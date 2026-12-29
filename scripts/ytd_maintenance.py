"""yt-dlp 诊断和单独升级；业务命令不调用这些检查。"""
from contextlib import contextmanager
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.request

from utils import DependencyError

MANAGED_MARKER = '.ytd-managed'
MARKER_TEXT = 'yt-dlp\n'
OFFICIAL_RELEASE = 'https://api.github.com/repos/yt-dlp/yt-dlp/releases/latest'
OFFICIAL_DOWNLOAD = 'https://github.com/yt-dlp/yt-dlp/releases/download/'


def version_date(version):
    if version and re.fullmatch(r'[0-9]{4}\.[0-9]{2}\.[0-9]{2}', version):
        try:
            return date.fromisoformat(version.replace('.', '-'))
        except ValueError:
            pass
    return None


def downloader_age(version, today=None):
    released = version_date(version)
    age = ((today or date.today()) - released).days if released else None
    old = age is not None and age > 90
    report = {'age_days': age, 'outdated': old}
    if old:
        report['warning'] = f'版本已超过 90 天（{age} 天）；请运行 ytd upgrade-ytdlp 查看维护方式。'
    return report


def system_report(path, source='system'):
    label = '系统或自行安装' if source == 'system' else '无法确认由 ytd 管理'
    return {'source': source, 'path': str(path), 'updated': False, 'confirmed': False,
            'current': None, 'latest': None,
            'message': f'yt-dlp（{path}）{label}，ytd 不会修改；请按原安装方式维护。'}


def upgrade_source():
    path = shutil.which('yt-dlp')
    if not path:
        raise DependencyError('PATH 中未找到 yt-dlp，请先准备运行环境')
    return system_report(Path(path).absolute())


def managed_origin(path, data, artifact):
    """接受已标记的安装或确切符合本版内置校验值的旧安装，拒绝链接。"""
    root = data / 'runtime' / 'yt_dlp'
    if not path.is_relative_to(root):
        return 'system'
    relative = path.relative_to(root).parts
    if len(relative) != 2 or '..' in relative or relative[1] != artifact['entry']:
        return 'unknown'

    def owned_type(item, check):
        info = item.lstat()
        return info.st_uid == os.getuid() and check(info.st_mode)

    try:
        if not all(owned_type(item, stat.S_ISDIR) for item in (data, root.parent, root, path.parent)):
            return 'unknown'
        if not owned_type(path, stat.S_ISREG):
            return 'unknown'
        marker = path.with_name(MANAGED_MARKER)
        if os.path.lexists(marker):
            if owned_type(marker, stat.S_ISREG):
                with marker.open('rb') as file:
                    if file.read(len(MARKER_TEXT) + 1) == MARKER_TEXT.encode():
                        return 'managed'
            return 'unknown'
        if relative[0] == artifact['version']:
            digest = hashlib.sha256()
            with path.open('rb') as file:
                for chunk in iter(lambda: file.read(256 * 1024), b''):
                    digest.update(chunk)
            if digest.hexdigest() == artifact['sha256']:
                return 'legacy-managed'
    except OSError:
        pass
    return 'unknown'


@contextmanager
def maintenance_lock(data):
    import fcntl
    fd = os.open(data / '.setup.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError('已有 ytd setup 或 yt-dlp 升级在运行') from exc
        yield
    finally:
        os.close(fd)


def current_version(path):
    try:
        result = subprocess.run([path, '--version'], check=True, capture_output=True,
                                encoding='utf-8', stdin=subprocess.DEVNULL, timeout=10)
        version = result.stdout.strip().splitlines()[0]
        if version_date(version):
            return version
    except (OSError, UnicodeError, IndexError, subprocess.SubprocessError):
        pass
    raise RuntimeError('无法确认 yt-dlp 版本，未替换当前文件')


def latest_release(redirect, current):
    request = urllib.request.Request(OFFICIAL_RELEASE, headers={'User-Agent': 'ytd-tool-maintenance',
                                                               'Accept': 'application/vnd.github+json'})
    try:
        with urllib.request.build_opener(redirect).open(request, timeout=20) as response:
            raw = response.read(2 * 1024 * 1024 + 1)
        if len(raw) > 2 * 1024 * 1024:
            raise RuntimeError('yt-dlp 发布信息超过大小限制')
        release = json.loads(raw)
        latest = release['tag_name']
        if not isinstance(latest, str) or not version_date(latest) or release.get('prerelease') or release.get('draft'):
            raise RuntimeError('yt-dlp 官方稳定版本信息无效')
        if version_date(latest) <= version_date(current):
            return latest, None
        url = f'{OFFICIAL_DOWNLOAD}{latest}/yt-dlp_linux'
        asset, = (item for item in release['assets'] if item.get('name') == 'yt-dlp_linux')
        digest = asset.get('digest') or ''
        if asset.get('browser_download_url') != url or not re.fullmatch(r'sha256:[0-9a-f]{64}', digest):
            raise RuntimeError('yt-dlp 官方文件地址或 SHA-256 校验值无效，未替换当前文件')
        return latest, {'url': url, 'sha256': digest.removeprefix('sha256:')}
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise RuntimeError('yt-dlp 官方发布信息缺失或格式错误，未替换当前文件') from exc


def upgrade_native(recorded, data, artifact, *, yes, machine, download, redirect):
    saved = recorded()
    if not saved or not Path(saved).is_absolute():
        raise DependencyError('配置中未记录 yt-dlp 的绝对路径；请运行 ytd setup --yes')
    path = Path(saved)
    if not sys.platform.startswith('linux'):
        return system_report(path, 'unknown')
    origin = managed_origin(path, data, artifact)
    if origin not in ('managed', 'legacy-managed'):
        return system_report(path, origin)
    current = current_version(path)
    report = {'source': 'managed', 'path': str(path), 'current': current, 'latest': None,
              'updated': False, 'confirmed': False}
    if not yes:
        approved = False
        if not machine and sys.stdin.isatty():
            print(f'检查官方稳定版并在有新版时升级 ytd 自管的 yt-dlp {current}（{path}）？[y/N] ',
                  file=sys.stderr, end='', flush=True)
            approved = sys.stdin.readline().strip().lower() in ('y', 'yes')
        if not approved:
            return {**report, 'message': f'yt-dlp {current} 由 ytd 管理；未确认，未联网或升级。'
                                         '交互确认或使用 ytd upgrade-ytdlp --yes 后执行。'}
    with maintenance_lock(data):
        # setup 也持有此锁。交互确认期间若配置或版本发生变化，宁可要求重试。
        if (recorded() != saved or managed_origin(path, data, artifact) != origin or
                current_version(path) != current):
            raise RuntimeError('yt-dlp 配置或版本已变更，请重新执行 ytd upgrade-ytdlp')
        latest, release_asset = latest_release(redirect, current)
        report.update(confirmed=True, latest=latest)
        if not release_asset:
            return {**report, 'message': f'当前 yt-dlp {current} 不低于官方最新稳定版 {latest}，没有更改。'}
        with tempfile.TemporaryDirectory(prefix='.upgrade-', dir=path.parent) as work:
            pending = Path(work) / path.name
            download(release_asset, pending)
            pending.chmod(0o755)
            if current_version(pending) != latest:
                raise RuntimeError('下载的 yt-dlp 版本与发布信息不一致，未替换当前文件')
            # 旧版兼容：先记录已确认的安装来源，成功后保留同一运行路径。
            marker = path.with_name(MANAGED_MARKER)
            add_marker = origin == 'legacy-managed'
            if add_marker:
                with marker.open('x', encoding='utf-8') as file:
                    file.write(MARKER_TEXT)
            try:
                pending.replace(path)
            except OSError:
                if add_marker:
                    marker.unlink(missing_ok=True)
                raise
        return {**report, 'updated': True, 'message': f'yt-dlp 已从 {current} 升级至 {latest}，ytd 本身未更改。'}
