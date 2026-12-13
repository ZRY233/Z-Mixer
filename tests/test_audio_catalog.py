from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import quote
import wave

from audio_catalog import AUDIO_WEBSITE, add_sound, fetch_catalog, parse_catalog, sound_bytes


class CatalogTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.directory = Path(folder.name) / 'audio'
        buffer = BytesIO()
        with wave.open(buffer, 'wb') as wav:
            wav.setparams((1, 2, 8000, 0, 'NONE', ''))
            wav.writeframes(bytes(1600))
        self.data = buffer.getvalue()
        self.entry = dict(name='测试', file='测试 #1.wav', category='系统提示音', duration=0.1,
                          size=len(self.data), sha256=sha256(self.data).hexdigest())
        self.catalog = json.dumps({'version': 1, 'sounds': [self.entry]}).encode()
        self.sound, = parse_catalog(self.catalog)

    def test_catalog_and_preview_do_not_install(self):
        with patch('audio_catalog.urlopen', side_effect=[BytesIO(self.catalog), BytesIO(self.data)]) as request:
            sounds, installed = fetch_catalog(self.directory)
            self.assertEqual(sounds, [self.sound])
            self.assertFalse(installed)
            self.assertEqual(request.call_count, 1)
            self.assertEqual(sound_bytes(self.sound), self.data)
            self.assertEqual(request.call_args.args[0].full_url, AUDIO_WEBSITE + '/audio/' + quote(self.sound.file))
        self.assertFalse(self.directory.exists())

    def test_duplicate_and_conflicting_names(self):
        self.directory.mkdir()
        original = self.directory / self.sound.file
        original.write_bytes(b'local file')
        added = add_sound(self.directory, self.sound, self.data)
        self.assertEqual(added.name, '测试 #1 (2).wav')
        self.assertEqual(original.read_bytes(), b'local file')
        self.assertEqual(add_sound(self.directory, self.sound, self.data), added)
        self.assertEqual(set(self.directory.iterdir()), {original, added})
        with patch('audio_catalog.urlopen', return_value=BytesIO(self.catalog)) as request:
            _, installed = fetch_catalog(self.directory)
            self.assertEqual(installed[self.sound.sha256], added)
            self.assertEqual(sound_bytes(self.sound, added), self.data)
            self.assertEqual(request.call_count, 1)

    def test_reject_unsafe_or_invalid_catalog(self):
        for filename in ('../clip.mp3', r'a\clip.mp3', 'c:clip.wav', 'NUL.wav', 'a:b.wav', 'clip.exe'):
            with self.subTest(filename), self.assertRaises(ValueError):
                parse_catalog(json.dumps({'version': 1, 'sounds': [dict(self.entry, file=filename)]}))
        for data in (b'<html>', b'{}', b'{"version":1,"sounds":[{}]}', b'{"version":1,"sounds":null}'):
            with self.subTest(data), self.assertRaises(ValueError):
                parse_catalog(data)

    def test_reject_partial_oversized_and_modified_downloads(self):
        for data in (self.data[:-1], self.data + b'x', self.data[:-1] + b'x'):
            with patch('audio_catalog.urlopen', return_value=BytesIO(data)), self.assertRaises(ValueError):
                sound_bytes(self.sound)
        self.assertFalse(self.directory.exists())
