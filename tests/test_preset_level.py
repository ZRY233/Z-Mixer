from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np
import soundfile as sf

from mixer import Device, Mixer
from playback import PlaybackController
from preset_level import prepare_preset
from stream_audio import StreamSource


class PresetLevelTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'preset.wav'
        self.mixer = Mixer()
        self.playback = PlaybackController(self.mixer)
        self.addCleanup(self.playback.close)
        self.tone = np.sin(2 * np.pi * np.arange(4800) / 48).astype('f')[:, None]

    def load(self, amplitude):
        self.path = self.path.with_name(f'{amplitude}.wav')
        sf.write(self.path, self.tone * amplitude, 48000, subtype='FLOAT')
        return self.playback.cache.request(self.path, 48000).result(2)

    def render(self):
        out = np.empty((4800, 2), 'f')
        self.mixer._mix(np.zeros_like(out), out, len(out), None, False)
        return out

    def test_slider_and_live_toggle_on_different_presets(self):
        mixer = self.mixer
        soft = self.load(.025)
        loud = self.load(.8)
        mixer.normalize_presets = True
        for volume in (0, .25, .5, 1):
            mixer.clip_gain = volume
            mixer.play('a', soft, True)
            first = self.render()
            mixer.clips.clear()
            mixer.play('b', loud, True)
            second = self.render()
            np.testing.assert_allclose(first, second, atol=1e-6)
            self.assertAlmostEqual(float(np.sqrt(np.mean(second ** 2))), .1 * volume, places=6)
            mixer.clips.clear()
        mixer.play('a', soft, True)
        mixer.play('b', loud, True)
        np.testing.assert_allclose(self.render(), 2 * second, atol=1e-6)
        mixer.normalize_presets = False
        np.testing.assert_allclose(self.render()[:, :1], self.tone * .825, atol=1e-6)
        self.assertFalse(soft.samples.flags.writeable)

    def test_other_sources_unchanged_and_monitor_matches_mix(self):
        mixer = self.mixer
        mixer.normalize_presets = True
        mixer.clip_gain = .5
        mixer.mic_gain = .5
        mixer.system_gain = .25
        mixer.monitor_sources = (False, True, False)
        mixer._monitor_buffer = Mock()
        system = SimpleNamespace(read_into=lambda out: out.fill(.4))
        mixer.system_inputs = {1: SimpleNamespace(buffer=system)}
        mixer.play('a', self.load(.025), True)
        out = np.empty((4800, 2), 'f')
        mixer._mix(np.full_like(out, .3), out, len(out), None, False)
        monitor = mixer._monitor_buffer.write.call_args.args[0]
        np.testing.assert_allclose(out - monitor, .25, atol=1e-6)
        self.assertAlmostEqual(float(np.sqrt(np.mean(monitor ** 2))), .05, places=6)

    @patch('mixer.sd.OutputStream')
    def test_preview_and_uninstalled_catalog(self, output):
        mixer = self.mixer
        mixer.normalize_presets = True
        mixer.clip_gain = 1
        device = Device(7, 'Headphones', 2, 48000)
        soft = self.load(.025)
        mixer.play_preview('local', soft, device)
        render = output.call_args.kwargs['callback']
        out = np.empty((4800, 2), 'f')
        render(out, len(out), None, False)
        self.assertAlmostEqual(float(np.sqrt(np.mean(out ** 2))), .1, places=6)
        online = self.playback.cache.request('hash', 48000, BytesIO(self.path.read_bytes())).result(2)
        mixer.play_preview('online', online, device)
        render(out, len(out), None, False)
        np.testing.assert_allclose(out[:, :1], self.tone * .025, atol=1e-6)

    def test_silence_peak_protection_and_stereo_balance(self):
        silence = np.zeros_like(self.tone)
        self.assertEqual(prepare_preset(silence, 48000).gain, 1.0)
        stereo = np.hstack([self.tone, .5 * self.tone])
        padded = np.pad(stereo, ((4800, 9600), (0, 0)))
        self.assertAlmostEqual(prepare_preset(stereo, 48000).gain, prepare_preset(padded, 48000).gain)
        impulse = self.tone * .04
        impulse[0] = .8
        preset = prepare_preset(impulse, 48000)
        self.assertLessEqual(float(np.max(preset.samples)) * preset.gain, .971)

    @patch('audio_cache.MAX_CLIP_BYTES', 512)
    def test_streamed_audio_uses_bounded_excerpts(self):
        sf.write(self.path, np.tile(.05 * self.tone, (100, 1)), 48000)
        preset = self.playback.cache.request(self.path, 48000).result(2)
        self.assertIsInstance(preset.samples, StreamSource)
        self.assertAlmostEqual(preset.gain, 2 ** .5 * 2, places=3)
        self.assertEqual(self.playback.cache.size, 0)
