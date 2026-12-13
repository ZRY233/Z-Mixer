from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch

import numpy as np
import soundfile as sf
import soxr

from audio_cache import AudioCache, load_clip
from stream_audio import StreamSource, StreamPump


class StreamTests(TestCase):
    def setUp(self):
        self.pump = StreamPump()
        self.scratch = np.empty((2561, 2), dtype='f')
        self.addCleanup(self.shutdown)

    def shutdown(self):
        self.pump.close()
        if self.pump.thread:
            self.pump.thread.join(2)
            self.assertFalse(self.pump.thread.is_alive())

    def read(self, cursor, frames):
        deadline = monotonic() + 4
        result = []
        while frames and not cursor.finished:
            data = cursor.take(min(len(self.scratch), frames), self.scratch)
            if len(data):
                result.append(data.copy())
                frames -= len(data)
            else:
                sleep(.002)
            self.assertLess(monotonic(), deadline)
        self.assertIsNone(cursor.error)
        return np.concatenate(result)

    def test_long_source_never_uses_full_read_or_cache(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'large.wav'
            with sf.SoundFile(path, 'w', 48000, 2) as f:
                f.seek(48000 * 120)
                f.write(np.zeros((1, 2), dtype='f'))
            cache = AudioCache()
            self.addCleanup(cache.close)
            with patch.object(sf.SoundFile, 'read', side_effect=AssertionError):
                source = cache.request(path, 48000).result(2)
            self.assertIsInstance(source, StreamSource)
            self.assertEqual(cache.size, 0)
            self.assertEqual(len(source), 48000 * 120 + 1)
            cursor = self.pump.play(source, False)
            self.read(cursor, 16384)
            sleep(.1)
            self.assertLessEqual(sum(b.nbytes for b, _ in cursor.blocks), 8 * 8192 * 8)
            self.pump.release([cursor])
            self.assertTrue(cursor.released.is_set())
            path.rename(path.with_suffix('.released'))

    @patch('audio_cache.MAX_CLIP_BYTES', 128)
    def test_resampling_loops_and_independent_preview(self):
        for channels in (1, 2, 3):
            original = np.random.default_rng(42).uniform(-.5, .5, (44100, channels)).astype('f')
            data = BytesIO()
            sf.write(data, original, 44100, format='WAV', subtype='FLOAT')
            data.seek(0)
            source = load_clip(data, 48000)
            if channels > 2:
                original = original.mean(axis=1, keepdims=True)
            reference = soxr.resample(original, 44100, 48000, quality='HQ')
            mix = self.pump.play(source, True)
            preview = self.pump.play(source, False)
            np.testing.assert_allclose(self.read(mix, 48007), np.vstack((reference, reference[:7])), atol=1e-6)
            self.assertEqual(mix.position, 7)
            mix.loop = False
            np.testing.assert_allclose(self.read(mix, 48000), reference[7:], atol=1e-6)
            np.testing.assert_allclose(self.read(preview, 48000), reference, atol=1e-6)
            self.assertTrue(mix.finished and preview.finished)

    def test_missing_source_reports_failure(self):
        cursor = self.pump.play(StreamSource(b'invalid', 48000, 1, 48000), False)
        deadline = monotonic() + 2
        while not cursor.finished:
            self.assertLess(monotonic(), deadline)
            sleep(.01)
        self.assertTrue(cursor.error)
