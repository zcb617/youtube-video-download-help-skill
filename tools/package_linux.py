"""构建 Linux amd64 安装版和解压版。默认只生成开发试包，不安装、不发布。"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tarfile
import tempfile

import release

ROOT = release.ROOT


def build(stage, work, snapshot, portable):
    build_dir = work / 'cmake'
    subprocess.run(['cmake', '-S', ROOT, '-B', build_dir, '-DCMAKE_BUILD_TYPE=Release',
                    '-DBUILD_TESTING=OFF', f'-DPython3_EXECUTABLE={sys.executable}',
                    f'-DYTD_BUILD_INFO={snapshot}', f'-DYTD_PORTABLE={"ON" if portable else "OFF"}'], check=True)
    subprocess.run(['cmake', '--build', build_dir, '--config', 'Release', '--parallel', '3'], check=True)
    subprocess.run(['cmake', '--install', build_dir, '--config', 'Release', '--strip',
                    '--prefix', stage if portable else stage / 'usr'], check=True)
    exe = stage / ('ytd' if portable else 'usr/bin/ytd')
    actual = subprocess.check_output([exe, 'version', '--json'], cwd=work, env={'PATH': ''})
    if json.loads(actual)['data'] != json.loads(snapshot.read_bytes()):
        raise ValueError('启动器与打包快照不一致')


def deb_dependencies(work):
    # 根据实际链接的库获取包名（含 t64 过渡包），不把构建机推算的版本写进 Depends。
    (work / 'debian/control').write_text('Source: ytd\n\nPackage: ytd\nArchitecture: amd64\n', encoding='utf-8')
    result = subprocess.check_output(['dpkg-shlibdeps', '-O', 'debian/ytd/usr/bin/ytd'], cwd=work, text=True)
    libraries = next((line.split('=', 1)[1] for line in result.splitlines() if line.startswith('shlibs:Depends=')), '')
    if not libraries:
        raise ValueError('无法生成启动器的系统库依赖')
    libraries = re.sub(r'\s*\([^()]*\)', '', libraries)
    # ffmpeg 包同时提供 ffprobe。兼容性由已有 setup 处理。
    return f'{libraries}, ca-certificates, python3, python3-dotenv, yt-dlp, ffmpeg, nodejs'


def make_deb(artifact, work, stage, info):
    depends = deb_dependencies(work)
    size = sum((p.stat().st_size + 1023) // 1024 if p.is_file() else 1 for p in stage.rglob('*'))
    control = stage / 'DEBIAN/control'
    control.parent.mkdir()
    control.write_text(f"""Package: {info['name']}
Version: {info['deb_version']}
Architecture: {info['arch']}
Section: video
Priority: optional
Maintainer: ytd maintainers <zcb617@users.noreply.github.com>
Homepage: https://github.com/zcb617/youtube-video-download-help-skill
Installed-Size: {size}
Depends: {depends}
Description: Command-line video download, clipping and subtitle tools
 Run ytd setup --yes as the invoking user to save tool paths before first use.
""", encoding='utf-8')
    subprocess.run(['dpkg-deb', '--root-owner-group', '--build', stage, artifact], check=True)


def make_tar(artifact, stage):
    def normalize(member):
        member.uid = member.gid = 0
        member.uname = member.gname = 'root'
        member.mode = 0o755 if member.isdir() or member.name.endswith('/ytd') else 0o644
        return member

    with tarfile.open(artifact, 'w:gz') as archive:
        archive.add(stage, arcname=stage.name, filter=normalize)


def package(work, snapshot):
    info = json.loads(snapshot.read_bytes())
    artifact = work / info['filename']
    portable = info['distribution'] == 'tar.gz'
    stage = work / (artifact.name.removesuffix('.tar.gz') if portable else 'debian/ytd')
    build(stage, work, snapshot, portable)
    if portable:
        make_tar(artifact, stage)
    else:
        make_deb(artifact, work, stage, info)
    return artifact


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--release', action='store_true', help='检查标签、工作区和更新记录，禁止覆盖正式包')
    parser.add_argument('--deb-revision', type=int, help='构建 deb，指定独立打包修订号')
    parser.add_argument('--tar-revision', type=int, help='构建 tar.gz，指定独立打包修订号')
    args = parser.parse_args()
    if sys.platform != 'linux' or platform.machine() != 'x86_64':
        parser.error('请在 Linux amd64 构建机上运行')
    targets = {'deb': args.deb_revision, 'tar.gz': args.tar_revision}
    if all(value is None for value in targets.values()):
        if args.release:
            parser.error('正式构建必须指定各目标的打包修订号')
        targets = dict.fromkeys(targets, 1)
    snapshots = [release.write_metadata('linux', 'amd64', kind, revision, development=not args.release)
                 for kind, revision in targets.items() if revision is not None]
    output = ROOT / ('dist/linux' if args.release else 'build/linux-dev')
    output.mkdir(parents=True, exist_ok=True)
    for snapshot in snapshots:
        if args.release and (output / snapshot.parent.name).exists():
            raise FileExistsError(f'禁止覆盖正式包：{snapshot.parent.name}')
    # 每个目标都重新生成原生资源，避免复用另一种包的内嵌版本或残留脚本。
    with tempfile.TemporaryDirectory(dir=output) as temp:
        artifacts = [package(Path(temp) / snapshot.parent.name, snapshot) for snapshot in snapshots]
        sums = output / 'SHA256SUMS'
        lines = sums.read_text(encoding='utf-8').splitlines() if sums.exists() else []
        for artifact in artifacts:
            dest = output / artifact.name
            digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
            if args.release:
                os.link(artifact, dest)  # 即使另一个构建抢先完成，也不能覆盖。
            else:
                artifact.replace(dest)
            lines = [line for line in lines if not line.endswith('  ' + dest.name)]
            lines.append(f'{digest}  {dest.name}')
            print(f'{dest} ({dest.stat().st_size} bytes)')
        pending = Path(temp) / sums.name
        pending.write_text('\n'.join(sorted(lines)) + '\n', encoding='utf-8')
        pending.replace(sums)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        sys.exit(f'错误：{exc}')
