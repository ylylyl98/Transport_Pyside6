"""Read live pictures through the local DeckCraft control channel."""

from __future__ import annotations

from dataclasses import dataclass, field
from io import BytesIO
import json
import math
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile

from PIL import Image


_MAX_REPLY = 16 * 1024 * 1024
_MAX_ARCHIVE_MEMBER = 64 * 1024 * 1024


class DeckCraftError(RuntimeError):
    """DeckCraft did not provide a usable control reply or picture."""


@dataclass(frozen=True)
class _Geometry:
    window: tuple[float, float]
    canvas: tuple[float, float, float, float]
    slide: tuple[float, float, float, float]
    view: str
    pane: str | None
    ruler: bool

    def point_at(self, x_fraction, y_fraction):
        x, y = x_fraction * self.window[0], y_fraction * self.window[1]
        if not _contains(self.canvas, x, y) or not _contains(self.slide, x, y):
            return None
        if self.ruler and (x < self.canvas[0] + 16 or y < self.canvas[1] + 16):
            return None
        return (x - self.slide[0]) / self.slide[2], (y - self.slide[1]) / self.slide[3]


@dataclass(frozen=True)
class _Selection:
    document_path: Path | None
    document_title: str
    slide_id: int
    slide_index: int
    shape_id: int
    slide_size: tuple[float, float]
    version: tuple = field(repr=False)


@dataclass(frozen=True)
class DeckCraftViewport:
    """Editor geometry and native selected-picture identity after the first click."""

    port: int
    geometry: _Geometry
    selection: _Selection


@dataclass(frozen=True)
class DeckCraftPicture:
    document_path: Path | None
    document_title: str
    slide_id: int
    shape_id: int
    image_bytes: bytes = field(repr=False)


def _is_number(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _positive_size(value):
    if (not isinstance(value, list) or len(value) != 2
            or not all(_is_number(item) and item > 0 for item in value)):
        raise DeckCraftError('DeckCraft did not report a usable window or slide size.')
    return tuple(value)


def _rect(value):
    if (not isinstance(value, list) or len(value) != 4 or not all(map(_is_number, value))
            or min(value[2:]) <= 0):
        raise DeckCraftError('DeckCraft did not report usable geometry.')
    return tuple(value)


def _contains(rect, x, y, rotation=0):
    left, top, width, height = rect
    angle = math.radians(rotation)
    dx, dy = x - left - width / 2, y - top - height / 2
    cosine, sine = math.cos(angle), math.sin(angle)
    return abs(dx * cosine + dy * sine) <= width / 2 and abs(dy * cosine - dx * sine) <= height / 2


def _gesture_geometry(first, current):
    if first == current:
        return current
    # Opening Format is DeckCraft's native double-click action on a picture.
    if (first.pane != 'format' and current.pane == 'format' and first.window == current.window
            and first.view == current.view and first.ruler == current.ruler):
        return first
    return None


def _hit_picture(slide, shape_id, x, y):
    shapes = slide['shapes']
    for index, shape in enumerate(shapes):
        if shape['id'] != shape_id:
            continue
        if shape['kind'] != 'picture' or shape.get('hidden') or not _contains(
            _rect(shape['box']), x, y, shape['rotation'],
        ):
            return False
        # A control query can momentarily see an old selection. Don't capture
        # it through a foreground shape covering the clicked point.
        for higher in shapes[index + 1:]:
            if higher.get('hidden'):
                continue
            try:
                bounds = _rect(higher['box'])
            except DeckCraftError:
                continue
            if _contains(bounds, x, y, higher['rotation']):
                return False
        return True
    return False


def _archive_bytes(archive, name):
    member = archive.getinfo(name)
    if member.file_size > _MAX_ARCHIVE_MEMBER:
        raise DeckCraftError("The captured DeckCraft picture is too large to read.")
    return archive.read(member)


class DeckCraftClient:
    def __init__(self, port):
        if type(port) is not int or not 1 <= port <= 65535:
            raise DeckCraftError('DeckCraft control requires a valid local port.')
        self.port = port

    def _request(self, method, params, *, timeout=2):
        request = json.dumps({'id': 1, 'method': method, 'params': params}).encode('utf-8') + b'\n'
        try:
            connection = socket.create_connection(('127.0.0.1', self.port), timeout=.8)
        except OSError as error:
            raise DeckCraftError("The selected DeckCraft window's control connection is unavailable.") from error
        try:
            with connection:
                connection.settimeout(timeout)
                connection.sendall(request)
                with connection.makefile('rb') as reader:
                    line = reader.readline(_MAX_REPLY + 1)
            if len(line) > _MAX_REPLY or not line.endswith(b'\n'):
                raise ValueError('invalid control reply framing')
            reply = json.loads(line)
            if not isinstance(reply, dict) or type(reply.get('id')) is not int or reply['id'] != 1:
                raise ValueError('unexpected control request ID')
            if reply.get('ok') is True and 'result' in reply and 'error' not in reply:
                return reply['result']
            if reply.get('ok') is not False or not isinstance(reply.get('error'), str) or 'result' in reply:
                raise ValueError('invalid control reply envelope')
        except (OSError, ValueError) as error:
            raise DeckCraftError('DeckCraft did not return a valid control reply.') from error
        raise DeckCraftError(reply['error'])

    def _command(self, command, *, timeout=2, **params):
        if command not in ('slide.inspect', 'shape.inspect', 'file.export'):
            raise DeckCraftError('This DeckCraft client only inspects the editing window and pictures.')
        return self._request('engine.execute', {'command': command, 'params': params}, timeout=timeout)

    def _document(self):
        try:
            document = self._request('document.inspect', {})
        except DeckCraftError as error:
            if str(error) == 'command `document.inspect` is not available right now: no presentation open':
                return None
            raise
        if (not isinstance(document, dict) or 'path' not in document
                or (document['path'] is not None and not isinstance(document['path'], str))):
            raise DeckCraftError('DeckCraft did not report a usable document.')
        return document

    def current_document_path(self) -> Path | None:
        document = self._document()
        return Path(document['path']) if document and document['path'] else None

    def capture_viewport(self) -> DeckCraftViewport | None:
        try:
            return self._capture_viewport()
        except (KeyError, TypeError, IndexError, AttributeError, ValueError) as error:
            raise DeckCraftError('DeckCraft did not report a usable editor selection.') from error

    def _capture_viewport(self):
        ui = self._request('ui.inspect', {})
        if any(ui.get(key) for key in ('home', 'backstage', 'dialog', 'showing', 'animPreview')):
            return None
        state = ui['ui']
        if (state['view'] not in ('normal', 'outline')
                or ui['tool']['kind'] != 'select' or not ui.get('slideRect') or not ui.get('canvasRect')):
            return None
        geometry = _Geometry(_positive_size(ui['window']), _rect(ui['canvasRect']), _rect(ui['slideRect']),
                             state['view'], state.get('pane'), bool(state.get('ruler')))
        document = self._document()
        if document is None:
            return None
        selection = document['selection']
        shapes = selection['shapes']
        if selection['target']['kind'] != 'slides' or selection.get('text') or len(shapes) != 1:
            return None
        identity = document['path'], document['title']
        if sum((tab['path'], tab['title']) == identity for tab in ui['documents']) != 1:
            return None
        index = selection['slide']
        slides = document['slides']
        if type(index) is not int or not 0 <= index < len(slides):
            return None
        # These edit and media details also distinguish unsaved revisions
        # whose selected shape ID remains unchanged after Change Picture.
        version = (document.get('dirty'), document.get('undo'), document.get('redo'),
                   json.dumps(document.get('media'), sort_keys=True),
                   json.dumps(slides[index], sort_keys=True))
        active = _Selection(Path(identity[0]) if identity[0] else None, identity[1], slides[index]['id'], index,
                            shapes[0], _positive_size(document['slideSize']), version)
        return DeckCraftViewport(self.port, geometry, active)

    def capture_picture_at(
        self, x_fraction, y_fraction, *, viewport: DeckCraftViewport | None = None,
    ) -> DeckCraftPicture | None:
        """Read the selected picture if the pointer and live editor agree."""
        try:
            return self._capture_picture_at(x_fraction, y_fraction, viewport)
        except (KeyError, TypeError, IndexError, AttributeError, ValueError) as error:
            raise DeckCraftError('DeckCraft did not report a usable picture.') from error

    def _capture_picture_at(self, x_fraction, y_fraction, viewport):
        if not all(_is_number(value) and 0 <= value < 1 for value in (x_fraction, y_fraction)):
            return None
        current = self.capture_viewport()
        if current is None:
            return None
        selection = current.selection
        first = viewport if viewport is not None else current
        if first.port != self.port or first.selection != selection:
            return None
        geometry = _gesture_geometry(first.geometry, current.geometry)
        point = geometry.point_at(x_fraction, y_fraction) if geometry else None
        if point is None:
            return None
        x, y = (value * size for value, size in zip(point, selection.slide_size))
        slide = self._command('slide.inspect', index=selection.slide_index)
        if slide['id'] != selection.slide_id or not _hit_picture(slide, selection.shape_id, x, y):
            return None
        shape = self._command('shape.inspect', id=selection.shape_id)['shape']
        if shape['kind']['type'] != 'picture' or shape.get('hidden'):
            return None
        image = self._export_picture(selection, shape)
        latest = self.capture_viewport()
        if (image is None or latest is None or latest.selection != selection
                or _gesture_geometry(first.geometry, latest.geometry) is None):
            return None
        return DeckCraftPicture(selection.document_path, selection.document_title, selection.slide_id,
                                selection.shape_id, image)

    def _export_picture(self, selection, expected_shape):
        # The control channel publishes media IDs. Export a native copy to a
        # private temporary path to read the original embedded PNG bytes.
        with TemporaryDirectory(prefix='transport-deckcraft-') as folder:
            snapshot = Path(folder) / 'snapshot.deckcraft'
            self._command('file.export', format='deckcraft', path=str(snapshot), timeout=65)
            try:
                with ZipFile(snapshot) as archive:
                    slides = json.loads(_archive_bytes(archive, 'presentation.json'))['presentation']['slides']
                    slide = next((item for item in slides if item['id'] == selection.slide_id), None)
                    if slide is None:
                        return None
                    shape = next((item for item in slide['shapes'] if item['id'] == selection.shape_id), None)
                    if shape != expected_shape:
                        return None
                    media_id = shape['kind']['fill']['media']
                    png = _archive_bytes(archive, f'media/{media_id}')
                with Image.open(BytesIO(png), formats=['PNG']) as image:
                    image.verify()
                return png
            except (OSError, BadZipFile, KeyError, TypeError, SyntaxError, ValueError, Image.DecompressionBombError) as error:
                raise DeckCraftError("Could not read the DeckCraft picture's embedded PNG.") from error
