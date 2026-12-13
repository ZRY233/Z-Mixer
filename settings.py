"""Load and atomically replace local settings, preserving an unreadable original."""
import json
import re
from pathlib import Path
from tempfile import NamedTemporaryFile


class SettingsStore:
    def __init__(self, path: Path, legacy=None):
        self.path = path
        self.legacy = legacy
        self._invalid = None
        self.read_error = None

    def load(self):
        """Return the settings and whether a new local file needs to be written."""
        self._invalid = self.read_error = None
        source = self.path
        try:
            raw = source.read_bytes()
        except FileNotFoundError:
            if self.legacy is None:
                return {}, True
            source = self.legacy
            try:
                raw = source.read_bytes()
            except OSError:
                return {}, True
        except OSError as error:
            self.read_error = error
            return {}, False

        try:
            data = json.loads(raw.decode('utf-8-sig'))
            if not isinstance(data, dict):
                raise ValueError('配置文件最外层应为 JSON 对象。')
        except (ValueError, RecursionError):
            if source == self.path:
                self._invalid = raw
            return {}, True
        return data, source != self.path

    def save(self, data):
        if self.read_error is not None:
            raise self.read_error
        path = self.path
        path.parent.mkdir(parents=True, exist_ok=True)
        if self._invalid is not None:
            with NamedTemporaryFile(dir=path.parent, prefix=f'{path.stem}.invalid-',
                                    suffix=path.suffix, delete=False) as backup:
                backup.write(self._invalid)
            self._invalid = None
        payload = json.dumps(data, indent=2, ensure_ascii=False) + '\n'
        # Keep the three top-level percentages numeric, with two decimal places.
        payload = re.sub(
            r'^(  "(?:mic|clip|system)_volume": )([0-9.eE+-]+)(?=,?$)',
            lambda m: f'{m[1]}{round(float(m[2])):.2f}', payload, flags=re.MULTILINE)
        stream = NamedTemporaryFile(dir=path.parent, prefix=f'{path.stem}.', suffix='.tmp', delete=False)
        temporary = Path(stream.name)
        try:
            with stream:
                stream.write(payload.encode('utf-8'))
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def saved_volume(saved, key, default):
    value = saved.get(key)
    return round(value) if type(value) in (int, float) and 0 <= value <= 100 else default
