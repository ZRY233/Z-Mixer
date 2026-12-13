import ctypes
from ctypes import wintypes
from pathlib import Path
from tempfile import TemporaryDirectory
import tkinter as tk
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np
import soundfile as sf

from app import MixerWindow
from preset_hotkeys import GlobalHotkeys, Hotkey, WM_HOTKEY


class HotkeyPlaybackTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        config = base / 'config.json'
        config.write_text('{"auto_check_updates":false}')
        directory = base / 'audio'
        directory.mkdir()
        self.files = [directory / name for name in ('a.wav', 'b.wav')]
        for path in self.files:
            sf.write(path, np.zeros(128, dtype='f'), 48000)
        self.root = tk.Tk()
        self.root.attributes('-alpha', 0)
        with patch('app.audio_devices', return_value=([], [], -1, -1)):
            window = self.window = MixerWindow(self.root, config, directory)
        self.addCleanup(window.close)
        self.root.update()
        self.root.after_cancel(window.tick_id)  # No 60 ms UI polling during these tests.
        self.assertIsNone(window.hotkey_id)
        self.hwnd = self.root.winfo_id()
        keys = window.global_hotkeys = GlobalHotkeys(self.hwnd)
        # Use the real window procedure without claiming any system shortcuts.
        keys._register = Mock(return_value=True)
        keys._unregister = Mock(return_value=True)
        window.preset_hotkeys = dict(zip(self.files, (Hotkey(0, 'F1'), Hotkey(0, 'F2'))))
        window._sync_preset_hotkeys()
        window.mixer.stream = SimpleNamespace(active=True, samplerate=48000)
        self.addCleanup(setattr, window.mixer, 'stream', None)
        self.played = []
        window.mixer.play = lambda path, *_: self.played.append(path)

    def press(self, *ids):
        post = ctypes.WinDLL('user32').PostMessageW
        post.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        post.restype = wintypes.BOOL
        for identifier in ids:
            self.assertTrue(post(self.hwnd, WM_HOTKEY, identifier, 0))

    def pump_until(self, done):
        def check():
            if done():
                self.root.quit()
            else:
                self.root.after(5, check)

        timer = self.root.after(2000, self.root.quit)
        self.root.after(5, check)
        self.root.mainloop()
        self.root.after_cancel(timer)
        self.assertTrue(done())

    def test_hotkeys_play_without_meter_refresh_and_stop_polling_when_unbound(self):
        self.press(1)
        self.pump_until(lambda: bool(self.played))
        self.assertEqual(self.played, self.files[:1])
        self.assertIsNone(self.window.playback_id)
        self.window.preset_hotkeys.clear()
        self.window._sync_preset_hotkeys()
        self.pump_until(lambda: self.window.hotkey_id is None)

    def test_parallel_hotkeys_and_recording(self):
        self.window.parallel_playback.set(True)
        self.press(1, 2)
        self.pump_until(lambda: len(self.played) == 2)
        self.assertCountEqual(self.played, self.files)
        self.window.hotkey_window = recorder = Mock(recording=True)
        self.press(2)
        self.pump_until(lambda: recorder.record_hotkey.called)
        recorder.record_hotkey.assert_called_once_with(Hotkey(0, 'F2'))
        self.assertFalse(self.window.playback.pending)
        self.assertEqual(len(self.played), 2)

    def test_loop_hotkey_stops_only_its_clip_then_restarts(self):
        w = self.window
        del w.mixer.play  # Use real playback cursors without opening an audio device.
        w.loop.set(True)
        w.parallel_playback.set(True)
        a, b = self.files
        self.press(1, 2)
        self.pump_until(lambda: len(w.mixer.clips) == 2)
        first, other = w.mixer.clips[a], w.mixer.clips[b]
        self.assertTrue(first.loop)
        self.press(1)
        self.pump_until(lambda: a not in w.mixer.clips)
        self.assertIs(w.mixer.clips[b], other)
        self.press(1)
        self.pump_until(lambda: a in w.mixer.clips)
        self.assertIsNot(first, w.mixer.clips[a])

    def test_loop_pair_cancels_pending_playback_in_one_poll(self):
        w = self.window
        w.loop.set(True)
        keys = w.global_hotkeys
        keys.pressed.extend([keys.by_id[1]] * 2)
        self.pump_until(lambda: not keys.pressed and w.playback_id is None)
        self.assertFalse(w.playback.pending)
        self.assertFalse(self.played)

    @patch('mixer.sd.OutputStream')
    def test_loop_preview_hotkey_and_manual_preview(self, output):
        w = self.window
        w.mixer.stream = None
        w.preview_device = SimpleNamespace(index=1, channels=2, sample_rate=48000)
        w.loop.set(True)
        a = self.files[0]
        self.press(1)
        self.pump_until(lambda: a in w.mixer.preview_clips)
        self.assertTrue(w.mixer.preview_clips[a].loop)
        self.press(1)
        self.pump_until(lambda: not w.mixer.preview_clips)
        output.return_value.close.assert_called_once()
        w._preview_selected(a)
        self.pump_until(lambda: a in w.mixer.preview_clips)
        self.assertFalse(w.mixer.preview_clips[a].loop)

    def test_non_loop_repeated_key_restarts(self):
        self.press(1)
        self.pump_until(lambda: len(self.played) == 1)
        self.press(1)
        self.pump_until(lambda: len(self.played) == 2)
        self.assertEqual(self.played, [self.files[0]] * 2)
