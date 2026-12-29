"""从项目外启动真实入口；外站和大模型用本地替身，不触网。"""
import argparse
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import ytd_cli
import ytd_deps

VIDEO = 'https://youtu.be/Ckt1cj0xjRM'
CHANNEL = 'https://www.youtube.com/@example/videos'


class CommandTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cwd = Path(tmp.name)
        self.bin = self.cwd / 'bin'
        self.bin.mkdir()
        (self.bin / 'ytd').symlink_to(ROOT / 'ytd')
        (self.bin / 'python3').symlink_to(sys.executable)
        self.env = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}",
                        PYTHONPATH=str(self.cwd), PYTHON_DOTENV_DISABLED='1',
                        HF_HUB_CACHE=str(self.cwd / 'hf'), MODELSCOPE_CACHE=str(self.cwd / 'ms'),
                        PO_TOKEN_ENABLED='false', YT_DLP_PROXY='', FFMPEG_PATH='', AUTO_TRANSCRIBE='false')

    def executable(self, name, body):
        path = self.bin / name
        path.write_text('#!/usr/bin/env python3\n' + body, encoding='utf-8')
        path.chmod(0o755)

    def invoke(self, *args, status=0):
        result = subprocess.run(['ytd', *args], env=self.env, cwd=self.cwd,
                                capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL)
        self.assertEqual(result.returncode, status, result.stderr + result.stdout)
        self.logs = result.stderr
        if '--json' not in args:
            return result.stdout
        response = json.loads(result.stdout)
        self.assertEqual(response['ok'], status == 0)
        if status:
            self.assertEqual(response['error']['code'], {
                1: 'EXECUTION_FAILED', 2: 'INVALID_ARGUMENT', 3: 'MISSING_DEPENDENCY',
            }[status])
            return response['error']['message']
        return response['data']

    def test_source_update_is_guidance_only(self):
        self.env['PATH'] = str(self.bin)
        for flag in ('--check', '--yes'):
            report = self.invoke('update', flag, '--json')
            self.assertEqual(report['distribution'], 'source')
            self.assertFalse(report['updated'])
            self.assertIn('git pull', report['message'])
        self.assertIn('git pull', self.invoke('update'))
        self.invoke('update', '--check', '--yes', '--json', status=2)

    def test_help_and_usage(self):
        self.assertIn('ytd ', self.invoke('--version'))
        self.assertIn('subtitle', self.invoke('--help'))
        self.assertIn('--start', self.invoke('--json', 'subtitle', 'extract', '--help')['text'])
        for args in [[], ['info'], ['list', CHANNEL, '--limit', '0'], ['info', CHANNEL],
                     ['list', 'https://example.org/@example'], ['subtitle'],
                     ['clip', 'input', '--start', 'NaN', '--end', '1', '-o', 'out'],
                     ['clip', 'input', '--start', '2', '--end', '1', '-o', 'out']]:
            with self.subTest(args=args):
                self.assertTrue(self.invoke(*args, '--json', status=2))

    def test_help_covers_every_argument_and_examples_parse(self):
        root = ytd_cli.build_parser()

        def check(parser, path):
            page = self.invoke(*path, '--help')
            self.assertEqual(page, self.invoke(*path, '-h'))
            self.assertTrue(page.startswith('用法：' + ' '.join(['ytd', *path]) + ' '), page)
            self.assertIn('示例：\n  ytd ', page)
            for action in parser._actions:
                if isinstance(action, argparse._SubParsersAction):
                    for name, child in action.choices.items():
                        self.assertIn(name, page)
                        check(child, [*path, name])
                    continue
                self.assertTrue(action.help and action.help != argparse.SUPPRESS, action.dest)
                for flag in action.option_strings or [action.metavar]:
                    self.assertIn(flag, page)
            # 只解析示例，避免实际安装、下载或更新。
            for example in page.split('示例：\n', 1)[1].strip().splitlines():
                with self.subTest(example=example):
                    program, *args = shlex.split(example)
                    self.assertEqual(program, 'ytd')
                    if '--help' in args:
                        self.assertIn('示例：', self.invoke(*args))
                    else:
                        parsed = root.parse_args(args)
                        if parsed.command == 'download':
                            ytd_cli.validate_download_options(parsed)

        with patch.dict(os.environ, AUTO_TRANSCRIBE='false'):
            check(root, [])

    def fake_downloader(self):
        self.executable('yt-dlp', '''import json, sys
from pathlib import Path
args = sys.argv
assert '--ignore-config' in args
item = {'id': 'Ckt1cj0xjRM', 'title': '样片', 'duration': 5}
if '--dump-single-json' in args:
    assert '--simulate' in args
    print(json.dumps(item))
elif '--dump-json' in args:
    assert args[args.index('--playlist-end')+1] == '1'
    print(json.dumps(item))
elif 'failure' in args[-1]:
    sys.exit('failed http://name:secret@host/')
else:
    path = Path(args[args.index('-o')+1].replace('%(ext)s', 'mov'))
    path.write_bytes(b'video')
    Path('download-args.json').write_text(json.dumps(args))
    if 'subs' in args[-1] and '--write-subs' in args:
        path.with_suffix('.en.vtt').write_text('WEBVTT')
    print('progress')
    print('__YT_DLP_VIDEO_PATH__' + json.dumps(str(path)))
''')

    def test_info_list_download_and_failure(self):
        self.fake_downloader()
        self.assertEqual(self.invoke('--json', 'info', VIDEO)['title'], '样片')
        self.assertIn('样片', self.invoke('info', VIDEO))
        entries = self.invoke('list', CHANNEL, '--json', '--limit', '1')['entries']
        self.assertEqual(entries[0]['url'], 'https://www.youtube.com/watch?v=Ckt1cj0xjRM')
        result = self.invoke('download', VIDEO, '-o', 'my files', '--json')
        self.assertEqual(Path(result['video_path']).read_bytes(), b'video')
        self.assertIsNone(result['subtitle_path'])
        self.assertIn('progress', self.logs)
        self.assertNotIn('Whisper', self.logs)
        result = self.invoke('download', VIDEO + '?subs', '--json')
        self.assertTrue(Path(result['subtitle_path']).is_file())
        error = self.invoke('download', VIDEO + '?failure', '--json', status=1)
        self.assertIn('failed', error)
        self.assertNotIn('secret', error + self.logs)

    def test_caller_controls_subtitles(self):
        self.fake_downloader()
        self.env['AUTO_TRANSCRIBE'] = 'true'
        args = ['download', VIDEO + '?subs', '--json']
        for flag in ['--auto-transcribe', '--no-transcribe']:
            data = self.invoke(*args, flag)
            self.assertTrue(data['subtitle_path'].endswith('.en.vtt'))
            self.assertNotIn('Whisper', self.logs)
        data = self.invoke(*args, '--no-subtitles')
        self.assertIsNone(data['subtitle_path'])  # 不复用同目录的旧字幕
        command = json.loads((self.cwd / 'download-args.json').read_text())
        self.assertNotIn('--write-subs', command)
        self.assertNotIn('--write-auto-subs', command)
        data = self.invoke('download', VIDEO, '-o', 'fresh', '--no-transcribe', '--json')
        self.assertIsNone(data['subtitle_path'])
        self.assertNotIn('Whisper', self.logs)
        for flags in [('--auto-transcribe', '--no-transcribe'), ('--no-subtitles', '--auto-transcribe'),
                      ('--no-transcribe', '--model', 'base')]:
            self.invoke(*args, *flags, status=2)

    def test_download_prepares_configured_model_and_honors_overrides(self):
        self.fake_downloader()
        self.env.update(WHISPER_MODEL='small', AUTO_TRANSCRIBE='true')
        (self.cwd / 'faster_whisper.py').write_text('''from pathlib import Path
from types import SimpleNamespace

def download_model(name, local_files_only=False):
    cache = Path('cache') / name
    if not local_files_only:
        if name == 'tiny':
            raise RuntimeError('offline')
        cache.mkdir(parents=True)
        for file in ['model.bin', 'config.json', 'tokenizer.json', 'vocabulary.txt']:
            (cache / file).write_bytes(b'fake')
    return str(cache)

class WhisperModel:
    def __init__(self, path, device, local_files_only, compute_type):
        assert local_files_only and device == 'cpu'
        self.model = Path(path).name

    def transcribe(self, path, language, beam_size):
        text = self.model + ':' + str(language)
        return [SimpleNamespace(start=0., end=1., text=text)], SimpleNamespace()
''')
        args = ['download', VIDEO, '--json', '--cpu', '-l', 'zh']
        self.invoke(*args, '--local-only', status=3)
        self.assertFalse((self.cwd / 'cache').exists())
        result = self.invoke(*args)
        self.assertIn('small:zh', Path(result['subtitle_path']).read_text())
        self.env['AUTO_TRANSCRIBE'] = 'false'
        result = self.invoke(*args, '--auto-transcribe', '--model', 'base')
        self.assertIn('base:zh', Path(result['subtitle_path']).read_text())
        result = self.invoke(*args, '--auto-transcribe', '--local-only')
        self.assertIn('small:zh', Path(result['subtitle_path']).read_text())
        self.invoke(*args, '--auto-transcribe', '-m', 'tiny', status=1)
        self.assertTrue(Path(result['video_path']).is_file())

    def test_dependencies_are_feature_specific(self):
        self.env['PATH'] = str(self.bin)
        self.assertIn('yt-dlp', self.invoke('info', VIDEO, '--json', status=3))
        (self.cwd / 'sample').touch()
        (self.cwd / 'sub').touch()
        self.invoke('clip', 'sample', '--start', '0', '--end', '2', '-o', 'out', '--json', status=3)
        self.executable('ffmpeg', """import sys
if '-filters' in sys.argv:
    print(' ... ass V->V Render ASS subtitles')
elif '-version' in sys.argv:
    print('ffmpeg version 8.1')
else:
    sys.exit("No such filter: 'subtitles'")
""")
        self.assertIn('libass', self.invoke('subtitle', 'burn', 'sample', 'sub', '-o', 'out', '--json', status=3))
        features = self.invoke('doctor', '--json')['features']
        self.assertTrue(features['clip'])
        self.assertFalse(features['subtitle burn'])
        self.assertFalse(features['info'])
        plan = self.invoke('setup', '--json')
        self.assertFalse(plan['confirmed'])
        self.assertEqual(plan['plan'], {'packages': ['yt-dlp'], 'model': None})

    def test_extract_merge_and_protect_input(self):
        vtt = self.cwd / 'input.vtt'
        vtt.write_text('WEBVTT\n\n00:00:00.000 --> 00:00:02.900\nHello\n\n', encoding='utf-8')
        self.env['PATH'] = str(self.bin)
        args = ['subtitle', 'extract', 'input.vtt', '--start', '1', '--end', '00:00:02.350', '--json']
        self.invoke(*args, '-o', 'input.vtt', status=2)
        data = self.invoke(*args, '-o', 'sub/en.srt')
        self.assertEqual(data['count'], 1)
        en = Path(data['subtitle_path']).read_text(encoding='utf-8')
        self.assertIn('00:00:00,000 --> 00:00:01,350', en)
        (self.cwd / 'zh.srt').write_text(en.replace('Hello', '你好'), encoding='utf-8')
        data = self.invoke('subtitle', '--json', 'merge', 'sub/en.srt', 'zh.srt', '-o', 'both.srt')
        self.assertIn('Hello\n你好', Path(data['subtitle_path']).read_text(encoding='utf-8'))

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), '需要 FFmpeg 和 FFprobe')
    def test_clip_between_keyframes_discards_preroll(self):
        # 每秒 15 帧，只有第 0 秒是关键帧。直接复制会把前 2 秒的 30 帧也写进输出。
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=128x96:r=15:d=4',
                        '-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=stereo', '-t', '4',
                        '-c:v', 'mpeg4', '-g', '120', '-sc_threshold', '0', '-c:a', 'aac', 'input.mp4'],
                       cwd=self.cwd, check=True)
        clip = self.invoke('clip', 'input.mp4', '--start', '2', '--end', '3', '-o', 'clip.mp4', '--json')
        probe = json.loads(subprocess.check_output([
            'ffprobe', '-v', 'error', '-show_entries',
            'stream=codec_type,start_time,duration,nb_frames:frame=media_type,best_effort_timestamp_time',
            '-of', 'json', clip['video_path']]))
        streams = {s['codec_type']: s for s in probe['streams']}
        self.assertEqual(int(streams['video']['nb_frames']), 15)
        for kind in ('video', 'audio'):
            self.assertAlmostEqual(float(streams[kind]['start_time']), 0, delta=0.001)
            self.assertAlmostEqual(float(streams[kind]['duration']), 1, delta=0.025)
        times = [float(f['best_effort_timestamp_time']) for f in probe['frames'] if f['media_type'] == 'video']
        self.assertEqual(len(times), 15)
        for index, timestamp in enumerate(times):
            self.assertAlmostEqual(timestamp, index / 15, delta=0.001)

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), '需要 FFmpeg 和 FFprobe')
    def test_clip_preserves_variable_frame_timestamps(self):
        # 前两秒每隔一帧取一帧，后两秒全部保留。剪辑范围跨越 30 → 60 帧/秒的切换点。
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=128x96:r=60:d=4',
                        '-vf', "select='if(lt(t,2),not(mod(n,2)),1)'", '-vsync', '0',
                        '-c:v', 'libx264', '-g', '300', '-sc_threshold', '0', 'variable.mp4'],
                       cwd=self.cwd, check=True)

        def timestamps(path):
            data = json.loads(subprocess.check_output([
                'ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
                'frame=best_effort_timestamp_time', '-of', 'json', path], cwd=self.cwd))
            return [float(f['best_effort_timestamp_time']) for f in data['frames']]

        expected = [t - 1 for t in timestamps('variable.mp4') if 1 <= t < 3]
        self.assertEqual(len(expected), 90)
        clip = self.invoke('clip', 'variable.mp4', '--start', '1', '--end', '3', '-o', 'clip.mp4', '--json')
        actual = timestamps(clip['video_path'])
        self.assertEqual(len(actual), len(expected))
        for observed, original in zip(actual, expected):
            self.assertAlmostEqual(observed, original, delta=0.000002)

    @unittest.skipUnless(shutil.which('ffmpeg'), '需要 FFmpeg')
    def test_real_clip_and_burn(self):
        result = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                                 'color=c=blue:s=128x96:r=5:d=3', '-c:v', 'mpeg4', 'sample.mp4'],
                                capture_output=True, cwd=self.cwd)
        if result.returncode:
            self.skipTest('FFmpeg 缺少样片生成组件')
        clip = self.invoke('clip', 'sample.mp4', '--start', '00:00:01', '--end', '2.5',
                           '-o', 'my clip.mp4', '--json')
        self.assertGreater(Path(clip['video_path']).stat().st_size, 0)
        if not ytd_deps.check_libass_support('ffmpeg'):
            self.skipTest('缺少字幕滤镜')
        (self.cwd / 'sub.srt').write_text('1\n00:00:00,000 --> 00:00:01,000\nHello\n\n')
        burned = self.invoke('subtitle', 'burn', 'my clip.mp4', 'sub.srt', '-o', 'result.mp4', '--json')
        self.assertGreater(Path(burned['video_path']).stat().st_size, 0)

    def test_transcribe_is_offline_and_requires_a_complete_model(self):
        (self.cwd / 'faster_whisper.py').write_text('''from types import SimpleNamespace

def download_model(name, local_files_only=False):
    assert local_files_only
    return 'cached'

class WhisperModel:
    def __init__(self, path, device, local_files_only, compute_type):
        assert local_files_only and device == 'cpu'

    def transcribe(self, path, language, beam_size):
        assert language == 'en'
        return [SimpleNamespace(start=0., end=1.5, text='Hello')], SimpleNamespace()
''')
        (self.cwd / 'audio.wav').touch()
        args = ['transcribe', 'audio.wav', '--cpu', '-m', 'base', '-l', 'en', '--json']
        self.invoke(*args, status=3)
        self.assertFalse((self.cwd / 'audio.vtt').exists())
        cache = self.cwd / 'cached'
        cache.mkdir()
        for name in ['model.bin', 'config.json', 'tokenizer.json', 'vocabulary.txt']:
            (cache / name).write_bytes(b'fake')
        path = self.invoke(*args)['subtitle_path']
        self.assertIn('00:00:00.000 --> 00:00:01.500\nHello', Path(path).read_text())

    def test_shared_modelscope_cache_across_commands(self):
        self.fake_downloader()
        (self.cwd / 'faster_whisper.py').write_text('''from pathlib import Path
from types import SimpleNamespace

def download_model(name, local_files_only=False):
    assert local_files_only, 'unexpected download'
    raise FileNotFoundError()

class WhisperModel:
    def __init__(self, path, device, local_files_only, compute_type):
        assert local_files_only and Path(path).name == 'faster-whisper-base'

    def transcribe(self, path, language, beam_size):
        return [SimpleNamespace(start=0., end=1., text='cached')], SimpleNamespace()
''')
        folder = self.cwd / 'ms/models/Systran/faster-whisper-base'
        folder.mkdir(parents=True)
        for name in ['model.bin', 'config.json', 'tokenizer.json', 'vocabulary.txt']:
            (folder / name).write_bytes(b'fake')
        data = self.invoke('doctor', '--model', 'base', '--json')['checks']['model']
        self.assertEqual((data['source'], data['path']), ('modelscope', str(folder)))
        plan = self.invoke('setup', '--model', 'base', '--source', 'modelscope', '--json')['plan']
        self.assertIsNone(plan['model'])
        self.assertNotIn('modelscope', plan['packages'])
        (self.cwd / 'audio.wav').touch()
        self.invoke('transcribe', 'audio.wav', '--model', 'base', '--cpu', '--json')
        self.invoke('transcribe', 'audio.wav', '--model-path', str(folder), '--cpu', '--json')
        for flags in [('--model', 'base'), ('--model-path', str(folder))]:
            data = self.invoke('download', VIDEO, '--auto-transcribe', '--cpu', *flags, '--json')
            self.assertIn('cached', Path(data['subtitle_path']).read_text())
        self.assertFalse((self.cwd / 'hf').exists())
        self.invoke('setup', '--source', 'modelscope', '--json', status=2)
        self.invoke('download', VIDEO, '--auto-transcribe', '--source', 'modelscope', '--local-only',
                    '--json', status=2)

    def test_modelscope_download_plan_requires_confirmation(self):
        checks = {name: {'available': name not in ('model', 'modelscope')} for name in
                  ('python-dotenv', 'yt-dlp', 'faster-whisper', 'model', 'modelscope')}
        with patch.object(ytd_deps, 'doctor', return_value={'checks': checks}), \
                patch.object(subprocess, 'run') as run, patch('whisper_gpu.prepare_model') as prepare:
            plan = ytd_deps.setup('base', False, 'modelscope')['plan']
            self.assertEqual(plan, {'model': 'base', 'source': 'modelscope', 'packages': ['modelscope']})
            run.assert_not_called()
            prepare.assert_not_called()

    def test_setup_installs_only_after_confirmation(self):
        def report(ready):
            return {'checks': {name: {'available': ready} for name in
                               ['python-dotenv', 'yt-dlp', 'faster-whisper', 'model']}}

        with patch.object(ytd_deps, 'doctor', side_effect=[report(False), report(False), report(True)]), \
             patch.object(subprocess, 'run') as run, patch('whisper_gpu.prepare_model') as prepare:
            ytd_deps.setup('base', False)
            run.assert_not_called()
            prepare.assert_not_called()
            run.return_value.returncode = 0
            ytd_deps.setup('base', True)
            self.assertEqual(run.call_args.args[0][-3:], ['python-dotenv', 'yt-dlp', 'faster-whisper'])
            prepare.assert_called_once_with('base', source='huggingface')
