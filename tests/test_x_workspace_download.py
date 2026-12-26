from contextlib import chdir
import http.client
from http.server import BaseHTTPRequestHandler, HTTPServer
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
from x_workspace_download import MediaError, download


class WorkspaceDownloadTest(unittest.TestCase):
    def fetch(self, directory, status, headers, body, limit=32):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append(self.path)
                self.assert_headers()
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(body)

            def assert_headers(self):
                if 'Cookie' in self.headers or self.headers.get('Accept-Encoding') != 'identity':
                    raise AssertionError('the private download must not send cookies or accept compression')

            def log_message(self, *_args):
                pass

        with HTTPServer(('127.0.0.1', 0), Handler) as server:
            def connect(host, timeout):
                self.assertEqual((host, timeout), ('video.twimg.com', 20))
                return http.client.HTTPConnection(*server.server_address, timeout=2)

            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                with chdir(directory), patch('x_workspace_download.http.client.HTTPSConnection', connect):
                    return download('https://video.twimg.com/file.mp4?tag=2', limit)
            finally:
                server.shutdown()
                thread.join()
                self.assertEqual(requests, ['/file.mp4?tag=2'])

    def test_ytdlp_after_move_reports_the_real_file_at_the_stream_limit(self):
        data = b'0123456789abcdef' * 2
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            directory = root / '$USER' / '%(id)s' / '.x-video-download'
            directory.mkdir(parents=True)
            with patch.dict(os.environ, {'USER': 'expanded-user'}):
                result = self.fetch(directory, 200, {'Content-Type': 'video/mp4'}, data)
            path = Path(result['video_path'])
            self.assertEqual(path.parent, directory)
            self.assertEqual(path.read_bytes(), data)
            self.assertEqual(list(directory.iterdir()), [path])
            self.assertEqual(list(root.iterdir()), [root / '$USER'])
            self.assertEqual(list(directory.parent.parent.iterdir()), [directory.parent])

    def test_failed_download_does_not_create_an_expanded_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            directory = root / '$USER' / '%(id)s' / '.x-video-download'
            directory.mkdir(parents=True)
            with patch.dict(os.environ, {'USER': 'expanded-user'}), self.assertRaisesRegex(MediaError, '^size$'):
                self.fetch(directory, 200, {'Content-Type': 'video/mp4'}, b'x' * 1600, limit=1500)
            self.assertEqual(list(root.iterdir()), [root / '$USER'])
            self.assertEqual(list(directory.parent.parent.iterdir()), [directory.parent])
            self.assertFalse(list(directory.glob('*.mp4')))

    def test_cancelled_download_leaves_part_only_inside_literal_scratch_directory(self):
        release = threading.Event()

        class Streaming(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header('Content-Type', 'video/mp4')
                self.end_headers()
                self.wfile.write(b'x' * 65536)
                release.wait(5)

            def log_message(self, *_args):
                pass

        with tempfile.TemporaryDirectory() as tmp, HTTPServer(('127.0.0.1', 0), Streaming) as server:
            root = Path(tmp)
            parent = root / '$USER' / '%(id)s'
            directory = parent / '.x-video-download'
            directory.mkdir(parents=True)
            main = '''
import http.client
import sys
sys.path.insert(0, sys.argv[1])
from x_workspace_download import download
http.client.HTTPSConnection = lambda *a, **kw: http.client.HTTPConnection('127.0.0.1', int(sys.argv[2]))
download('https://video.twimg.com/file.mp4', 1024 * 1024)
'''
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                with subprocess.Popen([sys.executable, '-B', '-c', main, str(SCRIPTS), str(server.server_port)],
                                      cwd=directory, env=dict(os.environ, USER='expanded-user')) as child:
                    try:
                        until = time.monotonic() + 4
                        partial = directory / 'media.mp4.part'
                        while not partial.is_file() and child.poll() is None and time.monotonic() < until:
                            time.sleep(.02)
                        self.assertTrue(partial.is_file())
                    finally:
                        child.kill()
                        child.wait(timeout=2)
            finally:
                release.set()
                server.shutdown()
                thread.join()
            # Mirror the archive bridge's cleanup of its owned scratch directory.
            shutil.rmtree(directory)
            self.assertEqual(list(root.iterdir()), [root / '$USER'])
            self.assertEqual(list(parent.parent.iterdir()), [parent])
            self.assertEqual(list(parent.iterdir()), [])

    def test_truncated_response_with_content_length_is_incomplete_with_or_without_identity(self):
        # The partial body looks like MP4 to the archive's format check.
        partial = b'\0\0\0\x18ftypisom'
        for encoding in ({}, {'Content-Encoding': 'identity'}):
            with self.subTest(encoding=encoding), tempfile.TemporaryDirectory() as tmp:
                directory = Path(tmp)
                headers = {'Content-Type': 'video/mp4', 'Content-Length': '32', **encoding}
                with self.assertRaisesRegex(MediaError, '^incomplete$'):
                    self.fetch(directory, 200, headers, partial)
                self.assertFalse(list(directory.glob('*.mp4')))
                complete = partial.ljust(32, b'\0')
                result = self.fetch(directory, 200, headers, complete)
                self.assertEqual(Path(result['video_path']).read_bytes(), complete)

    def test_size_limit_with_content_length_and_unknown_length(self):
        for more in [{'Content-Length': '33'}, {}, {'Transfer-Encoding': 'chunked'}]:
            with self.subTest(headers=more), tempfile.TemporaryDirectory() as tmp:
                body = b'0' * 33 if 'Transfer-Encoding' not in more else b'21\r\n' + b'0' * 33 + b'\r\n0\r\n\r\n'
                with self.assertRaisesRegex(MediaError, '^size$'):
                    self.fetch(Path(tmp), 200, {'Content-Type': 'video/mp4', **more}, body)
                self.assertFalse(list(Path(tmp).glob('*.mp4')))

    def test_refuses_retry_after_block_statuses_redirects_and_wrong_mime(self):
        cases = [
            (401, {}, 'blocked'), (403, {}, 'blocked'), (429, {}, 'blocked'),
            (200, {'Retry-After': ''}, 'blocked'),
            (302, {'Location': 'https://video.twimg.com/other.mp4'}, 'http'),
            (200, {'Content-Type': 'text/html'}, 'type'),
            (200, {'Content-Type': 'video/mp4', 'Content-Length': '0'}, 'incomplete'),
        ]
        for status, headers, code in cases:
            with self.subTest(status=status, headers=headers), tempfile.TemporaryDirectory() as tmp:
                with self.assertRaisesRegex(MediaError, f'^{code}$'):
                    self.fetch(Path(tmp), status, headers, b'')
                self.assertFalse(list(Path(tmp).iterdir()))

    def test_workstation_venv_can_disable_loading_the_checkout_env_during_setup(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            scripts = project / 'scripts'
            scripts.mkdir()
            for name in ('download_video.py', 'utils.py'):
                shutil.copy(SCRIPTS / name, scripts / name)
            (project / '.env').write_text('PIP_TARGET=checkout-default\n')
            env = dict(os.environ, PYTHON_DOTENV_DISABLED='1')
            env.pop('PIP_TARGET', None)
            subprocess.run([
                sys.executable, '-B', '-c', 'import download_video, os; assert "PIP_TARGET" not in os.environ',
            ], cwd=scripts, env=env, check=True)

    def test_only_accepts_https_video_host_and_direct_extensions(self):
        for url in ['http://video.twimg.com/a.mp4', 'https://video.twimg.com.evil/a.mp4',
                    'https://secret@video.twimg.com/a.mp4', 'https://video.twimg.com/a.m3u8']:
            with self.subTest(url=url), self.assertRaisesRegex(MediaError, '^type$'):
                download(url, 32)


if __name__ == '__main__':
    unittest.main()
