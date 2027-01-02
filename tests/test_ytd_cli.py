"""从项目外启动真实入口；外站和大模型用本地替身，不触网。"""
import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import site
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import ytd_cli
import ytd_deps

VIDEO = 'https://youtu.be/Ckt1cj0xjRM'
CHANNEL = 'https://www.youtube.com/@example/videos'
BILI_BV = 'BV1aa111a1aa'
BILI_VIDEO = f'https://www.bilibili.com/video/{BILI_BV}'
BILI_SPACE = 'https://space.bilibili.com/123'


class ErrorDetailTests(unittest.TestCase):
    def test_bilibili_errors_preserve_json_envelope_and_exit_status(self):
        import bilibili
        for detail in ('video_unavailable', 'private_or_members_only', 'unsupported_video', None):
            with self.subTest(detail=detail):
                output = io.StringIO()
                with patch.object(ytd_cli, 'execute', side_effect=bilibili.BilibiliError(detail, '脱敏错误')), \
                     contextlib.redirect_stdout(output):
                    status = ytd_cli.main(['info', BILI_VIDEO, '--json'])
                error = {'code': 'EXECUTION_FAILED', 'message': '脱敏错误'}
                if detail:
                    error['detail'] = detail
                self.assertEqual(status, 1)
                self.assertEqual(json.loads(output.getvalue()), {'ok': False, 'error': error})

    def test_plain_runtime_error_does_not_gain_detail(self):
        output = io.StringIO()
        with patch.object(ytd_cli, 'execute', side_effect=RuntimeError('原有错误')), \
             contextlib.redirect_stdout(output):
            status = ytd_cli.main(['info', BILI_VIDEO, '--json'])
        self.assertEqual(status, 1)
        self.assertEqual(json.loads(output.getvalue()), {
            'ok': False, 'error': {'code': 'EXECUTION_FAILED', 'message': '原有错误'}})

    def test_http_error_integer_code_is_not_emitted_as_detail(self):
        from urllib.error import HTTPError
        error = HTTPError(BILI_VIDEO, 404, 'Not Found', None, None)
        output = io.StringIO()
        with patch.object(ytd_cli, 'execute', side_effect=error), contextlib.redirect_stdout(output):
            status = ytd_cli.main(['info', BILI_VIDEO, '--json'])
        self.assertEqual(status, 1)
        self.assertEqual(json.loads(output.getvalue()), {
            'ok': False, 'error': {'code': 'EXECUTION_FAILED', 'message': str(error)}})

    def test_bilibili_api_failure_reaches_cli_detail_without_querying_ytdlp(self):
        import bilibili
        import download_video
        for code, detail in ((-404, 'video_unavailable'), (-403, 'private_or_members_only')):
            with self.subTest(code=code):
                output = io.StringIO()
                opener = unittest.mock.Mock()
                opener.open.return_value = io.BytesIO(json.dumps({'code': code, 'message': 'SECRET'}).encode())
                with patch.object(bilibili, '_cookie_opener', return_value=opener), \
                     patch.object(ytd_cli, 'platform_cookies', return_value=''), \
                     patch.object(download_video, 'configured_proxy', return_value=''), \
                     patch.object(download_video, 'run_tool') as run_tool, contextlib.redirect_stdout(output):
                    status = ytd_cli.main(['info', BILI_VIDEO, '--json'])
                error = json.loads(output.getvalue())['error']
                self.assertEqual(status, 1)
                self.assertEqual((error['code'], error['detail']), ('EXECUTION_FAILED', detail))
                self.assertNotIn('SECRET', error['message'])
                opener.open.assert_called_once()
                run_tool.assert_not_called()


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
                        XDG_CONFIG_HOME=str(self.cwd / 'config'),
                        YOUTUBE_COOKIES_PATH='', BILIBILI_COOKIES_PATH='',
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
                     ['channel', VIDEO], ['channel', 'https://example.org/@example'],
                     ['channel', 'https://youtube.com/playlist?list=PL123'],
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

    def test_youtube_cookie_priority_and_scope(self):
        self.env.update(YOUTUBE_COOKIES_PATH='env.txt')
        config = self.cwd / 'config/ytd/config.ini'
        config.parent.mkdir(parents=True)
        for path in [self.cwd / 'env.txt', config.parent / 'conf.txt', self.cwd / 'cli file.txt']:
            path.touch()
        self.executable('yt-dlp', '''import json, sys
from pathlib import Path
args = sys.argv
Path('cookie-path').write_text(args[args.index('--cookies')+1] if '--cookies' in args else '')
print(json.dumps({'id': 'Ckt1cj0xjRM', 'title': '样片', 'channel_id': 'UC' + 'a'*22, 'channel': '样片'}))
''')
        log = self.cwd / 'cookie-path'
        self.invoke('info', VIDEO)
        self.assertEqual(log.read_text(), str(self.cwd / 'env.txt'))
        config.write_text('[youtube]\ncookies = conf.txt\n')
        for cmd in ('channel', 'list'):
            self.invoke(cmd, CHANNEL)
            self.assertEqual(log.read_text(), str(config.parent / 'conf.txt'))
        self.invoke('info', 'https://example.org/video')
        self.assertEqual(log.read_text(), '')
        self.invoke('info', VIDEO, '--cookies', 'missing', '--json', status=2)
        self.assertEqual(log.read_text(), '')
        self.fake_downloader()
        self.invoke('download', VIDEO, '--cookies', 'cli file.txt')
        args = json.loads((self.cwd / 'download-args.json').read_text())
        self.assertEqual(args[args.index('--cookies') + 1], str(self.cwd / 'cli file.txt'))

    def fake_bilibili_view(self, count=3):
        payload = {'code': 0, 'data': {'aid': 42, 'bvid': BILI_BV, 'videos': count,
                   'title': '稿件标题', 'pages': [
                       {'page': p, 'part': f'分集标题 {p}', 'duration': p * 12}
                       for p in range(count, 0, -1)]}}
        (self.cwd / 'bilibili-view.json').write_text(json.dumps(payload))
        # 真正经过 CLI、Cookie 加载和目录校验；仅在标准库 HTTP 边界替换网络。
        (self.cwd / 'sitecustomize.py').write_text('''import io, json, urllib.request
from pathlib import Path
from email.message import Message
from urllib.error import HTTPError
class Opener:
    def __init__(self, handlers): self.handlers = handlers
    def open(self, request, timeout):
        if request.full_url == 'https://b23.tv/test123':
            assert not any(isinstance(h, urllib.request.HTTPCookieProcessor) for h in self.handlers)
            headers = Message()
            headers['Location'] = 'https://www.bilibili.com/video/av42?p=2'
            raise HTTPError(request.full_url, 302, 'redirect', headers, io.BytesIO())
        assert request.full_url.startswith('https://api.bilibili.com/x/web-interface/view?')
        cookies = [h.cookiejar.filename for h in self.handlers if isinstance(h, urllib.request.HTTPCookieProcessor)]
        Path('view-cookie.json').write_text(json.dumps(cookies[0] if cookies else None))
        with Path('view-requests.txt').open('a') as log: log.write(request.full_url + '\\n')
        return io.BytesIO(Path('bilibili-view.json').read_bytes())
urllib.request.build_opener = lambda *handlers: Opener(handlers)
''')

    def test_bilibili_info_catalog_single_multi_av_short_and_out_of_range(self):
        self.fake_bilibili_view()
        self.executable('yt-dlp', '''import json, sys
from pathlib import Path
args = sys.argv[1:]
assert '--simulate' in args and '--no-playlist' in args
assert '--flat-playlist' not in args
assert '--write-subs' not in args and '--write-thumbnail' not in args
url = args[-1]
assert url.startswith('https://www.bilibili.com/video/BV1aa111a1aa?p=')
p = int(url.rsplit('=', 1)[-1])
with Path('metadata-requests.txt').open('a') as log: log.write(url + '\\n')
print(json.dumps({'id': f'BV1aa111a1aa_p{p}', 'title': f'当前第 {p} P', 'duration': p * 12}))
''')
        for url, part in [(BILI_VIDEO, 1), (BILI_VIDEO + '?p=2', 2),
                          ('https://www.bilibili.com/video/av42', 1),
                          ('https://www.bilibili.com/video/av42?p=2', 2),
                          ('https://b23.tv/test123', 2)]:
            with self.subTest(url=url):
                data = self.invoke('info', url, '--json')
                self.assertEqual(data['part_count'], 3)
                self.assertEqual(data['parts'], [
                    {'part': p, 'title': f'分集标题 {p}', 'duration': p * 12, 'url': BILI_VIDEO + f'?p={p}'}
                    for p in (1, 2, 3)])
                self.assertEqual(data['webpage_url'], BILI_VIDEO + f'?p={part}')
        self.assertIn('分 P：共 3 集', self.invoke('info', BILI_VIDEO))
        requests = self.cwd / 'metadata-requests.txt'
        before = requests.read_bytes()
        self.assertIn('超出范围', self.invoke('info', BILI_VIDEO + '?p=9999', '--json', status=2))
        self.assertEqual(requests.read_bytes(), before)
        self.assertEqual(len((self.cwd / 'view-requests.txt').read_text().splitlines()), 7)
        self.assertEqual(len(requests.read_text().splitlines()), 6)
        payload = json.loads((self.cwd / 'bilibili-view.json').read_text())
        payload['data']['videos'] = 4
        (self.cwd / 'bilibili-view.json').write_text(json.dumps(payload))
        self.assertIn('总数不一致', self.invoke('info', BILI_VIDEO, '--json', status=1))
        self.assertEqual(requests.read_bytes(), before)
        self.fake_bilibili_view(count=1)
        data = self.invoke('info', BILI_VIDEO, '--json')
        self.assertEqual(data['part_count'], 1)
        self.assertEqual(len(data['parts']), 1)
        self.assertNotIn('分 P：', self.invoke('info', BILI_VIDEO))

    def test_bilibili_cookie_priority_scope_and_no_po_token(self):
        self.fake_bilibili_view(count=1)
        self.env.update(PO_TOKEN_ENABLED='true', BILIBILI_COOKIES_PATH='env B.txt', YOUTUBE_COOKIES_PATH='env YT.txt',
                        HOME=str(self.cwd), PYTHONUSERBASE=site.getuserbase())
        config = self.cwd / 'config/ytd/config.ini'
        config.parent.mkdir(parents=True)
        env_bili = self.cwd / 'env B.txt'
        config_bili = config.parent / 'conf B.txt'
        home_bili = self.cwd / 'home B.txt'
        env_yt = self.cwd / 'env YT.txt'
        for file in (env_bili, config_bili, home_bili, env_yt):
            file.write_text('# Netscape HTTP Cookie File\n# 测试占位文件，不含真实凭证\n')
        self.executable('yt-dlp', '''import json, sys
from pathlib import Path
args = sys.argv[1:]
Path('observed.json').write_text(json.dumps(args))
if 'bilibili.com' in args[-1] and 'evil.invalid' not in args[-1]:
    assert '--extractor-args' not in args and '--js-runtimes' not in args
    print(json.dumps({'id': 'BV1aa111a1aa_p1', 'title': 'B站样片'}))
else:
    print(json.dumps({'id': 'Ckt1cj0xjRM', 'title': '其他网站'}))
''')

        def cookie():
            logged = json.loads((self.cwd / 'observed.json').read_text())
            path = logged[logged.index('--cookies') + 1] if '--cookies' in logged else None
            if 'www.bilibili.com/video/' in logged[-1]:
                self.assertEqual(json.loads((self.cwd / 'view-cookie.json').read_text()), path)
            return path

        self.invoke('info', BILI_VIDEO, '--json')
        self.assertEqual(cookie(), str(env_bili))
        config.write_text('[youtube]\n\n[bilibili]\ncookies = conf B.txt\n')
        self.invoke('info', BILI_VIDEO, '--json')
        self.assertEqual(cookie(), str(config_bili))
        config.write_text('[bilibili]\ncookies = ~/home B.txt\n')
        self.invoke('info', BILI_VIDEO, '--json')
        self.assertEqual(cookie(), str(home_bili))
        self.invoke('info', BILI_VIDEO, '--cookies', 'env B.txt', '--json')
        self.assertEqual(cookie(), str(env_bili))
        config.write_text('[bilibili]\ncookies = missing\n')
        self.assertIn('文件不存在', self.invoke('info', BILI_VIDEO, '--json', status=2))
        self.assertIn('文件不存在', self.invoke('info', BILI_VIDEO, '--cookies', 'missing', '--json', status=2))
        self.assertEqual(cookie(), str(env_bili))
        self.env['PO_TOKEN_ENABLED'] = 'false'
        self.invoke('info', VIDEO, '--json')
        self.assertEqual(cookie(), str(env_yt))
        forged = 'https://www.bilibili.com.evil.invalid/video/' + BILI_BV
        self.invoke('info', forged, '--json')
        self.assertIsNone(cookie())
        self.assertIn('仅支持', self.invoke('info', forged, '--cookies', 'env B.txt', '--json', status=2))
        prior = (self.cwd / 'observed.json').read_bytes()
        self.assertIn('文件不存在',
                      self.invoke('download', BILI_VIDEO, '--transcript-only', '--json', status=2))
        self.assertEqual((self.cwd / 'observed.json').read_bytes(), prior)

    def test_bilibili_list_uses_valid_video_entries_and_reports_failures(self):
        self.executable('yt-dlp', '''import json, sys
from pathlib import Path
args = sys.argv[1:]
assert all(x in args for x in ('--simulate', '--flat-playlist', '--dump-single-json'))
assert args[args.index('--playlist-end') + 1] == '2'
assert args[args.index('--cookies') + 1] == str(Path('B站.txt').resolve())
assert '--extractor-args' not in args
url = args[-1]
if '/333/' in url:
    sys.exit('Request is blocked by server (412) https://secret.invalid/?sig=DO_NOT_SHOW')
item = {'id': '123', '_type': 'playlist', 'entries': [
    {'id': 'BV1aa111a1aa', 'url': 'https://www.bilibili.com/video/BV1aa111a1aa?p=2', 'title': '第一个'},
    {'id': 'BV1bb222b2bb', 'url': 'https://www.bilibili.com/video/BV1bb222b2bb', 'duration': 5},
    {'id': 'BV1cc333c3cc', 'url': 'https://www.bilibili.com/video/BV1cc333c3cc'},
]}
if 'lists' in url:
    sid = url.split('lists/')[1].split('?')[0]
    item['id'] = '123_' + sid
    assert args[args.index('--use-extractors')+1] == ('BilibiliSeriesList' if 'type=series' in url else 'BilibiliCollectionList')
else:
    item['entries'].insert(0, {'ie_key': 'BilibiliCollectionList', 'url': 'https://space.bilibili.com/123/lists/99'})
if '/222/' in url:
    item.update(id='222', entries=[])
print(json.dumps(item))
''')
        (self.cwd / 'B站.txt').touch()
        args = ('--limit', '2', '--cookies', 'B站.txt', '--json')
        for url in (BILI_SPACE, BILI_SPACE + '/channel/collectiondetail?sid=456', BILI_SPACE + '/lists/456?type=series'):
            with self.subTest(url=url):
                report = self.invoke('list', url, *args)
                self.assertEqual(report['count'], 2)
                self.assertEqual([r['id'] for r in report['entries']], [BILI_BV, 'BV1bb222b2bb'])
                self.assertEqual(report['entries'][0]['url'], BILI_VIDEO + '?p=2')
                self.assertIsNone(report['entries'][1]['title'])
                self.assertIsNone(report['entries'][1]['thumbnails'])
        self.assertEqual(self.invoke('list', 'https://space.bilibili.com/222', *args)['entries'], [])
        error = self.invoke('list', 'https://space.bilibili.com/333', *args, status=1)
        self.assertIn('访问频繁', error)
        self.assertNotIn('DO_NOT_SHOW', error + self.logs)

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), '需要 FFmpeg 和 FFprobe')
    def test_bilibili_local_av_fixture_and_vtt_pipeline(self):
        for part in (1, 2):
            subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=128x72:r=12',
                            '-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=mono', '-t', str(part),
                            '-c:v', 'libx264', '-c:a', 'aac', f'part{part}.mp4'], cwd=self.cwd, check=True)
        self.executable('yt-dlp', '''import json, shutil, sys
from pathlib import Path
args = sys.argv[1:]
bv = 'BV1aa111a1aa'
if '--yes-playlist' in args:
    print(json.dumps({'_type': 'playlist', 'id': bv,
                      'entries': [{'url': f'https://www.bilibili.com/video/{bv}?p=2'}]}))
else:
    part = int(args[-1].rsplit('?p=', 1)[1])
    identifier = f'{bv}_p{part}'
    if '--dump-single-json' in args:
        print(json.dumps({'id': identifier, 'duration': part, 'title': f'分 P {part}'}))
    else:
        template = args[args.index('-o')+1].replace('%%', '%').replace('%(id)s', identifier)
        if '--skip-download' in args:
            Path(template.replace('%(ext)s', 'zh-CN.srt')).write_text(
                f'1\\n00:00:00,125 --> 00:00:00,875\\n分 P {part}\\n第二行\\n', encoding='utf-8')
        else:
            destination = template.replace('%(ext)s', 'mp4')
            shutil.copyfile(f'part{part}.mp4', destination)
            print('__YT_DLP_VIDEO_PATH__' + json.dumps(destination))
''')
        for part in (1, 2):
            with self.subTest(part=part):
                data = self.invoke('download', f'{BILI_VIDEO}?p={part}', '-o', '有空格 % 文件夹', '--json')
                self.assertEqual(Path(data['video_path']).name, f'{BILI_BV}_p{part}.mp4')
                probe = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_entries',
                    'format=duration:stream=codec_type', '-of', 'json', data['video_path']]))
                self.assertEqual({stream['codec_type'] for stream in probe['streams']}, {'video', 'audio'})
                self.assertAlmostEqual(float(probe['format']['duration']), part, delta=0.05)
                self.assertEqual(data['duration'], part)
                subprocess.run(['ffmpeg', '-v', 'error', '-i', data['video_path'], '-f', 'null', '-'], check=True)
                vtt = Path(data['subtitle_path'])
                self.assertIn(f'分 P {part}\n第二行', vtt.read_text(encoding='utf-8'))
                self.invoke('subtitle', 'analyze', str(vtt), '-o', 'analysis.json', '--json')
                extracted = self.invoke('subtitle', 'extract', str(vtt), '--start', '0', '--end', '1',
                                        '-o', 'extract.srt', '--json')
                self.assertEqual(extracted['count'], 1)
                self.assertIn('00:00:00,125 --> 00:00:00,875', (self.cwd / 'extract.srt').read_text())

    def test_channel_metadata_without_video_entries(self):
        self.executable('yt-dlp', '''import json, sys
args = sys.argv
assert all(x in args for x in ['--ignore-config', '--simulate', '--flat-playlist', '--dump-single-json'])
assert args[args.index('--playlist-items') + 1] == '1:0'
print(json.dumps({'channel_id': 'UC' + 'a' * 22, 'channel': '示例频道', 'description': '简介',
                  'thumbnails': [{'id': 'avatar_uncropped', 'url': 'https://example.org/avatar'},
                                 {'id': 'banner_uncropped', 'url': 'https://example.org/banner'}]}))
''')
        data = self.invoke('channel', CHANNEL, '--json')
        self.assertEqual(data['channelName'], '示例频道')
        self.assertEqual(data['avatarUrl'], 'https://example.org/avatar')
        self.assertEqual(data['bannerUrl'], 'https://example.org/banner')
        self.assertIsNone(data['subscriberCount'])
        self.assertIn('头像：https://example.org/avatar', self.invoke('channel', CHANNEL))

    def test_info_list_download_and_failure(self):
        self.fake_downloader()
        info = self.invoke('--json', 'info', VIDEO)
        self.assertEqual(info['title'], '样片')
        self.assertIsNone(info['part_count'])
        self.assertIsNone(info['parts'])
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

    def test_bilibili_transcript_only_files_identity_and_audio_safety(self):
        temp = self.cwd / 'temp'
        temp.mkdir()
        self.env.update(TMPDIR=str(temp), PO_TOKEN_ENABLED='true', TEST_STAGE_LOG=str(self.cwd / 'stages'))
        (self.cwd / 'av.py').write_text('''from types import SimpleNamespace
class FFmpegError(Exception): pass
class open:
    def __init__(self, path, *, options):
        assert options['protocol_whitelist'] == 'file'
        self.duration = 3000000
        self.streams = [SimpleNamespace(type='audio')]
    def __enter__(self): return self
    def __exit__(self, *args): pass
''')
        self.executable('yt-dlp', '''import json, os, sys
from pathlib import Path
args = sys.argv[1:]
assert '--ignore-config' in args
assert '--extractor-args' not in args and '--js-runtimes' not in args
mode = os.getenv('TEST_BILI_MODE', 'manual')
if '--simulate' in args:
    assert '--use-extractors' in args
    if '--flat-playlist' in args:
        entries = [] if args[args.index('--playlist-items') + 1] != '2' else [
            {'url': 'https://www.bilibili.com/video/BV1aa111a1aa?p=2'}]
        print(json.dumps({'_type': 'playlist', 'id': 'BV1aa111a1aa', 'entries': entries}))
        sys.exit()
    assert '--write-subs' in args and '--no-playlist' in args
    p = 2 if args[-1].endswith('?p=2') else 1
    language = 'ai-zh' if mode == 'automatic' else 'zh-CN'
    subtitles = {language: [{'ext': 'srt', 'data': '1\\n00:00:00,100 --> 00:00:02,000\\n原创技术测试。\\n'}]}
    if mode in ('audio', 'no_audio'):
        subtitles = {'danmaku': [{'ext': 'xml', 'url': 'https://comment.bilibili.com/1.xml'}]}
    formats = [{'format_id': 'mixed', 'url': 'https://example.invalid/video', 'ext': 'mp4',
                'vcodec': 'h264', 'acodec': 'aac'}]
    if mode == 'audio':
        formats.append({'format_id': 'audio', 'url': 'https://example.invalid/audio', 'ext': 'm4a',
                        'vcodec': 'none', 'acodec': 'aac'})
    print(json.dumps({'id': 'BV1aa111a1aa_p' + str(p), 'title': 'B站技术样片', 'duration': 3,
                     'uploader': '样片 UP', 'uploader_id': '123', 'extractor_key': 'BiliBili',
                     'timestamp': 1577923200, 'formats': formats, 'subtitles': subtitles,
                     '_old_archive_ids': ['bilibili 12_part' + str(p)]}))
    stage = 'metadata'
else:
    payload = json.load(sys.stdin)
    assert 'webpage_url' not in payload and 'url' not in payload
    if '--skip-download' in args:
        assert 'formats' not in payload
        entry = payload['subtitles']['original'][0]
        target = args[args.index('-o') + 1].replace('%(ext)s', 'original.srt')
        Path(target).write_text(entry['data'], encoding='utf-8')
        stage = 'subtitle'
    else:
        assert len(payload['formats']) == 1 and payload['formats'][0]['vcodec'] == 'none'
        assert payload['formats'][0]['acodec'] == 'aac'
        assert args[args.index('--format') + 1] == 'bestaudio[vcodec=none][acodec!=none]'
        Path('audio.m4a').write_bytes(b'audio fixture')
        stage = 'audio'
with open(os.environ['TEST_STAGE_LOG'], 'a') as log:
    log.write(stage + '\\n')
''')
        args = ('download', BILI_VIDEO, '--transcript-only', '--json')
        for mode, expected_source in [('manual', 'manual'), ('automatic', 'automatic')]:
            self.env['TEST_BILI_MODE'] = mode
            result = self.invoke(*args, '-o', mode, '--model-path', 'missing-model', '--gpu')
            self.assertEqual(result['source'], expected_source)
            self.assertEqual(result['videoId'], BILI_BV)
            self.assertEqual(result['channelId'], '123')
            self.assertTrue(result['url'].endswith('?p=1'))
            txt, structured = Path(result['transcript_path']), Path(result['transcript_json_path'])
            self.assertEqual(txt.read_text(), result['text'])
            self.assertEqual(json.loads(structured.read_text()), result)
            self.assertEqual(set(txt.parent.iterdir()), {txt, structured})
        self.assertEqual((self.cwd / 'stages').read_text().splitlines(), ['metadata', 'subtitle'] * 2)
        result = self.invoke('download', BILI_VIDEO + '?p=2', '--transcript-only', '-o', 'manual', '--json')
        self.assertEqual(result['videoId'], BILI_BV + '_p2')
        self.assertTrue(Path(result['transcript_path']).name.startswith(BILI_BV + '_p2_'))
        self.assertIn('已有', self.invoke(*args, '-o', 'manual', status=1))
        self.assertIn('超出范围', self.invoke('download', BILI_VIDEO + '?p=9', '--transcript-only', '--json', status=2))
        self.env['TEST_BILI_MODE'] = 'no_audio'
        self.assertIn('纯音频', self.invoke(*args, '-o', 'no-audio', status=1))
        self.assertNotIn('audio', (self.cwd / 'stages').read_text().splitlines())
        self.env['TEST_BILI_MODE'] = 'audio'
        self.assertIn('本地模型缺失', self.invoke(*args, '-o', 'no-model', '--model-path', 'missing-model', status=3))
        self.assertEqual((self.cwd / 'stages').read_text().splitlines()[-2:], ['metadata', 'audio'])
        self.assertEqual(list(temp.iterdir()), [])
        for directory in ('no-model', 'no-audio'):
            self.assertFalse((self.cwd / directory).exists())
        for url in (BILI_SPACE, 'https://space.bilibili.com/123/lists/456?type=series', BILI_VIDEO + '?p=0'):
            self.invoke('download', url, '--transcript-only', '--json', status=2)
        for flags in (['--language', 'zh'], ['--source', 'modelscope']):
            self.invoke(*args, *flags, status=2)

    def test_transcript_only_returns_full_text_timing_and_files_without_video(self):
        self.env.update(AUTO_TRANSCRIBE='true', WHISPER_MODEL='missing-model')
        self.executable('yt-dlp', '''import json, sys
from pathlib import Path
args = sys.argv[1:]
assert '--ignore-config' in args
cookies = Path(args[args.index('--cookies') + 1])
if '--dump-single-json' in args:
    assert cookies.read_text() in ('test-cookie', 'updated-cookie')
    cookies.write_text('metadata-cookie')
    assert '--simulate' in args and '--no-playlist' in args and '--no-check-formats' in args
    assert args[-1] == 'https://www.youtube.com/watch?v=Ckt1cj0xjRM'
    print(json.dumps({'id': 'Ckt1cj0xjRM', 'channel_id': 'UC' + 'x' * 22,
                     'title': '字幕样片', 'channel': '样片频道', 'duration': 3,
                     'extractor_key': 'Youtube', 'live_status': 'not_live', 'media_type': 'video',
                     'upload_date': '20200102', 'language': 'zh', 'formats': [],
                     'subtitles': {'zh': [{'ext': 'vtt', 'url': 'https://example.invalid/?lang=zh'}]},
                     'automatic_captions': {}}))
else:
    assert '--skip-download' in args and '--write-subs' in args
    assert cookies.read_text() == 'metadata-cookie'
    cookies.write_text('updated-cookie')
    payload = json.load(sys.stdin)
    assert 'formats' not in payload and 'webpage_url' not in payload
    path = Path(args[args.index('-o') + 1].replace('.%(ext)s', '.original.vtt'))
    path.write_text('WEBVTT\\n\\n00:00:00.100 --> 00:00:02.000\\n'
                    + '原创测试内容。' * 2000 + '结尾。\\n', encoding='utf-8')
''')
        (self.cwd / 'cookie.txt').write_text('test-cookie')
        args = ('download', VIDEO, '--transcript-only', '--no-po-token', '-o', '录 文', '--cookies', 'cookie.txt')
        result = self.invoke(*args, '--json')
        self.assertEqual((self.cwd / 'cookie.txt').read_text(), 'updated-cookie')
        self.assertEqual(result['text'], '原创测试内容。' * 2000 + '结尾。')
        self.assertEqual((result['source'], result['language'], result['channelId']), ('manual', 'zh', 'UC' + 'x' * 22))
        self.assertEqual(result['segments'][0]['startMs'], 100)
        txt, structured = Path(result['transcript_path']), Path(result['transcript_json_path'])
        self.assertEqual(txt.read_text(encoding='utf-8'), result['text'])
        self.assertEqual(json.loads(structured.read_text(encoding='utf-8')), result)
        self.assertEqual(set(txt.parent.iterdir()), {txt, structured})
        self.assertIn('已有', self.invoke(*args, '--json', status=1))
        display = self.invoke('download', VIDEO, '--transcript-only', '-o', 'plain', '--cookies', 'cookie.txt')
        self.assertIn('字幕样片', display)
        self.assertIn('结尾。', display)

    def test_transcript_file_collision_rolls_back_only_its_own_file(self):
        txt, structured = self.cwd / 'transcript.txt', self.cwd / 'transcript.json'
        link = os.link

        def competing_output(source, destination):
            if destination == structured:
                structured.write_text('另一任务的成果', encoding='utf-8')
            link(source, destination)

        with patch.object(os, 'link', side_effect=competing_output), self.assertRaises(FileExistsError):
            ytd_cli.save_transcript(self.cwd, (txt, structured), {'text': '本次全文'})
        self.assertFalse(txt.exists())
        self.assertEqual(structured.read_text(encoding='utf-8'), '另一任务的成果')
        self.assertEqual(set(self.cwd.iterdir()), {self.bin, structured})

    def test_transcript_rejects_non_video_urls_and_conflicting_options(self):
        self.executable('yt-dlp', 'from pathlib import Path; Path("called").touch()\n')
        for url in (CHANNEL, 'https://example.invalid/watch?v=Ckt1cj0xjRM',
                    'https://www.youtube.com/playlist?list=test', 'https://www.youtube.com/shorts/Ckt1cj0xjRM',
                    'https://www.youtube.com/watch?v=Ckt1cj0xjRM&v=TestVideo01', 'https://youtu.be/test'):
            with self.subTest(url=url):
                self.invoke('download', url, '--transcript-only', '--json', status=2)
        for flags in (['--no-transcribe'], ['--no-subtitles'], ['--auto-transcribe'], ['-l', 'en'], ['--source', 'modelscope']):
            with self.subTest(flags=flags):
                self.invoke('download', VIDEO, '--transcript-only', *flags, '--json', status=2)
        self.assertFalse((self.cwd / 'called').exists())

    def test_transcript_audio_is_original_only_and_never_downloads_model(self):
        work = self.cwd / 'temp'
        work.mkdir()
        log = self.cwd / 'requests'
        self.env.update(TMPDIR=str(work), REQUEST_LOG=str(log), WHISPER_LANGUAGE='en', WHISPER_FORCE_CPU='true')
        self.executable('yt-dlp', '''import json, os, sys
from pathlib import Path
args = sys.argv[1:]
assert '--ignore-config' in args
original = {'format_id': 'original', 'url': 'https://example.invalid/safe-audio',
            'format_note': 'Original', 'language': 'zh', 'ext': 'webm', 'vcodec': 'none', 'acodec': 'opus'}
if '--simulate' in args:
    stage = 'metadata'
    assert '--no-playlist' in args and args[-1].endswith('watch?v=Ckt1cj0xjRM')
    print(json.dumps({'id': 'Ckt1cj0xjRM', 'channel_id': 'UC' + 'x' * 22,
                     'title': '音频样片', 'channel': '样片频道', 'duration': 4,
                     'extractor_key': 'Youtube', 'live_status': 'not_live', 'media_type': 'video',
                     'upload_date': '20200102', 'language': 'en', 'subtitles': {},
                     'formats': [original, dict(original, format_id='video', vcodec='avc1'),
                                 dict(original, format_id='dubbed', format_note='dubbed-auto', language='en')],
                     'automatic_captions': {'en': [{'ext': 'vtt', 'url': 'https://example.invalid/?lang=zh&tlang=en'}]}}))
else:
    stage = 'audio'
    assert args[args.index('--format') + 1] == 'bestaudio[vcodec=none][acodec!=none]'
    assert '--load-info-json' in args and '--abort-on-unavailable-fragments' in args
    payload = json.load(sys.stdin)
    assert payload['formats'] == [original] and 'webpage_url' not in payload
    Path('audio.webm').write_bytes(b'safe original audio fixture')
with open(os.environ['REQUEST_LOG'], 'a') as log:
    log.write(stage + '\\n')
''')
        (self.cwd / 'av.py').write_text('''import os
from pathlib import Path
from types import SimpleNamespace
class FFmpegError(Exception): pass
class open:
    def __init__(self, path, *, options):
        assert options['protocol_whitelist'] == 'file' and 'hls' not in options['format_whitelist']
        assert Path(path).read_bytes() == b'safe original audio fixture'
        self.streams = [SimpleNamespace(type='audio')]
        if os.getenv('TEST_MIXED'):
            self.streams.append(SimpleNamespace(type='video'))
    def __enter__(self): return self
    def __exit__(self, *args): pass
''', encoding='utf-8')
        (self.cwd / 'faster_whisper.py').write_text('''import os
from types import SimpleNamespace

def download_model(name, local_files_only=False):
    assert local_files_only, '不得下载模型'
    raise OSError('本地没有命名缓存')

class WhisperModel:
    def __init__(self, model, *, device, local_files_only, compute_type):
        assert model == os.environ['TEST_MODEL'] and local_files_only
        assert device == ('cuda' if os.getenv('TEST_EXPLICIT_GPU') else 'cpu')
        if os.getenv('TEST_EXPLICIT_GPU'):
            import sys
            assert '--cpu' not in sys.argv
            assert os.environ['CUDA_VISIBLE_DEVICES'] == os.environ['TEST_EXPLICIT_GPU']
    def transcribe(self, path, language, beam_size, vad_filter=False):
        assert language is None, '不受 WHISPER_LANGUAGE 影响'
        assert vad_filter is True
        return [SimpleNamespace(start=0.25, end=4, text='这是原创音频测试。')], SimpleNamespace(
            language=os.getenv('TEST_LANGUAGE', 'zh'), duration=4)
''', encoding='utf-8')
        args = ('download', VIDEO, '--transcript-only', '--json')
        self.assertIn('ytd setup --model base --yes', self.invoke(*args, '-m', 'base', '-o', 'no-model', status=3))
        self.assertFalse((self.cwd / 'no-model').exists())
        self.assertEqual(list(work.iterdir()), [])
        model = self.cwd / '本地模型'
        model.mkdir()
        for name in ('model.bin', 'config.json', 'tokenizer.json', 'vocabulary.txt'):
            (model / name).write_text('fixture', encoding='utf-8')
        self.env['TEST_MODEL'] = str(model)
        args += ('--model-path', model.name)
        self.env.update(XDG_CONFIG_HOME=str(self.cwd), APPDATA=str(self.cwd))
        config = self.cwd / 'ytd/config.ini'
        config.parent.mkdir(exist_ok=True)
        config.write_text('[whisper]\ndevice=gpu\nmin_memory=99999999\n')
        self.assertIn('转写设备选择失败', self.invoke(*args, '-o', 'strict-gpu', status=1))
        self.executable('nvidia-smi', "print('0, First, 16000, 5000, GPU-a')\nprint('1, Second, 16000, 8000, GPU-b')")
        config.write_text('[whisper]\ndevice=cpu\n')
        self.env['TEST_EXPLICIT_GPU'] = 'GPU-b'
        self.invoke(*args, '-o', 'auto-gpu', '--gpu')
        self.env['TEST_EXPLICIT_GPU'] = 'GPU-a'
        result = self.invoke(*args, '--gpu', '0', '--min-memory', '5000', '-o', 'recognized')
        del self.env['TEST_EXPLICIT_GPU']
        config.unlink()
        self.assertEqual((result['source'], result['language'], result['text']), ('whisper', 'zh', '这是原创音频测试。'))
        self.assertEqual(result['segments'], [{'startMs': 250, 'endMs': 4000, 'text': result['text']}])
        self.env['TEST_LANGUAGE'] = 'en'
        self.assertIn('原声不符', self.invoke(*args, '-o', 'wrong-language', status=1))
        self.env['TEST_MIXED'] = '1'
        self.assertIn('单轨纯音频', self.invoke(*args, '-o', 'wrong-media', status=1))
        self.assertEqual(log.read_text().splitlines(), ['metadata', 'audio'] * 6)
        for path in ('wrong-language', 'wrong-media'):
            self.assertFalse((self.cwd / path).exists())
        self.assertEqual(list(work.iterdir()), [])

    @unittest.skipUnless(os.name == 'posix', '需要 POSIX 进程信号')
    def test_transcript_cli_termination_cleans_task_and_returns_json(self):
        self._check_transcript_cli_termination(VIDEO, signal.SIGTERM)

    @unittest.skipUnless(os.name == 'posix', '需要 POSIX 进程信号')
    def test_bilibili_transcript_cli_termination_cleans_task_and_returns_json(self):
        self._check_transcript_cli_termination(BILI_VIDEO, signal.SIGINT)

    def _check_transcript_cli_termination(self, url, signum):
        work = self.cwd / 'temp'
        work.mkdir()
        self.env['TMPDIR'] = str(work)
        self.executable('yt-dlp', '''import time
from pathlib import Path
Path('pending.part').touch()
time.sleep(30)
''')
        args = ['ytd', 'download', url, '--transcript-only', '--no-po-token', '--json', '-o', 'cancelled']
        with subprocess.Popen(args, cwd=self.cwd, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True) as process:
            try:
                deadline = time.monotonic() + 5
                while not list(work.glob('*/pending.part')):
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.01)
                process.send_signal(signum)
                stdout, stderr = process.communicate(timeout=5)
                self.assertEqual(process.returncode, 130, stdout + stderr)
                error = json.loads(stdout)['error']
                self.assertEqual((error['code'], error['detail']), ('CANCELLED', 'cancelled'))
            finally:
                if process.poll() is None:
                    process.kill()
        self.assertFalse((self.cwd / 'cancelled').exists())
        self.assertEqual(list(work.iterdir()), [])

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

    def transcribe(self, path, language, beam_size, vad_filter=False):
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
        expected = ['yt-dlp'] if plan['checks']['yt-dlp-ejs']['available'] else ['yt-dlp', 'yt-dlp-ejs']
        self.assertEqual(plan['plan'], {'packages': expected, 'model': None})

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

    def transcribe(self, path, language, beam_size, vad_filter=False):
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

    def transcribe(self, path, language, beam_size, vad_filter=False):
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
                  ('python-dotenv', 'yt-dlp', 'yt-dlp-ejs', 'faster-whisper', 'model', 'modelscope')}
        with patch.object(ytd_deps, 'doctor', return_value={'checks': checks}), \
                patch.object(subprocess, 'run') as run, patch('whisper_gpu.prepare_model') as prepare:
            plan = ytd_deps.setup('base', False, 'modelscope')['plan']
            self.assertEqual(plan, {'model': 'base', 'source': 'modelscope', 'packages': ['modelscope']})
            run.assert_not_called()
            prepare.assert_not_called()

    def test_setup_plans_ejs_upgrade_only_for_old_or_missing_versions(self):
        for version, expected in [(None, False), ('0.8.0', False), ('0.9.0', True), ('0.10.0', True)]:
            with self.subTest(version=version), patch.object(ytd_deps, '_package', return_value=version), \
                    patch.object(ytd_deps, '_version', return_value=None), \
                    patch.dict(os.environ, {'PO_TOKEN_ENABLED': 'false'}):
                report = ytd_deps.setup(None, False)
                self.assertEqual(report['checks']['yt-dlp-ejs']['available'], expected)
                self.assertEqual('yt-dlp-ejs' in report['plan']['packages'], not expected)

    def test_setup_installs_only_after_confirmation(self):
        def report(ready):
            return {'checks': {name: {'available': ready} for name in
                               ['python-dotenv', 'yt-dlp', 'yt-dlp-ejs', 'faster-whisper', 'model']}}

        with patch.object(ytd_deps, 'doctor', side_effect=[report(False), report(False), report(True)]), \
             patch.object(subprocess, 'run') as run, patch('whisper_gpu.prepare_model') as prepare:
            ytd_deps.setup('base', False)
            run.assert_not_called()
            prepare.assert_not_called()
            run.return_value.returncode = 0
            ytd_deps.setup('base', True)
            self.assertEqual(run.call_args.args[0][-4:], ['python-dotenv', 'yt-dlp', 'yt-dlp-ejs>=0.9.0', 'faster-whisper'])
            prepare.assert_called_once_with('base', source='huggingface')
