from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from app.deckcraft_windows import DeckCraftWindow, DeckCraftWindows, _ClickSequence, _NativeWindows


class ClickSequenceTests(unittest.TestCase):
    def setUp(self):
        self.sequence = _ClickSequence()
        self.window = DeckCraftWindow(100, 200, 300)

    def event(self, pressed, time, x=20, y=30, *, window=True):
        target = self.window if window is True else window
        hit = (target, 0.4, 0.6) if target else None
        return self.sequence.receive(pressed, time, x, y, hit, 500, 4, 6)

    def first(self, time):
        self.assertIsNone(self.event(True, time))
        self.assertEqual(self.event(False, (time + 20) & 0xffffffff), (False, (self.window, 0.4, 0.6)))

    def test_native_distance_interval_and_time_wrap(self):
        self.first(0xffffff00)
        self.assertEqual(self.event(True, 244, 22, 33), (True, (self.window, 0.4, 0.6)))
        self.assertIsNone(self.event(False, 260))
        for time, x, y in ((601, 20, 30), (600, 23, 30), (600, 20, 34)):
            with self.subTest(time=time, x=x, y=y):
                self.first(100)
                self.assertIsNone(self.event(True, time, x, y))
                self.sequence.reset()

    def test_unverified_clicks_and_drag_release_do_not_complete_a_pair(self):
        self.first(100)
        self.event(True, 220, window=None)
        self.assertIsNone(self.event(True, 250))
        self.sequence.reset()
        self.first(100)
        other = DeckCraftWindow(101, 201, 301)
        self.assertIsNone(self.event(True, 250, window=other))
        self.sequence.reset()
        self.event(True, 100)
        self.assertIsNone(self.event(False, 120, x=100))
        self.assertIsNone(self.event(True, 150))


@unittest.skipUnless(sys.platform == "win32", "Uses Windows discovery")
class WindowsAdapterTests(unittest.TestCase):
    def setUp(self):
        patch_native = patch("app.deckcraft_windows._NativeWindows")
        native = patch_native.start()
        self.addCleanup(patch_native.stop)
        self.adapter = DeckCraftWindows()
        self.native = native.return_value
        self.exe = Path("DeckCraft.exe")

    def test_discovery_rejects_ambiguous_frames_and_multiple_listeners(self):
        self.native.frames.return_value = [(39, 9, self.exe), (41, 10, self.exe), (42, 10, self.exe),
                                           (51, 11, self.exe), (61, 12, self.exe)]
        with patch("app.deckcraft_windows._loopback_ports", return_value={10: {8100}, 11: {8100, 8101}, 12: {8200}}):
            self.assertEqual(self.adapter.connections(), (DeckCraftWindow(61, 12, 8200),))

    def test_observer_checks_selected_foreground_window_and_live_pid(self):
        first, second = DeckCraftWindow(35, 10, 8080), DeckCraftWindow(36, 11, 8081)
        self.native.frames.return_value = [(35, 10, self.exe), (36, 11, self.exe)]
        self.native.visible.return_value = True
        with patch("app.deckcraft_windows._loopback_ports", return_value={10: {8080}, 11: {8081}}), \
                patch("app.deckcraft_windows._MouseObserver") as observer:
            callback = Mock()
            self.adapter.observe(callback, windows=[first])
            foreground_window = observer.call_args.args[1]
            self.native.foreground.return_value = second.hwnd
            self.assertIsNone(foreground_window())
            self.native.pid.assert_not_called()
            self.native.foreground.return_value = first.hwnd
            self.native.pid.return_value = second.pid
            self.assertIsNone(foreground_window())
            self.native.pid.return_value = first.pid
            self.assertEqual(foreground_window(), first)
            observer.return_value.start.assert_called_once()
            self.native.frames.return_value = []
            with self.assertRaisesRegex(ValueError, "verified DeckCraft"):
                self.adapter.observe(callback)

    def test_launch_waits_for_owned_port_and_reuses_its_open_document(self):
        process = Mock(pid=123)
        process.poll.return_value = None
        window = DeckCraftWindow(12, 123, 4242)
        other_windows = (DeckCraftWindow(12, 123, 4243), DeckCraftWindow(13, 124, 4242))
        with TemporaryDirectory() as temp:
            exe, deck = Path(temp) / "DeckCraft.exe", Path(temp) / "example.deck"
            exe.touch()
            deck.touch()
            with patch.object(self.adapter, "connections", side_effect=[(), other_windows, (window,), (window,), (window,)]), \
                    patch("app.deckcraft_windows._installation_candidates", return_value=[exe]), \
                    patch("app.deckcraft_windows._free_port", return_value=window.port), \
                    patch("app.deckcraft_windows.sleep"), \
                    patch("app.deckcraft_windows.subprocess.Popen", return_value=process) as launch:
                self.assertEqual(self.adapter.launch(deck), window)
                self.assertEqual(self.adapter.launch(deck), window)
                launch.assert_called_once_with([str(exe.resolve()), "--control", "4242", str(deck.resolve())],
                                               cwd=exe.parent.resolve())

    def test_activation_refuses_to_steal_focus_from_another_application(self):
        window = DeckCraftWindow(12, 123, 4242)
        self.native.foreground.return_value = 10
        self.native.pid.return_value = 777
        with patch.object(self.adapter, "connections", return_value=(window,)), \
                patch("app.deckcraft_windows.os.getpid", return_value=1000):
            self.assertFalse(self.adapter.activate(window))
        self.native.focus.assert_not_called()


class ViewportGeometryTests(unittest.TestCase):
    def test_hit_requires_target_root_and_normalizes_points_inside_client(self):
        native = _NativeWindows.__new__(_NativeWindows)
        native.window_at = Mock(return_value=44)
        native.ancestor = Mock(return_value=42)

        def client(_, point):
            point._obj.x -= 200
            point._obj.y -= 100
            return True

        def rectangle(_, rect):
            rect._obj.right = 800
            rect._obj.bottom = 400
            return True

        native.to_client = Mock(side_effect=client)
        native.client_rect = Mock(side_effect=rectangle)
        self.assertIsNone(native.viewport_point(43, 600, 300))
        native.to_client.assert_not_called()
        self.assertEqual(native.viewport_point(42, 600, 300), (0.5, 0.5))
        self.assertIsNone(native.viewport_point(42, 1000, 300))
