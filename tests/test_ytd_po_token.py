import http.server
import json
import os
from pathlib import Path
import signal
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

import download_video as downloader
import ytd_cli
import ytd_po_token


class PoTokenCommandArgsTests(unittest.TestCase):
    def test_custom_provider_url_passes_bgutil_base_url_arg(self):
        with patch.dict(os.environ, {
            'PO_TOKEN_ENABLED': 'true',
            'PO_TOKEN_PROVIDER_URL': 'http://127.0.0.1:45123/',
        }, clear=True), patch.object(downloader, 'check_po_token_server', return_value=True):
            info_cmd = downloader.build_info_command('https://www.youtube.com/watch?v=Ckt1cj0xjRM')
            dl_cmd = downloader.build_download_command(
                'https://www.youtube.com/watch?v=Ckt1cj0xjRM', 'out.%(ext)s',
                use_po_token=True, po_token_url='http://127.0.0.1:45123/',
            )
        for cmd in (info_cmd, dl_cmd):
            self.assertIn('youtube:player_client=mweb', cmd)
            self.assertIn('youtubepot-bgutilhttp:base_url=http://127.0.0.1:45123', cmd)

    def test_disabled_po_token_passes_fetch_pot_never(self):
        with patch.dict(os.environ, {'PO_TOKEN_ENABLED': 'false'}, clear=True):
            info_cmd = downloader.build_info_command('https://www.youtube.com/watch?v=Ckt1cj0xjRM')
            list_cmd = downloader.build_channel_list_command('https://www.youtube.com/@YouTube/videos', 5)
            dl_cmd = downloader.build_download_command(
                'https://www.youtube.com/watch?v=Ckt1cj0xjRM', 'out.%(ext)s',
                use_po_token=False, disable_po_token=True,
            )
        for cmd in (info_cmd, list_cmd, dl_cmd):
            self.assertIn('youtube:fetch_pot=never', cmd)
            self.assertNotIn('youtube:player_client=mweb', cmd)

    def test_ping_ignores_http_proxy(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == '/ping':
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b'{"version":"2.0.2"}')
                else:
                    self.send_response(404)
                    self.end_headers()

            def log_message(self, *_args):
                pass

        with socketserver.TCPServer(('127.0.0.1', 0), Handler) as server:
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with patch.dict(os.environ, {'http_proxy': 'http://127.0.0.1:9', 'https_proxy': 'http://127.0.0.1:9'}):
                    self.assertTrue(ytd_po_token.ping_server(f'http://127.0.0.1:{port}'))
                    self.assertTrue(downloader.check_po_token_server(f'http://127.0.0.1:{port}'))
            finally:
                server.shutdown()


class PoTokenSubcommandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name) / 'ytd-data'

    def test_non_loopback_host_is_rejected(self):
        with self.assertRaisesRegex(ValueError, '本机回环'):
            ytd_po_token.serve(host='0.0.0.0', port=0, data=self.data)

    def test_serve_without_prepare_raises_dependency_error(self):
        with patch.object(ytd_po_token, 'plugin_version', return_value=None):
            with self.assertRaises(ytd_po_token.DependencyError):
                ytd_po_token.serve(port=0, auto_prepare=False, data=self.data)

    def test_prepare_is_idempotent_when_plugin_and_entry_exist(self):
        entry = ytd_po_token.server_entry(self.data)
        entry.parent.mkdir(parents=True, exist_ok=True)
        entry.write_text('// built\n', encoding='utf-8')
        with patch.object(ytd_po_token, 'plugin_version', return_value='2.0.2'), \
             patch.object(ytd_po_token, '_build_server') as build:
            result = ytd_po_token.prepare(self.data)
        build.assert_not_called()
        self.assertTrue(result['prepared'])
        self.assertFalse(result['changed'])
        self.assertEqual(result['entry'], str(entry))

    def test_serve_writes_ready_file_and_stops_cleanly_on_sigterm(self):
        entry = ytd_po_token.server_entry(self.data)
        entry.parent.mkdir(parents=True, exist_ok=True)
        entry.write_text(
            'import http.server, socketserver, sys\n'
            'port = int(sys.argv[sys.argv.index("--port") + 1])\n'
            'class H(http.server.BaseHTTPRequestHandler):\n'
            '    def do_GET(self):\n'
            '        self.send_response(200); self.end_headers(); self.wfile.write(b"ok")\n'
            '    def log_message(self, *a): pass\n'
            'socketserver.TCPServer.allow_reuse_address = True\n'
            'with socketserver.TCPServer(("127.0.0.1", port), H) as s:\n'
            '    s.serve_forever()\n',
            encoding='utf-8',
        )
        fake_node = Path(self.tmp.name) / 'fake-node'
        fake_node.write_text(
            f'#!{sys.executable}\n'
            'import os, sys\n'
            'if sys.argv[1:] == ["--version"]:\n'
            '    print("v24.0.0")\n'
            '    raise SystemExit(0)\n'
            'os.execv(sys.executable, [sys.executable, *sys.argv[1:]])\n',
            encoding='utf-8',
        )
        fake_node.chmod(0o755)
        ready_file = Path(self.tmp.name) / 'ready.json'

        env = dict(
            os.environ,
            YTD_DATA_DIR=str(self.data),
            YTD_NATIVE_RUNTIME='1',
            YTD_RUNTIME_NODE=str(fake_node),
            PYTHON_DOTENV_DISABLED='1',
        )
        # Stub plugin check via sitecustomize in PYTHONPATH so the subprocess sees it as installed.
        stub_dir = Path(self.tmp.name) / 'stub'
        stub_dir.mkdir()
        (stub_dir / 'bgutil_ytdlp_pot_provider-2.0.2.dist-info').mkdir()
        (stub_dir / 'bgutil_ytdlp_pot_provider-2.0.2.dist-info' / 'METADATA').write_text(
            'Metadata-Version: 2.1\nName: bgutil-ytdlp-pot-provider\nVersion: 2.0.2\n',
            encoding='utf-8',
        )
        env['PYTHONPATH'] = f"{stub_dir}{os.pathsep}{ROOT / 'scripts'}"

        proc = subprocess.Popen(
            [sys.executable, '-B', str(ROOT / 'scripts' / 'ytd_cli.py'),
             'po-token', 'serve', '--port', '0', '--ready-file', str(ready_file), '--json'],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline and not ready_file.is_file():
                if proc.poll() is not None:
                    self.fail(proc.stderr.read() if proc.stderr else f'exited with {proc.returncode}')
                time.sleep(0.05)
            self.assertTrue(ready_file.is_file(), 'ready_file was not created in time')
            info = json.loads(ready_file.read_text(encoding='utf-8'))
            self.assertTrue(info['url'].startswith('http://127.0.0.1:'))
            self.assertGreater(info['port'], 0)
            self.assertTrue(ytd_po_token.ping_server(info['url']))

            proc.send_signal(signal.SIGTERM)
            stdout, stderr = proc.communicate(timeout=10)
            self.assertEqual(proc.returncode, 0, stderr)
            envelope = json.loads(stdout)
            self.assertTrue(envelope['ok'])
            self.assertTrue(envelope['data']['stopped'])
            # Child server should be down after serve exits.
            self.assertFalse(ytd_po_token.ping_server(info['url'], timeout=0.5))
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)

    def test_cli_help_includes_po_token(self):
        parser = ytd_cli.build_parser()
        self.assertIn('po-token', parser.format_help())


if __name__ == '__main__':
    unittest.main()
