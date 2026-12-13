from ctypes import addressof, c_int16
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np

from mixer import AudioBuffer, Mixer
from system_audio import AUDCLNT_BUFFERFLAGS_SILENT, SystemAudioCapture


class MixerTests(TestCase):
    def test_int16_mono_gain_and_saturation(self):
        mixer = Mixer()
        source = np.array([[32767, 32767], [-32768, -32768], [1234, -1234]], dtype=np.int16)
        target = np.empty((3, 2), dtype='f')
        mixer.mic_gain = 2
        mixer._mix(source, target, 3, None, False)
        np.testing.assert_array_equal(target, [[1, 1], [-1, -1], [0, 0]])
        self.assertEqual(mixer.levels, (2, 1))
        self.assertGreater(mixer.clipping_until, 0)

    def test_monitor_routes_do_not_leak_between_blocks(self):
        mixer = Mixer()
        mixer._mix_stereo = True
        mixer.clip_gain = mixer.system_gain = .5
        monitor = mixer._monitor_buffer = Mock()
        system = SimpleNamespace(read_into=lambda block: block.fill(.25))
        mixer.system_inputs = {1: SimpleNamespace(buffer=system)}
        samples = np.full((3, 1), .5, dtype='f')
        samples.setflags(write=False)
        mixer.play('loop', samples, True)
        for flags in range(7, -1, -1):
            mic, clip, desktop = mixer.monitor_sources = tuple(bool(flags & bit) for bit in (1, 2, 4))
            source = np.tile(np.array([.125, -.125], dtype='f'), (37, 1))
            target = np.empty_like(source)
            mixer._mix(source, target, len(target), None, False)
            np.testing.assert_array_equal(target, source + .375)
            np.testing.assert_array_equal(monitor.write.call_args.args[0], source * mic + .25 * clip + .125 * desktop)
        np.testing.assert_array_equal(samples, .5)

    def test_variable_block_sizes_and_stereo_to_mono(self):
        mixer = Mixer()
        mixer.clip_gain = 1
        mixer.play('loop', np.array([[.5, 1], [-.5, 0]], dtype='f'), True)
        mixer._mix(np.zeros((4097, 1), 'f'), np.empty((4097, 1), 'f'), 4097, None, False)
        work = mixer._buffers.work
        for frames in (128, 1024, 4):
            out = np.empty((frames, 1), dtype='f')
            mixer._mix(np.zeros_like(out), out, frames, None, False)
            np.testing.assert_array_equal(out[:, 0], np.tile([-.25, .75], frames // 2))
            self.assertIs(mixer._buffers.work, work)

    def test_ring_buffer_overflow_wrap_and_underflow(self):
        buffer = AudioBuffer(100, 1)
        buffer.write(np.ones((18, 2), 'f'))
        buffer.write(np.tile(np.array([2, 4], dtype='f'), (6, 1)))
        out = np.empty((22, 1), dtype='f')
        buffer.read_into(out)
        np.testing.assert_array_equal(out[:, 0], [1] * 14 + [3] * 6 + [0, 0])
        buffer.write(np.ones((2, 1), 'f'))
        buffer.read_into(out)
        np.testing.assert_array_equal(out, 0)

    def test_capture_packets_copied_before_release(self):
        received = []
        capture = SystemAudioCapture(48000, lambda samples: received.append(samples.copy()))
        pcm = (c_int16 * 4)(-32768, 16384, -8192, 0)
        client = Mock()
        client.GetNextPacketSize.side_effect = [2, 2, 0]
        client.GetBuffer.side_effect = [(addressof(pcm), 2, 0), (None, 2, AUDCLNT_BUFFERFLAGS_SILENT)]
        client.ReleaseBuffer.side_effect = lambda frames: pcm.__setitem__(0, 0)
        capture._read_packets(client)
        np.testing.assert_array_equal(received[0], [[-1, .5], [-.25, 0]])
        np.testing.assert_array_equal(received[1], 0)
        self.assertEqual(client.ReleaseBuffer.call_count, 2)

    @patch('mixer.SystemAudioCapture')
    def test_capture_stop_signals_all_before_nonblocking_reaping(self, factory):
        captures = [Mock(), Mock(), Mock()]
        factory.side_effect = captures
        mixer = Mixer()
        mixer.stream = SimpleNamespace(samplerate=48000, channels=(1, 2))
        mixer.set_system_audio((11, 12, 13))
        mixer.set_system_audio((12,))
        captures[1].stop.assert_not_called()
        mixer.set_system_audio(())
        for capture in captures:
            capture.stop.assert_called_once()
            capture.wait_stopped.assert_not_called()
            capture.wait_stopped.side_effect = [False, True]
        mixer.reap_captures()
        for capture in captures:
            capture.wait_stopped.assert_called_once_with(0)
        mixer.reap_captures(timeout=.5)
        self.assertEqual(mixer._retiring, [])
