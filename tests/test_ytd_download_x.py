"""验证 X 受限模式；不连接 X，也不启动服务器。"""
import contextlib
from email.message import Message
import http.client
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import download_video
import ytd_cli

URL = 'https://video.twimg.com/ext_tw_video/123/pu/vid/sample.mp4?tag=12'
MP4 = bytes.fromhex('000000186674797069736f6d0000000069736f6d61766331')
WEBM = bytes.fromhex('1a45dfa3874282847765626d')  # EBML 文件头和 webm 格式标识


class Response(io.BytesIO):
    def __init__(self, data, status, headers):
        super().__init__(data)
        self.status = status
        self.headers = Message()
        for key, value in headers:
            self.headers[key] = value
        self.bytes_read = 0

    def read(self, size):
        data = super().read(size)
        self.bytes_read += len(data)
        return data


class DownloadXTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.output = self.root / '$USER' / '%(id)s'

    def invoke(self, *args, status=0):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            result = ytd_cli.main(['download-x', *args, '-o', str(self.output), '--json'])
        reply = json.loads(stdout.getvalue())
        self.assertNotIn('tag=12', stdout.getvalue() + stderr.getvalue())
        self.assertEqual(result, status, reply)
        self.assertEqual(reply['ok'], status == 0)
        if status:
            self.assertEqual(reply['error']['code'], {2: 'INVALID_ARGUMENT', 1: 'EXECUTION_FAILED'}[status])
            return reply['error']['message']
        return reply['data']

    def transport(self, response, url=URL):
        connection = self.enterContext(patch('x_workspace_download.http.client.HTTPSConnection'))
        peer = connection.return_value
        peer.getresponse.return_value = response

        def check():
            from urllib.parse import urlsplit
            parsed = urlsplit(url)
            target = parsed.path + (f'?{parsed.query}' if parsed.query else '')
            connection.assert_called_once_with('video.twimg.com', timeout=20)
            peer.request.assert_called_once_with('GET', target, headers={'Accept-Encoding': 'identity'})
            peer.close.assert_called_once_with()
            self.assertTrue(response.closed)

        return check

    def assert_no_output(self):
        self.assertFalse(list(self.output.glob('*')))

    def test_two_formats_and_literal_output_without_overwriting(self):
        for ext, data in [('mp4', MP4), ('webm', WEBM)]:
            with self.subTest(ext=ext), contextlib.ExitStack() as stack:
                url = URL.replace('.mp4', f'.{ext}')
                self.output.mkdir(parents=True, exist_ok=True)
                existing = self.output / f'media.{ext}'
                existing.write_bytes(b'keep')
                response = Response(data, 200, [('Content-Type', f'video/{ext}'),
                                                ('Content-Length', str(len(data)))])
                with stack, patch.dict(os.environ, {'AUTO_TRANSCRIBE': 'ignored',
                                                       'HTTPS_PROXY': 'http://bad.invalid:99'}):
                    # Restricted mode does not use the normal downloader, FFmpeg or models.
                    stack.enter_context(patch.object(download_video, 'download_video', side_effect=AssertionError))
                    check = self.transport(response, url)
                    reply = self.invoke(url, '--max-bytes', str(len(data)))
                    check()
                path = Path(reply['video_path'])
                self.assertEqual((path.parent, path.suffix, path.read_bytes()), (self.output, f'.{ext}', data))
                self.assertNotEqual(path, existing)
                self.assertEqual(existing.read_bytes(), b'keep')
                self.assertEqual(reply['file_size'], len(data))
                self.assertEqual(set(reply), {'video_path', 'file_size'})
        self.assertEqual(len(list(self.output.iterdir())), 4)

    def test_rejects_invalid_source_and_limits_before_network(self):
        cases = [('http://video.twimg.com/a.mp4',), ('https://x.com/a/status/1',),
                 ('https://video.twimg.com.evil.invalid/a.mp4',),
                 ('https://video.twimg.com@wrong.invalid/a.mp4',),
                 ('https://video.twimg.com:443/a.mp4',), ('https://video.twimg.com/a.m3u8',),
                 ('https://video.twimg.com/a.mp4/',), ('https://video.twimg.com/a.mp4#',),
                 ('https://video.twimg.com/a.mp4\n?test',),
                 ('https://[bad/a.mp4',), (URL, '--max-bytes', '0'),
                 (URL, '--max-bytes', str(32 * 1024 * 1024 + 1)), (URL, '--auto-transcribe')]
        with patch('x_workspace_download.http.client.HTTPSConnection') as connect:
            for args in cases:
                with self.subTest(args=args):
                    self.invoke(*args, status=2)
            connect.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_rejects_redirects_and_types_without_publishing(self):
        for status, headers, body, message in [
            (302, [('Location', 'https://video.twimg.com/other.mp4')], b'', '重定向'),
            (307, [('Location', 'https://outside.invalid/test.mp4')], b'', '重定向'),
            (200, [('Content-Type', 'text/html')], b'<html>', '类型'),
            (200, [('Content-Type', 'video/webm')], WEBM, '类型'),
            (200, [('Content-Type', 'video/mp4')], b'<html>wrong</html>', '类型'),
            (200, [('Content-Type', 'video/mp4'), ('Content-Encoding', 'gzip')], MP4, '类型'),
            (429, [('Retry-After', '5')], b'', '拒绝'),
        ]:
            with self.subTest(status=status, headers=headers):
                check = self.transport(Response(body, status, headers))
                self.assertIn(message, self.invoke(URL, status=1))
                check()
                self.assert_no_output()

    def test_rejects_matroska_disguised_as_webm(self):
        matroska = bytes.fromhex('1a45dfa38b4282886d6174726f736b61')
        url = URL.replace('.mp4', '.webm')
        check = self.transport(Response(matroska, 200, [('Content-Type', 'video/webm')]), url)
        self.assertIn('类型', self.invoke(url, status=1))
        check()
        self.assert_no_output()

    def test_rejects_oversize_before_or_during_writing(self):
        limit = 65536
        body = MP4.ljust(limit + 100, b'0')
        for headers, read in [([('Content-Length', str(len(body)))], 0), ([], limit + 1),
                              ([('Transfer-Encoding', 'chunked')], limit + 1)]:
            with self.subTest(headers=headers):
                response = Response(body, 200, [('Content-Type', 'video/mp4'), *headers])
                check = self.transport(response)
                self.assertIn('上限', self.invoke(URL, '--max-bytes', str(limit), status=1))
                check()
                self.assertEqual(response.bytes_read, read)
                self.assert_no_output()

    def test_cleans_truncated_and_interrupted_streams(self):
        data = MP4.ljust(65536, b'0')
        for error, message in [(None, '不完整'), (http.client.IncompleteRead(b''), '不完整'),
                               (TimeoutError(), '超时')]:
            with self.subTest(error=error):
                response = Response(data, 200, [('Content-Type', 'video/mp4'),
                                                ('Content-Length', str(len(data) + 10))])
                if error is not None:
                    original = response.read

                    def read(size):
                        if response.bytes_read == len(data):
                            raise error
                        return original(size)

                    response.read = read
                check = self.transport(response)
                self.assertIn(message, self.invoke(URL, status=1))
                check()
                self.assert_no_output()

    def test_rejects_conflicting_length_and_chunked_headers(self):
        response = Response(MP4, 200, [('Content-Type', 'video/mp4'), ('Transfer-Encoding', 'chunked'),
                                       ('Content-Length', str(len(MP4)))])
        check = self.transport(response)
        self.assertIn('不完整', self.invoke(URL, status=1))
        check()
        self.assertEqual(response.bytes_read, 0)
        self.assert_no_output()

    def test_output_failure_cleans_staging_and_preserves_existing_files(self):
        self.output.mkdir(parents=True)
        existing = self.output / 'media.mp4'
        existing.write_bytes(b'keep')
        check = self.transport(Response(MP4, 200, [('Content-Type', 'video/mp4')]))
        with patch('x_workspace_download.os.link', side_effect=PermissionError('fake denied')):
            self.assertIn('保存', self.invoke(URL, status=1))
        check()
        self.assertEqual(list(self.output.iterdir()), [existing])
        self.assertEqual(existing.read_bytes(), b'keep')

    def test_ordinary_download_still_uses_normal_backend(self):
        for url in [URL, 'https://x.com/test/status/1', 'https://example.invalid/other.mp4']:
            stdout = io.StringIO()
            with self.subTest(url=url), contextlib.redirect_stdout(stdout), \
                    patch.object(download_video, 'download_video', return_value={'video_path': '/video.mov'}) as normal, \
                    patch('x_workspace_download.http.client.HTTPSConnection') as bounded:
                self.assertEqual(ytd_cli.main(['download', url, '--no-subtitles', '--json']), 0)
                self.assertEqual(json.loads(stdout.getvalue())['data']['video_path'], '/video.mov')
                self.assertEqual(normal.call_args.args[0], url)
                bounded.assert_not_called()

    def test_old_stdin_stdout_protocol_does_not_change(self):
        response = Response(MP4, 200, [('Content-Type', 'video/mp4')])
        check = self.transport(response)
        for expected, changes in [(0, {}), (1, {'max_bytes': 1}), (1, {'directory': '/wrong/path'})]:
            stdout = io.StringIO()
            request = {'url': URL, 'max_bytes': 32, 'directory': str(self.root), **changes}
            with self.subTest(changes=changes), contextlib.chdir(self.root), \
                    patch.object(sys, 'argv', ['download_video.py', '--x-workspace']), \
                    patch.object(sys, 'stdin', io.StringIO(json.dumps(request))), contextlib.redirect_stdout(stdout):
                if not changes:
                    self.assertEqual(download_video.main(), expected)
                    self.assertEqual(json.loads(stdout.getvalue()), {'video_path': str(self.root / 'media.mp4')})
                    check()
                else:
                    response = Response(MP4, 200, [('Content-Type', 'video/mp4'), ('Content-Length', str(len(MP4)))])
                    with patch('x_workspace_download.http.client.HTTPSConnection') as connection:
                        connection.return_value.getresponse.return_value = response
                        self.assertEqual(download_video.main(), expected)
                        self.assertEqual(json.loads(stdout.getvalue()),
                                         {'error': 'size' if 'max_bytes' in changes else 'http'})
                        if 'directory' in changes:
                            connection.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [self.root / 'media.mp4'])

    def test_real_source_entry_has_chinese_help_without_site_packages(self):
        proc = subprocess.run([sys.executable, '-ISB', str(ROOT / 'ytd'), 'download-x', '--help'],
                              cwd=self.root, capture_output=True, text=True, timeout=10)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for text in ('用法：ytd download-x', '32 MiB', 'video.twimg.com', '--max-bytes', '重定向'):
            self.assertIn(text, proc.stdout)


if __name__ == '__main__':
    unittest.main()
