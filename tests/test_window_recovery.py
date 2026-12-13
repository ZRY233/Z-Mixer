import ctypes
import json
import sounddevice as sd
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import tkinter as tk
from unittest import TestCase
from unittest.mock import Mock, patch

from app import APP_ICON, RUNNING_ICON, MixerWindow
from audio_catalog import Sound
from device_watch import IMMNotificationClient
from mixer import Device
import system_tray


MIC = Device(1, 'USB Mic', 2, 48000)
CABLE = Device(2, 'CABLE Input (VB-Audio Virtual Cable)', 2, 48000)
SPEAKER = Device(3, 'Speakers', 2, 48000)
HEADSET = Device(4, 'Headphones', 2, 48000)


class WindowTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.config = self.base / 'config.json'
        self.config.write_text(json.dumps(dict(auto_check_updates=False, microphone=MIC.name,
                                               output=CABLE.name, input_channels=2)))
        self.root = tk.Tk()
        self.root.attributes('-alpha', 0)
        reset = patch('app.reset_audio_devices')
        reset.start()
        self.addCleanup(reset.stop)
        devices = patch('app.audio_devices', return_value=([], [SPEAKER], -1, 3))
        self.devices = devices.start()
        self.addCleanup(devices.stop)
        self.window = MixerWindow(self.root, self.config, self.base / 'audio')
        self.addCleanup(self.window.close)
        self.root.update()

    def wait(self, condition):
        deadline = monotonic() + 3
        while not condition():
            self.assertLess(monotonic(), deadline)
            self.root.update()
            sleep(.005)

    def test_preset_normalization_checkbox_and_autosave(self):
        w = self.window
        group = w.clip_amount.master
        check = next(widget for widget in group.winfo_children() if widget.winfo_class() == 'TCheckbutton')
        self.assertEqual(check['text'], '音量均衡')
        self.assertFalse(w.mixer.normalize_presets)
        volumes = w.mixer.mic_gain, w.mixer.clip_gain, w.mixer.system_gain
        check.invoke()
        self.assertTrue(w.mixer.normalize_presets)
        self.assertEqual(volumes, (w.mixer.mic_gain, w.mixer.clip_gain, w.mixer.system_gain))
        self.wait(lambda: w.save_id is None)
        self.assertTrue(json.loads(self.config.read_text(encoding='utf8'))['normalize_presets'])
        check.invoke()
        self.assertFalse(w.mixer.normalize_presets)

    def test_missing_preferences_autosave_and_notification_recovery(self):
        w = self.window
        self.assertEqual(w.mic_box.current(), -1)
        self.assertEqual(w.output_box.current(), -1)
        w.clip_volume.set(23)
        w.mute.set(True)
        w.loop.set(True)
        w.rate_box.set('48 kHz')
        w.rate_box.event_generate('<<ComboboxSelected>>')
        self.wait(lambda: w.save_id is None)
        saved = json.loads(self.config.read_text(encoding='utf8'))
        self.assertEqual((saved['microphone'], saved['output']), (MIC.name, CABLE.name))
        self.assertEqual((saved['input_rate'], saved['input_channels']), (48000, 2))
        self.assertTrue(saved['mute'] and saved['loop'])
        self.assertEqual(saved['clip_volume'], 23)
        self.devices.return_value = ([MIC], [SPEAKER, CABLE, HEADSET], 1, 4)
        callback = w.device_watch.callback.QueryInterface(IMMNotificationClient)
        callback.OnDeviceAdded('USB')
        callback.OnDeviceStateChanged('USB', 1)
        self.wait(lambda: w.mic_box.current() == 0)
        self.assertEqual(w.output_box.get(), CABLE.name)
        self.assertEqual(w.preview_device, HEADSET)
        self.assertEqual(self.devices.call_count, 2)
        w.output_box.current(0)
        w.output_box.event_generate('<<ComboboxSelected>>')
        self.wait(lambda: w.save_id is None)
        self.assertEqual(json.loads(self.config.read_text(encoding='utf8'))['output'], SPEAKER.name)

    def test_opening_each_dropdown_refreshes_once_before_showing_choices(self):
        w = self.window
        self.devices.return_value = ([MIC], [SPEAKER, CABLE], 1, 3)
        for count, box, expected in ((2, w.mic_box, MIC), (3, w.output_box, CABLE)):
            box.event_generate('<ButtonPress-1>', x=10, y=10)
            self.root.update()
            try:
                self.assertTrue(box.instate(['pressed']))
                self.assertEqual(self.devices.call_count, count)
                self.assertIn(expected.name, box['values'])
                self.assertEqual(box.get(), expected.name)
            finally:
                box.tk.call('ttk::combobox::Unpost', box)
                self.root.update()

    def test_refresh_keeps_preview_cursor_when_output_index_changes(self):
        w = self.window
        self.devices.return_value = ([MIC], [Device(9, SPEAKER.name, 2, 48000)], 1, 9)
        cursor = Mock(position=4321, finished=False)
        w.mixer.preview_clips = {'preview': cursor}
        w.mixer.preview_stream = Mock()
        with patch('mixer.sd.OutputStream') as stream:
            w._refresh_devices()
            self.assertEqual(stream.call_args.kwargs['device'], 9)
            self.assertIs(w.mixer.preview_clips['preview'], cursor)
            self.assertEqual(cursor.position, 4321)

    def test_monitor_waits_for_original_device_without_speaker_fallback(self):
        w = self.window
        self.devices.return_value = ([MIC], [CABLE, HEADSET, SPEAKER], 1, 4)
        w._refresh_devices()
        w.use_monitor.set(True)
        with patch('mixer.sd.Stream') as stream, patch('mixer.sd.OutputStream') as monitor:
            stream.return_value = Mock(device=(1, 2), samplerate=48000, channels=(2, 2),
                                       dtype=('float32', 'float32'), active=True)
            w._toggle()
            self.assertEqual(monitor.call_args.kwargs['device'], 4)
            self.devices.return_value = ([MIC], [CABLE, SPEAKER], 1, 3)
            w._refresh_devices()
            self.assertTrue(w.use_monitor.get())
            self.assertIsNone(w.mixer.monitor_stream)
            self.assertEqual(monitor.call_count, 1)
            self.devices.return_value = ([MIC], [CABLE, SPEAKER, Device(9, HEADSET.name, 2, 48000)], 1, 3)
            w._refresh_devices()
            self.assertEqual(monitor.call_args.kwargs['device'], 9)
            self.assertEqual(monitor.call_count, 2)
            self.assertIsNotNone(w.mixer.stream)
            self.devices.return_value = ([], [CABLE, SPEAKER], -1, 3)
            w._refresh_devices()
            self.assertIsNone(w.mixer.stream)

    def test_background_download_survives_close_and_reopen(self):
        w = self.window
        sounds = [Sound(str(i), f'{i}.wav', '分类', 1, 4, str(i)*64) for i in range(3)]
        gate = Event()

        def download(sound):
            gate.wait(2)
            if sound is sounds[1]:
                raise ValueError('test')
            return b'data'

        with patch('audio_library.fetch_catalog', return_value=(sounds, {})), \
                patch('audio_library.sound_bytes', side_effect=download):
            w._open_audio_library()
            lib = w.audio_library
            self.wait(lambda: lib.job is None)
            lib._select_all()
            lib.add_selected()
            lib.close()
            self.assertTrue(lib.hidden)
            with patch('app.messagebox.askyesno', return_value=False):
                w._request_exit()
            self.assertFalse(w.closed)
            w._open_audio_library()
            self.assertIs(w.audio_library, lib)
            self.assertFalse(lib.hidden)
            lib.close()
            gate.set()
            self.wait(lambda: w.audio_library is None)
            self.assertEqual([p.name for p in w.presets], ['0.wav', '2.wav'])
            self.assertIn('失败 1', w.playback_status.get())

    def test_tray_active_controls_window_close_but_not_explicit_exit(self):
        w = self.window
        close_command = self.root.protocol('WM_DELETE_WINDOW')
        self.assertFalse(w.tray_active)
        with patch.object(w, '_request_exit') as exit_app, patch('system_tray._track', return_value=4), \
                patch('system_tray._append', wraps=system_tray._append) as append:
            self.root.tk.call(close_command)
            exit_app.assert_called_once()
            for enabled in (True, False):
                w.tray.events.append('menu')
                w._poll_tray()
                self.assertEqual(w.tray_active, enabled)
                saved = json.loads(self.config.read_text(encoding='utf8'))
                self.assertEqual(saved['tray_active'], enabled)
                if enabled:
                    w.tray.events.append('exit')
                    w._poll_tray()
                    self.assertEqual(exit_app.call_count, 2)
            flags = [call.args[1] for call in append.call_args_list if call.args[3] == '托盘活跃']
            self.assertEqual(flags, [0, 0x08])
            self.root.tk.call(close_command)
            self.assertEqual(exit_app.call_count, 3)

    def test_window_and_tray_icons_follow_mixing(self):
        w = self.window
        def taskbar_icon():
            return ctypes.windll.user32.SendMessageW(w.tray.window, 0x7F, 1, 0)  # WM_GETICON, ICON_BIG

        initial = taskbar_icon()
        self.assertTrue(initial)
        self.devices.return_value = ([MIC], [CABLE, SPEAKER], 1, 3)
        w._refresh_devices()
        idle = w.tray.data.icon
        self.assertTrue(idle)
        with patch.object(w, '_start_stream', side_effect=sd.PortAudioError('failed')), \
                patch('app.messagebox.showerror'):
            w._toggle()
        self.assertEqual(w.tray.data.icon, idle)
        self.assertEqual(taskbar_icon(), initial)
        with patch('mixer.sd.Stream') as stream, patch.object(
                self.root, 'iconbitmap', wraps=self.root.iconbitmap) as set_icon:
            stream.return_value = Mock(device=(1, 2), samplerate=48000, channels=(2, 2),
                                       dtype=('float32', 'float32'), active=True)
            w._toggle()
            self.assertTrue(w.tray.data.icon)
            self.assertNotEqual(w.tray.data.icon, idle)
            set_icon.assert_called_with(str(RUNNING_ICON))
            active = taskbar_icon()
            self.assertTrue(active)
            self.assertNotEqual(active, initial)
            w._toggle()
            set_icon.assert_called_with(str(APP_ICON))
        self.assertEqual(w.tray.data.icon, idle)
        self.assertTrue(taskbar_icon())
        self.assertNotEqual(taskbar_icon(), active)

    def test_tray_restore_and_toggle(self):
        w = self.window
        if not w.tray.available:
            self.skipTest('需要 Windows Explorer 托盘')
        w.tray_active = True
        self.root.tk.call(self.root.protocol('WM_DELETE_WINDOW'))
        self.assertEqual(self.root.state(), 'withdrawn')
        self.assertFalse(w.closed)
        system_tray._post(w.tray.window, system_tray._TRAY, 1, 0x202)
        self.wait(lambda: self.root.state() == 'normal')
        with patch.object(w, '_toggle') as toggle, patch('system_tray._track', return_value=2):
            w.tray.events.append('menu')
            w._poll_tray()
            toggle.assert_called_once()
