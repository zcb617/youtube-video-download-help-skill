"""下载器维护：命令级测试只运行本地工具替身。"""
from contextlib import redirect_stderr
from datetime import date, timedelta
import hashlib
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
import ytd_maintenance as maintenance
from ytd_native_setup import HttpsRedirect, download


class SourceMaintenanceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cwd = Path(tmp.name)
        (self.cwd / 'python3').symlink_to(sys.executable)
        self.tool = self.cwd / 'yt-dlp'
        self.log = self.cwd / 'tool.log'
        (self.cwd / 'dotenv.py').write_text('def load_dotenv(*args, **kwargs):\n    pass\n', encoding='utf-8')
        self.env = dict(HOME=str(self.cwd), PATH=str(self.cwd), PO_TOKEN_ENABLED='false', PYTHONPATH=str(self.cwd),
                        PYTHON_DOTENV_DISABLED='1', HF_HUB_CACHE=str(self.cwd / 'hf'),
                        MODELSCOPE_CACHE=str(self.cwd / 'ms'), YT_DLP_PROXY='')

    def fake_tool(self, version):
        self.tool.write_text(f'''#!{sys.executable}
import sys
from pathlib import Path
with open({str(self.log)!r}, 'a', encoding='utf-8') as log:
    log.write(repr(sys.argv[1:]) + '\\n')
if sys.argv[1:] == ['--version']:
    print({version!r})
else:
    assert '--simulate' in sys.argv
    print('{{"id":"fixture", "title":"本地测试素材"}}')
''', encoding='utf-8')
        self.tool.chmod(0o755)

    def invoke(self, *args, status=0, machine=True, legacy=False):
        entry = ROOT / ('scripts/download_video.py' if legacy else 'ytd')
        command = [sys.executable, entry, *args, *(['--json'] if machine else [])]
        result = subprocess.run(command, cwd=self.cwd, env=self.env, capture_output=True,
                                encoding='utf-8', stdin=subprocess.DEVNULL, timeout=15)
        self.assertEqual(result.returncode, status, result.stderr + result.stdout)
        if not machine:
            return result
        response = json.loads(result.stdout)
        self.assertEqual(response['ok'], status == 0)
        return response['data' if status == 0 else 'error']

    def test_doctor_only_warns_after_90_days(self):
        today = date.today()
        for age, old in ((90, False), (91, True)):
            with self.subTest(age=age):
                self.fake_tool((today - timedelta(days=age)).strftime('%Y.%m.%d'))
                data = self.invoke('doctor')['checks']['yt-dlp']
                self.assertTrue(data['available'])
                self.assertEqual(data['age_days'], age)
                self.assertIs(data['outdated'], old)
                human = self.invoke('doctor', machine=False).stdout
                self.assertEqual('超过 90 天' in human, old)
        self.fake_tool('2026.02.31')
        data = self.invoke('doctor')['checks']['yt-dlp']
        self.assertIsNone(data['age_days'])
        self.assertFalse(data['outdated'])
        self.assertNotIn('outdated', self.invoke('setup')['checks']['yt-dlp'])

    def test_business_commands_do_not_probe_version(self):
        self.fake_tool('2020.01.01')
        url = 'https://example.invalid/video.mp4'
        self.assertEqual(self.invoke('info', url)['id'], 'fixture')
        self.assertIn('--no-update', self.log.read_text(encoding='utf-8'))
        result = self.invoke(url, '--info-only', legacy=True, machine=False)
        self.assertEqual(json.loads(result.stdout)['id'], 'fixture')
        self.assertNotIn('--version', self.log.read_text(encoding='utf-8'))
        self.assertNotIn('超过 90 天', result.stderr)

    def test_source_upgrade_never_changes_system_downloader(self):
        self.fake_tool('2025.01.01')
        for flags in ((), ('--yes',)):
            report = self.invoke('upgrade-ytdlp', *flags)
            self.assertEqual(report['source'], 'system')
            self.assertEqual(report['path'], str(self.tool))
            self.assertFalse(report['updated'])
            self.assertIn('原安装方式', report['message'])
        self.assertFalse(self.log.exists())
        self.tool.unlink()
        self.assertEqual(self.invoke('upgrade-ytdlp', status=3)['code'], 'MISSING_DEPENDENCY')


@unittest.skipUnless(sys.platform.startswith('linux'), 'Linux 自管下载工具升级')
class ManagedMaintenanceTests(unittest.TestCase):
    CURRENT = '2026.09.20'
    LATEST = '2026.12.12'

    @staticmethod
    def binary(version):
        return f'#!{sys.executable}\nprint({version!r})\n'.encode()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name) / '用户数据'
        self.tool = self.data / 'runtime/yt_dlp' / self.CURRENT / 'yt-dlp'
        self.tool.parent.mkdir(parents=True)
        self.original = self.binary(self.CURRENT)
        self.tool.write_bytes(self.original)
        self.tool.chmod(0o755)
        self.marker = self.tool.with_name(maintenance.MANAGED_MARKER)
        self.payload = self.binary(self.LATEST)
        self.asset = {'name': 'yt-dlp_linux',
                      'browser_download_url': f'{maintenance.OFFICIAL_DOWNLOAD}{self.LATEST}/yt-dlp_linux',
                      'digest': 'sha256:' + hashlib.sha256(self.payload).hexdigest()}
        self.release = {'tag_name': self.LATEST, 'assets': [self.asset]}
        self.pin = {'version': self.CURRENT, 'entry': 'yt-dlp',
                    'sha256': hashlib.sha256(self.original).hexdigest()}
        self.recorded_path = self.tool
        self.requests = []

    def mock_open(self, request, timeout):
        url = request if isinstance(request, str) else request.full_url
        self.requests.append(url)
        self.assertGreater(timeout, 0)
        if url == maintenance.OFFICIAL_RELEASE:
            return io.BytesIO(json.dumps(self.release).encode())
        if url == self.asset['browser_download_url']:
            return io.BytesIO(self.payload)
        self.fail(f'未预期访问 {url}')

    def upgrade(self, *, yes=False, machine=True):
        with patch.object(maintenance.urllib.request, 'build_opener') as opener:
            opener.return_value.open.side_effect = self.mock_open
            return maintenance.upgrade_native(lambda: str(self.recorded_path), self.data, self.pin, yes=yes,
                                              machine=machine, download=download, redirect=HttpsRedirect)

    def assert_unchanged(self):
        self.assertEqual(self.tool.read_bytes(), self.original)
        self.assertFalse(self.marker.exists())
        self.assertFalse(list(self.tool.parent.glob('.upgrade-*')))

    def test_json_preview_and_noninteractive_or_declined_do_not_contact_upstream(self):
        class Console(io.StringIO):
            def isatty(self):
                return True

        for machine, input_stream in ((True, Console('y\n')), (False, Console('n\n')),
                                      (False, io.StringIO('y\n'))):
            with self.subTest(machine=machine, input_stream=input_stream), \
                    patch.object(sys, 'stdin', input_stream), redirect_stderr(io.StringIO()):
                report = self.upgrade(machine=machine)
                self.assertEqual(report['source'], 'managed')
                self.assertFalse(report['updated'])
                self.assertFalse(report['confirmed'])
        self.assertEqual(self.requests, [])
        self.assertFalse((self.data / '.setup.lock').exists())
        self.assert_unchanged()

    def test_verified_confirmed_upgrade_keeps_configured_path_and_marks_legacy_install(self):
        class Console(io.StringIO):
            def isatty(self):
                return True

        with patch.object(sys, 'stdin', Console('yes\n')), redirect_stderr(io.StringIO()) as prompt:
            report = self.upgrade(machine=False)
        self.assertIn('[y/N]', prompt.getvalue())
        self.assertEqual(self.requests, [maintenance.OFFICIAL_RELEASE, self.asset['browser_download_url']])
        self.assertEqual(report['current'], self.CURRENT)
        self.assertEqual(report['latest'], self.LATEST)
        self.assertEqual(report['path'], str(self.tool))
        self.assertTrue(report['updated'])
        self.assertTrue(report['confirmed'])
        self.assertEqual(self.tool.read_bytes(), self.payload)
        self.assertEqual(self.marker.read_text(encoding='utf-8'), maintenance.MARKER_TEXT)
        self.requests.clear()
        report = self.upgrade(yes=True)
        self.assertFalse(report['updated'])
        self.assertEqual(report['current'], self.LATEST)
        self.assertEqual(self.requests, [maintenance.OFFICIAL_RELEASE])

    def test_tampered_file_bad_version_or_missing_checksum_keep_original(self):
        version_mismatch = self.binary('2026.12.13')
        for payload, digest, message in ((b'tampered', self.asset['digest'], 'SHA-256'),
                                         (version_mismatch, 'sha256:' + hashlib.sha256(version_mismatch).hexdigest(),
                                          '版本与发布信息不一致'),
                                         (self.payload, None, 'SHA-256')):
            with self.subTest(message=message):
                self.payload = payload
                self.asset['digest'] = digest
                with self.assertRaisesRegex(RuntimeError, message):
                    self.upgrade(yes=True)
                self.assert_unchanged()

    def test_replace_failure_preserves_original_and_clears_legacy_marker(self):
        with patch.object(Path, 'replace', side_effect=PermissionError('fixture denied')), \
                self.assertRaises(PermissionError):
            self.upgrade(yes=True)
        self.assert_unchanged()

    def test_source_unknown_and_symlink_never_contact_upstream(self):
        outside = self.data / 'system-yt-dlp'
        outside.write_bytes(self.original)
        self.recorded_path = outside
        self.assertEqual(self.upgrade(yes=True)['source'], 'system')
        self.recorded_path = self.tool
        self.pin['sha256'] = '0' * 64
        self.assertEqual(self.upgrade(yes=True)['source'], 'unknown')
        self.tool.unlink()
        self.tool.symlink_to(outside)
        self.marker.write_text(maintenance.MARKER_TEXT, encoding='utf-8')
        self.assertEqual(self.upgrade(yes=True)['source'], 'unknown')
        self.assertEqual(outside.read_bytes(), self.original)
        self.assertTrue(self.tool.is_symlink())
        self.assertEqual(self.requests, [])

    def test_setup_lock_prevents_upgrade(self):
        with maintenance.maintenance_lock(self.data):
            with self.assertRaisesRegex(RuntimeError, '已有 ytd setup'):
                self.upgrade(yes=True)
        self.assertEqual(self.requests, [])
        self.assert_unchanged()


if __name__ == '__main__':
    unittest.main()
