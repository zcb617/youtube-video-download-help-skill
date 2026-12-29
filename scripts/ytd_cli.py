"""ytd 命令行适配层：校验输入、调用原有脚本、统一输出协议。"""
import argparse
import contextlib
import io
import json
import math
import os
from pathlib import Path
import re
import sys

from utils import classify_youtube_url, time_to_seconds
from ytd_deps import DependencyError, doctor, ffmpeg_path, local_model, setup
from ytd_version import product_version, version_info
from whisper_cache import MODEL_SIZES, MODEL_SOURCES


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, allow_abbrev=False, **kwargs)
        self.add_argument('--json', action='store_true', default=argparse.SUPPRESS,
                          help='只向标准输出写入一个 JSON 对象')

    def error(self, message):
        raise ValueError(f'{self.prog}: {message}')


def timestamp(value):
    if re.fullmatch(r'(?:(?:\d+:)?[0-5]\d:[0-5]\d|\d+)(?:\.\d+)?', value):
        seconds = time_to_seconds(value)
        if math.isfinite(seconds):
            return seconds
    raise argparse.ArgumentTypeError('请使用非负秒数或 HH:MM:SS')


def build_parser():
    root = Parser(prog='ytd', description='查询、下载、剪辑视频并处理字幕')
    root.add_argument('--version', action='version', version=f'ytd {product_version()}')
    commands = root.add_subparsers(dest='command', required=True)

    def command(group, name, help_text, handler):
        parser = group.add_parser(name, help=help_text, description=help_text)
        parser.set_defaults(handler=handler)
        return parser

    command(commands, 'version', '显示产品和接口版本、平台及打包信息', lambda a: version_info())

    p = command(commands, 'update', '检查并更新 ytd；源码版仅提示使用 Git',
                lambda a: {'distribution': 'source', 'updated': False, 'message': '源码版请在项目目录执行 git pull 更新。'})
    mode = p.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true', help='只检查版本，不安装')
    mode.add_argument('--yes', action='store_true', help='有新版时跳过 ytd 确认并安装')

    def model_options(parser):
        group = parser.add_mutually_exclusive_group()
        group.add_argument('-m', '--model', choices=MODEL_SIZES, help='默认读取 WHISPER_MODEL，否则使用 large')
        group.add_argument('--model-path', type=Path, help='只使用指定的本地 faster-whisper 模型目录')

    def transcription_options(parser):
        model_options(parser)
        parser.add_argument('-l', '--language', help='识别语言，如 zh、en 或 auto')
        parser.add_argument('--cpu', action='store_true', help='强制使用 CPU')

    for name, desc in [('info', '查询单个视频'), ('list', '枚举 YouTube 频道或播放列表'),
                       ('download', '下载视频，按调用者选择获取字幕或转写')]:
        p = command(commands, name, desc, remote)
        p.add_argument('url', metavar='URL')
        if name == 'list':
            p.add_argument('--limit', type=int, default=10, help='最多列出多少条（默认 10）')
        else:
            p.add_argument('--no-po-token', action='store_true', help='不连接验证服务')
        if name == 'download':
            p.add_argument('-o', '--output', type=Path, default=Path('.'), help='输出目录（默认当前目录）')
            mode = p.add_mutually_exclusive_group()
            mode.add_argument('--auto-transcribe', dest='auto_transcribe', action='store_true',
                              help='缺字幕时转写，本地缺少模型时自动下载')
            mode.add_argument('--no-transcribe', '--no-auto-transcribe', dest='auto_transcribe',
                              action='store_false', help='获取现有字幕，不转写（默认，受 AUTO_TRANSCRIBE 控制）')
            mode.add_argument('--no-subtitles', action='store_true', help='只下载视频，不获取或生成字幕')
            p.set_defaults(auto_transcribe=None)
            options = p.add_argument_group('自动转写选项')
            transcription_options(options)
            options.add_argument('--local-only', action='store_true', help='仅用已缓存的模型，缺失时报错')
            options.add_argument('--source', choices=MODEL_SOURCES, help='本地无可用模型时的下载源，默认 huggingface')

    def output(parser):
        parser.add_argument('-o', '--output', type=Path, required=True, help='输出文件')

    def interval(parser):
        parser.add_argument('--start', type=timestamp, required=True, help='起点（秒或 HH:MM:SS）')
        parser.add_argument('--end', type=timestamp, required=True, help='终点（秒或 HH:MM:SS）')
        output(parser)

    p = command(commands, 'clip', '剪辑视频片段', clip)
    p.add_argument('input', type=Path, metavar='VIDEO')
    interval(p)
    subtitles = commands.add_parser('subtitle', help='提取、合并或烧录字幕').add_subparsers(
        dest='action', required=True)
    p = command(subtitles, 'extract', '从 VTT 提取片段并将时间归零，输出 SRT', extract)
    p.add_argument('input', type=Path, metavar='VTT')
    interval(p)
    p = command(subtitles, 'merge', '按顺序合并两份 SRT，原文在上', merge)
    p.add_argument('input', type=Path, metavar='ORIGINAL')
    p.add_argument('second', type=Path, metavar='TRANSLATION')
    output(p)
    p = command(subtitles, 'burn', '将 SRT 字幕烧录到视频，输出 MP4', burn)
    p.add_argument('input', type=Path, metavar='VIDEO')
    p.add_argument('second', type=Path, metavar='SRT')
    output(p)
    p = command(commands, 'transcribe', '使用本地语音模型转写为 VTT', transcribe)
    p.add_argument('input', type=Path, metavar='MEDIA')
    p.add_argument('-o', '--output', type=Path, help='默认在输入文件旁生成同名 .vtt')
    transcription_options(p)
    p = command(commands, 'doctor', '检查各项功能是否可用，不安装依赖',
                lambda a: doctor(selected_model(a)))
    model_options(p)
    p = command(commands, 'setup', '预览缺失项和安装计划，只有 --yes 才执行',
                run_setup)
    p.add_argument('--model', choices=MODEL_SIZES, help='额外准备语音识别组件和指定模型')
    p.add_argument('--source', choices=MODEL_SOURCES, help='本地无可用模型时的下载源，默认 huggingface')
    p.add_argument('--yes', action='store_true', help='确认安装计划，不交互')
    return root


def selected_model(args):
    if args.model_path:
        return str(args.model_path.expanduser().resolve())
    return args.model or os.getenv('WHISPER_MODEL', 'large')


def run_setup(args):
    if args.source and not args.model:
        raise ValueError('--source 需要指定 --model')
    return setup(args.model, args.yes, args.source or 'huggingface')


def validate_download_options(args):
    if args.no_subtitles:
        args.auto_transcribe = False
    elif args.auto_transcribe is None:
        value = os.getenv('AUTO_TRANSCRIBE', 'false').strip().lower()
        if value not in ('true', 'false'):
            raise ValueError('AUTO_TRANSCRIBE 必须为 true 或 false')
        args.auto_transcribe = value == 'true'
    if not args.auto_transcribe and (args.model or args.model_path or args.source or
                                     args.language is not None or args.cpu or args.local_only):
        raise ValueError('模型、下载源、语言及转写选项需要启用 --auto-transcribe')
    if args.source and (args.local_only or args.model_path):
        raise ValueError('--source 不能与 --local-only 或 --model-path 一起使用')
    if args.language is not None and not re.fullmatch(r'auto|[a-z]{2,3}', args.language, re.I):
        raise ValueError('--language 需要语言代码或 auto')


def remote(args):
    import download_video as backend
    url = args.url.strip()
    if args.command == 'list':
        if not backend.is_youtube_url(url) or classify_youtube_url(url) not in ('channel', 'playlist'):
            raise ValueError('list 需要 YouTube 频道或播放列表网址')
        if args.limit < 1:
            raise ValueError('--limit 必须是正整数')
    else:
        backend.require_video_url(url)
    if args.command == 'download':
        validate_download_options(args)
    if args.command == 'list':
        return backend.enumerate_videos(url, args.limit, ignore_config=True)
    if args.command == 'info':
        return backend.fetch_video_info(url, no_po_token=args.no_po_token, ignore_config=True)

    def generate(video_path, output_dir):
        # 只有视频下载成功且没有现成字幕时，才检查转写依赖。
        model = selected_model(args)
        if args.local_only or args.model_path:
            model = str(local_model(model))
        path = backend.generate_subtitle_with_whisper(
            video_path, output_dir, model=model, language=args.language,
            cpu=args.cpu or os.getenv('WHISPER_FORCE_CPU', '').lower() == 'true',
            local_only=bool(args.local_only or args.model_path), allow_install=False,
            source=args.source or 'huggingface',
        )
        if not path:
            raise RuntimeError(f'模型 {model} 准备或转写失败，视频已保存：{video_path}')
        return path

    return backend.download_video(url, args.output.resolve(), no_po_token=args.no_po_token,
                                  ignore_config=True, auto_transcribe=args.auto_transcribe,
                                  download_subtitles=not args.no_subtitles, transcriber=generate)


def clip(args):
    from clip_video import clip_video
    path = clip_video(args.input, args.start, args.end, args.output, ffmpeg_path())
    return {'video_path': path}


def extract(args):
    from extract_subtitle_clip import extract_subtitle_clip
    args.output.parent.mkdir(parents=True, exist_ok=True)
    cues = extract_subtitle_clip(args.input, args.start, args.end, args.output)
    return {'subtitle_path': str(args.output), 'count': len(cues)}


def merge(args):
    from merge_bilingual_subtitles import merge_bilingual_subtitles
    args.output.parent.mkdir(parents=True, exist_ok=True)
    merge_bilingual_subtitles(args.input, args.second, args.output)
    return {'subtitle_path': str(args.output)}


def burn(args):
    from burn_subtitles import burn_subtitles
    path = burn_subtitles(args.input, args.second, args.output, ffmpeg_path())
    return {'video_path': path}


def transcribe(args):
    import whisper_gpu
    model = selected_model(args)
    language = args.language or os.getenv('WHISPER_LANGUAGE', 'auto')
    directory = local_model(model)
    if args.cpu or os.getenv('WHISPER_FORCE_CPU', '').lower() == 'true':
        device, index = 'cpu', -1
    else:
        device, index = whisper_gpu.select_best_gpu(min_memory_mb=int(os.getenv('WHISPER_MIN_MEMORY', '4096')))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if not whisper_gpu.transcribe(str(args.input), str(args.output), device, index,
                                  str(directory), language, local_only=True, raise_errors=True):
        raise RuntimeError('语音转写失败，详见标准错误')
    return {'subtitle_path': str(args.output), 'model': model, 'device': device}


def execute(args):
    if args.command in ('version', 'update'):
        return args.handler(args)
    dotenv = Path(__file__).resolve().parents[1] / '.env'
    if os.getenv('PYTHON_DOTENV_DISABLED') != '1' and dotenv.is_file():
        try:
            from dotenv import load_dotenv
        except ImportError:
            pass  # 无须加载 .env 的本地操作仍可运行。
        else:
            load_dotenv(dotenv)
    if hasattr(args, 'start') and args.start >= args.end:
        raise ValueError('--end 必须大于 --start')
    if hasattr(args, 'input'):
        args.output = (args.output or args.input.with_suffix('.vtt')).resolve()
        if args.output.is_dir():
            raise ValueError('-o 必须是文件路径')
        for path in (args.input, getattr(args, 'second', None)):
            if path is not None:
                if not path.is_file():
                    raise ValueError(f'找不到输入文件：{path}')
                if args.output.exists() and args.output.samefile(path):
                    raise ValueError('输出不能覆盖输入文件')
    return args.handler(args)


def display(data):
    if 'message' in data:
        print(data['message'])
    elif 'api_version' in data:
        print(f"ytd {data['version']}")
        for key, label in [('api_version', '接口版本'), ('revision', '打包修订'),
                           ('platform', '目标系统'), ('arch', '处理器架构'), ('distribution', '分发方式'),
                           ('commit', '代码提交')]:
            value = data[key]
            print(f"{label}：{value if value is not None else '未知'}")
    elif 'checks' in data:
        for name, item in data['checks'].items():
            state = '可用' if item['available'] else '不可用'
            print(f"{name}: {state} {item['version'] or ''} {item['hint']}".rstrip())
            if name == 'model' and item.get('path'):
                print(f"模型来源：{item['source']}，目录：{item['path']}")
        print('可用命令：' + '、'.join(k for k, v in data['features'].items() if v))
        if 'plan' in data:
            plan = data['plan']
            items = list(plan['packages'])
            if plan['model']:
                items.append(f"{plan['model']}（{plan['source']}）")
            if items:
                print(('已准备：' if data['confirmed'] else '待准备（加 --yes 确认）：') + '、'.join(items))
            else:
                print('没有需要自动安装的项目。')
    elif 'entries' in data:
        print(f"共 {data['count']} 条视频")
        for n, entry in enumerate(data['entries'], 1):
            print(f"{n}. {entry['title']}  {entry['url']}")
    elif 'video_path' in data or 'subtitle_path' in data:
        if 'video_path' in data:
            print('视频：' + data['video_path'])
        if 'subtitle_path' in data:
            print('字幕：' + (data['subtitle_path'] or '无'))
    else:
        print(data['title'] or data['id'])
        for key, label in [('channel', '频道'), ('duration', '时长（秒）'), ('webpage_url', '网址')]:
            if data.get(key) is not None:
                print(f'{label}：{data[key]}')


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    machine = '--json' in argv
    try:
        # argparse 的帮助和版本也遵守单份 JSON 的约定。
        buffer = io.StringIO()
        try:
            with contextlib.redirect_stdout(buffer):
                args = build_parser().parse_args(argv)
        except SystemExit as exc:
            if exc.code != 0:
                raise
            if not machine:
                print(buffer.getvalue(), end='')
                return 0
            data = {'text': buffer.getvalue().rstrip()}
        else:
            with contextlib.redirect_stdout(sys.stderr):
                data = execute(args)
        if machine:
            print(json.dumps({'ok': True, 'data': data}, ensure_ascii=False, allow_nan=False))
        else:
            display(data)
        return 0
    except Exception as exc:
        if isinstance(exc, (DependencyError, ImportError)):
            status, code = 3, 'MISSING_DEPENDENCY'
        elif isinstance(exc, ValueError):
            status, code = 2, 'INVALID_ARGUMENT'
        else:
            status, code = 1, 'EXECUTION_FAILED'
        message = str(exc)
        if isinstance(exc, ModuleNotFoundError) and exc.name == 'dotenv':
            message = '缺少 python-dotenv，请运行 ytd setup'
        if machine:
            print(json.dumps({'ok': False, 'error': {'code': code, 'message': message}}, ensure_ascii=False))
        else:
            print(f'错误：{message}', file=sys.stderr)
        return status


if __name__ == '__main__':
    sys.exit(main())
