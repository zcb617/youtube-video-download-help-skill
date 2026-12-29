"""源码读 VERSION，分发版读打包时生成的快照。规则见 VERSIONING.md。"""
import json
from pathlib import Path
import platform
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
BUILD_INFO = Path(__file__).with_name('ytd-build.json')
API_VERSION = 1
NUMBER = r'(0|[1-9][0-9]{0,4})'
VERSION_PATTERN = re.compile(r'\.'.join([NUMBER] * 3) + r'(?:-(alpha|beta|rc)\.([1-9][0-9]?))?')


def parse_version(value):
    match = VERSION_PATTERN.fullmatch(value)
    if not match or any(int(n) > 65535 for n in match.groups()[:3]):
        raise ValueError(f'无效产品版本 {value!r}，规则见 VERSIONING.md')
    core = tuple(int(n) for n in match.groups()[:3])
    return core, match[4] or 'stable', int(match[5] or 0)


def source_version():
    value = (ROOT / 'VERSION').read_text(encoding='utf-8')
    if value.endswith('\n'):
        value = value[:-1]
    parse_version(value)
    return value


def _build_info():
    if not BUILD_INFO.is_file():
        return None
    if (ROOT / 'VERSION').is_file():
        raise RuntimeError('源码 VERSION 与 ytd-build.json 不能混用，请检查打包目录')
    data = json.loads(BUILD_INFO.read_text(encoding='utf-8'))
    _, channel, _ = parse_version(data['version'])
    if data['api_version'] != API_VERSION or data['channel'] != channel:
        raise RuntimeError('打包信息与程序不一致，请重新打包')
    return data


def product_version():
    build = _build_info()
    return build['version'] if build else source_version()


def source_commit():
    # 下载的源码压缩包可能没有 Git，也不能误用外层仓库的提交号。
    if not (ROOT / '.git').exists():
        return None
    try:
        return subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT,
                                       stderr=subprocess.DEVNULL, text=True, timeout=3).strip()
    except (OSError, subprocess.SubprocessError):
        return None


def version_info():
    build = _build_info()
    if build:
        return build
    version = source_version()
    system = platform.system().lower()
    machine = platform.machine().lower()
    return {
        'name': 'ytd', 'version': version, 'revision': 0,
        'channel': parse_version(version)[1], 'api_version': API_VERSION,
        'platform': 'macos' if system == 'darwin' else system,
        'arch': {'x86_64': 'amd64', 'aarch64': 'arm64'}.get(machine, machine),
        'distribution': 'source', 'commit': source_commit(),
    }
