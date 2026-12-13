from dataclasses import dataclass
from datetime import datetime
from http.client import HTTPException
from itertools import count
import json
from queue import SimpleQueue
import re
import socket
import ssl
from sysconfig import get_platform
from threading import Thread
from time import time
from urllib.error import HTTPError, URLError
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
    error: str = ''


def _rate_limit_message(headers):
    now = time()
    retry_at = []
    try:
        retry_at.append(now + int(headers.get('Retry-After', '0')))
    except ValueError:
        pass
    if headers.get('X-RateLimit-Remaining') == '0':
        try:
            retry_at.append(int(headers.get('X-RateLimit-Reset', '0')))
        except ValueError:
            pass
    next_attempt = max(retry_at, default=0)
    if next_attempt > now:
        try:
            local_time = datetime.fromtimestamp(next_attempt).strftime('%m-%d %H:%M:%S')
        except (OverflowError, OSError, ValueError):
            pass
        else:
            return f'GitHub 请求已限流，请在 {local_time} 后重试。'
    return 'GitHub 请求已限流，请稍后重试。'


def _update_error_message(error):
    if isinstance(error, HTTPError):
        with error:
            if error.code in (403, 429):
                headers = error.headers or {}
                limited = (error.code == 429 or headers.get('X-RateLimit-Remaining') == '0'
                           or bool(headers.get('Retry-After')))
                if not limited:
                    try:
                        limited = b'rate limit' in error.read(4096).lower()
                    except (HTTPException, OSError):
                        pass
                if limited:
                    return _rate_limit_message(headers)
            if error.code == 404:
                return '找不到 GitHub 发布列表（HTTP 404）。'
            if error.code in (401, 403):
                return f'GitHub 拒绝访问发布列表（HTTP {error.code}）。'
            if 500 <= error.code < 600:
                return f'GitHub 服务暂时异常（HTTP {error.code}）。'
            return f'GitHub 返回 HTTP {error.code}，无法读取发布列表。'

    reason = error.reason if isinstance(error, URLError) else error
    if isinstance(reason, TimeoutError):
        return '连接 GitHub 超时。'
    if isinstance(reason, socket.gaierror):
        return '无法解析 GitHub 域名（DNS）。'
    if isinstance(reason, ssl.SSLCertVerificationError):
        return 'GitHub 的 HTTPS 证书验证失败。'
    if isinstance(reason, ssl.SSLError):
        return '与 GitHub 建立 HTTPS 连接失败。'
    if isinstance(reason, HTTPException):
        return 'GitHub 响应中断。'
    if isinstance(reason, ValueError):
        return 'GitHub 返回的发布列表格式无法识别。'
    return '无法连接到 GitHub，请检查网络连接。'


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
    if architecture is None:
        return UpdateCheckResult(error='无法识别当前的 Windows 架构。')
    if best_version is None:
        return UpdateCheckResult(error='无法识别当前的软件版本号。')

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
    except (OSError, HTTPException, ValueError) as error:
        return UpdateCheckResult(available_update, _update_error_message(error))
    return UpdateCheckResult(available_update)


def check_for_update_async(channel='stable'):
    result = SimpleQueue()

    def check():
        result.put(check_for_update(channel))

    Thread(target=check, name='update-check', daemon=True).start()
    return result
