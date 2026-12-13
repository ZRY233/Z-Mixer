import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from audio_sources import AudioSources
from settings import SettingsStore, saved_volume
from windows_apps import AudioApp


class SettingsTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'config.json'
        self.store = SettingsStore(self.path)

    def test_missing_invalid_and_recovery(self):
        self.assertEqual(self.store.load(), ({}, True))
        original = b'{"partial":'
        self.path.write_bytes(original)
        self.assertEqual(self.store.load(), ({}, True))
        self.store.save({'presets': []})
        self.store.save({'presets': ['提示音.wav']})
        backups = list(self.path.parent.glob('config.invalid-*.json'))
        self.assertEqual([p.read_bytes() for p in backups], [original])
        self.assertEqual(self.store.load(), ({'presets': ['提示音.wav']}, False))

    def test_unreadable_file_not_overwritten(self):
        self.path.write_bytes(b'{}')
        with patch.object(Path, 'read_bytes', side_effect=PermissionError):
            self.assertEqual(self.store.load(), ({}, False))
        with self.assertRaises(PermissionError):
            self.store.save({'x': 1})
        self.assertEqual(self.path.read_bytes(), b'{}')

    def test_failed_replace_keeps_previous_and_removes_temporary(self):
        self.store.save({'a': 1})
        with patch.object(Path, 'replace', side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                self.store.save({'a': 2})
        self.assertEqual(json.loads(self.path.read_text()), {'a': 1})
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_volume_format(self):
        data = {'mic_volume': 100, 'clip_volume': 0.0, 'system_volume': 20.3065}
        self.assertEqual(saved_volume(data, 'system_volume', 75), 20)
        self.store.save(data)
        raw = self.path.read_text()
        for key, value in [('mic_volume', 100), ('clip_volume', 0), ('system_volume', 20)]:
            self.assertIn(f'"{key}": {value:.2f}', raw)
            self.assertEqual(json.loads(raw)[key], value)

    def test_migration_and_validation(self):
        legacy = self.path.with_name('old.json')
        legacy.write_text('{"mic_volume": 75}', encoding='utf-8-sig')
        self.assertEqual(SettingsStore(self.path, legacy).load(), ({'mic_volume': 75}, True))
        for value in (False, None, '123', -1, 101, float('nan')):
            self.assertEqual(saved_volume({'gain': value}, 'gain', 65), 65)


class AudioSourcesTests(TestCase):
    def test_missing_apps_retained_and_child_capture_skipped(self):
        parent = AudioApp(12, 'player.exe', 'Player', 1, (), r'C:\player.exe')
        child = AudioApp(13, 'tab.exe', 'Tab', 2, (12,), r'C:\tab.exe')
        missing = {'executable': 'other.exe'}
        sources = AudioSources({'mode': 'processes', 'programs': [{'path': parent.executable_path}, missing]})
        matched, unavailable = sources.match([parent, child])
        self.assertEqual(matched, {12: parent})
        self.assertEqual(unavailable, [missing])
        with patch('audio_sources.AudioTarget', side_effect=lambda app: SimpleNamespace(app=app, alive=True)):
            sources.select(False, [parent, child], unavailable)
        self.assertIn(missing, sources.settings['programs'])
        self.assertEqual(sources.process_ids(), (12,))
        sources.targets[12].alive = False
        self.assertEqual(sources.process_ids(), (13,))
