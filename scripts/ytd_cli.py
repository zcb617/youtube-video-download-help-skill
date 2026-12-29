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


class HelpFormatter(argparse.RawTextHelpFormatter):
    def add_usage(self, usage, actions, groups, prefix=None):
        # argparse 用空前缀生成下级命令名，此时不能再加“用法”。
        super().add_usage(usage, actions, groups, '用法：' if prefix is None else prefix)


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, examples, **kwargs):
        super().__init__(*args, allow_abbrev=False, add_help=False, formatter_class=HelpFormatter,
                         epilog='示例：\n' + '\n'.join('  ytd ' + line for line in examples), **kwargs)
        self._positionals.title = '必填参数'
        self._optionals.title = '可选参数'
        self.add_argument('-h', '--help', action='help', help='显示当前命令的帮助并退出')
        self.add_argument('--json', action='store_true', default=argparse.SUPPRESS,
                          help='供程序调用：标准输出只写一个 JSON 对象')

    def error(self, message):
        raise ValueError(f'{self.prog}: {message}')


def timestamp(value):
    if re.fullmatch(r'(?:(?:\d+:)?[0-5]\d:[0-5]\d|\d+)(?:\.\d+)?', value):
        seconds = time_to_seconds(value)
        if math.isfinite(seconds):
            return seconds
    raise argparse.ArgumentTypeError('请使用非负秒数或 HH:MM:SS')


def build_parser():
    video = '"https://youtu.be/jNQXAC9IVRw"'
    root = Parser(prog='ytd', description=(
        '查询、下载、剪辑视频并处理字幕。方括号表示可选，竖线表示任选其一。\n'
        '首次使用若提示未配置，请运行 ytd setup --yes。\n'
        '查看详细用法：ytd 命令 --help 或 ytd subtitle 子命令 --help。'),
        examples=['setup --yes', 'download --help', f'download {video}', 'subtitle extract --help'])
    root.add_argument('--version', action='version', version=f'ytd {product_version()}',
                      help='只显示本地版本号；详细信息见 ytd version')
    commands = root.add_subparsers(dest='command', title='命令', metavar='COMMAND', required=True)

    def command(group, name, summary, handler, examples, detail=''):
        description = summary + ('\n' + detail if detail else '')
        parser = group.add_parser(name, help=summary, description=description, examples=examples)
        parser.set_defaults(handler=handler)
        return parser

    command(commands, 'version', '显示版本、平台和打包信息', lambda a: version_info(),
            ['version', 'version --json'], '不联网。包含接口版本、处理器架构、安装方式和代码提交号。')

    p = command(commands, 'update', '检查并更新 ytd',
                lambda a: {'distribution': 'source', 'updated': False, 'message': '源码版请在项目目录执行 git pull 更新。'},
                ['update --check', 'update', 'update --yes', 'update --check --json'],
                'Linux 安装版和解压版每天首次执行业务时自动检查，不自动升级。\n'
                '有新版时每次执行业务都提醒，--json 不附加提醒。\n'
                '手动运行 update 随时查询 GitHub，确认后安装。--check 和 --yes 互斥。\n'
                '使用 --json 时默认只检查，需加 --yes 才安装。\n'
                'DEB 通过 APT 安装，可能需要管理员密码；解压版原地更新。\n'
                '源码版仅提示使用 git pull，不下载或安装。')
    mode = p.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true', help='立即联网检查并刷新缓存，不受每日次数限制，不安装')
    mode.add_argument('--yes', action='store_true', help='有新版时跳过 ytd 的确认直接安装')

    def model_option(group, help_text, *flags):
        group.add_argument(*flags, choices=MODEL_SIZES, metavar='MODEL',
                           help=help_text + '\n可选：' + '、'.join(MODEL_SIZES))

    def model_options(parser):
        group = parser.add_mutually_exclusive_group()
        model_option(group, '模型大小，默认读取 WHISPER_MODEL，未设置用 large', '-m', '--model')
        group.add_argument('--model-path', type=Path, metavar='DIR',
                           help='本地 faster-whisper 模型目录，与 --model 二选一')

    def transcription_options(parser):
        model_options(parser)
        parser.add_argument('-l', '--language', metavar='LANG',
                            help='语音语言代码，如 zh、en；auto 自动识别\n默认读取 WHISPER_LANGUAGE，未设置用 auto')
        parser.add_argument('--cpu', action='store_true',
                            help='强制使用 CPU，默认自动选择设备\n也可设置 WHISPER_FORCE_CPU=true')

    def source_option(parser):
        parser.add_argument('--source', choices=MODEL_SOURCES, metavar='SOURCE',
                            help='缺少模型时的下载平台，默认 huggingface\n可选：' + '、'.join(MODEL_SOURCES) + '（魔搭）')

    def video_options(parser):
        parser.add_argument('url', metavar='URL', help='单个视频的网址，不是频道或播放列表')
        parser.add_argument('--no-po-token', action='store_true',
                            help='跳过 YouTube 验证服务，默认在服务启用且可用时使用')

    p = command(commands, 'info', '查询单个视频的信息，不下载视频', remote,
                [f'info {video}', f'info {video} --json'],
                '显示标题、频道、时长和网址；用 --json 获取更多字段。')
    video_options(p)
    p = command(commands, 'list', '列出 YouTube 频道或播放列表中的视频', remote,
                ['list "https://www.youtube.com/@YouTube/videos" --limit 5'],
                '只列出视频，不下载。查询单个视频请用 ytd info。')
    p.add_argument('url', metavar='URL', help='YouTube 频道或播放列表的网址')
    p.add_argument('--limit', type=int, default=10, metavar='N', help='最多列出的条数，必须是正整数，默认 10')

    p = command(commands, 'download', '下载视频，可同时获取字幕或将语音转为字幕', remote,
                [f'download {video} -o ./videos', f'download {video} --no-subtitles',
                 f'download {video} --auto-transcribe -m base -l en'],
                '默认尝试获取 YouTube 的中英文 VTT 字幕，其他网站默认只下载视频。\n'
                '默认按最高 1080p 选择视频，可用 MAX_VIDEO_HEIGHT 设置高度上限。\n'
                '三种字幕模式只能选一种。默认不转写，启用转写后才能使用下方的转写选项。\n'
                '启用方式：加 --auto-transcribe 或设置 AUTO_TRANSCRIBE=true。\n'
                '--source 不能与 --local-only 或 --model-path 同用。')
    video_options(p)
    p.add_argument('-o', '--output', type=Path, default=Path('.'), metavar='DIR', help='保存目录，默认当前目录')
    mode = p.add_argument_group('字幕模式（可选）').add_mutually_exclusive_group()
    mode.add_argument('--auto-transcribe', dest='auto_transcribe', action='store_true',
                      help='缺字幕时转写，缺模型时下载\n可先运行 ytd setup --model base --yes 准备 base 模型')
    mode.add_argument('--no-transcribe', '--no-auto-transcribe', dest='auto_transcribe',
                      action='store_false', help='尝试获取已有字幕，但不转写')
    mode.add_argument('--no-subtitles', action='store_true', help='只下载视频，不获取或生成字幕')
    p.set_defaults(auto_transcribe=None)
    options = p.add_argument_group('自动转写选项')
    transcription_options(options)
    options.add_argument('--local-only', action='store_true', help='只用本地模型，缺失时报错，不下载模型')
    source_option(options)

    def output(parser, target, *, interval=False):
        required = parser.add_argument_group('必填选项')
        if interval:
            required.add_argument('--start', type=timestamp, required=True, metavar='TIME',
                                  help='起点，非负秒数、MM:SS 或 HH:MM:SS，支持小数秒')
            required.add_argument('--end', type=timestamp, required=True, metavar='TIME',
                                  help='终点，格式同 --start，必须大于起点，不是时长')
        required.add_argument('-o', '--output', type=Path, required=True, metavar='FILE',
                              help=target + '，不能覆盖输入文件')

    p = command(commands, 'clip', '按时间剪辑视频片段', clip,
                ['clip input.mp4 --start 10 --end 60 -o clip.mp4',
                 'clip "my video.mp4" --start 00:01:20.5 --end 00:02:00 -o part.mp4'],
                '按指定起止时间重新编码。例如从第 10 秒剪到第 60 秒，得到 50 秒片段。')
    p.add_argument('input', type=Path, metavar='VIDEO', help='本地视频文件，如 input.mp4')
    output(p, '输出视频文件，建议使用 .mp4', interval=True)

    subtitle = commands.add_parser(
        'subtitle', help='提取、合并或烧录字幕',
        description='提取、合并或烧录字幕。查看单项用法：ytd subtitle 子命令 --help。',
        examples=['subtitle extract input.vtt --start 10 --end 60 -o clip.srt',
                  'subtitle merge clip.srt zh.srt -o both.srt',
                  'subtitle burn clip.mp4 both.srt -o result.mp4'])
    subtitles = subtitle.add_subparsers(dest='action', title='字幕子命令', metavar='ACTION', required=True)
    p = command(subtitles, 'extract', '从 VTT 提取指定时段的字幕并保存为 SRT', extract,
                ['subtitle extract input.vtt --start 10 --end 60 -o clip.srt'],
                '时间以片段起点为零。给剪辑配字幕时，请与 ytd clip 使用相同的起止时间。')
    p.add_argument('input', type=Path, metavar='VTT', help='原视频的 VTT 字幕文件')
    output(p, '输出 SRT 字幕文件', interval=True)
    p = command(subtitles, 'merge', '按条目顺序合并两份 SRT 字幕', merge,
                ['subtitle merge en.srt zh.srt -o both.srt'],
                '沿用原文时间轴，原文在上、译文在下。不自动翻译或按时间匹配。\n'
                '请事先逐条对齐两份字幕；条数不同时只保留配对成功的部分。')
    p.add_argument('input', type=Path, metavar='ORIGINAL', help='第一份 SRT 文件，提供原文和时间轴')
    p.add_argument('second', type=Path, metavar='TRANSLATION', help='第二份 SRT 文件，提供对应译文')
    output(p, '输出双语 SRT 字幕文件')
    p = command(subtitles, 'burn', '将 SRT 字幕烧录到视频画面中', burn,
                ['subtitle burn clip.mp4 both.srt -o result.mp4'],
                '字幕成为画面的一部分，播放时不能关闭。需 FFmpeg 支持字幕滤镜，可用 ytd doctor 检查。')
    p.add_argument('input', type=Path, metavar='VIDEO', help='本地视频文件，如 clip.mp4')
    p.add_argument('second', type=Path, metavar='SRT', help='与视频时间对应的 SRT 字幕文件')
    output(p, '输出 MP4 视频文件')

    p = command(commands, 'transcribe', '把本地音视频中的语音转成 VTT 字幕', transcribe,
                ['transcribe audio.wav -m base -l zh -o speech.vtt', 'transcribe video.mp4 --model-path ./model --cpu'],
                '只使用本地模型，不自动下载。首次使用可先运行 ytd setup --model base --yes，\n'
                '然后用 -m base 选择该模型。')
    p.add_argument('input', type=Path, metavar='MEDIA', help='本地音频或视频文件，如 audio.wav 或 video.mp4')
    p.add_argument('-o', '--output', type=Path, metavar='FILE',
                   help='输出 VTT 文件，默认在输入文件旁生成同名 .vtt\n不能覆盖输入文件')
    transcription_options(p)
    p = command(commands, 'doctor', '检查运行环境并列出可用命令，不安装依赖',
                lambda a: doctor(selected_model(a)), ['doctor', 'doctor -m base', 'doctor --model-path ./model --json'],
                '检查工具、验证服务和本地语音模型。缺少某项不代表所有功能都不可用。\n'
                '如需补齐依赖，运行 ytd setup 预览安装计划。')
    model_options(p)
    p = command(commands, 'setup', '预览或安装运行所需的组件', run_setup,
                ['setup', 'setup --yes', 'setup --model base --source modelscope --yes'],
                '默认只预览。加 --yes 后复用已有组件、补齐缺失项并保存配置。\n'
                '默认不安装语音模型。--source 必须与 --model 一起使用。')
    model_option(p, '额外准备语音识别组件和指定模型', '--model')
    source_option(p)
    p.add_argument('--yes', action='store_true', help='确认执行安装计划，不再询问')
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
