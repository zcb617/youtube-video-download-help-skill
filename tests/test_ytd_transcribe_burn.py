"""转写设备、报告、烧录样式：本地模拟设备，实际渲染由 FFmpeg 完成。"""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
VIDEO = 'https://youtu.be/Ckt1cj0xjRM'


class MediaOptionsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cwd = Path(temp.name)
        self.bin = self.cwd / 'bin'
        self.bin.mkdir()
        (self.bin / 'python3').symlink_to(sys.executable)
        self.env = {key: value for key, value in os.environ.items()
                    if not key.startswith(('WHISPER_', 'YTD_', 'CUDA_VISIBLE_DEVICES'))}
        self.env.update(XDG_CONFIG_HOME=str(self.cwd), APPDATA=str(self.cwd), PATH=str(self.bin), PYTHONPATH=str(self.cwd), PYTHON_DOTENV_DISABLED='1',
                        AUTO_TRANSCRIBE='false', PO_TOKEN_ENABLED='false', YT_DLP_PROXY='',
                        FFMPEG_PATH='', HF_HUB_OFFLINE='1')
        self.model = self.cwd / 'tiny-test-model'
        self.model.mkdir()
        for name in ['model.bin', 'config.json', 'tokenizer.json', 'vocabulary.txt']:
            (self.model / name).write_text('fixture', encoding='utf-8')
        (self.cwd / 'speech.wav').write_bytes(b'fixture audio')
        (self.cwd / 'faster_whisper.py').write_text('''import json, os
from pathlib import Path
from types import SimpleNamespace

class WhisperModel:
    def __init__(self, path, device, local_files_only, compute_type):
        assert local_files_only
        assert compute_type == ('int8' if device == 'cpu' else 'float16')
        Path('selected.json').write_text(json.dumps([device, os.getenv('CUDA_VISIBLE_DEVICES')]))

    def transcribe(self, path, language, beam_size, vad_filter=False):
        assert vad_filter is True
        def segments():
            yield SimpleNamespace(start=0.2, end=1.6, text='test speech')
            if os.getenv('FIXTURE_INTERRUPTED'):
                raise RuntimeError('interrupted after first segment')
        return segments(), SimpleNamespace(language=language or 'en', duration=3.75)
''', encoding='utf-8')
        self.executable('nvidia-smi', '''import os
from pathlib import Path
Path('gpu-probed').touch()
if not os.getenv('FIXTURE_NO_GPU'):
    print('2, Unavailable, [N/A], [N/A], GPU-c')
    print('0, Less Free, 16000, 3000, GPU-a')
    print('7, More Free, 16000, 8000, GPU-b')
''')

    def executable(self, name, body):
        path = self.bin / name
        path.write_text('#!/usr/bin/env python3\n' + body, encoding='utf-8')
        path.chmod(0o755)

    def run_ytd(self, *args, status=0, raw=False):
        result = subprocess.run([sys.executable, str(ROOT / 'ytd'), *args, *([] if raw else ['--json'])],
                                cwd=self.cwd, env=self.env, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, status, result.stderr + result.stdout)
        self.logs = result.stderr
        if raw:
            return result.stdout
        payload = json.loads(result.stdout)
        self.assertEqual(payload['ok'], status == 0)
        return payload['error']['message'] if status else payload['data']

    def transcribe(self, *args, **kwargs):
        return self.run_ytd('transcribe', 'speech.wav', '--model-path', str(self.model), *args, **kwargs)

    def check_device(self, device, mask):
        self.assertEqual(json.loads((self.cwd / 'selected.json').read_text()), [device, mask])

    def test_selects_gpu_with_memory_precedence_and_fallbacks(self):
        # 默认门槛 4096，空闲 3000 的卡不可用。
        self.assertIn('GPU 0', self.transcribe('--gpu', '0', status=1))
        self.transcribe('--gpu')
        self.check_device('cuda', 'GPU-b')
        self.env['WHISPER_MIN_MEMORY'] = '9000'
        self.assertEqual(self.transcribe()['device'], 'cpu')
        self.check_device('cpu', None)
        self.assertEqual(self.transcribe('-g', '0', '--min-memory', '3000')['device'], 'cuda')
        self.check_device('cuda', 'GPU-a')
        self.assertIn('GPU 2 不存在', self.transcribe('--gpu', '2', '--min-memory', '0', status=1))
        self.assertIn('显存', self.transcribe('-g', status=1))
        self.env['FIXTURE_NO_GPU'] = '1'
        for args in [('--gpu',), ('--gpu', '0')]:
            self.assertIn('未检测到', self.transcribe(*args, status=1))
        self.assertEqual(self.transcribe()['device'], 'cpu')

    def test_cpu_skips_detection_and_explicit_gpu_overrides_environment(self):
        self.env['WHISPER_FORCE_CPU'] = 'true'
        self.env['WHISPER_MIN_MEMORY'] = 'not-an-integer'
        self.transcribe()
        self.check_device('cpu', None)
        self.transcribe('--cpu', '--min-memory', '1')
        self.assertFalse((self.cwd / 'gpu-probed').exists())
        self.transcribe('--gpu', '0', '--min-memory', '2000')
        self.check_device('cuda', 'GPU-a')
        self.assertIn('WHISPER_MIN_MEMORY', self.transcribe('--gpu', '0', status=2))
        for args in [('--cpu', '--gpu', '0'), ('--gpu', '-1'), ('--min-memory', '-1')]:
            with self.subTest(args=args):
                self.transcribe(*args, status=2)

    def test_whisper_config_precedence_and_strict_devices(self):
        config = self.cwd / 'ytd/config.ini'
        config.parent.mkdir()
        self.env.update(WHISPER_FORCE_CPU='true', WHISPER_MIN_MEMORY='9000')
        config.write_text('[whisper]\ndevice=auto\nmin_memory=3000\n')
        self.transcribe()
        self.check_device('cuda', 'GPU-b')
        self.transcribe('--gpu', '0')
        self.check_device('cuda', 'GPU-a')
        config.write_text('[whisper]\ndevice=gpu:0\n')
        self.assertIn('GPU 0', self.transcribe(status=1))
        self.transcribe('--min-memory', '3000')
        self.check_device('cuda', 'GPU-a')
        config.write_text('[whisper]\ndevice=gpu\nmin_memory=0\n')
        self.env['FIXTURE_NO_GPU'] = '1'
        self.assertIn('GPU', self.transcribe(status=1))
        self.transcribe('--cpu')
        self.check_device('cpu', None)
        config.write_text('[whisper]\ndevice=gpu:-1\nmin_memory=-1\n')
        self.assertIn('device', self.transcribe(status=2))
        self.assertIn('min_memory', self.transcribe('--gpu', '0', status=2))

    def test_report_is_opt_in_and_does_not_alias_input_or_subtitle(self):
        default = self.transcribe('--cpu')
        self.assertNotIn('report_path', default)
        report = self.cwd / 'reports' / 'speech.json'
        data = self.transcribe('--cpu', '--transcript-report', str(report))
        self.assertEqual(data['report_path'], str(report))
        self.assertEqual(json.loads(report.read_text()), {'language': 'en', 'durationSeconds': 3.75})
        self.assertIn('00:00:01.600', Path(data['subtitle_path']).read_text())
        self.assertIn('转写报告：', self.transcribe('--cpu', '--transcript-report', str(report), raw=True))
        (self.cwd / 'alias.json').hardlink_to(self.cwd / 'speech.wav')
        (self.cwd / 'subtitle-link.json').symlink_to(self.cwd / 'speech.vtt')
        for path in ['speech.wav', 'speech.vtt', 'alias.json', 'subtitle-link.json', 'speech.vtt/sub.json']:
            self.assertIn('不能覆盖', self.transcribe('--cpu', '--transcript-report', path, status=2))
        self.assertEqual((self.cwd / 'speech.wav').read_bytes(), b'fixture audio')
        self.env['FIXTURE_INTERRUPTED'] = '1'
        broken = self.cwd / 'interrupted.json'
        self.transcribe('--cpu', '--transcript-report', str(broken), status=1)
        self.assertFalse(broken.exists())

    def test_download_passes_device_options_only_if_it_needs_to_transcribe(self):
        (self.cwd / 'dotenv.py').write_text('def load_dotenv(*args, **kwargs): pass\n', encoding='utf-8')
        self.executable('yt-dlp', '''import json, sys
from pathlib import Path
args = sys.argv
if '--dump-single-json' in args:
    print(json.dumps({'id': 'Ckt1cj0xjRM', 'title': 'fixture', 'duration': 5}))
else:
    path = Path(args[args.index('-o') + 1].replace('%(ext)s', 'mp4'))
    path.write_bytes(b'fixture video')
    if '?subs' in args[-1]:
        path.with_suffix('.en.vtt').write_text('WEBVTT')
    print('__YT_DLP_VIDEO_PATH__' + json.dumps(str(path)))
''')
        for options in [('--no-transcribe', '--gpu', '0'), ('--no-subtitles', '--min-memory', '0')]:
            self.assertIn('--auto-transcribe', self.run_ytd('download', VIDEO, *options, status=2))
        options = ['--auto-transcribe', '--model-path', str(self.model), '-g', '0', '--min-memory', '3000']
        self.env.update(WHISPER_FORCE_CPU='true', WHISPER_MIN_MEMORY='9000')
        self.run_ytd('download', VIDEO + '?subs', '-o', 'has-subs', *options)
        self.assertFalse((self.cwd / 'gpu-probed').exists())
        result = self.run_ytd('download', VIDEO, '-o', 'no-subs', *options)
        self.assertIn('test speech', Path(result['subtitle_path']).read_text())
        self.check_device('cuda', 'GPU-a')
        (self.cwd / 'ytd').mkdir()
        (self.cwd / 'ytd/config.ini').write_text('[whisper]\ndevice=gpu:0\nmin_memory=3000\n')
        self.run_ytd('download', VIDEO, '-o', 'configured', *options[:3])
        self.check_device('cuda', 'GPU-a')
        (self.cwd / 'ytd/config.ini').write_text('[whisper]\ndevice=cpu\nmin_memory=3000\n')
        self.run_ytd('download', VIDEO, '-o', 'automatic', *options[:3], '--gpu')
        self.check_device('cuda', 'GPU-b')

    def test_burn_defaults_and_custom_style_change_rendered_pixels(self):
        ffmpeg = shutil.which('ffmpeg')
        if not ffmpeg:
            self.skipTest('无真实 FFmpeg')
        filters = subprocess.run([ffmpeg, '-hide_banner', '-filters'], check=True,
                                 capture_output=True, text=True, timeout=10).stdout
        if not re.search(r'^\s*[.A-Z]+\s+subtitles\s', filters, re.M):
            self.skipTest('FFmpeg 没有 subtitles 滤镜')
        self.env['FFMPEG_PATH'] = ffmpeg
        video = self.cwd / 'black.mp4'
        sub = self.cwd / 'sample.srt'
        sub.write_text('1\n00:00:00,000 --> 00:00:01,000\nTEST\n', encoding='utf-8')
        width, height = 320, 240
        subprocess.run([ffmpeg, '-v', 'error', '-f', 'lavfi', '-i', f'color=c=black:s={width}x{height}:r=1',
                        '-t', '1', '-c:v', 'mpeg4', str(video)], check=True, timeout=10)
        args = ['subtitle', 'burn', str(video), str(sub)]
        for option in [('--font-size', '0'), ('--margin-v', '-1'), ('--font-size', 'NaN')]:
            self.run_ytd(*args, '-o', 'invalid.mp4', *option, status=2)
        self.assertFalse((self.cwd / 'invalid.mp4').exists())

        def subtitle_box(name, *options):
            result = self.run_ytd(*args, '-o', name + '.mp4', *options)
            data = subprocess.check_output([ffmpeg, '-v', 'error', '-i', result['video_path'], '-frames:v', '1',
                                            '-pix_fmt', 'gray', '-f', 'rawvideo', '-'], timeout=10)
            bright = [(i % width, i // width) for i, value in enumerate(data) if value > 128]
            self.assertTrue(bright, '烧录后的黑底应出现白色字幕')
            xs, ys = zip(*bright)
            return min(xs), min(ys), max(xs), max(ys)

        default = subtitle_box('default')
        self.assertEqual(default, subtitle_box('explicit-default', '--font-size', '24', '--margin-v', '30'))
        larger = subtitle_box('larger', '--font-size', '42')
        raised = subtitle_box('raised', '--margin-v', '70')
        self.assertGreater(larger[2] - larger[0], default[2] - default[0])
        self.assertGreater(larger[3] - larger[1], default[3] - default[1])
        self.assertLess(raised[3], default[3] - 10)
        self.assertEqual(raised[2] - raised[0], default[2] - default[0])


if __name__ == '__main__':
    unittest.main()
