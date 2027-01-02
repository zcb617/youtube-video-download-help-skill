"""Native launcher integration tests. Run through CTest: no network or real HOME."""
import configparser
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
import zipfile

ROOT = Path(__file__).resolve().parents[1]
ENABLED = os.environ.get('YTD_NATIVE_TEST') == '1' and sys.platform.startswith('linux')
VIDEO = 'https://youtu.be/Ckt1cj0xjRM'


def executable(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'#!{sys.executable}\n' + body, encoding='utf-8')
    path.chmod(0o755)
    return path


def wheel(path, dist, module, code):
    identity = dist + '-1.0.dist-info'
    with zipfile.ZipFile(path, 'w') as archive:
        archive.writestr(module + '/__init__.py', code)
        archive.writestr(identity + '/METADATA', f'Metadata-Version: 2.1\nName: {dist}\nVersion: 1.0\n')
        archive.writestr(identity + '/WHEEL', 'Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n')
        archive.writestr(identity + '/RECORD', '')
    return path


def artifact(path, entry, version=None, **extra):
    result = {'entry': entry, 'url': path.as_uri(), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(), **extra}
    if version:
        result['version'] = version
    return result


TOOL = r'''
import json, os, sys
from pathlib import Path
name = Path(sys.argv[0]).name
version = {'yt-dlp': '2026.12.12', 'ffmpeg': 'ffmpeg version 8.1',
           'ffprobe': 'ffprobe version 8.1', 'node': 'v24.1.2'}
args = sys.argv[1:]
with open(os.environ['YTD_TEST_LOG'], 'a', encoding='utf-8') as log:
    log.write(json.dumps({'tool': name, 'location': sys.argv[0], 'args': args, 'cwd': os.getcwd(),
                          'path': os.environ.get('PATH')}, ensure_ascii=False) + '\n')
if args in (['-version'], ['--version']):
    print(version[name])
elif args == ['-filters']:
    print(' ... subtitles V->V Render subtitles')
elif name == 'ffmpeg':
    if '故障' in ' '.join(args):
        sys.exit('clip tool reported actual error')
    Path(args[-1]).write_bytes(b'fixture clip')
elif name == 'yt-dlp':
    if 'failure' in args[-1]:
        sys.exit('fixture remote error')
    assert args[args.index('--js-runtimes') + 1].startswith('node:')
    print(json.dumps({'id': 'Ckt1cj0xjRM', 'title': '中文标题'}))
else:
    sys.exit('unexpected call')
'''


@unittest.skipUnless(ENABLED, '通过 Linux CTest 运行原生集成测试')
class NativeIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix='ytd-native-fixtures-')
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        assets = cls.root / '本地 安装源'
        assets.mkdir()
        # This fixture models an independent launch path without copying the
        # host user environment. The copied binary uses the build host stdlib;
        # the production pinned standalone asset is separately smoke-tested.
        cls.python_asset = assets / 'python.tar.gz'
        base_python = Path(sys._base_executable).resolve()
        runtime_config = assets / 'pyvenv.cfg'
        runtime_config.write_text(f'home = {base_python.parent}\ninclude-system-site-packages = false\n', encoding='utf-8')
        with tarfile.open(cls.python_asset, 'w:gz') as archive:
            archive.add(base_python, arcname='python/bin/python3')
            archive.add(runtime_config, arcname='python/pyvenv.cfg')
        binroot = assets / 'fixture-bin'
        for name in ('ffmpeg', 'ffprobe', 'yt-dlp', 'node'):
            executable(binroot / name, TOOL)
        ffmpeg = assets / 'ffmpeg.tar.xz'
        with tarfile.open(ffmpeg, 'w:xz') as archive:
            for name in ('ffmpeg', 'ffprobe'):
                archive.add(binroot / name, arcname='ffmpeg-fixture/bin/' + name)
        node = assets / 'node.tar.gz'
        with tarfile.open(node, 'w:gz') as archive:
            archive.add(binroot / 'node', arcname='node-fixture/bin/node')
        manifest = json.loads((ROOT / 'native/dependencies.json').read_text(encoding='utf-8'))
        manifest['linux'] = {
            'python': artifact(cls.python_asset, 'python/bin/python3', 'fixture'),
            'yt_dlp': artifact(binroot / 'yt-dlp', 'yt-dlp', 'fixture'),
            'ffmpeg': artifact(ffmpeg, 'bin/ffmpeg', 'fixture', ffprobe='bin/ffprobe'),
            'node': artifact(node, 'bin/node', 'fixture'),
        }
        import ensurepip
        possible = [Path(ensurepip.__file__).with_name('_bundled')]
        if directory := sysconfig.get_config_var('WHEEL_PKG_DIR'):
            possible.append(Path(directory))
        pip = next((p for directory in possible for p in directory.glob('pip-*.whl')), None)
        if not pip:
            raise RuntimeError('原生测试需构建机 ensurepip 自带的 pip wheel，不联网下载')
        dotenv = wheel(assets / 'python_dotenv-1.0-py3-none-any.whl', 'python_dotenv', 'dotenv',
                       'def load_dotenv(*args, **kwargs):\n    return False\n')
        ejs = wheel(assets / 'yt_dlp_ejs-1.0-py3-none-any.whl', 'yt_dlp_ejs', 'yt_dlp_ejs', '')
        whisper = wheel(assets / 'faster_whisper-1.0-py3-none-any.whl', 'faster_whisper', 'faster_whisper', '''
from types import SimpleNamespace
class WhisperModel:
    def __init__(self, path, **kwargs):
        assert 'faster-whisper-base' in path
    def transcribe(self, path, **kwargs):
        return [SimpleNamespace(start=0.0, end=1.0, text='共享模型成功')], SimpleNamespace()
''')
        manifest['wheels'].update({'yt-dlp-ejs': artifact(ejs, ejs.name),
                                   'pip': artifact(pip, pip.name), 'python-dotenv': artifact(dotenv, dotenv.name),
                                   'faster-whisper': artifact(whisper, whisper.name)})
        path = assets / 'dependencies.json'
        path.write_text(json.dumps(manifest), encoding='utf-8')
        build = cls.root / 'build'
        cmake = os.environ.get('YTD_TEST_CMAKE', 'cmake')
        build_options = json.loads(os.environ.get('YTD_TEST_CMAKE_ARGS', '[]'))
        for key in ('CMAKE_CXX_COMPILER', 'CURL_INCLUDE_DIR', 'CURL_LIBRARY', 'LibArchive_INCLUDE_DIR', 'LibArchive_LIBRARY'):
            if val := os.environ.get(f'YTD_TEST_{key}'):
                build_options.append(f'-D{key}={val}')
        subprocess.run([cmake, '-S', str(ROOT), '-B', str(build), '-DCMAKE_BUILD_TYPE=Release', '-DBUILD_TESTING=OFF',
                        '-DYTD_LOCAL_ASSETS=ON', f'-DYTD_DEPENDENCIES_MANIFEST={path}', *build_options], check=True)
        subprocess.run([cmake, '--build', str(build), '--parallel', '4'], check=True)
        cls.ytd = build / 'runtime/ytd'
        # Interpose only in the privilege-selection tests: never depend on the
        # build user's uid or the host's pkexec installation, and never elevate.
        shim = cls.root / 'privilege-fixture.cpp'
        shim.write_text('''#include <cstdlib>
#include <dlfcn.h>
#include <string>
#include <unistd.h>
extern "C" uid_t geteuid() noexcept { return 1000; }
extern "C" int access(const char *path, int mode) noexcept {
    static auto original = reinterpret_cast<int (*)(const char *, int)>(dlsym(RTLD_NEXT, "access"));
    if (std::string(path) == "/usr/bin/pkexec") {
        auto fixture = std::string(std::getenv("YTD_TEST_RELEASE_DIR")) + "/pkexec-available";
        return original(fixture.c_str(), mode);
    }
    return original(path, mode);
}
''', encoding='utf-8')
        compiler = next(line.split('=', 1)[1] for line in (build / 'CMakeCache.txt').read_text().splitlines()
                        if line.startswith('CMAKE_CXX_COMPILER:'))
        cls.privilege_shim = cls.root / 'privilege-fixture.so'
        subprocess.run([compiler, '-shared', '-fPIC', str(shim), '-o', str(cls.privilege_shim), '-ldl'], check=True)
        cls.dotenv_asset = dotenv
        cls.ejs_asset = ejs
        cls.whisper_asset = whisper
        cls.tool_assets = [binroot / 'yt-dlp', ffmpeg, node]

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='中文 ytd 测试 ', dir=self.root)
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.cwd = self.home / '调用 目录'
        self.cwd.mkdir()
        self.bin = self.home / '系统 路径'
        self.bin.mkdir()
        self.log = self.home / 'calls.jsonl'
        self.config = self.home / '配置 根/ytd/config.ini'
        self.data = self.home / '数据 根/ytd'
        self.env = dict(HOME=str(self.home), XDG_CONFIG_HOME=str(self.config.parent.parent),
                        XDG_DATA_HOME=str(self.data.parent), PATH=str(self.bin),
                        YTD_TEST_LOG=str(self.log), LC_ALL='C.UTF-8', PO_TOKEN_ENABLED='false',
                        HF_HUB_CACHE=str(self.home / 'hf'), MODELSCOPE_CACHE=str(self.home / 'ms'),
                        PYTHONPATH=str(self.home / 'ignored'), TMPDIR=str(self.home),
                        http_proxy='http://127.0.0.1:9', https_proxy='http://127.0.0.1:9')

    def invoke(self, *args, status=0, machine=True, stdin=subprocess.DEVNULL):
        result = subprocess.run([self.ytd, *args, *(['--json'] if machine else [])], env=self.env, cwd=self.cwd,
                                capture_output=True, encoding='utf-8', stdin=stdin, timeout=80)
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        if not machine:
            return result
        payload = json.loads(result.stdout)
        self.assertEqual(payload['ok'], status == 0, result.stdout)
        if not status:
            return payload['data'], result.stderr
        self.assertEqual(payload['error']['code'], {1: 'EXECUTION_FAILED', 2: 'INVALID_ARGUMENT', 3: 'MISSING_DEPENDENCY'}[status])
        return payload['error']['message'], result.stderr

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding='utf-8').splitlines()]

    def read_config(self):
        config = configparser.ConfigParser(interpolation=None)
        config.read(self.config, encoding='utf-8-sig')
        return config

    def tools(self, bindir):
        for name in ('ffmpeg', 'ffprobe', 'yt-dlp', 'node'):
            executable(bindir / name, TOOL)

    def system_python(self, bindir):
        (bindir / 'python3').symlink_to(sys.executable)

    def test_maintenance_doctor_uses_recorded_downloader_even_without_python(self):
        target = self.home / '指定 下载器' / 'yt-dlp'
        self.config.parent.mkdir(parents=True)
        for python in (sys.executable, self.home / 'missing-python'):
            self.config.write_text(f'[setup]\nsetup_completed=1\n[runtime]\npython={python}\nyt_dlp={target}\n',
                                   encoding='utf-8')
            for age in (90, 91, 3650):
                with self.subTest(python=python, age=age):
                    version = (date.today() - timedelta(days=age)).strftime('%Y.%m.%d')
                    executable(target, TOOL.replace('2026.12.12', version))
                    result, _ = self.invoke('doctor')
                    check = result['checks']['yt-dlp']
                    self.assertEqual(check['path'], str(target))
                    self.assertEqual(check['version'], version)
                    self.assertEqual(check['age_days'], age)
                    self.assertEqual(check['outdated'], age > 90)
                    self.assertEqual(check['available'], version >= '2025.11.12')

    def test_maintenance_native_upgrade_preview_and_system_safety(self):
        self.assertIn('单独升级', self.invoke('upgrade-ytdlp', '--help')[0]['text'])
        self.invoke('upgrade-ytdlp', '--yes', status=3)
        self.config.parent.mkdir(parents=True)
        target = executable(self.data / 'runtime/yt_dlp/fixture/yt-dlp', TOOL)
        (target.parent / '.ytd-managed').write_text('yt-dlp\n', encoding='utf-8')
        ini = f'[setup]\nsetup_completed=1\n[runtime]\npython={sys.executable}\nyt_dlp='
        self.config.write_text(ini + str(target) + '\n', encoding='utf-8')
        self.env['PATH'] = ''
        report, _ = self.invoke('upgrade-ytdlp')
        self.assertEqual(report['source'], 'managed')
        self.assertFalse(report['confirmed'])
        self.assertFalse(report['updated'])
        self.assertEqual(report['path'], str(target))
        self.assertFalse((self.data / '.setup.lock').exists())
        self.assertEqual([call['args'] for call in self.calls()], [['--version']])
        external = executable(self.bin / 'yt-dlp', TOOL)
        self.config.write_text(ini + str(external) + '\n', encoding='utf-8')
        report, _ = self.invoke('upgrade-ytdlp', '--yes')
        self.assertEqual(report['source'], 'system')
        self.assertFalse(report['updated'])
        self.assertEqual(external.read_text(encoding='utf-8').split('\n', 1)[1], TOOL)
        self.assertEqual([call['args'] for call in self.calls()], [['--version']])

    def test_unconfigured_gate_only_reads_marker(self):
        self.tools(self.bin)
        spy = self.home / 'python-called'
        executable(self.bin / 'python3', f'from pathlib import Path\nPath({str(spy)!r}).touch()\n')
        patterns = [None, '[setup]\n', '[setup]\nsetup_completed=0\n',
                    '[setup]\nsetup_completed=TRUE\n', '[other]\nsetup_completed=1\n']
        for ini in patterns:
            if ini:
                self.config.parent.mkdir(parents=True, exist_ok=True)
                self.config.write_text(ini, encoding='utf-8')
            for command in [('info', VIDEO), ('download', VIDEO, '--transcript-only'),
                            ('clip', 'missing.mp4'), ('unknown-business',)]:
                with self.subTest(ini=ini, command=command):
                    message, _ = self.invoke(*command, status=3)
                    self.assertEqual(message, '请先执行 ytd setup --yes')
        self.assertFalse(spy.exists())
        self.assertFalse(self.log.exists())
        self.assertFalse(self.data.exists())
        self.assertIn('setup --yes', self.invoke('list', status=3, machine=False).stderr)

    def test_no_python_preview_doctor_help_and_version_are_read_only(self):
        self.system_python(self.cwd)  # Not in PATH; must not search even cwd.
        self.tools(self.cwd)
        original, _ = self.invoke('setup')
        self.assertFalse(original['confirmed'])
        self.assertIn('python', original['plan']['packages'])
        self.assertIn('yt-dlp-ejs', original['plan']['packages'])
        for name in ('python', 'ffmpeg', 'ffprobe', 'yt-dlp', 'node'):
            self.assertFalse(original['checks'][name]['available'])
        doctor, _ = self.invoke('doctor')
        self.assertFalse(doctor['checks']['python']['available'])
        self.assertIn('--start', self.invoke('subtitle', 'extract', '--help')[0]['text'])
        self.assertIn('subtitle', self.invoke('--help')[0]['text'])
        release = (ROOT / 'VERSION').read_text().strip()
        self.assertEqual(self.invoke('--version')[0]['text'], f'ytd {release}')
        source = json.loads(subprocess.check_output([sys.executable, str(ROOT / 'ytd'), 'version', '--json'],
                                                       encoding='utf-8'))['data']
        self.assertEqual(self.invoke('version')[0], source)
        self.invoke('setup', '--yes', '--source', 'modelscope', status=2)
        self.assertFalse(self.log.exists())
        self.assertFalse(self.config.exists())
        self.assertFalse(self.data.exists())

    def test_managed_setup_retry_reuse_and_shared_model(self):
        self.system_python(self.cwd)
        self.tools(self.cwd)
        model = self.home / 'ms/models/Systran/faster-whisper-base'
        model.mkdir(parents=True)
        for name in ('model.bin', 'config.json', 'tokenizer.json', 'vocabulary.txt'):
            (model / name).write_text('fixture', encoding='utf-8')
        report, logs = self.invoke('setup', '--yes')
        self.assertTrue(report['confirmed'])
        self.assertIn('下载并验证独立 Python', logs)
        self.assertEqual(report['checks']['yt-dlp-ejs']['version'], '1.0')
        self.assertFalse(report['checks']['faster-whisper']['available'])
        config = self.read_config()
        self.assertEqual(config['setup']['setup_completed'], '1')
        self.assertEqual(config['python']['source'], 'managed')
        base = Path(config['python']['executable'])
        runtime = Path(config['runtime']['python'])
        self.assertTrue(base.is_relative_to(self.data / 'runtime/python'))
        self.assertTrue(runtime.is_relative_to(self.data / 'venv'))
        self.assertNotEqual(base, runtime)
        for name in ('ffmpeg', 'ffprobe', 'node', 'yt_dlp'):
            self.assertTrue(Path(config['runtime'][name]).is_relative_to(self.data / 'runtime'))
        report, repeated = self.invoke('setup', '--yes')
        self.assertEqual(report['plan']['packages'], [])
        self.assertNotIn('下载并验证', repeated)
        self.assertEqual(str(runtime), self.read_config()['runtime']['python'])
        self.assertTrue(all(str(self.data) in call['location'] for call in self.calls()))
        explicit, _ = self.invoke('setup', '--model', 'base', '--source', 'modelscope')
        self.assertIsNone(explicit['plan']['model'])
        self.assertNotIn('modelscope', explicit['plan']['packages'])
        report, _ = self.invoke('setup', '--model', 'base', '--source', 'modelscope', '--yes')
        self.assertEqual(report['checks']['model']['path'], str(model))
        self.assertEqual(report['checks']['model']['source'], 'modelscope')
        self.assertFalse((self.home / 'hf').exists())
        (self.cwd / '录音 文件').touch()
        result, _ = self.invoke('transcribe', '录音 文件', '--model', 'base', '--cpu')
        self.assertIn('共享模型成功', Path(result['subtitle_path']).read_text(encoding='utf-8'))

    def test_system_selection_reuses_first_compatible_and_updates_atomically(self):
        good = self.home / '中间 路径'
        later = self.home / '后面 路径'
        for directory in (good, later):
            self.tools(directory)
            self.system_python(directory)
        executable(self.bin / 'python3', 'raise SystemExit(1)\n')
        executable(self.bin / 'ffmpeg', TOOL.replace('ffmpeg version 8.1', 'ffmpeg version 3.0'))
        executable(self.bin / 'yt-dlp', TOOL.replace('2026.12.12', '2024.01.01'))
        self.env['PATH'] = os.pathsep.join(map(str, (self.bin, good, later)))
        self.config.parent.mkdir(parents=True)
        contents = '; 不可丢失的注释\n[other]\nnew=%hello#yes\n\n[setup]\nsetup_completed=0\nkeep=unchanged\n'
        self.config.write_text(contents, encoding='utf-8-sig')
        self.invoke('setup')
        self.assertEqual(self.config.read_text(encoding='utf-8-sig'), contents)
        report, logs = self.invoke('setup', '--yes')
        self.assertNotIn('下载并验证独立 Python', logs)
        c = self.read_config()
        self.assertEqual(c['python']['source'], 'system')
        self.assertEqual(c['python']['executable'], str(good / 'python3'))
        self.assertEqual(c['setup']['keep'], 'unchanged')
        self.assertEqual(c['other']['new'], '%hello#yes')
        self.assertTrue(self.config.read_bytes().startswith(b'\xef\xbb\xbf; '))
        for key, name in [('ffmpeg', 'ffmpeg'), ('ffprobe', 'ffprobe'), ('yt_dlp', 'yt-dlp'), ('node', 'node')]:
            self.assertEqual(c['runtime'][key], str(good / name))
        self.assertFalse(any(str(later) in item['location'] for item in self.calls()))
        configured = self.config.read_bytes()
        self.log.unlink()
        self.env['PATH'] = str(later)
        (self.cwd / '原始 视频.mp4').touch()
        target = '输出 "中文" 字幕.mp4'
        result, _ = self.invoke('clip', '原始 视频.mp4', '--start', '0', '--end', '2', '-o', target)
        self.assertEqual(Path(result['video_path']).read_bytes(), b'fixture clip')
        call, = self.calls()
        self.assertEqual(call['location'], str(good / 'ffmpeg'))
        self.assertEqual(call['cwd'], str(self.cwd))
        self.assertEqual(call['path'], str(good) + os.pathsep + str(later))
        self.assertEqual(call['args'][-1], str(self.cwd / target))
        self.assertEqual(self.env['PATH'], str(later))
        self.assertEqual(self.invoke('info', VIDEO)[0]['title'], '中文标题')
        message, _ = self.invoke('info', VIDEO + '?failure', status=1)
        self.assertIn('fixture remote error', message)
        failure, _ = self.invoke('clip', '原始 视频.mp4', '--start', '0', '--end', '2', '-o', '故障.mp4', status=1)
        self.assertIn('clip tool reported actual error', failure)
        failure = self.invoke('clip', '原始 视频.mp4', '--start', '0', '--end', '2', '-o', '故障.mp4', status=1, machine=False)
        self.assertIn('clip tool reported actual error', failure.stderr)
        self.log.unlink()
        (good / 'ffmpeg').unlink()
        message, _ = self.invoke('clip', '原始 视频.mp4', '--start', '0', '--end', '2', '-o', 'other', status=3)
        self.assertIn(str(good / 'ffmpeg'), message)
        self.assertNotIn('请先执行', message)
        self.assertFalse(self.log.exists())
        diagnosed, _ = self.invoke('doctor')
        self.assertFalse(diagnosed['checks']['ffmpeg']['available'])
        self.assertEqual(diagnosed['checks']['ffmpeg']['path'], str(good / 'ffmpeg'))
        self.assertFalse(any(str(later) in item['location'] for item in self.calls()))
        runtime = Path(c['runtime']['python'])
        self.assertTrue(runtime.is_relative_to(self.home))
        runtime.unlink()
        message, _ = self.invoke('unknown-business', status=1)
        self.assertIn(str(runtime), message)
        self.assertEqual(configured, self.config.read_bytes())
        self.env['PATH'] = ''  # Do not reuse the previously saved system interpreter outside PATH.
        self.invoke('setup', '--yes')
        self.assertEqual(self.read_config()['python']['source'], 'managed')

    def test_transcript_uses_saved_interpreter_node_and_downloader_without_path_fallback(self):
        selected = self.home / '已配置 工具'
        python = executable(selected / '运行解释器', '''import json, os, sys
with open(os.environ['YTD_TEST_LOG'], 'a', encoding='utf-8') as log:
    log.write(json.dumps({'location': sys.argv[0], 'args': sys.argv[1:]}) + '\\n')
os.execv(sys.executable, [sys.executable, *sys.argv[1:]])
''')
        node = executable(selected / '已记录 Node', 'raise SystemExit("元数据命令应只传入本地测试替身的路径")\n')
        downloader = executable(selected / '已记录 下载器', r'''import json, os, sys
from pathlib import Path
args = sys.argv[1:]
with open(os.environ['YTD_TEST_LOG'], 'a', encoding='utf-8') as log:
    log.write(json.dumps({'location': sys.argv[0], 'args': args, 'cwd': os.getcwd()}) + '\n')
assert '--ignore-config' in args
if '--simulate' in args:
    assert args[args.index('--js-runtimes') + 1] == os.environ['EXPECTED_NODE']
    print(json.dumps({'id': 'Ckt1cj0xjRM', 'channel_id': 'UC' + 'x' * 22, 'duration': 3,
                     'title': '应用目录样片', 'channel': '样片频道', 'upload_date': '20200102',
                     'extractor_key': 'Youtube', 'live_status': 'not_live', 'media_type': 'video',
                     'language': 'zh', 'subtitles': {}, 'automatic_captions': {}, 'formats': [
                         {'format_id': 'audio', 'url': 'https://example.invalid/audio', 'ext': 'webm',
                          'format_note': 'Original', 'language': 'zh', 'vcodec': 'none', 'acodec': 'opus'},
                         {'format_id': 'video', 'url': 'https://example.invalid/never', 'vcodec': 'avc1', 'acodec': 'aac'}]}))
else:
    assert args[args.index('--format') + 1] == 'bestaudio[vcodec=none][acodec!=none]'
    payload = json.load(sys.stdin)
    assert [f['format_id'] for f in payload['formats']] == ['audio'] and 'webpage_url' not in payload
    Path('audio.webm').write_bytes(b'fixture audio')
''')
        self.env['EXPECTED_NODE'] = 'node:' + str(node)
        for name in ('yt-dlp', 'python3', 'node', 'ffmpeg', 'ffprobe'):
            executable(self.bin / name, f'import os\nfrom pathlib import Path\nPath(os.environ["YTD_TEST_LOG"]).write_text("unexpected {name}")\nraise SystemExit(99)\n')
        model = self.home / 'Model'
        model.mkdir()
        for name in ('model.bin', 'config.json', 'tokenizer.json', 'vocabulary.txt'):
            (model / name).write_text('fixture')
        libs = self.home / 'fixture libs'
        libs.mkdir()
        self.env['PYTHONPATH'] = str(libs)
        with zipfile.ZipFile(self.dotenv_asset) as fixture:
            fixture.extractall(libs)
        (libs / 'av.py').write_text('''from types import SimpleNamespace
class FFmpegError(Exception): pass
class open:
    streams = [SimpleNamespace(type='audio')]
    def __init__(self, path, **kwargs): pass
    def __enter__(self): return self
    def __exit__(self, *args): pass
''', encoding='utf-8')
        (libs / 'faster_whisper.py').write_text('''from pathlib import Path
from types import SimpleNamespace
class WhisperModel:
    def __init__(self, model, *, device, local_files_only, compute_type):
        assert Path(model).name == 'Model' and local_files_only
    def transcribe(self, path, **kwargs):
        assert Path(path).read_bytes() == b'fixture audio'
        return [SimpleNamespace(start=0, end=3, text='配置解释器识别')], SimpleNamespace(duration=3, language='zh')
''', encoding='utf-8')
        self.config.parent.mkdir(parents=True)
        self.config.write_text(f'[setup]\nsetup_completed=1\n[python]\nsource=system\n[runtime]\n'
                               f'python={python}\nyt_dlp={downloader}\nnode={node}\n', encoding='utf-8')
        result, _ = self.invoke('download', VIDEO, '--transcript-only', '--model-path', model, '--cpu', '-o', '稿件')
        self.assertEqual((result['text'], result['source']), ('配置解释器识别', 'whisper'))
        self.assertEqual(result['channelName'], '样片频道')
        self.assertEqual(Path(result['transcript_path']).parent, self.cwd / '稿件')
        calls = self.calls()
        self.assertEqual([call['location'] for call in calls], [str(python), str(downloader), str(downloader)])
        self.assertTrue(any(arg.endswith('ytd_cli.py') for arg in calls[0]['args']))
        self.assertTrue(Path(calls[1]['cwd']).is_relative_to(self.home))
        self.assertFalse(Path(calls[1]['cwd']).exists())

    def test_system_python_reuses_user_libraries_for_setup_doctor_and_business(self):
        self.tools(self.bin)
        python = self.bin / 'python3'
        python.symlink_to(sys._base_executable)
        self.env['PYTHONUSERBASE'] = str(self.home / '用户 Python 库')
        user_site = Path(subprocess.check_output([python, '-m', 'site', '--user-site'],
                                                 env=self.env, text=True).strip())
        self.assertTrue(user_site.is_relative_to(self.home))
        for asset in (self.dotenv_asset, self.ejs_asset, self.whisper_asset):
            with zipfile.ZipFile(asset) as fixture:
                fixture.extractall(user_site)
        model = self.home / 'ms/models/Systran/faster-whisper-base'
        model.mkdir(parents=True)
        for name in ('model.bin', 'config.json', 'tokenizer.json', 'vocabulary.txt'):
            (model / name).write_text('fixture', encoding='utf-8')
        for args in [('setup',), ('setup', '--yes'), ('doctor',)]:
            report, logs = self.invoke(*args, '--model', 'base')
            for name in ('python-dotenv', 'yt-dlp-ejs', 'faster-whisper'):
                self.assertEqual(report['checks'][name]['version'], '1.0')
            if args[0] == 'setup':
                self.assertEqual(report['plan'], {'packages': [], 'model': None})
            self.assertNotIn('下载并验证', logs)
        self.assertEqual(self.read_config()['runtime']['python'], str(python))
        self.assertFalse((self.data / 'venv').exists())
        self.assertEqual(self.invoke('info', VIDEO)[0]['title'], '中文标题')
        (self.cwd / '录音 文件').touch()
        result, _ = self.invoke('transcribe', '录音 文件', '--model', 'base', '--cpu')
        self.assertIn('共享模型成功', Path(result['subtitle_path']).read_text(encoding='utf-8'))

    def test_existing_base_with_libraries_does_not_create_venv(self):
        prefix = self.home / '已备好库的环境'
        subprocess.run([sys.executable, '-B', '-m', 'venv', '--without-pip', str(prefix)],
                       check=True, env=self.env)
        bindir = prefix / 'bin'
        python = bindir / 'python3'
        libraries = Path(subprocess.check_output([str(python), '-B', '-c',
                                                 'import sysconfig;print(sysconfig.get_path("purelib"))'],
                                                env=self.env, text=True).strip())
        with zipfile.ZipFile(self.dotenv_asset) as fixture:
            fixture.extractall(libraries)
        with zipfile.ZipFile(self.ejs_asset) as fixture:
            fixture.extractall(libraries)
        self.tools(bindir)
        self.env['PATH'] = str(bindir)
        report, logs = self.invoke('setup', '--yes')
        self.assertEqual(report['plan']['packages'], [])
        config = self.read_config()
        self.assertEqual(config['python']['source'], 'system')
        self.assertEqual(config['runtime']['python'], str(python))
        self.assertFalse((self.data / 'venv').exists())
        self.assertNotIn('下载并验证', logs)
        relocated = self.home / '移动 后的程序目录'
        shutil.copytree(self.ytd.parent, relocated)
        self.ytd = relocated / 'ytd'
        (self.cwd / '输入.mp4').touch()
        report, _ = self.invoke('clip', '输入.mp4', '--start', '0', '--end', '2', '-o', '片段.mp4')
        self.assertEqual(Path(report['video_path']).read_bytes(), b'fixture clip')

    def test_bootstrap_checksum_failure_preserves_prior_config_and_retries(self):
        self.config.parent.mkdir(parents=True)
        old = b'[setup]\nsetup_completed=1\n[custom]\nkeep=1\n[runtime]\npython=/prior/python\n'
        self.config.write_bytes(old)
        source = self.python_asset
        original = source.read_bytes()
        self.addCleanup(source.write_bytes, original)
        source.write_bytes(b'corrupted')
        error, _ = self.invoke('setup', '--yes', status=1)
        self.assertIn('SHA-256', error)
        self.assertEqual(self.config.read_bytes(), old)
        self.assertFalse((self.data / 'runtime/python/fixture').exists())
        source.write_bytes(original)
        self.invoke('setup', '--yes')
        self.assertEqual(self.read_config()['custom']['keep'], '1')
        self.assertNotEqual(self.read_config()['runtime']['python'], '/prior/python')

    def test_tool_checksum_failure_keeps_prepared_components(self):
        source = self.tool_assets[-1]
        original = source.read_bytes()
        self.addCleanup(source.write_bytes, original)
        source.write_bytes(b'corrupted')
        message, logs = self.invoke('setup', '--yes', status=1)
        self.assertIn('SHA-256', message)
        self.assertIn('下载并验证独立 Python', logs)
        self.assertFalse(self.config.exists())
        self.assertTrue((self.data / 'runtime/ffmpeg/fixture/bin/ffmpeg').is_file())
        source.write_bytes(original)
        _, logs = self.invoke('setup', '--yes')
        self.assertIn('下载并验证 node', logs)
        for provided in ('Python', 'ffmpeg', 'yt-dlp', 'python-dotenv'):
            self.assertNotIn('下载并验证 ' + provided, logs)
        self.assertEqual(self.read_config()['setup']['setup_completed'], '1')

    def update_fixture(self, kind='tar.gz'):
        self.release = self.home / '发布 附件'
        self.release.mkdir()
        self.env.update(YTD_TEST_RELEASE_DIR=str(self.release), YTD_TEST_DISTRIBUTION=kind, PATH='')
        self.install = self.home / '自定义 安装目录'
        shutil.copytree(self.ytd.parent, self.install)
        (self.install / 'LICENSE').write_text('old')
        self.ytd = self.bin / 'ytd'
        self.ytd.symlink_to(self.install / 'ytd')
        self.version = (ROOT / 'VERSION').read_text().strip()

    def publish(self, package, version, extra=()):
        sums = self.release / 'SHA256SUMS'
        sums.write_text(hashlib.sha256(package.read_bytes()).hexdigest() + '  ' + package.name + '\n')
        assets = [{'name': f.name, 'size': f.stat().st_size} for f in (package, sums)]
        (self.release / 'release.json').write_text(json.dumps({'tag_name': 'v' + version, 'assets': assets + list(extra)}))

    def tar_release(self, fail_after_swap=False, symlink=False):
        root = self.home / f'ytd-{self.version}-r2-linux-amd64'
        root.mkdir()
        shutil.copytree(self.install / 'scripts', root / 'scripts')
        (root / 'LICENSE').write_text('new')
        (root / 'scripts/added.py').write_text('new')
        if symlink:
            (root / 'scripts/link.py').symlink_to('../../outside')
        package = self.release / (root.name + '.tar.gz')
        info = dict(name='ytd', version=self.version, platform='linux', arch='amd64', distribution='tar.gz',
                    revision=2, filename=package.name)
        (root / 'scripts/ytd-build.json').write_text(json.dumps(info))
        executable(root / 'ytd', f'''from pathlib import Path
if {fail_after_swap} and Path(__file__).parent == Path({str(self.install)!r}):
    raise SystemExit(1)
print({json.dumps({'ok': True, 'data': info})!r})
''')
        with tarfile.open(package, 'w:gz') as archive:
            archive.add(root, arcname=root.name)
        self.publish(package, self.version, [{'name': package.name.replace('-r2-', '-r1-'), 'size': 1},
                                             {'name': package.name.replace('amd64', 'arm64'), 'size': 1}])
        return package

    def reminder_fixture(self, kind='tar.gz'):
        self.update_fixture(kind)
        self.cache = self.home / '.cache/ytd/update.ini'
        self.requests = self.release / 'requests.log'
        self.config.parent.mkdir(parents=True)
        self.config.write_text(f'[setup]\nsetup_completed=1\n[runtime]\npython={sys.executable}\n')
        (self.cwd / 'en.srt').write_text('1\n00:00:00,000 --> 00:00:01,000\nHello\n\n')
        (self.cwd / 'zh.srt').write_text('1\n00:00:00,000 --> 00:00:01,000\n你好\n\n')
        self.merge = ('subtitle', 'merge', 'en.srt', 'zh.srt', '-o', 'both.srt')
        self.today = time.strftime('%Y-%m-%d')

    def wait_until(self, condition):
        deadline = time.monotonic() + 5
        while not condition():
            if time.monotonic() >= deadline:
                self.fail('等待异步版本检查超时')
            time.sleep(0.02)

    def test_daily_reminder_and_manual_refresh(self):
        self.reminder_fixture()
        original = self.config.read_bytes()
        self.invoke('subtitle', 'merge', '--help', machine=False)
        self.invoke('version', machine=False)
        self.assertFalse(self.cache.exists())
        package = self.release / 'ytd-65535.10.0-r1-linux-amd64.tar.gz'
        package.write_bytes(b'not downloaded')
        self.publish(package, '65535.10.0')
        self.invoke(*self.merge, machine=False)
        self.wait_until(lambda: 'latest_version=65535.10.0' in self.cache.read_text())
        self.assertIn('last_check_date=' + self.today, self.cache.read_text())
        for _ in range(2):
            result = self.invoke(*self.merge, machine=False)
            self.assertIn(f'发现新版本：{self.version} → 65535.10.0', result.stderr)
            self.assertIn('ytd update', result.stderr)
            self.assertNotIn('发现新版本', result.stdout)
        self.assertNotIn('发现新版本', self.invoke(*self.merge)[1])
        self.assertEqual(self.requests.read_text().splitlines(), ['release.json'])
        # A manual check always goes online, and can clear a stale reminder.
        same = self.release / f'ytd-{self.version}-r1-linux-amd64.tar.gz'
        same.write_bytes(b'same version')
        self.publish(same, self.version, [{'name': f'ytd_{self.version}-2_amd64.deb', 'size': 1}])
        self.assertFalse(self.invoke('update', '--check')[0]['available'])
        self.assertNotIn('发现新版本', self.invoke(*self.merge, machine=False).stderr)
        self.env['YTD_TEST_DISTRIBUTION'] = 'deb'
        self.assertIn('(r1) → ' + self.version + ' (r2)', self.invoke(*self.merge, machine=False).stderr)
        self.assertEqual(self.requests.read_text().splitlines(), ['release.json'] * 2)
        self.assertEqual(self.config.read_bytes(), original)

    def test_daily_check_does_not_wait_for_network_or_keep_pipes_open(self):
        self.reminder_fixture('deb')
        package = self.release / f'ytd_{self.version}-2_amd64.deb'
        package.write_bytes(b'not downloaded')
        self.publish(package, self.version)
        # Block the test fetch at its request log until the business process
        # has exited and closed both output pipes.
        os.mkfifo(self.requests)
        with subprocess.Popen([self.ytd, *self.merge], env=self.env, cwd=self.cwd,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            try:
                out, _ = process.communicate(timeout=5)
            finally:
                reader = os.open(self.requests, os.O_RDWR | os.O_NONBLOCK)
                self.addCleanup(os.close, reader)
            self.assertEqual(process.returncode, 0)
            self.assertIn(b'both.srt', out)
        self.wait_until(lambda: 'latest_revision=2' in self.cache.read_text())
        self.assertEqual(os.read(reader, 1024), b'release.json\n')

    def test_daily_check_concurrency_failure_and_cache_deletion(self):
        self.reminder_fixture()
        self.cache.parent.mkdir(parents=True)
        self.cache.write_text('[update]\nlast_check_date=2000-01-01\nlatest_version=65535.9.0\nlatest_revision=1\n')
        # No release.json: a failed request must still count for today.
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(lambda n: self.invoke(*self.merge[:-1], f'{n}.srt', machine=False), range(6)))
        self.assertTrue(all('字幕' in r.stdout for r in results))
        self.wait_until(lambda: self.requests.exists() and not list(self.home.glob('.ytd-*')))
        self.assertIn('last_check_date=' + self.today, self.cache.read_text())
        self.assertIn('65535.9.0', self.invoke(*self.merge, machine=False).stderr)
        self.assertEqual(self.requests.read_text().splitlines(), ['release.json'])
        self.cache.unlink()
        self.invoke(*self.merge)
        self.wait_until(lambda: len(self.requests.read_text().splitlines()) == 2 and not list(self.home.glob('.ytd-*')))
        self.assertNotIn('latest_version', self.cache.read_text())
        self.assertNotIn('发现新版本', self.invoke(*self.merge, machine=False).stderr)
        self.assertEqual(self.requests.read_text().splitlines(), ['release.json'] * 2)

    def test_update_check_is_explicit_and_does_not_require_setup(self):
        self.assertIn('git pull', self.invoke('update', '--yes')[0]['message'])
        self.assertIn('--check', self.invoke('update', '--help')[0]['text'])
        self.invoke('update', '--check', '--yes', status=2)
        self.invoke('update', '--unknown', status=2)
        self.update_fixture()
        self.invoke('info', VIDEO, status=3)
        self.assertFalse((self.home / '.cache/ytd/update.ini').exists())
        for version, revision, available in [(self.version, 1, False), ('65535.10.0', 1, True), ('0.0.0', 99, False)]:
            package = self.release / f'ytd-{version}-r{revision}-linux-amd64.tar.gz'
            package.write_bytes(b'not downloaded')
            self.publish(package, version)
            package.unlink()
            (self.release / 'SHA256SUMS').unlink()
            result, _ = self.invoke('update', '--check')
            self.assertEqual(result['available'], available)
            self.assertFalse(result['updated'])
            self.assertFalse(self.invoke('update')[0]['updated'])
            if not available:
                self.assertFalse(self.invoke('update', '--yes')[0]['updated'])
            else:
                self.assertIn('取消', self.invoke('update', machine=False).stdout)
        self.assertFalse(self.config.exists())
        self.assertFalse(self.data.exists())

    def test_update_refuses_bad_or_incomplete_release(self):
        self.update_fixture()
        for response in ('', 'not json', '[]', '{"tag_name":"v1.0.1-beta"}',
                         '{"tag_name":"v1.0.1","assets":[{"name":"other.deb"}]}'):
            (self.release / 'release.json').write_text(response)
            self.invoke('update', '--yes', status=1)
        self.assertEqual((self.install / 'LICENSE').read_text(), 'old')

    def test_portable_update_preserves_user_files_and_link(self):
        self.update_fixture()
        package = self.tar_release()
        self.config.parent.mkdir(parents=True)
        self.config.write_text('user config')
        for path in ('video.mp4', 'scripts/personal.py'):
            (self.install / path).write_text('user data')
        check, _ = self.invoke('update', '--check')
        self.assertEqual(check['filename'], package.name)
        self.assertTrue(check['available'])
        self.assertTrue(self.invoke('update', '--yes')[0]['updated'])
        self.assertTrue(self.ytd.is_symlink())
        self.assertEqual(self.invoke('version')[0]['revision'], 2)
        self.assertEqual((self.install / 'LICENSE').read_text(), 'new')
        self.assertEqual((self.install / 'scripts/added.py').read_text(), 'new')
        for path in ('video.mp4', 'scripts/personal.py'):
            self.assertEqual((self.install / path).read_text(), 'user data')
        self.assertEqual(self.config.read_text(), 'user config')
        self.assertFalse(list(self.install.glob('.ytd-*')))

    def test_portable_update_rolls_back_failed_start(self):
        self.update_fixture()
        self.tar_release(fail_after_swap=True)
        def snapshot():
            return {p: p.read_bytes() for p in self.install.rglob('*') if p.is_file()}
        before = snapshot()
        self.assertIn('无法运行', self.invoke('update', '--yes', status=1)[0])
        self.assertEqual(snapshot(), before)
        self.assertEqual(self.invoke('version')[0]['version'], self.version)

    def test_update_rejects_checksum_and_filename_collisions(self):
        self.update_fixture()
        package = self.tar_release()
        collision = self.install / 'scripts/added.py'
        collision.write_text('user')
        self.assertIn('不覆盖', self.invoke('update', '--yes', status=1)[0])
        self.assertEqual(collision.read_text(), 'user')
        original = package.read_bytes()
        package.write_bytes(b'x' + original[1:])
        self.assertIn('SHA-256', self.invoke('update', '--yes', status=1)[0])
        self.assertEqual((self.install / 'LICENSE').read_text(), 'old')

    def test_update_refuses_archive_links(self):
        self.update_fixture()
        self.tar_release(symlink=True)
        self.assertIn('非法', self.invoke('update', '--yes', status=1)[0])
        self.assertFalse((self.home / 'outside').exists())

    def test_deb_update_verifies_identity_and_delegates_only_installation(self):
        self.update_fixture('deb')
        deb = self.release / f'ytd_{self.version}-2_amd64.deb'
        control = self.home / 'deb/DEBIAN/control'
        control.parent.mkdir(parents=True)
        executable(self.release / 'mock-apt', '''from pathlib import Path
import sys
Path(__file__).with_name('args').write_text(' '.join(sys.argv[1:]))
assert Path(sys.argv[-1]).is_file()
print('APT 输出')
''')
        for name in ('other', 'ytd'):
            control.write_text(f'Package: {name}\nVersion: {self.version}-2\nArchitecture: amd64\n'
                               'Maintainer: Test <test@example.org>\nDescription: fixture\n')
            subprocess.run(['dpkg-deb', '--build', control.parent.parent, deb], check=True)
            self.publish(deb, self.version)
            if name != 'ytd':
                self.assertIn('Package', self.invoke('update', '--yes', status=1)[0])
                self.assertFalse((self.release / 'args').exists())
        result, logs = self.invoke('update', '--yes')
        self.assertTrue(result['updated'])
        self.assertIn('APT 输出', logs)
        args = (self.release / 'args').read_text()
        self.assertIn('install -y /', args)
        self.assertTrue(args.endswith(deb.name))

    def deb_privilege_fixture(self):
        self.update_fixture('deb')
        self.env['LD_PRELOAD'] = str(self.privilege_shim)
        deb = self.release / f'ytd_{self.version}-2_amd64.deb'
        control = self.home / 'deb/DEBIAN/control'
        control.parent.mkdir(parents=True)
        control.write_text(f'Package: ytd\nVersion: {self.version}-2\nArchitecture: amd64\n'
                           'Maintainer: Test <test@example.org>\nDescription: fixture\n')
        subprocess.run(['dpkg-deb', '--build', control.parent.parent, deb], check=True)
        self.publish(deb, self.version)
        executable(self.release / 'mock-apt', '''import json, os, sys
from pathlib import Path
root = Path(__file__).parent
(root / 'apt-call.json').write_text(json.dumps({'args': sys.argv[1:], 'terminal': os.isatty(0)}))
assert Path(sys.argv[-1]).is_file()
print('APT 输出')
status = root / 'apt-status'
sys.exit(int(status.read_text()) if status.exists() else 0)
''')
        self.pkexec_available = self.release / 'pkexec-available'
        self.pkexec_available.touch()
        self.pkexec_available.chmod(0o755)
        return deb

    def assert_deb_installer(self, prefix, deb, terminal=False):
        call = json.loads((self.release / 'apt-call.json').read_text())
        self.assertEqual(call['args'][:-1], [*prefix, '/usr/bin/apt-get', 'install', '-y'])
        self.assertEqual(Path(call['args'][-1]).name, deb.name)
        self.assertTrue(Path(call['args'][-1]).is_absolute())
        self.assertEqual(call['terminal'], terminal)

    def test_deb_update_without_terminal_uses_graphical_authorization(self):
        deb = self.deb_privilege_fixture()
        for variable, value in [('DISPLAY', ':0'), ('WAYLAND_DISPLAY', 'wayland-0')]:
            with self.subTest(variable=variable):
                self.env.pop('DISPLAY', None)
                self.env.pop('WAYLAND_DISPLAY', None)
                self.env[variable] = value
                result, logs = self.invoke('update', '--yes')
                self.assertTrue(result['updated'])
                self.assertIn('APT 输出', logs)
                self.assert_deb_installer(['/usr/bin/pkexec'], deb)

    def test_deb_update_without_graphical_authorization_uses_nonblocking_sudo(self):
        deb = self.deb_privilege_fixture()
        for desktop, available in [(None, True), ('', True), (':0', False)]:
            self.pkexec_available.chmod(0o755 if available else 0o644)
            for variable in ('DISPLAY', 'WAYLAND_DISPLAY'):
                self.env.pop(variable, None)
                if desktop is not None:
                    self.env[variable] = desktop
            for machine in (True, False):
                with self.subTest(desktop=desktop, available=available, machine=machine):
                    self.invoke('update', '--yes', machine=machine)
                    self.assert_deb_installer(['/usr/bin/sudo', '-n'], deb)

    def test_deb_update_with_terminal_preserves_sudo_behavior(self):
        import pty
        deb = self.deb_privilege_fixture()
        self.env['DISPLAY'] = ':0'
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        for machine in (True, False):
            with self.subTest(machine=machine):
                self.invoke('update', '--yes', machine=machine, stdin=slave)
                prefix = ['/usr/bin/sudo', *(['-n'] if machine else [])]
                self.assert_deb_installer(prefix, deb, terminal=True)

    def test_deb_update_pkexec_cancellation_and_authorization_errors_are_json(self):
        deb = self.deb_privilege_fixture()
        self.env['WAYLAND_DISPLAY'] = 'wayland-0'
        generic = 'APT 升级失败，请检查安装日志和管理员权限'
        for status, expected in [(126, '已取消安装'), (127, '未获得安装授权'), (1, generic)]:
            with self.subTest(status=status):
                (self.release / 'apt-status').write_text(str(status))
                message, logs = self.invoke('update', '--yes', status=1)
                self.assertEqual(message, expected)
                self.assertIn('APT 输出', logs)
                self.assert_deb_installer(['/usr/bin/pkexec'], deb)
        # The special meanings of 126/127 apply only to pkexec, not sudo/APT.
        self.env.pop('WAYLAND_DISPLAY')
        for status in (126, 127):
            with self.subTest(sudo_status=status):
                (self.release / 'apt-status').write_text(str(status))
                self.assertEqual(self.invoke('update', '--yes', status=1)[0], generic)
                self.assert_deb_installer(['/usr/bin/sudo', '-n'], deb)

    def test_launch_forwards_unknown_commands_exactly_without_probes(self):
        self.config.parent.mkdir(parents=True)
        capture = self.home / 'captured.json'
        mock = executable(self.bin / '保存 的解释器', f'''import json, os, sys
from pathlib import Path
from sys import argv
Path({str(capture)!r}).write_text(json.dumps([argv[1:], os.getcwd(), os.getenv('PATH')]))
print('passthrough stdout')
print('passthrough stderr', file=sys.stderr)
sys.exit(23)
''')
        self.config.write_text(f'[setup]\nsetup_completed=1\n[runtime]\npython={mock}\n', encoding='utf-8')
        args = ['future-command', '', '中文 目录', 'quote"inside', 'backslash\\', '--', '--help']
        result = self.invoke(*args, status=23, machine=False)
        self.assertEqual(result.stdout, 'passthrough stdout\n')
        self.assertEqual(result.stderr, 'passthrough stderr\n')
        forwarded, cwd, path = json.loads(capture.read_text(encoding='utf-8'))
        self.assertEqual(forwarded[:3], ['-B', '-X', 'utf8'])
        self.assertTrue(forwarded[3].endswith('/scripts/ytd_cli.py'))
        self.assertEqual(forwarded[4:], args)
        self.assertEqual(cwd, str(self.cwd))
        self.assertEqual(path, str(self.bin))


if __name__ == '__main__':
    unittest.main(verbosity=2)
