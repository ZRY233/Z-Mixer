from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from unittest import TestCase
from unittest.mock import Mock

import numpy as np
import soundfile as sf

from audio_cache import AudioCache, load_clip
from mixer import Mixer
from playback import Playback, PlaybackController


class DecodeTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.paths = [Path(tmp.name) / f'{i}.wav' for i in range(6)]
        for path in self.paths:
            path.write_bytes(b'first')

    def cache(self, **kwargs):
        cache = AudioCache(**kwargs)
        self.addCleanup(cache.close)
        return cache

    def test_hits_eviction_and_large_files(self):
        decoder = Mock(side_effect=lambda path, rate: np.zeros((rate, 1), dtype=np.float32))
        cache = self.cache(max_bytes=80, decoder=decoder)
        a, b, c = self.paths[:3]
        first = cache.request(a, 10).result(2)
        cache.request(b, 10).result(2)
        self.assertIs(first, cache.request(a, 10).result(2))
        self.assertFalse(first.flags.writeable)
        cache.request(c, 10).result(2)
        self.assertIs(first, cache.request(a, 10).result(2))
        cache.request(b, 10).result(2)
        self.assertEqual(decoder.call_count, 4)
        for _ in range(2):
            cache.request(b, 21).result(2)
        self.assertEqual(decoder.call_count, 6)
        self.assertEqual(cache.size, 80)

    def test_rate_change_file_replacement_and_deletion(self):
        path = self.paths[0]
        sf.write(path, np.ones(80, dtype='f') * .25, 8000)
        cache = self.cache()
        first = cache.request(path, 8000).result(2)
        self.assertEqual(cache.request(path, 16000).result(2).shape, (160, 1))
        self.assertIs(cache.request(path, 8000).result(2), first)
        sf.write(self.paths[1], np.zeros(80, dtype='f'), 8000)
        self.paths[1].replace(path)
        self.assertFalse(cache.request(path, 8000).result(2).any())
        path.unlink()
        with self.assertRaises(FileNotFoundError):
            cache.request(path, 8000).result(2)

    def test_catalog_preview_uses_content_identity(self):
        data = BytesIO()
        sf.write(data, np.ones(32, dtype='f') * .5, 8000, format='WAV')
        decoder = Mock(wraps=load_clip)
        cache = self.cache(decoder=decoder)
        for _ in range(2):
            clip = cache.request('hash', 8000, BytesIO(data.getvalue())).result(2)
            np.testing.assert_array_equal(clip, .5)
        self.assertEqual(decoder.call_count, 1)

    def test_workers_deduplicate_limit_queue_and_cancel_unused(self):
        gate, busy, lock = Event(), Event(), Lock()
        calls = []

        def decode(path, rate):
            with lock:
                calls.append(path)
                if len(calls) == 2:
                    busy.set()
            gate.wait(3)
            return np.ones((1, 1), dtype='f')

        cache = self.cache(decoder=decode, workers=2, max_pending=2)
        self.addCleanup(gate.set)
        first = [cache.request(self.paths[0], 48000) for _ in range(12)]
        self.assertEqual(len(set(first)), 1)
        other = cache.request(self.paths[1], 48000)
        self.assertTrue(busy.wait(2))
        waiting = cache.request(self.paths[2], 48000)
        wanted = cache.request(self.paths[3], 48000)
        with self.assertRaises(ValueError):
            cache.request(self.paths[4], 48000).result(1)
        cache.retain({wanted})
        self.assertTrue(waiting.cancelled())
        self.assertEqual(len(calls), 2)
        gate.set()
        for job in (first[0], other, wanted):
            job.result(2)
        self.assertCountEqual(calls, [self.paths[i] for i in (0, 1, 3)])

    def test_mix_and_preview_can_cancel_independently(self):
        gate = Event()

        def decode(path, rate):
            gate.wait(3)
            return np.zeros((3, 1), dtype='f')

        controller = PlaybackController(Mixer(), self.cache(decoder=decode, workers=1))
        self.addCleanup(gate.set)
        a, b = self.paths[:2]
        controller.request(a, 44100, parallel=False)
        controller.request(a, 44100, parallel=False, preview=True)
        first = controller.pending[a]
        self.assertIs(controller.preview_pending[a], first)
        controller.request(b, 44100, parallel=False)
        self.assertEqual(list(controller.pending), [b])
        controller.stop({b}, preview=False)
        gate.set()
        first.result(2)
        self.assertFalse(list(controller.ready(controller.pending)))
        self.assertEqual([k for k, _ in controller.ready(controller.preview_pending)], [a])

    def test_failed_decode_can_retry(self):
        cache = self.cache(decoder=Mock(side_effect=[ValueError('invalid'), np.zeros((2, 1))]))
        with self.assertRaises(ValueError):
            cache.request(self.paths[0], 44100).result(2)
        self.assertEqual(len(cache.request(self.paths[0], 44100).result(2)), 2)

    def test_change_during_decode_does_not_cache_stale_audio(self):
        def decode(path, rate):
            if path.read_bytes() == b'first':
                path.write_bytes(b'changed')
            return np.ones((4, 1), dtype='f')

        cache = self.cache(decoder=decode)
        with self.assertRaisesRegex(ValueError, '已更改'):
            cache.request(self.paths[0], 44100).result(2)
        self.assertEqual(cache.size, 0)
        self.assertEqual(len(cache.request(self.paths[0], 44100).result(2)), 4)

    def test_latest_request_replaces_full_queue_and_stop_discards_result(self):
        started, gate = Event(), Event()

        def decode(path, rate):
            started.set()
            gate.wait(3)
            return np.zeros((4, 1), dtype='f')

        cache = self.cache(decoder=decode, workers=1, max_pending=1)
        self.addCleanup(gate.set)
        controller = PlaybackController(Mixer(), cache)
        a, b, c = self.paths[:3]
        controller.request(a, 48000, parallel=False)
        self.assertTrue(started.wait(2))
        controller.request(b, 48000, parallel=False)
        queued = controller.pending[b]
        controller.request(c, 48000, parallel=False)
        self.assertTrue(queued.cancelled())
        latest = controller.pending[c]
        for _ in range(12):
            controller.request(c, 48000, parallel=False)
            self.assertIs(controller.pending[c], latest)
        gate.set()
        self.assertEqual(len(latest.result(2)), 4)
        controller.stop_mix()
        self.assertFalse(list(controller.ready(controller.pending)))


class PlaybackTests(TestCase):
    def test_short_loops_across_variable_blocks(self):
        for length in (1, 2, 5, 97):
            samples = np.arange(length, dtype='f')[:, None]
            cursor = Playback(samples, True)
            scratch = np.empty((1024, 2), dtype='f')
            position = 0
            for frames in (2, 7, 1, 1024, 64):
                expected = samples[(np.arange(frames) + position) % length]
                np.testing.assert_array_equal(cursor.take(frames, scratch), expected)
                position = (position + frames) % length
                self.assertEqual(cursor.position, position)
            cursor.loop = False
            np.testing.assert_array_equal(cursor.take(1024), samples[position:])
            self.assertTrue(cursor.finished)
