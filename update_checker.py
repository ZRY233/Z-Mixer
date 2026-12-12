from dataclasses import dataclass
from http.client import HTTPException
from itertools import count
import json
from queue import SimpleQueue
import re
from sysconfig import get_platform
from threading import Thread
from urllib.parse import quote
from urllib.request import Request, urlopen

from app_info import APP_NAME, APP_VERSION, REPOSITORY, REPOSITORY_URL, WINDOWS_ARCHITECTURES


RELEASES_API = f'https://api.github.com/repos/{REPOSITORY}/releases'
VERSION_PATTERN = re.compile(r'v?(\d+(?:\.\d+)*)(?:[\s.-]*(alpha|beta|rc)[\s.-]*(\d+))?', re.IGNORECASE)
VERSION_STAGES = {'alpha': 0, 'beta': 1, 'rc': 2, '': 3}


@dataclass(frozen=True)
class AvailableUpdate:
    version: str
    release_url: str


@dataclass(frozen=True)
class UpdateCheckResult:
    update: AvailableUpdate | None = None
    failed: bool = False


def _version_key(version):
    match = VERSION_PATTERN.fullmatch(version)
    if match is None:
        return None
    numbers, stage, stage_number = match.groups()
    numbers = re.sub(r'(?:\.0+)+$', '', numbers)
    return tuple(map(int, numbers.split('.'))), VERSION_STAGES[(stage or '').lower()], int(stage_number or 0)


def _published_releases():
    for page in count(1):
        request = Request(f'{RELEASES_API}?per_page=100&page={page}', headers={
            'Accept': 'application/vnd.github+json',
            'User-Agent': APP_NAME,
        })
        with urlopen(request, timeout=6) as response:
            releases = json.load(response)
            has_next_page = 'rel="next"' in response.headers.get('Link', '')
        if not isinstance(releases, list):
            raise ValueError('Expected a list of GitHub releases')
        yield from releases
        if not has_next_page:
            return


def check_for_update(channel='stable'):
    architecture = WINDOWS_ARCHITECTURES.get(get_platform())
    best_version = _version_key(APP_VERSION)
    if architecture is None or best_version is None:
        return UpdateCheckResult(failed=True)

    prefix = f'{APP_NAME}-Windows-{architecture}-'
    available_update = None
    try:
        for release in _published_releases():
            if not isinstance(release, dict) or release.get('draft'):
                continue
            tag = release.get('tag_name')
            assets = release.get('assets')
            if not isinstance(tag, str) or not tag or not isinstance(assets, list):
                continue
            for asset in assets:
                if not isinstance(asset, dict) or asset.get('state') != 'uploaded':
                    continue
                name = asset.get('name')
                if not isinstance(name, str) or not name.startswith(prefix) or not name.endswith('.exe'):
                    continue
                version = name[len(prefix):-len('.exe')]
                key = _version_key(version)
                if key is None or key <= best_version:
                    continue
                stage = key[1]
                stable = stage == VERSION_STAGES[''] and not release.get('prerelease')
                beta = stage == VERSION_STAGES['beta'] and channel == 'beta'
                if not (stable or beta):
                    continue
                best_version = key
                available_update = AvailableUpdate(
                    version.replace('-', ' '), f'{REPOSITORY_URL}/releases/tag/{quote(tag, safe="")}')
    except (OSError, HTTPException, ValueError):
        return UpdateCheckResult(available_update, failed=True)
    return UpdateCheckResult(available_update)


def check_for_update_async(channel='stable'):
    result = SimpleQueue()

    def check():
        result.put(check_for_update(channel))

    Thread(target=check, name='update-check', daemon=True).start()
    return result
