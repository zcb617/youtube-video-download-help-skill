"""维护 VERSION、检查发布条件、为各平台生成打包信息。不提交、不打标签、不发布。"""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import ytd_version as versions

DISTRIBUTIONS = {'linux': ('deb', 'tar.gz'), 'windows': ('zip',), 'macos': ('tar.gz', 'homebrew')}
ARCHES = ('amd64', 'arm64')


def bump(version, part):
    core, _, _ = versions.parse_version(version)
    index = ('major', 'minor', 'patch').index(part)
    numbers = list(core)
    numbers[index] += 1
    numbers[index + 1:] = [0] * (2 - index)
    result = '.'.join(map(str, numbers))
    versions.parse_version(result)
    return result


def package_info(version, system, arch, distribution, revision, commit, *, development=False):
    core, channel, serial = versions.parse_version(version)
    if distribution not in DISTRIBUTIONS.get(system, ()) or arch not in ARCHES:
        raise ValueError('不支持的系统、架构或分发方式组合')
    if type(revision) is not int or not 1 <= revision <= 99:
        raise ValueError('打包修订号必须在 1～99 之间')
    info = dict(name='ytd', version=version, revision=revision, channel=channel,
                platform=system, arch=arch, distribution=distribution, commit=commit,
                api_version=versions.API_VERSION)
    if development:
        if system != 'linux':
            raise ValueError('开发试包暂只支持 Linux')
        info['development'] = True
    if distribution == 'deb':
        info['deb_version'] = version.replace('-', '~') + f'-{revision}' + ('~dev' if development else '')
        info['filename'] = f"ytd_{info['deb_version']}_{arch}.deb"
    else:
        extension = 'tar.gz' if distribution == 'homebrew' else distribution
        suffix = 'homebrew-' if distribution == 'homebrew' else ''
        marker = '-dev' if development else ''
        info['filename'] = f'ytd-{version}-r{revision}-{system}-{suffix}{arch}{marker}.{extension}'
    if system == 'windows':
        # Windows 的每一段最多 65535，第四段按渠道、预发布序号、修订号递增。
        base = {'alpha': 0, 'beta': 10000, 'rc': 20000, 'stable': 30000}[channel]
        info['windows_file_version'] = '.'.join(map(str, (*core, base + serial * 100 + revision)))
    if distribution == 'homebrew':
        info['homebrew_revision'] = revision - 1
    return info


def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT, text=True, timeout=10).strip()


def check(version, release):
    def cli(*args):
        return subprocess.check_output([sys.executable, str(ROOT / 'ytd'), *args], cwd=ROOT,
                                        encoding='utf-8', timeout=10).strip()

    sys.path.insert(0, str(ROOT))
    import scripts
    data = json.loads(cli('version', '--json'))['data']
    if (cli('--version') != f'ytd {version}' or scripts.__version__ != version
            or data['version'] != version or data['api_version'] != versions.API_VERSION
            or data['distribution'] != 'source'):
        raise ValueError('VERSION、Python 包或 CLI 版本不一致')
    commit = versions.source_commit()
    expected = f'v{version}'
    tags = git('tag', '--points-at', 'HEAD', '--list', 'v[0-9]*').splitlines() if commit else []
    if tags and tags != [expected]:
        raise ValueError(f'当前提交的版本标签 {tags} 与 {expected} 不一致')
    if release:
        if not commit or not tags:
            raise ValueError(f'发布需要 Git 仓库且当前提交必须带有标签 {expected}')
        if git('status', '--porcelain', '--untracked-files=all'):
            raise ValueError('发布必须使用干净的工作区')
        log = (ROOT / 'CHANGELOG.md').read_text(encoding='utf-8')
        if not re.search(rf'^## \[{re.escape(version)}\] - [0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}$', log, re.M):
            raise ValueError(f'CHANGELOG.md 缺少 ## [{version}] - YYYY-MM-DD 记录')
    return commit


def write_metadata(system, arch, distribution, revision, *, development=False):
    version = versions.source_version()
    commit = check(version, release=not development)
    info = package_info(version, system, arch, distribution, revision, commit, development=development)
    folder = 'dev-metadata' if development else 'metadata'
    path = ROOT / 'build' / folder / info['filename'] / versions.BUILD_INFO.name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(info, indent=2) + '\n', encoding='utf-8')
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('version', help='显示当前产品版本')
    p = commands.add_parser('bump', help='只修改 VERSION，不提交、不创建标签')
    p.add_argument('part', choices=('major', 'minor', 'patch'))
    p = commands.add_parser('check', help='检查版本一致性')
    p.add_argument('--release', action='store_true', help='强制检查 Git 标签、工作区和更新记录')
    p = commands.add_parser('metadata', help='严格检查后在 build/ 下生成打包信息')
    p.add_argument('--platform', choices=DISTRIBUTIONS, required=True)
    p.add_argument('--arch', choices=ARCHES, required=True)
    p.add_argument('--distribution', required=True)
    p.add_argument('--revision', type=int, required=True)
    args = parser.parse_args()
    version = versions.source_version()
    if args.command == 'version':
        print(version)
    elif args.command == 'bump':
        result = bump(version, args.part)
        (ROOT / 'VERSION').write_text(result + '\n', encoding='utf-8')
        print(f'{version} -> {result}')
    elif args.command == 'check':
        check(version, args.release)
        print(f'ytd {version} 版本检查通过' + ('（发布）' if args.release else '（开发）'))
    elif args.command == 'metadata':
        print(write_metadata(args.platform, args.arch, args.distribution, args.revision))


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        sys.exit(f'错误：{exc}')
