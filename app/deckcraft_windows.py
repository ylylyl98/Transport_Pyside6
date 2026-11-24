"""Discover DeckCraft control windows and observe mouse clicks for an active connection."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import os
from pathlib import Path
from queue import SimpleQueue
import shutil
import socket
import struct
import subprocess
import sys
import threading
from time import monotonic, sleep


@dataclass(frozen=True)
class DeckCraftWindow:
    hwnd: int
    pid: int
    port: int


def _api(dll, name, result, *arguments):
    function = getattr(dll, name)
    function.restype = result
    function.argtypes = arguments
    return function


class _NativeWindows:
    def __init__(self):
        user = self.user = ctypes.WinDLL("user32", use_last_error=True)
        kernel = self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        hwnd, dword, boolean = wintypes.HWND, wintypes.DWORD, wintypes.BOOL
        self.foreground = _api(user, "GetForegroundWindow", hwnd)
        self.visible = _api(user, "IsWindowVisible", boolean, hwnd)
        self.minimized = _api(user, "IsIconic", boolean, hwnd)
        self.show = _api(user, "ShowWindow", boolean, hwnd, ctypes.c_int)
        self.focus = _api(user, "SetForegroundWindow", boolean, hwnd)
        self.title = _api(user, "GetWindowTextW", ctypes.c_int, hwnd, wintypes.LPWSTR, ctypes.c_int)
        self.thread_for_window = _api(user, "GetWindowThreadProcessId", dword, hwnd, ctypes.POINTER(dword))
        self.ancestor = _api(user, "GetAncestor", hwnd, hwnd, wintypes.UINT)
        self.window_at = _api(user, "WindowFromPoint", hwnd, wintypes.POINT)
        self.to_client = _api(user, "ScreenToClient", boolean, hwnd, ctypes.POINTER(wintypes.POINT))
        self.client_rect = _api(user, "GetClientRect", boolean, hwnd, ctypes.POINTER(wintypes.RECT))
        self.open_process = _api(kernel, "OpenProcess", wintypes.HANDLE, dword, boolean, dword)
        self.process_image = _api(kernel, "QueryFullProcessImageNameW", boolean, wintypes.HANDLE,
                                  dword, wintypes.LPWSTR, ctypes.POINTER(dword))
        self.close_handle = _api(kernel, "CloseHandle", boolean, wintypes.HANDLE)

    def pid(self, hwnd):
        pid = wintypes.DWORD()
        self.thread_for_window(hwnd, ctypes.byref(pid))
        return pid.value

    def executable(self, pid):
        process = self.open_process(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not process:
            return None
        try:
            size = wintypes.DWORD(32768)
            path = ctypes.create_unicode_buffer(size.value)
            if self.process_image(process, 0, path, ctypes.byref(size)):
                return Path(path.value)
        finally:
            self.close_handle(process)
        return None

    def frames(self):
        found = []
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        enum = _api(self.user, "EnumWindows", wintypes.BOOL, callback_type, wintypes.LPARAM)

        @callback_type
        def visit(hwnd, _unused):
            title = ctypes.create_unicode_buffer(1024)
            if self.visible(hwnd) and self.title(hwnd, title, len(title)) and title.value.startswith("DeckCraft"):
                pid = self.pid(hwnd)
                executable = self.executable(pid)
                if executable and executable.name.casefold() == "deckcraft.exe":
                    found.append((hwnd, pid, executable))
            return True

        if not enum(visit, 0):
            raise ctypes.WinError(ctypes.get_last_error())
        return found

    def viewport_point(self, hwnd, x, y):
        point = wintypes.POINT(x, y)
        hit = self.window_at(point)
        if not hit or self.ancestor(hit, 2) != hwnd:  # GA_ROOT
            return None
        rect = wintypes.RECT()
        if not self.to_client(hwnd, ctypes.byref(point)) or not self.client_rect(hwnd, ctypes.byref(rect)):
            return None
        if rect.left <= point.x < rect.right and rect.top <= point.y < rect.bottom:
            return ((point.x - rect.left) / (rect.right - rect.left),
                    (point.y - rect.top) / (rect.bottom - rect.top))
        return None


def _loopback_ports():
    dll = ctypes.WinDLL("iphlpapi", use_last_error=True)
    table = _api(dll, "GetExtendedTcpTable", wintypes.DWORD, ctypes.c_void_p,
                 ctypes.POINTER(wintypes.DWORD), wintypes.BOOL, wintypes.ULONG, ctypes.c_int, wintypes.ULONG)
    size = wintypes.DWORD()
    table(None, ctypes.byref(size), False, socket.AF_INET, 3, 0)  # TCP_TABLE_OWNER_PID_LISTENER
    loopback = int.from_bytes(socket.inet_aton("127.0.0.1"), "little")
    for _ in range(3):
        if size.value < 4:
            break
        data = ctypes.create_string_buffer(size.value)
        result = table(data, ctypes.byref(size), False, socket.AF_INET, 3, 0)
        if result == 0:
            ports = {}
            count, = struct.unpack_from("<I", data)
            for index in range(count):
                _state, address, port, _remote, _remote_port, pid = struct.unpack_from("<6I", data, 4 + index * 24)
                if address == loopback:
                    ports.setdefault(pid, set()).add(socket.ntohs(port & 0xffff))
            return ports
        if result != 122:  # ERROR_INSUFFICIENT_BUFFER
            break
    raise OSError("Could not read the Windows TCP listener table")


def _registered_executables():
    import winreg

    key = r"Software\Microsoft\Windows\CurrentVersion\App Paths\deckcraft.exe"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, key) as entry:
                value, _ = winreg.QueryValueEx(entry, "")
                yield Path(os.path.expandvars(value).strip('"'))
        except OSError:
            continue


def _installation_candidates(recent):
    if configured := os.environ.get("DECKCRAFT_EXE"):
        yield Path(configured).expanduser()
    if recent:
        yield recent
    for program in ("deckcraft.exe", "deckcraft-cli.exe"):
        if found := shutil.which(program):
            yield Path(found).with_name("deckcraft.exe")
    yield from _registered_executables()
    for variable, subdir in (("LOCALAPPDATA", "Programs"), ("ProgramFiles", ""), ("ProgramFiles(x86)", "")):
        if root := os.environ.get(variable):
            yield Path(root) / subdir / "DeckCraft" / "deckcraft.exe"


def _free_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


class DeckCraftWindows:
    """Windows-only connection discovery. Call observe only for an active user connection."""

    def __init__(self):
        if sys.platform != "win32":
            raise OSError("DeckCraft control is supported on Windows only")
        self._native = _NativeWindows()
        self._discovery_lock = threading.Lock()
        self._launch_lock = threading.Lock()
        self._recent_executable = None
        self._windows = {}
        self._children = {}

    def connections(self):
        with self._discovery_lock:
            frames = self._native.frames()
            if frames:
                self._recent_executable = frames[0][2]
            ports = _loopback_ports() if frames else {}
            candidates = {}
            for hwnd, pid, _ in frames:
                listeners = ports.get(pid, ())
                if len(listeners) == 1:
                    candidates.setdefault(pid, []).append(DeckCraftWindow(hwnd, pid, next(iter(listeners))))
            # An endpoint belongs to one document window. Exclude ambiguous window mappings.
            self._windows = {items[0].hwnd: items[0] for items in candidates.values() if len(items) == 1}
            return tuple(self._windows.values())

    def launch(self, path=None):
        if path is not None:
            path = Path(path).expanduser().resolve(strict=True)
            if not path.is_file():
                raise ValueError("Choose a DeckCraft document file")
        with self._launch_lock:
            self.connections()
            self._children = {key: pair for key, pair in self._children.items() if pair[0].poll() is None}
            if path not in self._children:
                executable = next((item.resolve() for item in _installation_candidates(self._recent_executable)
                                   if item.name.casefold() == "deckcraft.exe" and item.is_file()), None)
                if executable is None:
                    raise FileNotFoundError("DeckCraft was not found. Set DECKCRAFT_EXE to its executable path.")
                port = _free_port()
                arguments = [str(executable), "--control", str(port)]
                if path is not None:
                    arguments.append(str(path))
                self._children[path] = subprocess.Popen(arguments, cwd=executable.parent), port
            process, port = self._children[path]
            deadline = monotonic() + 8
            while monotonic() < deadline:
                if (status := process.poll()) is not None:
                    self._children.pop(path, None)
                    raise RuntimeError(f"DeckCraft closed before its control connection was ready (exit code {status})")
                for window in self.connections():
                    if (window.pid, window.port) == (process.pid, port):
                        return window
                sleep(.08)
        raise RuntimeError("DeckCraft did not open a controlled window within 8 seconds")

    def activate(self, window):
        if window not in self.connections():
            return False
        native = self._native
        if native.foreground() == window.hwnd:
            return True
        foreground = native.foreground()
        if not foreground or native.pid(foreground) != os.getpid():
            return False
        if native.minimized(window.hwnd):
            native.show(window.hwnd, 9)  # SW_RESTORE
        if native.foreground() == foreground:
            native.focus(window.hwnd)
        deadline = monotonic() + .3
        while monotonic() < deadline:
            if native.foreground() == window.hwnd:
                return True
            sleep(.015)
        return native.foreground() == window.hwnd

    def observe(self, callback, *, first_click=None, windows=None):
        available = frozenset(self.connections())
        allowed = available if windows is None else available.intersection(windows)
        if not allowed:
            raise ValueError("No verified DeckCraft window to observe")

        def foreground_window():
            hwnd = self._native.foreground()
            window = self._windows.get(hwnd)
            if window in allowed and self._native.visible(hwnd) and self._native.pid(hwnd) == window.pid:
                return window
            return None

        observer = _MouseObserver(self._native, foreground_window, callback, first_click)
        observer.start()
        return observer


class _ClickSequence:
    """Pair deliberate clicks within the Windows time and distance settings."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.down = None
        self.previous = None

    def receive(self, pressed, time_ms, x, y, hit, interval, width, height):
        if hit is None:
            self.reset()
            return None
        window = hit[0]

        def nearby(other):
            return (other and other[0] == window and abs(x - other[2]) <= width // 2
                    and abs(y - other[3]) <= height // 2)

        if pressed:
            previous, self.previous = self.previous, None
            if nearby(previous) and ((time_ms - previous[1]) & 0xffffffff) <= interval:
                self.down = None
                return True, hit
            self.down = (window, time_ms, x, y)
        else:
            down, self.down = self.down, None
            if nearby(down):
                self.previous = down
                return False, hit
        return None


class _MouseEvent(ctypes.Structure):
    _fields_ = (("point", wintypes.POINT), ("data", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("extra", ctypes.c_size_t))


class _MouseObserver:
    def __init__(self, native, foreground_window, callback, first_click):
        self.native = native
        self.foreground_window = foreground_window
        self.callback = callback
        self.first_click = first_click
        self.ready = threading.Event()
        self.stopping = threading.Event()
        self.queue = SimpleQueue()
        self.error = None
        self.thread_id = None
        self.hook_thread = threading.Thread(target=self._run, name="deckcraft-mouse", daemon=True)
        self.dispatch_thread = threading.Thread(target=self._dispatch, name="deckcraft-click", daemon=True)

    def start(self):
        self.dispatch_thread.start()
        self.hook_thread.start()
        if not self.ready.wait(2) or self.error:
            self.close()
            raise RuntimeError("Could not start the DeckCraft mouse observer") from self.error

    def close(self, timeout=2):
        self.stopping.set()
        if self.thread_id:
            post = _api(self.native.user, "PostThreadMessageW", wintypes.BOOL, wintypes.DWORD,
                        wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
            post(self.thread_id, 0x0012, 0, 0)  # WM_QUIT
        self.queue.put(None)
        deadline = monotonic() + timeout
        for thread in (self.hook_thread, self.dispatch_thread):
            if thread is not threading.current_thread():
                thread.join(max(0., deadline - monotonic()))
        return not self.hook_thread.is_alive() and not self.dispatch_thread.is_alive()

    def _dispatch(self):
        while (item := self.queue.get()) is not None and not self.stopping.is_set():
            double, coordinates = item
            handler = self.callback if double else self.first_click
            if handler:
                try:
                    handler(*coordinates)
                except Exception:
                    # A caller error must not stop native input or capture subsequent events.
                    continue

    def _run(self):
        try:
            self._run_hook()
        except Exception as error:
            self.error = error
        finally:
            self.thread_id = None
            self.ready.set()
            self.queue.put(None)

    def _run_hook(self):
        user, kernel = self.native.user, self.native.kernel
        uint, hwnd, handle = wintypes.UINT, wintypes.HWND, wintypes.HANDLE
        point_dpi = _api(user, "SetThreadDpiAwarenessContext", handle, handle)
        point_dpi(-4)  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
        window_dpi = _api(user, "GetDpiForWindow", uint, hwnd)
        metric = _api(user, "GetSystemMetricsForDpi", ctypes.c_int, ctypes.c_int, uint)
        interval = _api(user, "GetDoubleClickTime", uint)
        result = ctypes.c_ssize_t
        callback_type = ctypes.WINFUNCTYPE(result, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
        install = _api(user, "SetWindowsHookExW", handle, ctypes.c_int, callback_type,
                       wintypes.HINSTANCE, wintypes.DWORD)
        next_hook = _api(user, "CallNextHookEx", result, handle, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
        uninstall = _api(user, "UnhookWindowsHookEx", wintypes.BOOL, handle)
        message_args = (ctypes.POINTER(wintypes.MSG), hwnd, uint, uint)
        peek = _api(user, "PeekMessageW", wintypes.BOOL, *message_args, uint)
        get = _api(user, "GetMessageW", ctypes.c_int, *message_args)
        thread_id = _api(kernel, "GetCurrentThreadId", wintypes.DWORD)
        clicks = _ClickSequence()

        @callback_type
        def deliver(code, message, data):
            if code == 0 and message in (0x0201, 0x0202) and not self.stopping.is_set():
                try:
                    window = self.foreground_window()
                    if window is None:
                        clicks.reset()
                    else:
                        event = ctypes.cast(data, ctypes.POINTER(_MouseEvent)).contents
                        x, y = event.point.x, event.point.y
                        point = self.native.viewport_point(window.hwnd, x, y)
                        dpi = window_dpi(window.hwnd) or 96
                        hit = (window, *point) if point is not None else None
                        action = clicks.receive(message == 0x0201, event.time, x, y, hit,
                                                interval(), metric(36, dpi), metric(37, dpi))
                        if action is not None:
                            self.queue.put(action)
                except Exception:
                    clicks.reset()
            return next_hook(None, code, message, data)

        message = wintypes.MSG()
        peek(ctypes.byref(message), None, 0, 0, 0)  # Ensure PostThreadMessage can reach this thread.
        hook = install(14, deliver, None, 0)  # WH_MOUSE_LL
        if not hook:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            self.thread_id = thread_id()
            self.ready.set()
            while not self.stopping.is_set() and get(ctypes.byref(message), None, 0, 0) > 0:
                pass
        finally:
            uninstall(hook)
