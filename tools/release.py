"""维护 VERSION、检查版本一致性、为各平台生成打包信息。"""
import argparse
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import ytd_version as versions

DISTRIBUTIONS = {'linux': ('deb', 'tar.gz'), 'windows': ('zip',), 'macos': ('tar.gz', 'homebrew')}
ARCHES = ('amd64', 'arm64')


def bump(version, part):
    core = versions.parse_version(version)
    index = ('major', 'minor', 'patch').index(part)
    numbers = list(core)
    numbers[index] += 1
    numbers[index + 1:] = [0] * (2 - index)
    result = '.'.join(map(str, numbers))
    versions.parse_version(result)
    return result


def package_info(version, system, arch, distribution, revision, commit):
    versions.parse_version(version)
    if distribution not in DISTRIBUTIONS.get(system, ()) or arch not in ARCHES:
        raise ValueError('不支持的系统、架构或分发方式组合')
    if type(revision) is not int or not 1 <= revision <= 99:
        raise ValueError('打包修订号必须在 1～99 之间')
    info = dict(name='ytd', version=version, revision=revision,
                platform=system, arch=arch, distribution=distribution, commit=commit,
                api_version=versions.API_VERSION)
    if distribution == 'deb':
        info['deb_version'] = f'{version}-{revision}'
        info['filename'] = f"ytd_{info['deb_version']}_{arch}.deb"
    else:
        extension = 'tar.gz' if distribution == 'homebrew' else distribution
        suffix = 'homebrew-' if distribution == 'homebrew' else ''
        info['filename'] = f'ytd-{version}-r{revision}-{system}-{suffix}{arch}.{extension}'
    if system == 'windows':
        info['windows_file_version'] = f'{version}.{revision}'
    if distribution == 'homebrew':
        info['homebrew_revision'] = revision - 1
    return info


def check(version):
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


def write_metadata(system, arch, distribution, revision):
    info = package_info(versions.source_version(), system, arch, distribution, revision, versions.source_commit())
    path = ROOT / 'build' / 'metadata' / info['filename'] / versions.BUILD_INFO.name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(info, indent=2) + '\n', encoding='utf-8')
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('version', help='显示当前产品版本')
    p = commands.add_parser('bump', help='只修改 VERSION，不提交、不创建标签')
    p.add_argument('part', choices=('major', 'minor', 'patch'))
    commands.add_parser('check', help='检查版本一致性')
    p = commands.add_parser('metadata', help='在 build/ 下生成打包信息')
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
        check(version)
        print(f'ytd {version} 版本检查通过')
    elif args.command == 'metadata':
        print(write_metadata(args.platform, args.arch, args.distribution, args.revision))


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        sys.exit(f'错误：{exc}')
