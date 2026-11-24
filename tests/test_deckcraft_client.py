import json
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image

from app.deckcraft_client import DeckCraftClient, DeckCraftError


def png_bytes():
    output = BytesIO()
    Image.new('RGB', (20, 10), 'blue').save(output, format='PNG')
    return output.getvalue()


class ScriptedDeckCraft(DeckCraftClient):
    def __init__(self):
        super().__init__(65432)
        self.png = png_bytes()
        self.ui = {
            'window': [1000, 600], 'canvasRect': [200, 100, 800, 500], 'slideRect': [300, 130, 650, 360],
            'ui': {'view': 'normal', 'pane': None, 'ruler': False}, 'tool': {'kind': 'select'},
            'documents': [{'path': None, 'title': 'Presentation1'}],
        }
        self.document = {
            'path': None, 'title': 'Presentation1', 'selection': {'slide': 0, 'target': {'kind': 'slides'}, 'shapes': [22]},
            'slides': [{'id': 10}, {'id': 11}], 'slideSize': [960, 540], 'dirty': True, 'undo': 'Insert Picture',
            'media': [{'id': 54, 'name': 'plot.png', 'bytes': len(self.png)}],
        }
        self.slide = {'id': 10, 'shapes': [{'id': 22, 'box': [100, 100, 400, 200], 'rotation': 0, 'kind': 'picture'}]}
        self.shape = {'id': 22, 'name': 'Picture 1', 'kind': {'type': 'picture', 'fill': {'media': 54}}}
        self.requests = []
        self.after_export = lambda: None
        self.archive_picture = self.shape

    def _request(self, method, params, *, timeout=2):
        self.requests.append((method, params))
        if method == 'ui.inspect':
            return self.ui
        if method == 'document.inspect':
            return self.document
        command, args = params['command'], params['params']
        if command == 'slide.inspect':
            return self.slide
        if command == 'shape.inspect':
            return {'shape': self.shape}
        if command == 'file.export':
            with ZipFile(args['path'], 'w') as archive:
                archive.writestr('presentation.json', json.dumps({
                    'presentation': {'slides': [{'id': self.slide['id'], 'shapes': [self.archive_picture]}]},
                }))
                archive.writestr('media/54', self.png)
            self.after_export()
            return {}
        raise AssertionError(f'Unexpected DeckCraft command {command}')

    def point(self, x=300, y=200):
        left, top, width, height = self.ui['slideRect']
        return ((left + width * x / self.document['slideSize'][0]) / self.ui['window'][0],
                (top + height * y / self.document['slideSize'][1]) / self.ui['window'][1])

    def export_requests(self):
        return [params['params'] for method, params in self.requests
                if method == 'engine.execute' and params['command'] == 'file.export']


class DeckCraftClientTests(unittest.TestCase):
    def test_reads_embedded_png_from_unsaved_presentation_and_discards_copy(self):
        client = ScriptedDeckCraft()
        self.assertIsNone(client.current_document_path())
        first = client.capture_viewport()
        picture = client.capture_picture_at(*client.point(), viewport=first)
        self.assertEqual((picture.document_path, picture.slide_id, picture.shape_id), (None, 10, 22))
        self.assertEqual(picture.image_bytes, client.png)
        temporary = Path(client.export_requests()[0]['path'])
        self.assertFalse(temporary.exists())
        self.assertEqual(client.export_requests()[0]['format'], 'deckcraft')
        self.assertTrue(client.document['dirty'])

    def test_deckcraft_format_pane_shift_uses_first_geometry_for_same_picture(self):
        client = ScriptedDeckCraft()
        point = client.point()
        first = client.capture_viewport()
        client.ui['ui']['pane'] = 'format'
        client.ui['slideRect'] = [650, 130, 300, 170]
        self.assertIsNone(client.capture_picture_at(*point))
        picture = client.capture_picture_at(*point, viewport=first)
        self.assertEqual(picture.shape_id, 22)

    def test_rejects_changed_slide_shape_and_unsaved_media(self):
        for field in ('slide', 'shape', 'media'):
            with self.subTest(field=field):
                client = ScriptedDeckCraft()
                prior = client.capture_viewport()
                if field == 'slide':
                    client.document['selection']['slide'] = 1
                elif field == 'shape':
                    client.document['selection']['shapes'] = [23]
                else:
                    client.document['media'][0]['id'] = 55
                self.assertIsNone(client.capture_picture_at(*client.point(), viewport=prior))
                self.assertEqual(client.export_requests(), [])

    def test_rejects_duplicate_unsaved_title_and_clicks_through_foreground_objects(self):
        client = ScriptedDeckCraft()
        original = dict(client.ui['documents'][0])
        client.ui['documents'].append(original)
        self.assertIsNone(client.capture_viewport())
        client.ui['documents'].pop()
        first = client.capture_viewport()
        client.slide['shapes'].append({'id': 23, 'kind': 'shape', 'box': [200, 100, 300, 200], 'rotation': 0})
        self.assertIsNone(client.capture_picture_at(*client.point(), viewport=first))
        self.assertEqual(client.export_requests(), [])

    def test_does_not_accept_export_when_active_selection_or_picture_changes(self):
        client = ScriptedDeckCraft()
        point = client.point()
        first = client.capture_viewport()
        client.archive_picture = {**client.shape, 'name': 'A different picture'}
        self.assertIsNone(client.capture_picture_at(*point, viewport=first))
        client.archive_picture = client.shape
        client.after_export = lambda: client.document['selection'].update(shapes=[23])
        self.assertIsNone(client.capture_picture_at(*point, viewport=first))

    def test_reports_unreachable_local_endpoint_and_rejects_invalid_port(self):
        with self.assertRaisesRegex(DeckCraftError, 'valid local port'):
            DeckCraftClient(0)
        with patch('app.deckcraft_client.socket.create_connection', side_effect=ConnectionRefusedError):
            with self.assertRaisesRegex(DeckCraftError, 'connection is unavailable'):
                DeckCraftClient(65432).current_document_path()

    def test_payload_schema_errors_are_deckcraft_errors(self):
        client = ScriptedDeckCraft()
        client.document['path'] = 45
        with self.assertRaisesRegex(DeckCraftError, 'usable document'):
            client.current_document_path()
        client = ScriptedDeckCraft()
        client.ui['tool'] = {}
        with self.assertRaisesRegex(DeckCraftError, 'usable editor selection'):
            client.capture_viewport()


if __name__ == '__main__':
    unittest.main()
