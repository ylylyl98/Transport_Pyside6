"""Route gestures in a controlled DeckCraft window to the existing Analysis viewer."""
from __future__ import annotations

from pathlib import Path
from queue import Empty, Queue
from threading import Event, Lock, Thread
from time import monotonic

from PySide6.QtCore import QObject, Qt, Signal, Slot


_CONTROL_ERRORS = (OSError, RuntimeError, ValueError, KeyError, TypeError)


class DeckCraftService(QObject):
    viewRequested = Signal(str)
    statusMessage = Signal(str)
    _result = Signal(object, str, str)

    def __init__(self, parent=None, *, windows=None, client_factory=None, resolver=None):
        super().__init__(parent)
        if windows is None:
            from app.deckcraft_windows import DeckCraftWindows
            windows = DeckCraftWindows()
        if client_factory is None:
            from app.deckcraft_client import DeckCraftClient
            client_factory = DeckCraftClient
        if resolver is None:
            from app.analysis_plot_link import view_for_png
            resolver = view_for_png
        self._windows = windows
        self._client_factory = client_factory
        self._resolve = resolver
        self._scope = (0, None)
        self._commands = Queue()
        self._closed = Event()
        self._lifecycle = Lock()
        self._thread = None
        self._result.connect(self._deliver, Qt.ConnectionType.QueuedConnection)

    def start(self):
        """Enable discovery and gestures after the user requests a connection."""
        if self._closed.is_set():
            return
        if self._thread is None:
            self._thread = Thread(target=self._run, name="transport-deckcraft", daemon=True)
            self._thread.start()
        else:
            self._commands.put(("discover",))

    def set_root(self, root):
        scope, previous = self._scope
        folder = Path(root).absolute() if root else None
        if folder != previous:
            self._scope = (scope + 1, folder)

    def launch(self, path):
        if not self._closed.is_set():
            self.start()
            self._commands.put(("launch", Path(path).absolute()))

    def close(self):
        with self._lifecycle:
            if self._closed.is_set():
                return
            self._closed.set()
        self._commands.put(("close",))
        if self._thread is not None:
            self._thread.join(timeout=.25)

    @Slot(object, str, str)
    def _deliver(self, scope, view, status):
        if self._closed.is_set() or (scope is not None and scope != self._scope):
            return
        if view:
            self.viewRequested.emit(view)
        elif status:
            self.statusMessage.emit(status)

    def _status(self, text, scope=None):
        self._post(scope, "", text)

    def _post(self, scope, view, status):
        # The owner may delete this QObject once close returns, even if the
        # read-only control request is still completing on the worker.
        with self._lifecycle:
            if not self._closed.is_set() and (scope is None or scope == self._scope):
                self._result.emit(scope, view, status)

    def _on_first_click(self, window, x, y):
        self._queue_click("first", window, x, y)

    def _on_double_click(self, window, x, y):
        self._queue_click("double", window, x, y)

    def _queue_click(self, command, window, x, y):
        if not self._closed.is_set():
            self._commands.put((command, self._scope, monotonic(), window, x, y))

    def _connections(self, verified):
        current = {}
        for window in self._windows.connections():
            client = verified.get(window)
            if client is None:
                try:
                    client = self._client_factory(window.port)
                    client.current_document_path()
                except _CONTROL_ERRORS:
                    continue
            current[window] = client
        return current

    def _launch(self, path, clients):
        if path.suffix.lower() not in (".deckcraft", ".pptx") or not path.is_file():
            raise ValueError("Choose an existing .deckcraft or .pptx presentation.")
        for window, client in clients.items():
            try:
                current = client.current_document_path()
            except _CONTROL_ERRORS:
                continue
            if current is not None and Path(current).resolve() == path.resolve():
                if not self._closed.is_set():
                    self._windows.activate(window)
                return window, client
        if self._closed.is_set():
            return None
        window = self._windows.launch(path)
        client = self._client_factory(window.port)
        current = client.current_document_path()
        if current is None or Path(current).resolve() != path.resolve():
            raise ValueError("DeckCraft opened, but the selected presentation could not be confirmed.")
        return window, client

    def _run(self):
        observer = first = None
        stopping = False
        watched = frozenset()
        clients = {}
        last_status = None
        next_poll = 0
        try:
            while not self._closed.is_set():
                if monotonic() >= next_poll:
                    next_poll = monotonic() + 1
                    try:
                        clients = self._connections(clients)
                        if self._closed.is_set():
                            return
                        current_windows = frozenset(clients)
                        if observer is not None and (stopping or current_windows != watched):
                            stopping = observer.close() is False
                            if not stopping:
                                observer = None
                            first = None
                        if clients and observer is None:
                            observer = self._windows.observe(self._on_double_click, first_click=self._on_first_click,
                                                             windows=current_windows)
                            watched = current_windows
                        status = ("DeckCraft is connected. Double-click an exported Analysis picture in DeckCraft."
                                  if clients and observer is not None and not stopping else
                                  "Waiting for a controlled DeckCraft window. Open a presentation from Analysis or start DeckCraft with --control.")
                    except _CONTROL_ERRORS as exc:
                        clients, first = {}, None
                        status = f"DeckCraft connection failed. {exc}"
                    if status != last_status:
                        self._status(status)
                        last_status = status

                try:
                    command, *args = self._commands.get(timeout=max(0, next_poll - monotonic()))
                except Empty:
                    continue
                if self._closed.is_set():
                    return
                if command == "discover":
                    next_poll, last_status = 0, None
                    continue
                if command == "launch":
                    try:
                        opened = self._launch(args[0], self._connections(clients))
                        if opened is not None:
                            window, client = opened
                            clients[window] = client
                            next_poll = 0
                    except _CONTROL_ERRORS as exc:
                        self._status(f"Could not open the DeckCraft presentation. {exc}")
                    continue

                scope, clicked_at, window, x, y = args
                recent = monotonic() - clicked_at <= 2
                if not (recent and scope == self._scope and scope[1] and observer is not None
                        and not stopping and window in watched and window in clients):
                    first = None
                    continue
                try:
                    if window not in self._windows.connections():
                        first = None
                        next_poll = 0
                        continue
                    if command == "first":
                        viewport = clients[window].capture_viewport()
                        first = (scope, window, clicked_at, viewport) if viewport is not None else None
                    elif first is not None and first[:2] == (scope, window) and clicked_at - first[2] <= 5:
                        viewport, first = first[3], None
                        self._capture(clients[window], scope, x, y, viewport)
                    else:
                        first = None
                except _CONTROL_ERRORS as exc:
                    first = None
                    self._status(f"Could not restore the DeckCraft picture. {exc}", scope)
        finally:
            if observer is not None:
                observer.close()

    def _capture(self, client, scope, x, y, viewport):
        if not self._closed.is_set() and scope == self._scope:
            picture = client.capture_picture_at(x, y, viewport=viewport)
            if (picture is not None and picture.image_bytes.startswith(b"\x89PNG\r\n\x1a\n")
                    and not self._closed.is_set() and scope == self._scope):
                path = self._resolve(picture.image_bytes, scope[1])
                if path is not None:
                    self._post(scope, str(path), "")
