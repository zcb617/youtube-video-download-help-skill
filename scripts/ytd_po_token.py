"""PO Token 验证服务（bgutil-ytdlp-pot-provider）的准备、状态查询与按需托管。"""
import contextlib
from importlib import metadata
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from urllib.parse import urlparse

from utils import DependencyError, runtime_tool

PO_TOKEN_VERSION = '2.0.2'
PO_TOKEN_REPO = 'https://github.com/Brainicism/bgutil-ytdlp-pot-provider.git'
DEFAULT_HOST = '127.0.0.1'
DEFAULT_PORT = 4416
DEFAULT_URL = f'http://{DEFAULT_HOST}:{DEFAULT_PORT}'
MIN_NODE_MAJOR = 22
LOOPBACK_HOSTS = {'127.0.0.1', 'localhost', '::1'}


def data_dir() -> Path:
    configured = os.getenv('YTD_DATA_DIR', '').strip()
    if configured:
        return Path(configured).expanduser()
    if os.name == 'nt':
        base = os.getenv('LOCALAPPDATA', '').strip()
        return (Path(base) if base else Path.home() / 'AppData' / 'Local') / 'ytd'
    base = os.getenv('XDG_DATA_HOME', '').strip()
    return (Path(base) if base else Path.home() / '.local' / 'share') / 'ytd'


def po_token_root(data: Path | None = None) -> Path:
    return (data if data is not None else data_dir()) / 'po-token'


def server_dir(data: Path | None = None) -> Path:
    return po_token_root(data) / f'bgutil-ytdlp-pot-provider-{PO_TOKEN_VERSION}'


def server_entry(data: Path | None = None) -> Path:
    return server_dir(data) / 'server' / 'build' / 'main.js'


def plugin_version() -> str | None:
    try:
        return metadata.version('bgutil-ytdlp-pot-provider')
    except metadata.PackageNotFoundError:
        return None


def normalize_host(host: str) -> str:
    cleaned = host.strip()
    if cleaned not in LOOPBACK_HOSTS:
        raise ValueError('PO Token 服务仅允许监听本机回环地址（127.0.0.1、localhost 或 ::1）')
    return cleaned


def validate_port(port: int, *, allow_ephemeral: bool = True) -> int:
    lower = 0 if allow_ephemeral else 1
    if not isinstance(port, int) or not lower <= port <= 65535:
        raise ValueError(f'--port 必须是 {lower} 至 65535 之间的整数')
    return port


def format_url(host: str, port: int) -> str:
    bracketed = f'[{host}]' if ':' in host else host
    return f'http://{bracketed}:{port}'


def ping_server(url: str = DEFAULT_URL, timeout: float = 2.0) -> bool:
    """探测本机 PO Token 服务是否就绪，绕过系统代理以避免回环流量被劫持。"""
    base = (url or DEFAULT_URL).strip().rstrip('/')
    if not base:
        return False
    parsed = urlparse(base)
    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
        return False
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f'{base}/ping', timeout=timeout) as response:
            return 200 <= getattr(response, 'status', 200) < 300
    except Exception:
        return False


def _node_major(version_text: str) -> int | None:
    match = re.match(r'^v?(\d+)\.', version_text.strip())
    return int(match.group(1)) if match else None


def resolve_node() -> tuple[str, str]:
    node = runtime_tool('NODE', 'node')
    try:
        result = subprocess.run(
            [node, '--version'], capture_output=True, text=True,
            encoding='utf-8', errors='replace', stdin=subprocess.DEVNULL, timeout=10,
        )
    except OSError as exc:
        raise DependencyError(f'找不到可用的 Node.js（需要 {MIN_NODE_MAJOR}+）：{exc}') from None
    version = (result.stdout or '').strip().splitlines()[0] if result.stdout else ''
    major = _node_major(version)
    if result.returncode != 0 or major is None or major < MIN_NODE_MAJOR:
        raise DependencyError(f'PO Token 服务需要 Node.js {MIN_NODE_MAJOR}+，当前：{version or "不可用"}')
    return node, version


def _tool_env(node: str) -> dict[str, str]:
    env = dict(os.environ)
    node_path = Path(node)
    if node_path.is_absolute():
        parent = str(node_path.parent)
        current = env.get('PATH', '')
        parts = current.split(os.pathsep) if current else []
        if parent not in parts:
            env['PATH'] = parent + (os.pathsep + current if current else '')
    return env


def _companion_tool(node: str, name: str) -> str:
    node_path = Path(node)
    suffixes = ('.cmd', '.exe', '') if os.name == 'nt' else ('',)
    if node_path.is_absolute():
        for suffix in suffixes:
            candidate = node_path.parent / (name + suffix)
            if candidate.is_file():
                return str(candidate)
    found = shutil.which(name)
    if found:
        return found
    raise DependencyError(f'找不到 {name}，无法准备 PO Token 服务，请确认 Node.js {MIN_NODE_MAJOR}+ 完整安装')


def _require_git() -> str:
    found = shutil.which('git')
    if not found:
        raise DependencyError('找不到 git，无法获取 PO Token 服务端源码')
    return found


@contextlib.contextmanager
def _prepare_lock(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    lock_path = root / '.prepare.lock'
    handle = open(lock_path, 'a+b')
    try:
        if os.name == 'nt':
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        try:
            if os.name == 'nt':
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        handle.close()


def _install_plugin() -> str:
    command = [sys.executable, '-m', 'pip', 'install', '--no-input']
    if sys.prefix == sys.base_prefix:
        command.append('--user')
    command.append(f'bgutil-ytdlp-pot-provider=={PO_TOKEN_VERSION}')
    result = subprocess.run(
        command, stdin=subprocess.DEVNULL, stdout=sys.stderr, stderr=sys.stderr,
    )
    if result.returncode != 0:
        raise RuntimeError(f'安装 Python 插件 bgutil-ytdlp-pot-provider=={PO_TOKEN_VERSION} 失败，请检查 pip 与网络')
    installed = plugin_version()
    if not installed:
        raise RuntimeError('bgutil-ytdlp-pot-provider 安装后仍无法读取版本信息')
    return installed


def _build_server(root: Path, target: Path, node: str) -> Path:
    git = _require_git()
    npm = _companion_tool(node, 'npm')
    npx = _companion_tool(node, 'npx')
    env = _tool_env(node)
    staging = Path(tempfile.mkdtemp(prefix='.po-token-build-', dir=root))
    try:
        clone = subprocess.run(
            [git, 'clone', '--depth', '1', '--single-branch', '--branch', PO_TOKEN_VERSION, PO_TOKEN_REPO, str(staging)],
            stdin=subprocess.DEVNULL, stdout=sys.stderr, stderr=sys.stderr, env=env,
        )
        if clone.returncode != 0:
            raise RuntimeError(f'拉取 bgutil-ytdlp-pot-provider {PO_TOKEN_VERSION} 源码失败，请检查网络或代理')
        server_path = staging / 'server'
        if not (server_path / 'package.json').is_file():
            raise RuntimeError('bgutil-ytdlp-pot-provider 源码不完整，缺少 server/package.json')
        install = subprocess.run(
            [npm, 'ci'], cwd=server_path, stdin=subprocess.DEVNULL, stdout=sys.stderr, stderr=sys.stderr, env=env,
        )
        if install.returncode != 0:
            raise RuntimeError('安装 PO Token 服务 Node 依赖（npm ci）失败，请检查网络或 npm 镜像')
        compile_step = subprocess.run(
            [npx, 'tsc'], cwd=server_path, stdin=subprocess.DEVNULL, stdout=sys.stderr, stderr=sys.stderr, env=env,
        )
        built = server_path / 'build' / 'main.js'
        if compile_step.returncode != 0 or not built.is_file():
            raise RuntimeError('编译 PO Token 服务（npx tsc）失败')
        if target.exists():
            shutil.rmtree(target)
        os.replace(staging, target)
        return target / 'server' / 'build' / 'main.js'
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def is_prepared(data: Path | None = None) -> bool:
    return plugin_version() is not None and server_entry(data).is_file()


def prepare(data: Path | None = None) -> dict:
    root = po_token_root(data)
    target = server_dir(data)
    entry = server_entry(data)
    with _prepare_lock(root):
        changed = False
        installed = plugin_version()
        if installed is None:
            installed = _install_plugin()
            changed = True
        if not entry.is_file():
            node, _ = resolve_node()
            entry = _build_server(root, target, node)
            changed = True
    return {
        'po_token': True,
        'prepared': True,
        'changed': changed,
        'version': PO_TOKEN_VERSION,
        'plugin_version': installed,
        'entry': str(entry),
    }


def status(url: str | None = None, data: Path | None = None) -> dict:
    effective_url = (url or os.getenv('PO_TOKEN_PROVIDER_URL', DEFAULT_URL)).strip().rstrip('/') or DEFAULT_URL
    entry = server_entry(data)
    installed = plugin_version()
    return {
        'po_token': True,
        'version': PO_TOKEN_VERSION,
        'plugin_version': installed,
        'server_prepared': entry.is_file(),
        'entry': str(entry),
        'url': effective_url,
        'running': ping_server(effective_url),
    }


def _pick_free_port(host: str) -> int:
    family = socket.AF_INET6 if ':' in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def _write_ready_file(path: Path, payload: dict) -> None:
    resolved = path.expanduser().resolve()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix='.po-token-ready-', dir=resolved.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as handle:
            json.dump(payload, handle, ensure_ascii=False)
            handle.write('\n')
        os.replace(tmp_path, resolved)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _terminate_child(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    try:
        if os.name == 'posix':
            os.killpg(process.pid, signal.SIGTERM)
        else:
            process.terminate()
    except OSError:
        pass
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        if process.poll() is not None:
            return
        time.sleep(0.05)
    try:
        if os.name == 'posix':
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
    except OSError:
        pass
    try:
        process.wait(timeout=2.0)
    except subprocess.SubprocessError:
        pass


def serve(*, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT, auto_prepare: bool = False,
          ready_file: Path | None = None, startup_timeout: float = 30.0, data: Path | None = None) -> dict:
    host = normalize_host(host)
    port = validate_port(port, allow_ephemeral=True)
    if ready_file is not None and ready_file.exists() and ready_file.is_dir():
        raise ValueError('--ready-file 必须是文件路径')

    if auto_prepare and not is_prepared(data):
        prepare(data)
    if not is_prepared(data):
        raise DependencyError('PO Token 验证服务尚未准备，请先运行 ytd po-token prepare')

    node, _ = resolve_node()
    entry = server_entry(data)
    actual_port = _pick_free_port(host) if port == 0 else port
    url = format_url(host, actual_port)
    env = _tool_env(node)

    popen_kwargs = {
        'cwd': entry.parents[1],
        'env': env,
        'stdin': subprocess.DEVNULL,
        'stdout': sys.stderr,
        'stderr': sys.stderr,
    }
    if os.name == 'posix':
        popen_kwargs['start_new_session'] = True
    elif hasattr(subprocess, 'CREATE_NEW_PROCESS_GROUP'):
        popen_kwargs['creationflags'] = subprocess.CREATE_NEW_PROCESS_GROUP

    process = subprocess.Popen(
        [node, str(entry), '--host', host, '--port', str(actual_port)],
        **popen_kwargs,
    )

    stop_requested = False

    def request_stop(*_args):
        nonlocal stop_requested
        stop_requested = True

    signals = [signal.SIGINT, signal.SIGTERM]
    if hasattr(signal, 'SIGHUP'):
        signals.append(signal.SIGHUP)
    previous = {sig: signal.signal(sig, request_stop) for sig in signals}

    try:
        deadline = time.monotonic() + startup_timeout
        ready = False
        while time.monotonic() < deadline:
            if stop_requested:
                break
            if process.poll() is not None:
                raise RuntimeError(f'PO Token 验证服务启动失败（退出码 {process.returncode}）')
            if ping_server(url, timeout=1.0):
                ready = True
                break
            time.sleep(0.1)

        if stop_requested:
            _terminate_child(process)
            return {'po_token': True, 'stopped': True, 'url': url, 'port': actual_port, 'version': PO_TOKEN_VERSION}
        if not ready:
            _terminate_child(process)
            raise RuntimeError('PO Token 验证服务启动超时，请检查端口或 Node.js 环境')

        payload = {
            'url': url,
            'host': host,
            'port': actual_port,
            'pid': process.pid,
            'version': PO_TOKEN_VERSION,
        }
        if ready_file is not None:
            _write_ready_file(ready_file, payload)
        print(f'PO Token 验证服务已就绪：{url}', file=sys.stderr, flush=True)

        while not stop_requested:
            code = process.poll()
            if code is not None:
                raise RuntimeError(f'PO Token 验证服务意外退出（退出码 {code}）')
            time.sleep(0.1)

        _terminate_child(process)
        return {'po_token': True, 'stopped': True, 'url': url, 'port': actual_port, 'version': PO_TOKEN_VERSION}
    except BaseException:
        _terminate_child(process)
        raise
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
