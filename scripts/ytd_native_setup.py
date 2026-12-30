"""Setup/doctor phase run by the native launcher after it selects a base Python.

This is a private interface. Only the launcher commits config.ini, after it
receives all verified paths and a complete report. Business never imports it.
"""
import contextlib
from configparser import ConfigParser, Error as IniError
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile

from burn_subtitles import check_libass_support
from utils import runtime_python_flags
from whisper_cache import find_cached_model
from ytd_cli import build_parser, display, selected_model
from ytd_deps import DependencyError, doctor, ejs_ready

MANIFEST = Path(__file__).with_name('ytd-dependencies.json')
WINDOWS = os.name == 'nt'
TOOL_NAMES = {'yt_dlp': 'yt-dlp', 'ffmpeg': 'ffmpeg', 'ffprobe': 'ffprobe', 'node': 'node'}
BASE_LIBRARIES = ('python-dotenv', 'yt-dlp-ejs')
LIBRARIES = {'python-dotenv': ['dotenv', 'load_dotenv'],
             'yt-dlp-ejs': None,
             'faster-whisper': ['faster_whisper', 'WhisperModel'],
             'modelscope': ['modelscope.hub.snapshot_download', 'snapshot_download'],
             'bgutil-ytdlp-pot-provider': None}
PYTHON_FLAGS = runtime_python_flags()
# Only isolate the installer itself, never user package discovery.
ISOLATED_FLAGS = ['-I', '-B', '-X', 'utf8']


def read_config(path):
    # No interpolation: '%' and '#' are valid characters in actual paths.
    config = ConfigParser(interpolation=None, strict=False, delimiters=('=',), default_section='__ytd_no_defaults__')
    config.optionxform = str
    try:
        config.read(path, encoding='utf-8-sig')
    except IniError:
        # Old or unrelated malformed sections must not prevent repairing setup.
        pass
    return config


def load_manifest():
    manifest = json.loads(MANIFEST.read_text(encoding='utf-8'))
    return manifest['minimum'], manifest['windows' if WINDOWS else 'linux'], manifest['wheels']


def path_candidates(name):
    name += '.exe' if WINDOWS else ''
    for directory in os.environ.get('PATH', '').split(os.pathsep):
        if WINDOWS and len(directory) >= 2 and directory[0] == directory[-1] == '"':
            directory = directory[1:-1]
        if directory:
            yield (Path(directory) / name).absolute()


def probe_tool(key, path, minimum):
    if not path or not Path(path).is_absolute():
        return None, False, False
    name = TOOL_NAMES[key]
    try:
        option = '-version' if key in ('ffmpeg', 'ffprobe') else '--version'
        result = subprocess.run([str(path), option], capture_output=True, stdin=subprocess.DEVNULL,
                                encoding='utf-8', errors='replace', timeout=10, check=True)
        version = result.stdout.strip().splitlines()[0]
        prefix = rf'{name} version\s+' if option == '-version' else ''
        match = re.match(prefix + r'[vn]?(\d{1,8}(?:\.\d{1,8}){0,2})', version)
        if not match:
            return version, False, False
        required = tuple(int(part) for part in minimum[key].split('.'))
        found = tuple(int(part) for part in match[1].split('.'))
        if found + (0,) * (len(required) - len(found)) < required:
            return version, False, False
        return version, True, key == 'ffmpeg' and check_libass_support(str(path))
    except (OSError, IndexError, subprocess.SubprocessError):
        return None, False, False


def managed_location(data, artifacts, key):
    component = 'ffmpeg' if key == 'ffprobe' else key
    artifact = artifacts[component]
    root = data / 'runtime' / component
    entry = artifact['ffprobe'] if key == 'ffprobe' else artifact['entry']
    return root, root / artifact['version'] / entry


def choose_tools(config, data, minimum, artifacts, configured=False, diagnosing=False):
    chosen = {}
    report = {}
    for key, name in TOOL_NAMES.items():
        root, expected = managed_location(data, artifacts, key)
        saved = config.get('runtime', key, fallback='')
        recorded = Path(saved) if saved else None
        candidates = []
        if configured:
            if recorded:
                candidates.append(recorded)
        else:
            candidates.extend(path_candidates(name))
            if recorded and recorded.is_absolute() and Path(os.path.normpath(recorded)).is_relative_to(root):
                candidates.append(recorded)
            candidates.append(expected)
        path, version, subs = recorded if configured else None, None, False
        older = None
        for candidate in dict.fromkeys(candidates):
            value, compatible, filters = probe_tool(key, candidate, minimum)
            if compatible:
                if not version or filters:
                    path, version, subs = candidate, value, filters
                if key != 'ffmpeg' or filters:
                    path, version, subs = candidate, value, filters
                    chosen[key] = candidate
                    break
            elif diagnosing and key == 'yt_dlp' and value and not older:
                older = (candidate, value)
        available = bool(version)
        if not available and older:
            path, version = older
        report[name] = {'available': available, 'version': version,
                        'hint': '' if available else '运行 ytd setup --yes'}
        if path is not None:
            report[name]['path'] = str(path)
        if key == 'ffmpeg':
            report['subtitles'] = {'available': subs, 'version': None,
                                   'hint': '' if subs else '需要带 subtitles 滤镜的 FFmpeg（libass）'}
    return chosen, report


class HttpsRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith('https://'):
            raise RuntimeError('安装源尝试跳转到非 HTTPS 地址')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download(artifact, output):
    url = artifact['url']
    if not url.startswith(('https://', 'file:///')):
        raise RuntimeError('安装源必须使用 HTTPS（本地开发清单可使用 file:）')
    digest = hashlib.sha256()
    total = 0
    with urllib.request.build_opener(HttpsRedirect).open(url, timeout=30) as response, output.open('wb') as file:
        while chunk := response.read(256 * 1024):
            total += len(chunk)
            if total > 512 * 1024 * 1024:
                raise RuntimeError('安装文件超出大小限制')
            digest.update(chunk)
            file.write(chunk)
    if digest.hexdigest() != artifact['sha256']:
        raise RuntimeError(f'{output.name} SHA-256 校验失败')


def extract_tools(archive, folder, entries):
    """Copy only hard-coded regular files, never an archive-controlled path/link."""
    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as src:
            for entry in entries:
                matches = [item for item in src.infolist()
                           if PurePosixPath(item.filename).parts[1:] == PurePosixPath(entry).parts
                           and not item.is_dir() and (item.external_attr >> 16) & 0o170000 != 0o120000]
                if len(matches) != 1:
                    raise RuntimeError(f'安装文件未唯一提供 {entry}')
                write_executable(src.open(matches[0]), folder / entry)
    else:
        with tarfile.open(archive) as src:
            for entry in entries:
                matches = [item for item in src.getmembers()
                           if PurePosixPath(item.name).parts[1:] == PurePosixPath(entry).parts and item.isfile()]
                if len(matches) != 1:
                    raise RuntimeError(f'安装文件未唯一提供 {entry}')
                write_executable(src.extractfile(matches[0]), folder / entry)


def write_executable(source, output):
    output.parent.mkdir(parents=True, exist_ok=True)
    with source, output.open('wb') as file:
        shutil.copyfileobj(source, file)
    output.chmod(0o755)


def install_tool(data, minimum, artifacts, key):
    component = 'ffmpeg' if key == 'ffprobe' else key
    artifact = artifacts[component]
    root, _ = managed_location(data, artifacts, component)
    root.mkdir(parents=True, exist_ok=True)
    print(f'正在下载并验证 {TOOL_NAMES[component]} {artifact["version"]}…', file=sys.stderr)
    with tempfile.TemporaryDirectory(prefix='.ytd-', dir=root) as temp:
        temp = Path(temp)
        payload = temp / TOOL_NAMES[component]
        download(artifact, payload)
        tree = temp / 'unpacked'
        tree.mkdir()
        entries = {component: artifact['entry']}
        if component == 'ffmpeg':
            entries['ffprobe'] = artifact['ffprobe']
        if component == 'yt_dlp':
            from ytd_maintenance import MANAGED_MARKER, MARKER_TEXT
            write_executable(payload.open('rb'), tree / artifact['entry'])
            (tree / MANAGED_MARKER).write_text(MARKER_TEXT, encoding='utf-8')
        else:
            extract_tools(payload, tree, entries.values())
        for item, entry in entries.items():
            _, compatible, subs = probe_tool(item, tree / entry, minimum)
            if not compatible or (item == 'ffmpeg' and not subs):
                raise RuntimeError(f'{TOOL_NAMES[item]} 安装后验证失败')
        target = root / artifact['version']
        previous = temp / 'previous'
        if target.exists():
            target.rename(previous)
        try:
            tree.rename(target)
        except OSError:
            if previous.exists():
                previous.rename(target)
            raise


def library_versions(python):
    code = '''import importlib, json, sys
from importlib.metadata import version
results = {}
for name, entrypoint in json.loads(sys.argv[1]).items():
    try:
        if entrypoint:
            module, attribute = entrypoint
            if not callable(getattr(importlib.import_module(module), attribute)):
                continue
        results[name] = version(name)
    except Exception:
        pass
print(json.dumps(results))
'''
    try:
        result = subprocess.run([str(python), *PYTHON_FLAGS, '-c', code, json.dumps(LIBRARIES)],
                                cwd=Path(__file__).parent, capture_output=True, stdin=subprocess.DEVNULL, encoding='utf-8',
                                timeout=60, check=True)
        return json.loads(result.stdout.strip().splitlines()[-1])
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return {}


def library_ready(versions, name):
    return ejs_ready(versions.get(name)) if name == 'yt-dlp-ejs' else name in versions


def venv_requirements(config, data, required):
    base = Path(sys.executable)
    saved = config.get('runtime', 'python', fallback='')
    old_base = config.get('python', 'executable', fallback='')
    if saved and old_base and Path(saved).is_absolute() and Path(saved).is_relative_to(data / 'venv'):
        try:
            if base.samefile(old_base):
                versions = library_versions(saved)
                if all(library_ready(versions, name) for name in required):
                    return Path(saved), versions, []
                # Keep optional libraries which an earlier explicit setup installed.
                required.extend(name for name in ('faster-whisper', 'modelscope')
                                if name in versions and name not in required)
        except OSError:
            pass
    versions = library_versions(base)
    return base, versions, [name for name in required if not library_ready(versions, name)]


def install_libraries(data, wheels, required):
    # Create a new venv for a changed dependency profile; never mutate a working
    # environment used by the last successful config. Failed venvs are discarded.
    # Keep the final path from creation onward (venv launchers are not relocatable).
    root = data / 'venv'
    root.mkdir(parents=True, exist_ok=True)
    profile = hashlib.sha256(('\0'.join([sys.executable, sys.version, *sorted(required),
                                        *(wheels[p]['sha256'] for p in sorted(required))])).encode()).hexdigest()[:20]
    ready = root / (profile + '.path')
    try:
        name = ready.read_text(encoding='utf-8')
        if name == Path(name).name and name.startswith(profile + '-'):
            python = root / name / ('Scripts/python.exe' if WINDOWS else 'bin/python')
            versions = library_versions(python)
            if all(library_ready(versions, p) for p in required):
                return python
    except OSError:
        pass
    folder = Path(tempfile.mkdtemp(prefix=profile + '-', dir=root))
    python = folder / ('Scripts/python.exe' if WINDOWS else 'bin/python')
    try:
        subprocess.run([sys.executable, *ISOLATED_FLAGS, '-m', 'venv', '--without-pip', str(folder)],
                       stdout=sys.stderr, check=True)
        pip_env = {**os.environ, 'PIP_CONFIG_FILE': os.devnull}
        pip_options = ['--no-input', '--disable-pip-version-check', '--no-cache-dir']
        with tempfile.TemporaryDirectory(prefix='.wheels-', dir=folder) as work:
            work = Path(work)
            pip = work / wheels['pip']['entry']
            download(wheels['pip'], pip)
            seed = 'import runpy,sys; sys.path.insert(0,sys.argv.pop(1)); runpy.run_module("pip",run_name="__main__")'
            subprocess.run([str(python), *ISOLATED_FLAGS, '-c', seed, str(pip), '--isolated', 'install',
                            *pip_options, '--no-index', '--no-deps', str(pip)], env=pip_env,
                           stdout=sys.stderr, check=True)
            pinned = []
            for name in required:
                wheel = work / wheels[name]['entry']
                print(f'正在下载并验证 {name}…', file=sys.stderr)
                download(wheels[name], wheel)
                pinned.append(str(wheel))
            pip_install = [str(python), *ISOLATED_FLAGS, '-m', 'pip', '--isolated', 'install', *pip_options]
            # The explicit component wheels are pinned above. For optional
            # transitive wheels rely on the HTTPS PyPI index and its file hashes.
            # Do not execute arbitrary source-distribution build steps.
            index = ['--no-index', '--no-deps']
            if set(required).difference(BASE_LIBRARIES):
                index = ['--only-binary=:all:', '--index-url', 'https://pypi.org/simple']
            subprocess.run(pip_install + index + pinned, env=pip_env, stdout=sys.stderr, check=True)
        versions = library_versions(python)
        if any(not library_ready(versions, name) for name in required):
            raise RuntimeError('隔离环境中的 Python 库安装后无法加载')
        # A later retry can reuse this ready environment even if the model or
        # another dependency failed after the environment was prepared.
        with tempfile.NamedTemporaryFile(dir=root, delete=False, mode='w', encoding='utf-8') as file:
            file.write(folder.name)
        try:
            os.replace(file.name, ready)
        finally:
            Path(file.name).unlink(missing_ok=True)
        return python
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise


def make_report(model, python, source, tools, libraries, diagnosing=False):
    report = doctor(model, tool_checks=tools, libraries=libraries, probe_service=diagnosing,
                    report_ytdlp_age=diagnosing)
    version = subprocess.check_output([str(python), *PYTHON_FLAGS, '-c', 'import platform;print(platform.python_version())'],
                                      cwd=Path(__file__).parent, timeout=10, encoding='utf-8').strip()
    report['checks']['python'].update(path=str(python), version=version)
    if source:
        report['checks']['python']['source'] = source
    return report


def finish(config, data, args, source, transaction, plan, tool_state=None):
    minimum, artifacts, _ = load_manifest()
    model = args.model or os.getenv('WHISPER_MODEL', 'large')
    chosen, checks = tool_state or choose_tools(config, data, minimum, artifacts)
    needed = {('ffmpeg' if key == 'ffprobe' else key) for key in TOOL_NAMES if key not in chosen}
    for key in TOOL_NAMES:
        if key in needed:
            install_tool(data, minimum, artifacts, key)
    if plan['model']:
        from whisper_cache import prepare_model
        prepare_model(plan['model'], source=plan['source'])
    if needed:
        chosen, checks = choose_tools(config, data, minimum, artifacts)
    if len(chosen) != len(TOOL_NAMES):
        missing = '、'.join(TOOL_NAMES[k] for k in TOOL_NAMES if k not in chosen)
        raise DependencyError(f'安装后仍缺少兼容组件：{missing}')
    python = Path(sys.executable)
    libraries = library_versions(python)
    report = make_report(model, python, source, checks, libraries)
    if not all(report['checks'][name]['available'] for name in BASE_LIBRARIES) or (args.model and
            (not report['checks']['faster-whisper']['available'] or not report['checks']['model']['available'])):
        raise DependencyError('安装后的 Python 库或模型不可用')
    values = {'python': python, **chosen}
    if any('\n' in str(path) or '\r' in str(path) for path in values.values()):
        raise RuntimeError('运行路径不能包含换行符')
    (transaction / 'runtime.ini').write_text('[runtime]\n' + ''.join(f'{k}={v}\n' for k, v in values.items()), encoding='utf-8')
    return {**report, 'plan': plan, 'confirmed': True}


def manage(config_path, data, source, transaction, args, raw, phase):
    config = read_config(config_path)
    minimum, artifacts, wheels = load_manifest()
    configured = config.get('setup', 'setup_completed', fallback='') == '1'
    if args.command == 'upgrade-ytdlp':
        from ytd_maintenance import upgrade_native

        def recorded():
            state = read_config(config_path)
            if state.get('setup', 'setup_completed', fallback='') == '1':
                return state.get('runtime', 'yt_dlp', fallback='')
            return ''

        return upgrade_native(recorded, data, artifacts['yt_dlp'], yes=args.yes, machine='--json' in raw,
                              download=download, redirect=HttpsRedirect)
    if args.command == 'doctor':
        _, tools = choose_tools(config, data, minimum, artifacts, configured=configured, diagnosing=True)
        return make_report(selected_model(args), sys.executable, source or config.get('python', 'source', fallback=''),
                           tools, library_versions(sys.executable), diagnosing=True)
    if args.source and not args.model:
        raise ValueError('--source 需要指定 --model')
    if phase == 'finish':
        plan = json.loads((transaction / 'plan.json').read_text(encoding='utf-8'))
        return finish(config, data, args, source, transaction, plan)
    model = args.model or os.getenv('WHISPER_MODEL', 'large')
    prepare = args.model if args.model and not find_cached_model(args.model) else None
    required = list(BASE_LIBRARIES)
    if args.model:
        required.append('faster-whisper')
    if prepare and args.source == 'modelscope':
        required.append('modelscope')
    python, versions, missing = venv_requirements(config, data, required)
    chosen, tools = choose_tools(config, data, minimum, artifacts)
    plan = {'packages': missing + [TOOL_NAMES[key] for key in TOOL_NAMES if key not in chosen], 'model': prepare}
    if prepare:
        plan['source'] = args.source or 'huggingface'
    if not args.yes:
        return {**make_report(model, python, source, tools, versions), 'plan': plan, 'confirmed': False}
    if missing:
        python = install_libraries(data, wheels, required)
    if python == Path(sys.executable):
        return finish(config, data, args, source, transaction, plan, (chosen, tools))
    (transaction / 'plan.json').write_text(json.dumps(plan), encoding='utf-8')
    command = [str(python), *PYTHON_FLAGS, __file__, str(config_path), str(data), source,
               str(transaction), '--finish-phase', *raw]
    # The final-runtime process owns dependency/model work and writes its report.
    # Keep its one JSON response on failures; on success the launcher commits.
    result = subprocess.run(command, stdout=sys.__stdout__)
    raise SystemExit(result.returncode)


def main(argv):
    config, data, source, transaction, *raw = argv
    transaction = Path(transaction) if transaction else None
    phase = 'finish' if raw[:1] == ['--finish-phase'] else 'plan'
    if phase == 'finish':
        raw = raw[1:]
    machine = '--json' in raw
    try:
        args = build_parser().parse_args(raw)
        with contextlib.redirect_stdout(sys.stderr):
            report = manage(Path(config), Path(data), source, transaction, args, raw, phase)
        if machine:
            output = json.dumps({'ok': True, 'data': report}, ensure_ascii=False) + '\n'
        else:
            from io import StringIO
            with contextlib.redirect_stdout(buffer := StringIO()):
                display(report)
            output = buffer.getvalue()
        if transaction:
            (transaction / 'report').write_text(output, encoding='utf-8')
        else:
            print(output, end='')
        return 0
    except Exception as exc:
        status, code = (3, 'MISSING_DEPENDENCY') if isinstance(exc, DependencyError) else (
            (2, 'INVALID_ARGUMENT') if isinstance(exc, ValueError) else (1, 'EXECUTION_FAILED'))
        message = str(exc) + ('；可重新执行 ytd setup --yes' if transaction else '')
        if machine:
            print(json.dumps({'ok': False, 'error': {'code': code, 'message': message}}, ensure_ascii=False))
        else:
            print('错误：' + message, file=sys.stderr)
        return status


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
