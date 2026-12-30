"""按需检查依赖。setup 负责安装组件；下载时可显式启用缺字幕自动转写。"""
import os
import platform
import subprocess
import sys
from importlib import metadata

from burn_subtitles import check_libass_support
from utils import DependencyError, runtime_tool
from ytd_content_tools import CONTENT_FEATURES
from whisper_cache import MODEL_SIZES, find_cached_model


def ffmpeg_path():
    if os.getenv('YTD_NATIVE_RUNTIME') == '1':
        return runtime_tool('FFMPEG', 'ffmpeg')
    return os.getenv('FFMPEG_PATH') or 'ffmpeg'


def local_model(name):
    from whisper_gpu import prepare_model
    try:
        from faster_whisper import WhisperModel  # 检查转写组件本身是否可加载
        return prepare_model(name, local_only=True)
    except (ImportError, OSError, RuntimeError) as exc:
        hint = f'请运行 ytd setup --model {name}' if name in MODEL_SIZES else '请检查转写组件和指定的模型目录'
        raise DependencyError(f'转写组件或模型不可用，{hint}：{exc}') from exc


def _version(*cmd):
    try:
        result = subprocess.run(cmd, text=True, capture_output=True, timeout=10)
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.splitlines()[0]
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def _package(name):
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


EJS_MIN_VERSION = '0.9.0'


def ejs_ready(version):
    try:
        return tuple(map(int, (version or '').split('.'))) >= tuple(map(int, EJS_MIN_VERSION.split('.')))
    except ValueError:
        return False


def doctor(model, *, tool_checks=None, libraries=None, probe_service=True, report_ytdlp_age=True):
    checks = {}

    def check(name, version, hint='', available=None):
        ready = bool(version) if available is None else available
        checks[name] = {'available': ready, 'version': version, 'hint': '' if ready else hint}
        return ready

    def package(name):
        return _package(name) if libraries is None else libraries.get(name)

    check('python', platform.python_version())
    dotenv = check('python-dotenv', package('python-dotenv'), '运行 ytd setup --yes')
    ejs = package('yt-dlp-ejs')
    check('yt-dlp-ejs', ejs, f'运行 ytd setup --yes 安装或升级到 {EJS_MIN_VERSION} 及以上', ejs_ready(ejs))
    if tool_checks is None:
        downloader = check('yt-dlp', _version('yt-dlp', '--version'), '运行 ytd setup --yes，确认安装目录在 PATH 中')
        executable = os.getenv('FFMPEG_PATH') or 'ffmpeg'
        ffmpeg = check('ffmpeg', _version(executable, '-version'), '安装 FFmpeg 或设置 FFMPEG_PATH')
        burn = check('subtitles', None, '安装带 libass 的 FFmpeg', ffmpeg and check_libass_support(executable))
        node = _version('node', '--version')
        major = (node or '').lstrip('v').split('.')[0]
        check('node', node, '按需安装 Node.js 20+（YouTube 验证）', major.isdigit() and int(major) >= 20)
    else:
        checks.update(tool_checks)
        downloader = checks['yt-dlp']['available']
        ffmpeg = checks['ffmpeg']['available']
        burn = checks['subtitles']['available']
    if report_ytdlp_age:
        from ytd_maintenance import downloader_age
        checks['yt-dlp'].update(downloader_age(checks['yt-dlp']['version']))
    check('bgutil-ytdlp-pot-provider', package('bgutil-ytdlp-pot-provider'), '可选：详见 README.zh-CN.md 的验证服务说明')
    running = False
    if probe_service and dotenv and os.getenv('PO_TOKEN_ENABLED', 'true').lower() == 'true':
        from download_video import check_po_token_server
        running = check_po_token_server(os.getenv('PO_TOKEN_PROVIDER_URL', 'http://127.0.0.1:4416'))
    check('po-token', None, '验证服务未启用或未运行，按需运行 start_po_token_service.sh', running)
    hint = f'运行 ytd setup --model {model} --yes' if model in MODEL_SIZES else '需要安装 faster-whisper'
    whisper = check('faster-whisper', package('faster-whisper'), hint)
    check('modelscope', package('modelscope'), '仅从魔搭下载新模型时需要')
    try:
        cached = find_cached_model(model)
    except (RuntimeError, ValueError) as exc:
        cached, hint = None, str(exc)
    check('model', model, hint, cached is not None)
    if cached:
        checks['model'].update(source=cached.source, path=str(cached.path))
    features = {
        'info': downloader and dotenv, 'list': downloader and dotenv,
        'download': downloader and dotenv, 'download-x': True, 'clip': ffmpeg,
        'subtitle extract': True, 'subtitle merge': True, 'subtitle burn': burn,
        'transcribe': whisper and cached is not None,
        **dict.fromkeys(CONTENT_FEATURES, True),
    }
    return {'checks': checks, 'features': features}


def setup(model, yes, source='huggingface'):
    """默认只列计划。显式指定模型才准备语音识别，其余系统组件仅提示。"""
    name = model or os.getenv('WHISPER_MODEL', 'large')
    report = doctor(name, report_ytdlp_age=False)
    packages = ['python-dotenv', 'yt-dlp', 'yt-dlp-ejs']
    if model:
        packages.append('faster-whisper')
    prepare = model if model and not report['checks']['model']['available'] else None
    if prepare and source == 'modelscope':
        packages.append('modelscope')
    missing = [p for p in packages if not report['checks'][p]['available']]
    plan = {'packages': missing, 'model': prepare}
    if prepare:
        plan['source'] = source
    if yes and missing:
        command = [sys.executable, '-m', 'pip', 'install', '--no-input']
        if sys.prefix == sys.base_prefix:
            command.append('--user')
        requirements = [f'yt-dlp-ejs>={EJS_MIN_VERSION}' if p == 'yt-dlp-ejs' else p for p in missing]
        result = subprocess.run(command + requirements, stdout=sys.stderr)
        if result.returncode:
            raise RuntimeError('安装失败，请检查 pip 和网络，或在 Python 虚拟环境中重试')
    if yes and prepare:
        from whisper_gpu import prepare_model
        prepare_model(prepare, source=source)
    if yes and (missing or prepare):
        report = doctor(name, report_ytdlp_age=False)
        for item in missing + (['model'] if prepare else []):
            if not report['checks'][item]['available']:
                raise DependencyError(f"{item} 仍不可用：{report['checks'][item]['hint']}")
    return {**report, 'plan': plan, 'confirmed': yes}
