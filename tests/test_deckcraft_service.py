"""Offline service coordination with fake DeckCraft windows and control ports."""
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
from threading import Event, get_ident
from time import monotonic, sleep
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication, QEvent
from shiboken6 import isValid

from app.quick.deckcraft_service import DeckCraftService


PNG = b"\x89PNG\r\n\x1a\n"


@dataclass(frozen=True)
class Window:
    port: int


class Windows:
    def __init__(self):
        self.connected = (Window(7979),)
        self.observed = []
        self.activated = []
        self.launched = []
        self.on_launch = None

    def connections(self):
        return self.connected

    def observe(self, callback, *, first_click, windows):
        observer = SimpleNamespace(closed=Event(), double=callback, first=first_click, watched=windows)
        observer.close = observer.closed.set
        self.observed.append(observer)
        return observer

    def launch(self, path):
        self.launched.append(path)
        window = Window(7980)
        self.connected = (*self.connected, window)
        self.on_launch(window, path)
        return window

    def activate(self, window):
        self.activated.append(window)
        return True


class Client:
    def __init__(self):
        self.document = None
        self.usable = True
        self.viewport = object()
        self.viewports = []
        self.captures = []
        self.image = PNG + b"sample"

    def current_document_path(self):
        if not self.usable:
            raise RuntimeError("Not a DeckCraft control endpoint")
        return self.document

    def capture_viewport(self):
        viewport = self.viewport
        self.viewports.append(get_ident())
        return viewport

    def capture_picture_at(self, x, y, *, viewport):
        self.captures.append((x, y, viewport))
        return SimpleNamespace(image_bytes=self.image)


class DeckCraftServiceTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).absolute()
        self.windows = Windows()
        self.clients = {7979: Client(), 7980: Client()}
        self.windows.on_launch = lambda window, path: setattr(self.clients[window.port], "document", path)
        self.views = []
        self.statuses = []
        self.requests = []
        self.resolver = lambda data, root: root / "sample_view.json"
        self.service = DeckCraftService(windows=self.windows, client_factory=self.clients.__getitem__,
                                        resolver=self.resolve)
        self.service.set_root(self.root)
        self.service.viewRequested.connect(lambda path: self.views.append((path, get_ident())))
        self.service.statusMessage.connect(self.statuses.append)
        self.addCleanup(self.service.close)

    def resolve(self, data, root):
        self.requests.append((data, root, get_ident()))
        return self.resolver(data, root)

    def wait_for(self, predicate):
        deadline = monotonic() + 3
        while monotonic() < deadline:
            QCoreApplication.processEvents()
            if predicate():
                return
            sleep(.005)
        self.fail(f"DeckCraft service did not settle. Status messages: {self.statuses}")

    def start(self):
        self.service.start()
        self.wait_for(lambda: bool(self.windows.observed))
        return self.windows.observed[0]

    def gesture(self, observer):
        window = self.windows.connected[0]
        observer.first(window, .3, .4)
        observer.double(window, .31, .41)

    def test_requires_explicit_start_and_delivers_a_verified_view_on_gui_thread(self):
        QCoreApplication.processEvents()
        self.assertEqual(self.windows.observed, [])
        observer = self.start()
        self.gesture(observer)
        self.wait_for(lambda: bool(self.views))
        client = self.clients[7979]
        self.assertEqual(client.captures, [(.31, .41, client.viewport)])
        self.assertEqual(self.requests[0][:2], (PNG + b"sample", self.root))
        self.assertNotEqual(self.requests[0][2], get_ident())
        self.assertEqual(self.views, [(str(self.root / "sample_view.json"), get_ident())])
        self.service.close()
        self.assertTrue(observer.closed.wait(1))
        self.gesture(observer)
        QCoreApplication.processEvents()
        self.assertEqual(len(self.views), 1)

    def test_rejects_a_discovered_port_until_read_only_handshake_succeeds(self):
        self.clients[7979].usable = False
        self.service.start()
        self.wait_for(lambda: bool(self.statuses))
        self.assertIn("Waiting", self.statuses[-1])
        self.assertEqual(self.windows.observed, [])
        self.clients[7979].usable = True
        self.service.start()
        self.wait_for(lambda: bool(self.windows.observed))
        self.windows.connected = ()
        self.wait_for(lambda: self.windows.observed[0].closed.is_set())

    def test_unrelated_picture_and_missing_first_viewport_are_silent(self):
        observer = self.start()
        client = self.clients[7979]
        client.viewport = None
        self.gesture(observer)
        self.wait_for(lambda: bool(client.viewports))
        client.viewport = object()
        client.image = b"JPEG"
        self.gesture(observer)
        self.wait_for(lambda: len(client.captures) == 1)
        self.assertEqual(self.requests, [])
        client.image = PNG + b"unrelated"
        self.resolver = lambda *_args: None
        self.gesture(observer)
        self.wait_for(lambda: bool(self.requests))
        self.assertEqual(self.views, [])
        self.assertTrue(all("restore" not in message for message in self.statuses))

    def test_root_change_discards_resolution_already_in_flight(self):
        waiting, resume = Event(), Event()
        self.addCleanup(resume.set)

        def delayed(_data, root):
            waiting.set()
            resume.wait(2)
            return root / "sample_view.json"

        self.resolver = delayed
        observer = self.start()
        self.gesture(observer)
        self.assertTrue(waiting.wait(1))
        new_root = self.root / "next"
        self.service.set_root(new_root)
        resume.set()
        self.gesture(observer)
        self.wait_for(lambda: bool(self.views))
        self.assertEqual(self.views, [(str(new_root / "sample_view.json"), get_ident())])

    def test_identified_picture_reports_missing_view_without_stopping_listener(self):
        def no_saved_view(_data, _root):
            raise ValueError("Saved view for this image was not found.")

        self.resolver = no_saved_view
        observer = self.start()
        self.gesture(observer)
        self.wait_for(lambda: any("Saved view" in message for message in self.statuses))
        self.assertEqual(self.views, [])
        self.resolver = lambda _data, root: root / "restored_view.json"
        self.gesture(observer)
        self.wait_for(lambda: bool(self.views))
        self.assertEqual(self.views[0][0], str(self.root / "restored_view.json"))

    def test_closed_service_does_not_emit_an_error_after_qobject_deletion(self):
        resolving, resume = Event(), Event()
        self.addCleanup(resume.set)

        def late_error(_data, _root):
            resolving.set()
            resume.wait(2)
            raise ValueError("This error arrived after disconnect.")

        self.resolver = late_error
        observer = self.start()
        self.gesture(observer)
        self.assertTrue(resolving.wait(1))
        worker = self.service._thread
        with patch.object(threading, "excepthook") as error:
            self.service.close()
            self.service.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            self.assertFalse(isValid(self.service))
            resume.set()
            self.wait_for(lambda: not worker.is_alive())
            error.assert_not_called()
        self.assertTrue(observer.closed.is_set())
        self.assertNotIn("This error arrived after disconnect.", "\n".join(self.statuses))

    def test_reuses_already_open_deck_and_launches_only_an_explicit_new_selection(self):
        first = self.root / "current.deckcraft"
        second = self.root / "open.pptx"
        first.touch()
        second.touch()
        self.clients[7979].document = first
        self.service.launch(first)
        self.wait_for(lambda: bool(self.windows.activated))
        self.assertEqual(self.windows.launched, [])
        self.service.launch(second)
        self.wait_for(lambda: len(self.windows.observed) == 2)
        self.assertEqual(self.windows.launched, [second])
        first_observer, latest_observer = self.windows.observed
        self.assertTrue(first_observer.closed.is_set())
        self.assertEqual(latest_observer.watched, set(self.windows.connected))
