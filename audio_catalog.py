from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
import math
import ntpath
from pathlib import Path, PureWindowsPath
import re
from tempfile import TemporaryDirectory
from urllib.parse import quote
from urllib.request import Request, urlopen

import soundfile as sf

from app_info import APP_NAME, APP_VERSION


AUDIO_WEBSITE = 'https://z-mixer.zhangruiyang.top'
AUDIO_SUFFIXES = ('.wav', '.mp3', '.flac', '.ogg', '.aif', '.aiff')
MAX_AUDIO_SIZE = 32 * 1024 * 1024


@dataclass(frozen=True)
class Sound:
    name: str
    file: str
    category: str
    duration: float
    size: int
    sha256: str


def _fetch(path, limit):
    request = Request(AUDIO_WEBSITE + path, headers={'User-Agent': f'{APP_NAME}/{APP_VERSION}'})
    with urlopen(request, timeout=12) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError('服务器返回的数据过大，请刷新音效库。')
    return data


def _valid_filename(filename):
    path = PureWindowsPath(filename)
    if path.name != filename or path.suffix.lower() not in AUDIO_SUFFIXES:
        return False
    if hasattr(ntpath, 'isreserved'):
        return not ntpath.isreserved(filename)
    return not path.is_reserved() and not re.search(r'[<>:"/\\|?*\x00-\x1f]', filename)


def parse_catalog(data):
    try:
        catalog = json.loads(data)
        if catalog['version'] != 1 or not isinstance(catalog['sounds'], list):
            raise ValueError
        sounds = []
        seen = set()
        for item in catalog['sounds']:
            sound = Sound(**item)
            if not all(isinstance(value, str) and value.strip() and len(value) <= 220
                       for value in (sound.file, sound.name, sound.category)):
                raise ValueError
            if (not _valid_filename(sound.file) or sound.file.casefold() in seen
                    or type(sound.size) is not int or sound.size <= 0
                    or type(sound.duration) not in (int, float) or not math.isfinite(sound.duration)
                    or sound.duration <= 0
                    or not re.fullmatch('[0-9a-f]{64}', sound.sha256)):
                raise ValueError
            seen.add(sound.file.casefold())
            sounds.append(sound)
        return sounds
    except (KeyError, TypeError, ValueError, OverflowError, RecursionError) as error:
        raise ValueError('无法识别网站的音效清单，请稍后刷新。') from error


def fetch_catalog(directory):
    sounds = parse_catalog(_fetch('/catalog.json', 1024 * 1024))
    sizes = {sound.size for sound in sounds if sound.size <= MAX_AUDIO_SIZE}
    installed = {}
    if directory.is_dir():
        for path in directory.iterdir():
            try:
                if (path.suffix.lower() in AUDIO_SUFFIXES and path.is_file()
                        and not path.is_symlink() and path.stat().st_size in sizes):
                    installed[sha256(path.read_bytes()).hexdigest()] = path
            except OSError:
                continue  # The preset may have been moved while the library was opening.
    return sounds, installed


def sound_bytes(sound, local=None):
    # The mixer decodes entire clips into memory. Keep limits per clip, not per catalog.
    if sound.size > MAX_AUDIO_SIZE or sound.duration > 600:
        raise ValueError('这段音频超过 32 MB 或 10 分钟，请打开网页浏览。')
    if local is not None:
        try:
            with local.open('rb') as stream:
                data = stream.read(sound.size + 1)
            if sha256(data).hexdigest() == sound.sha256:
                return data
        except OSError:
            pass
    data = _fetch('/audio/' + quote(sound.file, safe=''), sound.size)
    if len(data) != sound.size or sha256(data).hexdigest() != sound.sha256:
        raise ValueError('音频校验失败，请刷新后重试。')
    try:
        with sf.SoundFile(BytesIO(data)) as audio:
            if not 0 < audio.frames / audio.samplerate <= 600 or audio.frames * audio.channels > 32_000_000:
                raise ValueError('音频长度异常，无法添加或试听。')
    except sf.SoundFileError as error:
        raise ValueError('无法读取音频格式，请刷新后重试。') from error
    return data


def add_sound(directory, sound, data):
    directory.mkdir(parents=True, exist_ok=True)
    original = directory / sound.file
    # Keep partial writes out of the scanner. Windows rename fails if the target already exists.
    with TemporaryDirectory(dir=directory) as staging:
        temporary = Path(staging) / 'download.tmp'
        temporary.write_bytes(data)
        target = original
        number = 1
        while True:
            if not target.exists() and not target.is_symlink():
                try:
                    return temporary.rename(target)
                except FileExistsError:
                    pass  # Another instance finished first.
            if (target.is_file() and not target.is_symlink() and target.stat().st_size == sound.size
                    and target.read_bytes() == data):
                return target
            number += 1
            target = original.with_stem(f'{original.stem} ({number})')
