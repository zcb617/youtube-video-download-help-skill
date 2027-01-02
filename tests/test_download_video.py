import contextlib
import functools
import http.server
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import download_video as downloader


class BilibiliDownloadTests(unittest.TestCase):
    bv = 'BV1aa111a1aa'
    url = f'https://www.bilibili.com/video/{bv}'
    srt = '1\n00:00:00,150 --> 00:00:00,950\n样片\n'

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.output = Path(directory.name)
        self.calls = []
        self.subtitle_files = {}
        self.logs = ''
        self.media_failure = False
        self.subtitle_status = 0
        self.part = 1

    def fake_run(self, command, **kwargs):
        self.calls.append(command)
        identifier = f'{self.bv}_p{self.part}'
        if '--yes-playlist' in command:
            assert '--flat-playlist' in command and '--simulate' in command
            assert command[command.index('--playlist-items') + 1] == str(self.part)
            parts = [] if self.part > 2 else [{'url': self.url + f'?p={self.part}'}]
            return subprocess.CompletedProcess(command, 0, json.dumps({'_type': 'playlist', 'id': self.bv,
                                                                       'entries': parts}), '')
        if '--dump-single-json' in command:
            info = {'id': identifier, 'duration': self.part, 'title': f'第 {self.part} P',
                    'formats': [{'url': 'https://cdn.invalid/movie?sign=SECRET'}]}
            return subprocess.CompletedProcess(command, 0, json.dumps(info), '')
        assert '--no-playlist' in command
        assert command[command.index('--match-filters') + 1] == f'id={identifier}'
        template = command[command.index('-o') + 1]
        if '--skip-download' in command:
            assert '--write-auto-subs' in command and '--write-subs' in command
            directory = Path(template).parent
            for ending, content in self.subtitle_files.items():
                (directory / f'{identifier}.{ending}').write_text(content, encoding='utf-8')
            (directory / f'{self.bv}_p42.zh.srt').write_text(self.srt, encoding='utf-8')
            return subprocess.CompletedProcess(command, self.subtitle_status, '', self.logs)
        assert '--write-subs' not in command
        if self.media_failure:
            return subprocess.CompletedProcess(command, 1, '', 'HTTP Error 403: https://cdn.invalid/?sig=SECRET')
        path = Path(template.replace('%(ext)s', 'mp4'))
        path.write_bytes(b'authorized mock video')
        return subprocess.CompletedProcess(command, 0, downloader.VIDEO_PATH_MARKER + json.dumps(str(path)),
                                           'download progress https://cdn.invalid/?sig=SECRET')

    def run_download(self, *args, **kwargs):
        self.calls.clear()
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(downloader, 'run_tool', side_effect=self.fake_run), \
             patch.object(downloader.bilibili, 'fetch_parts', side_effect=AssertionError('下载路径不得查询全目录')), \
             patch.object(downloader, 'check_po_token_server') as po_server, \
             patch.dict(os.environ, {'PO_TOKEN_ENABLED': 'true', 'BILIBILI_COOKIES_PATH': '',
                                     'YT_DLP_PROXY': '', 'AUTO_TRANSCRIBE': 'false'}, clear=True), \
             contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            try:
                return downloader.download_video(*args, cookies_path='', **kwargs)
            finally:
                po_server.assert_not_called()
                self.messages = stdout.getvalue() + stderr.getvalue()
                self.assertNotIn('SECRET', self.messages)

    def test_bilibili_json_error_details_and_sanitized_messages(self):
        for diagnostics, detail, message in [
            ('HTTP Error 404', 'video_unavailable', '资源不存在、已删除或当前地区不可用'),
            ('request failed: (-404)', 'video_unavailable', '资源不存在、已删除或当前地区不可用'),
            ('video deleted', 'video_unavailable', '资源不存在、已删除或当前地区不可用'),
            ('video not found', 'video_unavailable', '资源不存在、已删除或当前地区不可用'),
            ('资源不存在', 'video_unavailable', '资源不存在、已删除或当前地区不可用'),
            ('request failed: (-403)', 'private_or_members_only', '当前账号权限不足或内容受访问限制'),
            ('HTTP Error 403', 'private_or_members_only', '当前账号权限不足或内容受访问限制'),
            ('HTTP Error 451', 'private_or_members_only', '当前账号权限不足或内容受访问限制'),
            ('supporter-only video', 'private_or_members_only', '当前账号权限不足或内容受访问限制'),
            ('private video', 'private_or_members_only', '当前账号权限不足或内容受访问限制'),
            ('premium video', 'private_or_members_only', '当前账号权限不足或内容受访问限制'),
            ('forbidden', 'private_or_members_only', '当前账号权限不足或内容受访问限制'),
            ('无权观看', 'private_or_members_only', '当前账号权限不足或内容受访问限制'),
            ('HTTP Error 401', None, '需要登录'),
            ('HTTP Error 412', None, '平台拦截'),
            ('unknown error', None, '平台或下载工具未返回所请求的数据'),
        ]:
            with self.subTest(diagnostics=diagnostics):
                result = subprocess.CompletedProcess([], 1, '', diagnostics + ' https://cdn.invalid/?sign=SECRET')
                with patch.object(downloader, 'run_tool', return_value=result), \
                     self.assertRaises(downloader.bilibili.BilibiliError) as error:
                    downloader._bilibili_json(['yt-dlp'], '获取 B 站视频信息')
                self.assertEqual(error.exception.code, detail)
                self.assertIn(message, str(error.exception))
                self.assertNotIn('SECRET', str(error.exception))

    def test_bv_and_av_parts_have_isolated_names_and_durations(self):
        self.subtitle_files = {'en.srt': self.srt.replace('样片', '第一P')}
        first = self.run_download(self.url, self.output)
        self.assertEqual(Path(first['video_path']).name, self.bv + '_p1.mp4')
        self.assertEqual(first['duration'], 1)
        self.part = 2
        self.subtitle_files = {'zh-CN.srt': self.srt.replace('样片', '第二P')}
        second = self.run_download('https://www.bilibili.com/video/av42?p=2', self.output)
        self.assertEqual(Path(second['video_path']).name, self.bv + '_p2.mp4')
        self.assertEqual(second['duration'], 2)
        self.assertIn('第一P', Path(first['subtitle_path']).read_text())
        self.assertIn('第二P', Path(second['subtitle_path']).read_text())
        self.assertTrue(all('--ignore-config' in command and '--js-runtimes' not in command
                            and '--extractor-args' not in command for command in self.calls))
        self.assertEqual(list(self.output.glob('.ytd-*')), [])

    def test_invalid_and_out_of_range_parts_never_download(self):
        for number, commands in [('0', 0), ('NaN', 0), ('2&p=1', 0), ('3', 1)]:
            with self.subTest(number=number):
                self.part = 3
                with self.assertRaisesRegex(ValueError, '分 P'):
                    self.run_download(self.url + '?p=' + number, self.output)
                self.assertEqual(len(self.calls), commands)
                self.assertEqual(list(self.output.iterdir()), [])

    def test_chinese_first_then_manual_within_language_and_valid_conversion(self):
        def transcribe(*args):
            self.fail('已有有效字幕时不能准备模型或探测设备')

        for files, expected in [
            ({'en.srt': '无效', 'ai-zh.srt': self.srt.replace('样片', '中文自动')}, '中文自动'),
            ({'en-US.srt': self.srt.replace('样片', '英文'), 'ai-en.srt': self.srt.replace('样片', '英文自动')}, '英文'),
            ({'zh-CN.srt': self.srt.replace('样片', '中文人工'), 'ai-zh.srt': self.srt.replace('样片', '中文自动')}, '中文人工'),
            ({'zh.srt': '格式错', 'en.srt': self.srt.replace('样片', '英文备选')}, '英文备选'),
            ({'en.vtt': 'WEBVTT\n\n00:00.150 --> 00:00.950\nEnglish VTT\n'}, 'English VTT'),
        ]:
            with self.subTest(files=files.keys()):
                self.subtitle_files = files
                data = self.run_download(self.url, self.output, auto_transcribe=True, transcriber=transcribe)
                subtitle = Path(data['subtitle_path']).read_text(encoding='utf-8')
                self.assertIn(expected, subtitle)
                self.assertTrue(subtitle.startswith('WEBVTT\n\n'))
                self.assertNotIn('0,150', subtitle)

    def test_unavailable_subtitles_follow_the_strategy_without_reusing_stale_files(self):
        calls = []

        def transcribe(video, staging):
            path = staging / 'fresh.vtt'
            path.write_text('WEBVTT\n\n00:00.150 --> 00:00.950\n新转写\n')
            calls.append(video)
            return path

        for files, logs, status, reason in [
            ({'danmaku.xml': '弹幕'}, '', 0, '弹幕不是字幕'), ({}, '', 0, '未提供'),
            ({}, 'Subtitles are only available when logged in. cookie=SECRET', 0, '登录'),
            ({'zh.srt': '损坏'}, '', 0, '转换失败'),
            ({}, 'HTTP error 503 https://example.invalid/?sign=SECRET', 1, '网络'),
        ]:
            with self.subTest(reason=reason):
                self.subtitle_files, self.logs, self.subtitle_status = files, logs, status
                for suffix in ('platform.vtt', 'whisper.vtt'):
                    (self.output / f'{self.bv}_p1.{suffix}').write_text('旧字幕')
                for options in ({}, {'auto_transcribe': False}, {'download_subtitles': False, 'auto_transcribe': True}):
                    calls.clear()
                    result = self.run_download(self.url, self.output, transcriber=transcribe, **options)
                    self.assertIsNone(result['subtitle_path'])
                    self.assertEqual(calls, [])
                    if options.get('download_subtitles', True):
                        self.assertIn(reason, self.messages)
                    else:
                        self.assertEqual(len(self.calls), 2)
                        self.assertNotIn('字幕不可用', self.messages)
                result = self.run_download(self.url, self.output, auto_transcribe=True, transcriber=transcribe)
                self.assertEqual(calls, [result['video_path']])
                self.assertIn('新转写', Path(result['subtitle_path']).read_text())
                self.assertIn(reason, self.messages)

    def test_video_failure_does_not_try_subtitles_or_transcription(self):
        self.media_failure = True
        with self.assertRaisesRegex(RuntimeError, '权限') as error:
            self.run_download(self.url, self.output, auto_transcribe=True, transcriber=lambda *a: self.fail())
        self.assertNotIn('SECRET', str(error.exception))
        self.assertEqual(len(self.calls), 2)

    def test_transcription_failure_reports_retained_video_and_dependency_code(self):
        def transcribe(video, directory):
            raise downloader.DependencyError('缺少本地模型')

        with self.assertRaisesRegex(downloader.DependencyError, '缺少本地模型.*视频已保存'):
            self.run_download(self.url, self.output, auto_transcribe=True, transcriber=transcribe)
        self.assertTrue((self.output / (self.bv + '_p1.mp4')).is_file())
        self.assertEqual(list(self.output.glob('.ytd-*')), [])


class DownloadVideoTests(unittest.TestCase):
    def test_web_urls_are_not_restricted_to_a_platform(self):
        for url in (
            'https://video.twimg.com/ext_tw_video/123/pu/vid/sample.mp4',
            'https://x.com/example/status/123/video/1',
            'https://example.com/a-video-page',
            'http://127.0.0.1:8000/stream.m3u8',
            'https://www.youtube.com/watch?v=Ckt1cj0xjRM',
        ):
            with self.subTest(url=url):
                downloader.require_video_url(url)
        for url in ('', 'not-a-url', 'file:///tmp/video.mp4', 'https://example.com:bad/a'):
            with self.subTest(url=url), self.assertRaises(ValueError):
                downloader.require_video_url(url)

    def test_youtube_channel_still_requires_limit(self):
        for url in ('https://youtube.com/@example/videos',
                    'https://youtube.com/playlist?list=PL123'):
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, '--limit'):
                downloader.require_video_url(url)

    def test_unknown_resolution_and_youtube_options_are_preserved(self):
        with patch.dict(os.environ, {'MAX_VIDEO_HEIGHT': '720'}, clear=True):
            youtube = downloader.build_download_command(
                'https://www.youtube.com/watch?v=Ckt1cj0xjRM', 'output.%(ext)s',
                use_po_token=True, ignore_config=True,
            )
            other = downloader.build_download_command(
                'https://example.com/media.mp4', 'output.%(ext)s',
                use_po_token=True, ignore_config=True,
            )
        for command in (youtube, other):
            self.assertIn('height<=?720', command[command.index('--format') + 1])
            self.assertIn('--ignore-config', command)
        self.assertIn('--write-subs', youtube)
        self.assertIn('--extractor-args', youtube)
        self.assertNotIn('--write-subs', other)
        self.assertNotIn('--extractor-args', other)
        self.assertIn('--abort-on-unavailable-fragments', other)

    def test_generic_output_directory_can_start_with_a_dash(self):
        _, args, _ = downloader.parse_cli_args(['https://example.com/video', '-output'])
        self.assertEqual(args.output_dir, '-output')

    def test_unknown_resolution_is_allowed_but_known_limit_is_enforced(self):
        try:
            import yt_dlp
        except ImportError:
            self.skipTest('需要 Python yt_dlp 才运行格式选择测试')
        with patch.dict(os.environ, {'MAX_VIDEO_HEIGHT': '720'}, clear=True):
            command = downloader.build_download_command('https://example.com/video', 'out.%(ext)s')
        format_spec = command[command.index('--format') + 1]
        for height, allowed in ((None, True), (720, True), (721, False)):
            video_format = {'format_id': 'video', 'url': 'https://example.invalid/v.mp4',
                            'ext': 'mp4', 'vcodec': 'avc1', 'acodec': 'mp4a'}
            if height is not None:
                video_format['height'] = height
            info = {'id': 'sample', 'title': 'Sample', 'extractor': 'generic',
                    'extractor_key': 'Generic', 'formats': [video_format]}
            with self.subTest(height=height), yt_dlp.YoutubeDL({
                'simulate': True, 'quiet': True, 'no_warnings': True, 'format': format_spec,
            }) as ydl:
                if allowed:
                    self.assertIsNotNone(ydl.process_ie_result(info, download=False))
                else:
                    with self.assertRaises(yt_dlp.utils.ExtractorError):
                        ydl.process_ie_result(info, download=False)

    def test_youtube_cookies_and_po_token_are_not_used_for_other_sites(self):
        with tempfile.TemporaryDirectory() as tmp:
            cookies = Path(tmp) / 'cookies.txt'
            cookies.write_text('cookies', encoding='utf-8')
            with patch.dict(os.environ, {'YOUTUBE_COOKIES_PATH': str(cookies)}, clear=True):
                youtube = downloader.build_info_command(
                    'https://youtube.com/watch?v=Ckt1cj0xjRM', use_po_token=True,
                )
                other = downloader.build_info_command(
                    'https://example.com/video', use_po_token=True,
                )
                other_download = downloader.build_download_command(
                    'https://example.com/video', 'output.%(ext)s',
                    use_po_token=True, cookies_path=str(cookies),
                )
        self.assertIn('--cookies', youtube)
        self.assertIn('--extractor-args', youtube)
        for command in (other, other_download):
            self.assertNotIn('--cookies', command)
            self.assertNotIn('--extractor-args', command)

    def test_generic_url_uses_real_result_path_without_youtube_subtitles(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            target = output / 'generic-video.mov'
            calls = []

            def fake_run(command, **kwargs):
                calls.append(command)
                if '--dump-single-json' in command:
                    info = {'id': 'generic-video', 'title': 'Example', 'duration': None}
                    return subprocess.CompletedProcess(command, 0, json.dumps(info), '')
                target.write_bytes(b'video')
                line = downloader.VIDEO_PATH_MARKER + json.dumps(str(target)) + '\n'
                return subprocess.CompletedProcess(command, 0, line, '')

            with patch.dict(os.environ, {'PO_TOKEN_ENABLED': 'true'}, clear=True), \
                 patch.object(downloader.subprocess, 'run', side_effect=fake_run), \
                 patch.object(downloader, 'check_po_token_server') as po_server, \
                 patch.object(downloader, 'generate_subtitle_with_whisper') as whisper, \
                 contextlib.redirect_stdout(io.StringIO()):
                result = downloader.download_video(
                    'https://video.twimg.com/ext_tw_video/123/pu/vid/sample.mp4', str(output),
                )
            self.assertEqual(Path(result['video_path']), target)
            self.assertEqual(result['file_size'], 5)
            self.assertIsNone(result['subtitle_path'])
            self.assertEqual(len(calls), 2)
            po_server.assert_not_called()
            whisper.assert_not_called()

    def test_generic_video_metadata_is_supported(self):
        info = {'id': '1', 'title': 'Example', 'duration': 2}
        completed = subprocess.CompletedProcess([], 0, json.dumps(info), '')
        with patch.object(downloader.subprocess, 'run', return_value=completed):
            result = downloader.fetch_video_info('https://example.com/video')
        self.assertEqual(result['id'], '1')
        self.assertEqual(result['title'], 'Example')

    def test_youtube_download_keeps_existing_subtitle_workflow(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            video = output / 'Ckt1cj0xjRM.mp4'
            subtitle = output / 'Ckt1cj0xjRM.en.vtt'

            def fake_run(command, **kwargs):
                if '--dump-single-json' in command:
                    info = {'id': 'Ckt1cj0xjRM', 'title': 'Example', 'duration': 12}
                    return subprocess.CompletedProcess(command, 0, json.dumps(info), '')
                video.write_bytes(b'video')
                subtitle.write_text('WEBVTT\n', encoding='utf-8')
                return subprocess.CompletedProcess(command, 0, '', '')

            with patch.dict(os.environ, {'PO_TOKEN_ENABLED': 'false'}, clear=True), \
                 patch.object(downloader.subprocess, 'run', side_effect=fake_run), \
                 patch.object(downloader, 'generate_subtitle_with_whisper') as whisper, \
                 contextlib.redirect_stdout(io.StringIO()):
                result = downloader.download_video(
                    'https://youtube.com/watch?v=Ckt1cj0xjRM', str(output),
                )
            self.assertEqual(result['video_path'], str(video))
            self.assertEqual(result['subtitle_path'], str(subtitle))
            whisper.assert_not_called()

    def test_missing_download_result_is_not_reported_as_success(self):
        info = {'id': '1', 'title': 'Example'}
        results = [subprocess.CompletedProcess([], 0, json.dumps(info), ''),
                   subprocess.CompletedProcess([], 0, 'download log only\n', '')]
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(downloader.subprocess, 'run', side_effect=results), \
             contextlib.redirect_stdout(io.StringIO()), \
             self.assertRaisesRegex(RuntimeError, '未找到有效的视频文件'):
            downloader.download_video('https://example.com/video', tmp)

    def test_playlist_result_is_not_silently_downloaded(self):
        info = {'_type': 'playlist', 'entries': []}
        completed = subprocess.CompletedProcess([], 0, json.dumps(info), '')
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(downloader.subprocess, 'run', return_value=completed), \
             contextlib.redirect_stdout(io.StringIO()), \
             self.assertRaisesRegex(ValueError, '播放列表|合集'):
            downloader.download_video('https://example.com/video', tmp)

    def test_channel_info_without_avatar_never_uses_banner(self):
        url = 'https://www.youtube.com/@example'
        info = {'channel_id': 'UC' + 'a' * 22, 'channel_follower_count': 0,
                'thumbnail': 'https://example.org/cover',
                'thumbnails': [{'id': 'banner_uncropped', 'url': 'https://example.org/banner'}]}
        completed = subprocess.CompletedProcess([], 0, json.dumps(info), '')
        with patch.object(downloader, 'run_tool', return_value=completed), \
             patch.object(sys, 'argv', ['download_video.py', url, '--channel-info']), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(downloader.main(), 0)
        data = json.loads(output.getvalue())
        self.assertIsNone(data['avatarUrl'])
        self.assertEqual(data['bannerUrl'], 'https://example.org/banner')
        self.assertEqual(data['subscriberCount'], 0)
        self.assertTrue(data['channelUrl'].endswith(info['channel_id']))

    def test_generic_info_cli_returns_only_json(self):
        info = {'id': '1', 'title': 'Example'}
        stdout = io.StringIO()
        with patch.object(sys, 'argv', ['download_video.py', 'https://example.com/video',
                                      '--info-only']), \
             patch.object(downloader, 'warn_if_ytdlp_outdated'), \
             patch.object(downloader, 'fetch_video_info', return_value=info), \
             contextlib.redirect_stdout(stdout):
            self.assertEqual(downloader.main(), 0)
        self.assertEqual(json.loads(stdout.getvalue()), info)

    def test_cli_passes_x_video_url_to_download_entry(self):
        url = 'https://video.twimg.com/ext_tw_video/123/pu/vid/sample.mp4?tag=12'
        result = {'video_path': 'sample.mp4'}
        stdout = io.StringIO()
        with patch.object(sys, 'argv', ['download_video.py', url]), \
             patch.object(downloader, 'warn_if_ytdlp_outdated'), \
             patch.object(downloader, 'download_video', return_value=result) as download, \
             contextlib.redirect_stdout(stdout):
            self.assertEqual(downloader.main(), 0)
        download.assert_called_once_with(url, None, no_po_token=False, ignore_config=False)
        self.assertEqual(json.loads(stdout.getvalue().split('下载结果 (JSON):\n', 1)[1]), result)

    def test_generic_url_propagates_ytdlp_failure(self):
        completed = subprocess.CompletedProcess([], 1, '', 'Unsupported URL')
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(downloader.subprocess, 'run', return_value=completed), \
             contextlib.redirect_stdout(io.StringIO()), \
             self.assertRaisesRegex(RuntimeError, 'Unsupported URL'):
            downloader.download_video('https://example.com/video', tmp)

    def test_existing_upgrade_command_remains_explicit(self):
        completed = subprocess.CompletedProcess([], 0, '', '')
        with patch.object(downloader.subprocess, 'run', return_value=completed) as run, \
             patch.object(downloader, 'get_ytdlp_version', return_value='2026.12.12'), \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(downloader.upgrade_ytdlp())
        self.assertEqual(run.call_args.args[0],
                         [sys.executable, '-m', 'pip', 'install', '-U', 'yt-dlp'])


def local_video_tools_available():
    if not all(shutil.which(tool) for tool in ('ffmpeg', 'ffprobe', 'yt-dlp')):
        return False
    try:
        result = subprocess.run(['ffmpeg', '-hide_banner', '-encoders'],
                                capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and 'libx264' in result.stdout


@unittest.skipUnless(local_video_tools_available(),
                     '需要 yt-dlp、ffprobe 和带 libx264 的 ffmpeg 才运行本地下载测试')
class LocalDownloadTests(unittest.TestCase):
    def test_cli_downloads_direct_video_video_page_hls_and_dash(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            source = base / 'source'
            source.mkdir()
            video = source / 'sample.mp4'
            subprocess.run([
                'ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                'color=c=blue:s=64x64:r=5:d=1', '-an', '-c:v', 'libx264',
                '-y', str(video),
            ], check=True, capture_output=True)
            first = source / 'a' / 'video.mp4'
            second = source / 'b' / 'video.mp4'
            first.parent.mkdir()
            second.parent.mkdir()
            shutil.copyfile(video, first)
            subprocess.run([
                'ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                'color=c=red:s=64x64:r=5:d=1', '-an', '-c:v', 'libx264',
                '-y', str(second),
            ], check=True, capture_output=True)
            subprocess.run([
                'ffmpeg', '-v', 'error', '-i', str(video), '-c:v', 'copy', '-an',
                '-f', 'hls', '-hls_time', '0.5', '-hls_playlist_type', 'vod',
                '-hls_segment_filename', str(source / 'segment%03d.ts'),
                '-y', str(source / 'stream.m3u8'),
            ], check=True, capture_output=True)
            manifest = (source / 'stream.m3u8').read_text(encoding='utf-8')
            self.assertIn('segment000.ts', manifest)
            (source / 'broken.m3u8').write_text(
                manifest.replace('segment000.ts', 'missing.ts'), encoding='utf-8',
            )
            subprocess.run([
                'ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                'color=c=blue:s=64x64:r=5:d=2', '-f', 'lavfi', '-i',
                'anullsrc=channel_layout=mono:sample_rate=44100', '-t', '2',
                '-map', '0:v', '-map', '1:a', '-c:v', 'libx264', '-c:a', 'aac',
                '-f', 'dash', '-seg_duration', '1', '-y', str(source / 'video.mpd'),
            ], check=True, capture_output=True)

            class Handler(http.server.SimpleHTTPRequestHandler):
                def log_message(self, *args):
                    pass

            handler = functools.partial(Handler, directory=str(source))
            server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                base_url = f'http://127.0.0.1:{server.server_port}'
                (source / 'page.html').write_text(
                    '<html><head><meta property="og:video" content="'
                    + base_url + '/sample.mp4"></head><body></body></html>',
                    encoding='utf-8',
                )
                env = os.environ.copy()
                env.update({
                    'YT_DLP_PROXY': '', 'YT_DLP_RATE_LIMIT': '',
                    'YOUTUBE_COOKIES_PATH': '', 'PO_TOKEN_ENABLED': 'false',
                    'MAX_VIDEO_HEIGHT': '1080', 'NO_PROXY': '127.0.0.1,localhost',
                    'no_proxy': '127.0.0.1,localhost', 'PYTHONDONTWRITEBYTECODE': '1',
                })
                info = subprocess.run([
                    sys.executable, '-B', str(ROOT / 'scripts/download_video.py'),
                    base_url + '/sample.mp4', '--info-only', '--ignore-config', '--no-po-token',
                ], capture_output=True, text=True, timeout=45, env=env)
                self.assertEqual(info.returncode, 0, info.stderr)
                self.assertTrue(json.loads(info.stdout)['id'])
                cases = [
                    ('direct', base_url + '/sample.mp4', 'direct', video),
                    ('direct-repeat', base_url + '/sample.mp4', 'direct', video),
                    ('direct-query', base_url + '/sample.mp4?tag=12', 'direct-query', video),
                    ('page', base_url + '/page.html', 'page', video),
                    ('hls', base_url + '/stream.m3u8', 'hls', None),
                    ('dash', base_url + '/video.mpd', 'dash', None),
                    ('same-name-a', base_url + '/a/video.mp4', 'same-name', first),
                    ('same-name-b', base_url + '/b/video.mp4', 'same-name', second),
                ]
                saved_paths = {}
                for name, url, folder, expected in cases:
                    with self.subTest(name=name):
                        output = base / folder
                        result = subprocess.run([
                            sys.executable, '-B', str(ROOT / 'scripts/download_video.py'),
                            url, str(output), '--ignore-config', '--no-po-token',
                        ], capture_output=True, text=True, timeout=45, env=env)
                        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                        marker = '下载结果 (JSON):\n'
                        self.assertIn(marker, result.stdout)
                        details = json.loads(result.stdout.split(marker, 1)[1])
                        saved = Path(details['video_path'])
                        self.assertTrue(saved.is_file())
                        saved_paths[name] = saved
                        if expected is None:
                            probe = subprocess.run([
                                'ffprobe', '-v', 'error', '-show_entries',
                                'stream=codec_type', '-of', 'json', str(saved),
                            ], capture_output=True, text=True)
                            self.assertEqual(probe.returncode, 0, probe.stderr)
                            kinds = [s['codec_type'] for s in json.loads(probe.stdout)['streams']]
                            self.assertIn('video', kinds)
                            if name == 'dash':
                                self.assertIn('audio', kinds)
                        else:
                            self.assertEqual(saved.read_bytes(), expected.read_bytes())
                        self.assertIsNone(details['subtitle_path'])
                self.assertEqual(saved_paths['direct'], saved_paths['direct-repeat'])
                self.assertNotEqual(saved_paths['same-name-a'], saved_paths['same-name-b'])
                broken = subprocess.run([
                    sys.executable, '-B', str(ROOT / 'scripts/download_video.py'),
                    base_url + '/broken.m3u8', str(base / 'broken'),
                    '--ignore-config', '--no-po-token',
                ], capture_output=True, text=True, timeout=45, env=env)
                self.assertNotEqual(broken.returncode, 0, broken.stdout)
                self.assertNotIn('下载结果 (JSON):', broken.stdout)
            finally:
                server.shutdown()
                thread.join()
                server.server_close()


if __name__ == '__main__':
    unittest.main()
