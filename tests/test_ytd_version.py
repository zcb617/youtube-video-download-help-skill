"""检查版本规则，在临时目录生成打包信息，不修改项目版本。"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import scripts
from scripts import ytd_version as versions
from tools.release import bump, package_info


class VersionTests(unittest.TestCase):
    def test_source_version(self):
        version = (ROOT / 'VERSION').read_text(encoding='utf-8').strip()
        self.assertEqual(scripts.__version__, version)
        with tempfile.TemporaryDirectory() as cwd:
            def invoke(*args):
                return subprocess.check_output([sys.executable, str(ROOT / 'ytd'), *args],
                                               cwd=cwd, encoding='utf-8').strip()
            self.assertEqual(invoke('--version'), 'ytd ' + version)
            self.assertEqual(json.loads(invoke('--version', '--json'))['data'], {'text': 'ytd ' + version})
            self.assertIn('ytd ' + version, invoke('version'))
            self.assertNotIn('发布渠道', invoke('version'))
            self.assertNotIn('channel', versions.version_info())
            self.assertEqual(json.loads(invoke('--json', 'version')), {'ok': True, 'data': versions.version_info()})

    def test_platform_names_and_missing_git(self):
        for system, machine, target, arch in [('Darwin', 'arm64', 'macos', 'arm64'),
                                               ('Windows', 'AMD64', 'windows', 'amd64'),
                                               ('Linux', 'aarch64', 'linux', 'arm64'),
                                               ('Linux', 'x86_64', 'linux', 'amd64')]:
            with patch('platform.system', return_value=system), patch('platform.machine', return_value=machine), \
                 patch('subprocess.check_output', side_effect=FileNotFoundError):
                info = versions.version_info()
            self.assertEqual((info['platform'], info['arch']), (target, arch))
            self.assertEqual((info['distribution'], info['revision'], info['commit']), ('source', 0, None))
            self.assertEqual(info['api_version'], 1)

    def test_format_and_bump(self):
        for version in ['1.2', 'v1.2.3', '01.2.3', '1.2.3-dev', '1.2.3+build', '1.2.3-rc.1',
                        '1.2.3-alpha.1', '1.2.3-beta.1', '65536.1.0', '1.2.3\n', '1.2.3 ']:
            with self.subTest(version=version), self.assertRaises(ValueError):
                versions.parse_version(version)
        self.assertEqual(bump('1.2.3', 'patch'), '1.2.4')
        self.assertEqual(bump('1.2.3', 'minor'), '1.3.0')
        self.assertEqual(bump('1.2.3', 'major'), '2.0.0')
        with self.assertRaises(ValueError):
            bump('1.2.65535', 'patch')

    def test_packaging(self):
        def info(system, distribution, revision=1):
            return package_info('1.2.3', system, 'arm64', distribution, revision, 'abc')
        self.assertEqual(info('linux', 'deb', 3)['filename'], 'ytd_1.2.3-3_arm64.deb')
        self.assertEqual(info('linux', 'tar.gz')['filename'], 'ytd-1.2.3-r1-linux-arm64.tar.gz')
        self.assertEqual(info('windows', 'zip')['filename'], 'ytd-1.2.3-r1-windows-arm64.zip')
        self.assertEqual(info('macos', 'tar.gz')['filename'], 'ytd-1.2.3-r1-macos-arm64.tar.gz')
        self.assertEqual(info('macos', 'homebrew', 2)['homebrew_revision'], 1)
        for args in [('macos', 'deb'), ('windows', 'zip', 100), ('linux', 'deb', 0)]:
            with self.assertRaises(ValueError):
                info(*args)

    def test_windows_and_debian_upgrade_order(self):
        previous = None
        for value in ('1.2.3', '1.2.4', '1.10.0', '2.0.0'):
            for revision in (1, 99):
                win = package_info(value, 'windows', 'amd64', 'zip', revision, 'abc')['windows_file_version']
                deb = package_info(value, 'linux', 'amd64', 'deb', revision, 'abc')['deb_version']
                numbers = tuple(map(int, win.split('.')))
                self.assertEqual(len(numbers), 4)
                self.assertLessEqual(max(numbers), 65535)
                if previous:
                    self.assertLess(previous[0], numbers)
                    if shutil.which('dpkg'):
                        subprocess.run(['dpkg', '--compare-versions', previous[1], 'lt', deb], check=True)
                previous = numbers, deb


class MetadataTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        shutil.copytree(ROOT / 'scripts', self.root / 'scripts', ignore=shutil.ignore_patterns('__pycache__'))
        (self.root / 'tools').mkdir()
        for name in ('ytd', '.gitignore', 'tools/release.py'):
            shutil.copy(ROOT / name, self.root / name)
        (self.root / 'VERSION').write_text('1.2.3\n', encoding='utf-8')

    def release(self, *args):
        return subprocess.check_output([sys.executable, 'tools/release.py', *args], cwd=self.root,
                                       env=dict(os.environ, PYTHONUTF8='1'), encoding='utf-8').strip()

    def metadata(self):
        path = self.release('metadata', '--platform', 'windows', '--arch', 'amd64',
                            '--distribution', 'zip', '--revision', '2')
        return Path(path)

    @unittest.skipUnless(shutil.which('git'), '需要 Git 模拟已有标签和未提交的改动')
    def test_git_state_does_not_control_packaging(self):
        def git(*args):
            subprocess.run(['git', *args], cwd=self.root, check=True)

        git('init', '-q')
        git('add', '.')
        git('-c', 'user.name=Test', '-c', 'user.email=test@example.org', '-c', 'commit.gpgsign=false',
            'commit', '-qm', 'test')
        path = self.metadata()
        git('tag', 'v1.2.3')
        self.release('bump', 'minor')
        self.release('check')
        updated = self.metadata()
        self.assertNotEqual(updated, path)
        self.assertEqual(updated.parent.name, 'ytd-1.3.0-r2-windows-amd64.zip')
        self.assertEqual(subprocess.check_output(['git', 'diff', '--name-only'], cwd=self.root).strip(), b'VERSION')

    def test_snapshot_without_git_or_changelog(self):
        path = self.metadata()
        info = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(info['windows_file_version'], '1.2.3.2')
        self.assertNotIn('channel', info)
        self.assertNotIn('development', info)
        self.assertIsNone(info['commit'])
        (self.root / 'VERSION').unlink()
        shutil.copy(path, self.root / 'scripts')
        env = dict(os.environ, PATH='')
        result = subprocess.check_output([sys.executable, 'ytd', 'version', '--json'], cwd=self.root,
                                         env=env, text=True)
        self.assertEqual(json.loads(result)['data'], info)
        brief = subprocess.check_output([sys.executable, 'ytd', '--version'], cwd=self.root, env=env, text=True)
        self.assertEqual(brief.strip(), 'ytd 1.2.3')
