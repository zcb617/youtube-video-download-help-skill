"""ytd 命令行适配层：校验输入、调用原有脚本、统一输出协议。"""
import argparse
import contextlib
from functools import partial
import io
import json
import math
import os
from pathlib import Path
import re
import sys

from utils import AUTO_GPU, non_negative_int, platform_cookies, time_to_seconds
from youtube_transcript import TranscriptError, cancellation_signals, fetch_transcript, task_directory, video_id_from_url
from ytd_content_tools import add_content_commands, display_content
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


def positive_int(value):
    number = non_negative_int(value)
    if number == 0:
        raise argparse.ArgumentTypeError('必须为正整数')
    return number


def build_parser():
    video = '"https://youtu.be/jNQXAC9IVRw"'
    bili_video = '"https://www.bilibili.com/video/BV1xx411c7mD/"'
    bili_space = '"https://space.bilibili.com/3985676"'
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
        if handler is remote:
            parser.add_argument('--cookies', metavar='FILE',
                                help='YouTube 或 B 站的登录凭证文件，支持相对路径和 ~\n优先级：--cookies > config.ini 对应平台的 cookies > 对应平台环境变量\nYouTube：YOUTUBE_COOKIES_PATH；B 站：BILIBILI_COOKIES_PATH')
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

    p = command(commands, 'upgrade-ytdlp', '单独升级下载工具 yt-dlp，不更新 ytd',
                run_upgrade_ytdlp, ['upgrade-ytdlp', 'upgrade-ytdlp --json', 'upgrade-ytdlp --yes'],
                '仅升级 Linux 打包版中可确认由 ytd 管理的 yt-dlp。需交互确认或加 --yes 才联网。\n'
                '系统、自行安装或来源不明时只提示按原安装方式维护，不提权。\n'
                '--json 或非交互调用不询问；未加 --yes 时只显示维护方式。')
    p.add_argument('--yes', action='store_true', help='确认检查并升级 ytd 自管的 yt-dlp')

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
        device = parser.add_mutually_exclusive_group()
        device.add_argument('--cpu', action='store_true',
                            help='强制使用 CPU，与 --gpu 互斥\n设备优先级：命令行 > config.ini [whisper] device > WHISPER_FORCE_CPU > auto\n可配置 auto、cpu、gpu、gpu:编号；配置强制显卡时不可用则报错')
        device.add_argument('-g', '--gpu', nargs='?', const=AUTO_GPU, type=non_negative_int, metavar='N',
                            help='强制使用 GPU；不带编号时选空闲显存最多的卡\n带编号时只用 nvidia-smi 对应的卡；不可用或显存不足时报错')
        parser.add_argument('--min-memory', type=non_negative_int, metavar='MB',
                            help='允许使用显卡的最低空闲显存（MB）；命令参数优先\n其次读取 [whisper] min_memory，再读 WHISPER_MIN_MEMORY，默认 4096，CPU 不受影响')

    def source_option(parser):
        parser.add_argument('--source', choices=MODEL_SOURCES, metavar='SOURCE',
                            help='缺少模型时的下载平台，默认 huggingface\n可选：' + '、'.join(MODEL_SOURCES) + '（魔搭）')

    def video_options(parser):
        parser.add_argument('url', metavar='URL', help='单个视频网址；B 站分 P 可用 ?p=N，不指定取第 1 P')
        parser.add_argument('--no-po-token', action='store_true',
                            help='跳过 YouTube 验证服务，默认在服务启用且可用时使用')

    p = command(commands, 'info', '查询单个视频的信息，不下载视频', remote,
                [f'info {video}', f'info {bili_video} --json'],
                '显示标题、频道或 UP 主、时长和网址；B 站还返回分 P 总数和完整分集目录。\n'
                'B 站 b23.tv 分享短链可直接使用，不下载视频、图片或字幕。')
    video_options(p)
    p = command(commands, 'channel', '查询 YouTube 频道或 B 站 UP 主资料', remote,
                ['channel "https://www.youtube.com/@YouTube" --json', f'channel {bili_space} --json'],
                '返回名称、ID、网址、头像、横幅、简介和订阅或粉丝人数，不下载图片或视频。')
    p.add_argument('url', metavar='URL', help='YouTube 频道或 B 站 UP 主空间/投稿页网址')
    p = command(commands, 'list', '列出 YouTube 频道/播放列表或 B 站投稿/合集/系列中的视频', remote,
                ['list "https://www.youtube.com/@YouTube/videos" --limit 5', f'list {bili_space} --limit 5 --json'],
                '只列出视频，不下载。查询单个视频请用 ytd info。')
    p.add_argument('url', metavar='URL', help='YouTube 频道/播放列表或 B 站 UP 主空间/合集/系列网址')
    p.add_argument('--limit', type=int, default=10, metavar='N', help='最多列出的条数，必须是正整数，默认 10')

    p = command(commands, 'download', '下载视频，可同时获取字幕或将语音转为字幕', remote,
                [f'download {video} -o ./videos', f'download {bili_video} --no-subtitles',
                 f'download {video} --auto-transcribe -m base -l en',
                 f'download {video} --transcript-only -o ./notes --json',
                 f'download {bili_video} --transcript-only -m base --cpu --json',
                 f'download {video} --transcript-only --gpu',
                 f'download {video} --auto-transcribe --gpu 1 --min-memory 3072'],
                '默认尝试获取 YouTube 和 B 站的中英文字幕，统一返回 VTT；其他网站默认只下载视频。\n'
                'B 站可直接用 BV、av 或 b23.tv 分享网址；每次只下载指定分 P，弹幕不是字幕。\n'
                '默认按最高 1080p 选择视频，可用 MAX_VIDEO_HEIGHT 设置高度上限。\n'
                '四种模式只能选一种。普通下载默认不转写，可加 --auto-transcribe 或设置 AUTO_TRANSCRIBE=true。\n'
                'YouTube 或 B 站只要逐字稿时用 --transcript-only：先取平台字幕，不可用时只下纯音频转写，绝不下载画面。\n'
                'YouTube 优先原语言人工、自动字幕；B 站优先中文、其次英文，同语言人工优先，弹幕不算字幕。\n'
                '逐字稿保存为 TXT 全文及带分段时间和视频信息的 JSON，不覆盖同名文件。\n'
                '逐字稿转写只用本地模型，缺少模型请先运行 ytd setup --model MODEL --yes；不接受 --language 或 --source。\n'
                '--source 不能与 --local-only 或 --model-path 同用。')
    video_options(p)
    p.add_argument('-o', '--output', type=Path, default=Path('.'), metavar='DIR', help='保存目录，默认当前目录')
    mode = p.add_argument_group('字幕模式（可选）').add_mutually_exclusive_group()
    mode.add_argument('--auto-transcribe', dest='auto_transcribe', action='store_true',
                      help='缺字幕时转写，缺模型时下载\n可先运行 ytd setup --model base --yes 准备 base 模型')
    mode.add_argument('--no-transcribe', '--no-auto-transcribe', dest='auto_transcribe',
                      action='store_false', help='尝试获取已有字幕，但不转写')
    mode.add_argument('--no-subtitles', action='store_true', help='只下载视频，不获取或生成字幕')
    mode.add_argument('--transcript-only', action='store_true', help='只取 YouTube 或 B 站单视频逐字稿，不下载画面')
    p.set_defaults(auto_transcribe=None)
    options = p.add_argument_group('转写选项（--transcript-only 仅用本地模型并自动识别语言）')
    transcription_options(options)
    options.add_argument('--local-only', action='store_true', help='只用本地模型，缺失时报错，不下载模型')
    source_option(options)

    p = command(commands, 'download-x', '按工作台的限制下载单个 X 视频直链', download_x,
                ['download-x "https://video.twimg.com/example.mp4" -o ./videos --json'],
                '只接受 video.twimg.com 的 HTTPS .mp4 或 .webm 文件直链，不接受 X 帖子链接。\n'
                '最多 32 MiB（33,554,432 字节），不跟随重定向，不使用代理或登录凭据。\n'
                '不获取字幕、不转写，不覆盖已有文件；普通下载请用 ytd download。')
    p.add_argument('url', metavar='URL', help='X 视频文件直链，可包含网址查询参数')
    p.add_argument('-o', '--output', type=Path, default=Path('.'), metavar='DIR', help='保存目录，默认当前目录')
    p.add_argument('--max-bytes', type=int, metavar='BYTES',
                   help='可将大小上限调低，单位为字节，范围 1 至 33554432，默认 33554432')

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
        'subtitle', help='分析、提取、准备翻译、合并或烧录字幕',
        description='分析、提取、准备翻译、合并或烧录字幕。查看单项用法：ytd subtitle 子命令 --help。',
        examples=['subtitle extract input.vtt --start 10 --end 60 -o clip.srt',
                  'subtitle merge clip.srt zh.srt -o both.srt',
                  'subtitle burn clip.mp4 both.srt -o result.mp4',
                  'subtitle analyze input.vtt -o analysis.json'])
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
                ['subtitle burn clip.mp4 both.srt -o result.mp4',
                 'subtitle burn clip.mp4 both.srt -o result.mp4 --font-size 32 --margin-v 48'],
                '字幕成为画面的一部分，播放时不能关闭。需 FFmpeg 支持字幕滤镜，可用 ytd doctor 检查。')
    p.add_argument('input', type=Path, metavar='VIDEO', help='本地视频文件，如 clip.mp4')
    p.add_argument('second', type=Path, metavar='SRT', help='与视频时间对应的 SRT 字幕文件')
    p.add_argument('--font-size', type=positive_int, default=24, metavar='N',
                   help='字幕字号，必须为正整数，默认 24')
    p.add_argument('--margin-v', type=non_negative_int, default=30, metavar='N',
                   help='字幕底部边距，必须为非负整数，默认 30')
    output(p, '输出 MP4 视频文件')
    add_content_commands(commands, subtitles, command)

    p = command(commands, 'transcribe', '把本地音视频中的语音转成 VTT 字幕', transcribe,
                ['transcribe audio.wav -m base -l zh -o speech.vtt', 'transcribe video.mp4 --model-path ./model --cpu',
                 'transcribe audio.wav -m base --gpu 1 --min-memory 3072 --transcript-report report.json'],
                '只使用本地模型，不自动下载。首次使用可先运行 ytd setup --model base --yes，\n'
                '然后用 -m base 选择该模型。')
    p.add_argument('input', type=Path, metavar='MEDIA', help='本地音频或视频文件，如 audio.wav 或 video.mp4')
    p.add_argument('-o', '--output', type=Path, metavar='FILE',
                   help='输出 VTT 文件，默认在输入文件旁生成同名 .vtt\n不能覆盖输入文件')
    transcription_options(p)
    p.add_argument('--transcript-report', type=Path, metavar='FILE',
                   help='另存 JSON 转写报告：识别语言、音频总时长（秒）\n不能覆盖输入文件或 VTT 文件')
    p = command(commands, 'doctor', '检查运行环境并列出可用命令，不安装依赖',
                lambda a: doctor(selected_model(a)), ['doctor', 'doctor -m base', 'doctor --model-path ./model --json'],
                '检查工具、验证服务和本地语音模型。缺少某项不代表所有功能都不可用。\n'
                'yt-dlp 发布日期超过 90 天时提示维护，不自动升级。\n'
                '如需补齐依赖，运行 ytd setup 预览安装计划。')
    model_options(p)
    p = command(commands, 'setup', '预览或安装运行所需的组件', run_setup,
                ['setup', 'setup --yes', 'setup --model base --source modelscope --yes'],
                '默认只预览。加 --yes 后复用已有组件、补齐缺失项并保存配置。\n'
                '包含 YouTube 验证脚本组件 yt-dlp-ejs，默认不安装语音模型。--source 必须与 --model 一起使用。')
    model_option(p, '额外准备语音识别组件和指定模型', '--model')
    source_option(p)
    p.add_argument('--yes', action='store_true', help='确认执行安装计划，不再询问')

    po_token = commands.add_parser(
        'po-token', help='准备、检查或按需运行 YouTube PO Token 验证服务',
        description='管理 bgutil-ytdlp-pot-provider 验证服务，供 YouTube 免登录采集按需使用。',
        examples=['po-token prepare', 'po-token status --json', 'po-token serve --port 4416',
                  'po-token serve --port 0 --auto-prepare --ready-file ./ready.json'])
    po_tokens = po_token.add_subparsers(dest='action', title='PO Token 子命令', metavar='ACTION', required=True)
    command(po_tokens, 'prepare', '准备 PO Token 插件与本地 Node 服务端（幂等缓存）', run_po_token_prepare,
            ['po-token prepare', 'po-token prepare --json'],
            '如尚未安装 bgutil-ytdlp-pot-provider 插件或服务端，将自动安装并编译缓存到 ytd 数据目录。')
    p = command(po_tokens, 'status', '检查 PO Token 准备情况与服务运行状态', run_po_token_status,
                ['po-token status', 'po-token status --json'],
                '检查插件安装状态、服务端缓存及指定地址的 /ping 可达性。')
    p.add_argument('--url', metavar='URL', help='探测的服务地址，默认读取 PO_TOKEN_PROVIDER_URL 或 http://127.0.0.1:4416')
    p = command(po_tokens, 'serve', '在前台运行 PO Token 验证服务，收到终止信号后自动关闭', run_po_token_serve,
                ['po-token serve', 'po-token serve --port 0 --auto-prepare --ready-file ./ready.json'],
                '仅允许监听本机回环地址。--port 0 自动选择空闲端口；就绪后可写入 --ready-file 供调用方读取。')
    p.add_argument('--host', default='127.0.0.1', metavar='HOST', help='监听地址（仅限本机回环），默认 127.0.0.1')
    p.add_argument('--port', type=non_negative_int, default=4416, metavar='PORT',
                   help='监听端口（0 表示自动选择空闲端口），默认 4416')
    p.add_argument('--auto-prepare', action='store_true', help='尚未准备服务端或插件时自动执行准备流程')
    p.add_argument('--ready-file', type=Path, metavar='FILE', help='服务就绪后原子写入包含 url/port/pid 的 JSON 文件')
    return root


def selected_model(args):
    if args.model_path:
        return str(args.model_path.expanduser().resolve())
    return args.model or os.getenv('WHISPER_MODEL', 'large')


def run_upgrade_ytdlp(_args):
    from ytd_maintenance import upgrade_source
    return upgrade_source()


def run_setup(args):
    if args.source and not args.model:
        raise ValueError('--source 需要指定 --model')
    return setup(args.model, args.yes, args.source or 'huggingface')


def run_po_token_prepare(_args):
    import ytd_po_token
    return ytd_po_token.prepare()


def run_po_token_status(args):
    import ytd_po_token
    return ytd_po_token.status(args.url)


def run_po_token_serve(args):
    import ytd_po_token
    return ytd_po_token.serve(
        host=args.host,
        port=args.port,
        auto_prepare=args.auto_prepare,
        ready_file=args.ready_file,
    )


def validate_download_options(args):
    if args.transcript_only:
        if args.language is not None or args.source:
            raise ValueError('--transcript-only 自动识别原声语言且不下载模型，不能与 --language 或 --source 同用')
        return  # 不受普通视频下载的 AUTO_TRANSCRIBE 影响。
    if args.no_subtitles:
        args.auto_transcribe = False
    elif args.auto_transcribe is None:
        value = os.getenv('AUTO_TRANSCRIBE', 'false').strip().lower()
        if value not in ('true', 'false'):
            raise ValueError('AUTO_TRANSCRIBE 必须为 true 或 false')
        args.auto_transcribe = value == 'true'
    if not args.auto_transcribe and (args.model or args.model_path or args.source or args.language is not None or
                                     args.cpu or args.gpu is not None or args.min_memory is not None or args.local_only):
        raise ValueError('模型、下载源、语言及转写选项需要启用 --auto-transcribe')
    if args.source and (args.local_only or args.model_path):
        raise ValueError('--source 不能与 --local-only 或 --model-path 一起使用')
    if args.language is not None and not re.fullmatch(r'auto|[a-z]{2,3}', args.language, re.I):
        raise ValueError('--language 需要语言代码或 auto')


def download_transcript(args, build_info_command, url, *, resource=None, cookies_path=''):
    if resource:
        import bilibili
        bilibili.require_kind(resource, 'video')
        video_id = (resource.key + (f'_p{resource.part}' if resource.part > 1 else '')
                    if resource.key.startswith('BV') else None)
    else:
        video_id = video_id_from_url(url)
    output = args.output.expanduser().resolve()
    paths = [output / f'{video_id}_transcript.{ext}' for ext in ('txt', 'json')] if video_id else []
    try:
        with cancellation_signals():
            if output.exists() and not output.is_dir():
                raise ValueError('-o 必须是保存目录')
            if any(os.path.lexists(path) for path in paths):
                raise TranscriptError('output_exists', '保存目录已有同名逐字稿，请改用其他目录。')
            try:
                options = dict(local_only=True, cpu=args.cpu, model=selected_model(args),
                               gpu=args.gpu, min_memory=args.min_memory)
                if resource:
                    from bilibili_transcript import fetch_transcript as fetch_bilibili_transcript
                    result = fetch_bilibili_transcript(resource, build_info_command, cookies_path=cookies_path, **options)
                else:
                    result = fetch_transcript(video_id, build_info_command, **options)
            except (TranscriptError, DependencyError, ValueError):
                raise
            except Exception:
                raise TranscriptError('transcript_failed', '处理逐字稿时发生本地错误。') from None
            paths = [output / f'{result["videoId"]}_transcript.{ext}' for ext in ('txt', 'json')]
            if any(os.path.lexists(path) for path in paths):
                raise TranscriptError('output_exists', '保存目录已有同名逐字稿，请改用其他目录。')
            result.update(transcript_path=str(paths[0]), transcript_json_path=str(paths[1]))
            save_transcript(output, paths, result)
            return result
    except KeyboardInterrupt:
        raise TranscriptError('cancelled', '已取消本次逐字稿任务。') from None


def save_transcript(output, paths, result):
    output.mkdir(parents=True, exist_ok=True)
    with task_directory(output) as staging:
        structured = json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2) + '\n'
        for destination, body in zip(paths, (result['text'], structured)):
            (staging / destination.name).write_text(body, encoding='utf-8', newline='\n')
        try:
            for destination in paths:
                # 先写完再发布单个文件，另一进程的同名文件也不覆盖。
                os.link(staging / destination.name, destination)
        except BaseException:
            # 只回滚本次创建的链接；不能删除其他调用刚生成的同名成果。
            for destination in paths:
                try:
                    if os.path.samestat((staging / destination.name).stat(), destination.lstat()):
                        destination.unlink()
                except FileNotFoundError:
                    pass
            raise


def remote(args):
    import download_video as backend
    url = args.url.strip()
    if args.command == 'download':
        validate_download_options(args)
    if args.command == 'list' and args.limit < 1:
        raise ValueError('--limit 必须是正整数')
    resource = backend.resolve_bilibili(url)
    if resource:
        url = resource.url
        platform = 'bilibili'
    else:
        platform = 'youtube' if backend.is_youtube_url(url) else None
    if not platform and args.cookies is not None:
        raise ValueError('--cookies 仅支持 YouTube 或 B 站网址')
    cookies = platform_cookies(platform, args.cookies) if platform else ''
    if args.command == 'download' and args.transcript_only:
        return download_transcript(args, partial(backend.build_info_command, no_po_token=args.no_po_token, cookies_path=cookies),
                                   url, resource=resource, cookies_path=cookies)
    if args.command == 'channel':
        return backend.fetch_channel_info(url, ignore_config=True, cookies_path=cookies)
    if args.command == 'list':
        return backend.enumerate_videos(url, args.limit, ignore_config=True, cookies_path=cookies)
    if args.command == 'info':
        return backend.fetch_video_info(url, no_po_token=args.no_po_token, ignore_config=True, cookies_path=cookies)

    def generate(video_path, output_dir):
        # 只有视频下载成功且没有现成字幕时，才检查转写依赖。
        model = selected_model(args)
        if args.local_only or args.model_path:
            model = str(local_model(model))
        path = backend.generate_subtitle_with_whisper(
            video_path, output_dir, model=model, language=args.language,
            cpu=args.cpu, gpu=args.gpu, min_memory=args.min_memory,
            local_only=bool(args.local_only or args.model_path), allow_install=False,
            source=args.source or 'huggingface',
        )
        if not path:
            raise RuntimeError(f'模型 {model} 准备或转写失败，视频已保存：{video_path}')
        return path

    return backend.download_video(url, args.output.resolve(), no_po_token=args.no_po_token,
                                  ignore_config=True, cookies_path=cookies, auto_transcribe=args.auto_transcribe,
                                  download_subtitles=not args.no_subtitles, transcriber=generate)


def download_x(args):
    from x_workspace_download import MAX_BYTES, MediaError, download_to

    limit = MAX_BYTES if args.max_bytes is None else args.max_bytes
    if not 0 < limit <= MAX_BYTES:
        raise ValueError(f'--max-bytes 必须是 1 至 {MAX_BYTES} 之间的整数')
    try:
        return download_to(args.url, limit, args.output)
    except MediaError as exc:
        code = str(exc)
        if code == 'source':
            raise ValueError('请传入 video.twimg.com 的 HTTPS .mp4 或 .webm 文件直链') from None
        message = {
            'size': 'X 视频超过本次下载的大小上限',
            'type': 'X 视频文件类型与网址或媒体响应不符',
            'redirect': 'X 视频直链返回重定向，本命令不会跟随跳转',
            'blocked': 'X 视频服务器拒绝或限制下载',
            'incomplete': 'X 视频响应为空或不完整',
            'timeout': '连接或读取 X 视频时超时',
            'output': '无法保存 X 视频，请检查输出目录、权限及可用空间',
        }.get(code, '无法下载 X 视频，请检查直链是否有效')
        raise RuntimeError(message) from None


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
    path = burn_subtitles(args.input, args.second, args.output, ffmpeg_path(),
                          font_size=args.font_size, margin_v=args.margin_v)
    return {'video_path': path}


def transcribe(args):
    import whisper_gpu
    report = args.transcript_report.resolve() if args.transcript_report else None
    if report is not None:
        if report.is_dir():
            raise ValueError('--transcript-report 必须是文件路径')
        for path in (args.input.resolve(), args.output):
            if (report == path or path in report.parents or report in path.parents or
                    (report.exists() and path.exists() and report.samefile(path))):
                raise ValueError('转写报告不能覆盖输入文件或 VTT 文件')
    model = selected_model(args)
    language = args.language or os.getenv('WHISPER_LANGUAGE', 'auto')
    directory = local_model(model)
    device, index, uuid = whisper_gpu.resolve_device(args.cpu, args.gpu, args.min_memory)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if report is not None:
        report.parent.mkdir(parents=True, exist_ok=True)
    if not whisper_gpu.transcribe(str(args.input), str(args.output), device, index,
                                  str(directory), language, transcript_report=report, gpu_uuid=uuid,
                                  local_only=True, raise_errors=True):
        raise RuntimeError('语音转写失败，详见标准错误')
    result = {'subtitle_path': str(args.output), 'model': model, 'device': device}
    if report is not None:
        result['report_path'] = str(report)
    return result


def execute(args):
    if args.command in ('version', 'update', 'upgrade-ytdlp'):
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
            if item.get('warning'):
                print(f"  提醒：{item['warning']}")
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
    elif 'transcript_path' in data:
        source = {'manual': '原语言人工字幕', 'automatic': '原语言自动字幕', 'whisper': '纯音频本地转写'}[data['source']]
        print(f"{data['title']}（{data['channelName']}）\n语言：{data['language']}，来源：{source}")
        print(f"全文：{data['transcript_path']}\n分段及视频信息：{data['transcript_json_path']}\n\n{data['text']}")
    elif 'video_path' in data or 'subtitle_path' in data:
        if 'video_path' in data:
            print('视频：' + data['video_path'])
        if 'subtitle_path' in data:
            print('字幕：' + (data['subtitle_path'] or '无'))
        if 'report_path' in data:
            print('转写报告：' + data['report_path'])
    elif data.get('po_token'):
        if data.get('prepared'):
            state = '已新准备' if data.get('changed') else '已就绪'
            print(f"PO Token 服务{state}（版本 {data['version']}，插件 {data['plugin_version']}）")
            print(f"入口：{data['entry']}")
        elif data.get('stopped'):
            print(f"PO Token 服务已停止（{data['url']}）")
        else:
            print(f"PO Token 插件：{data['plugin_version'] or '未安装'}")
            print(f"PO Token 服务端：{'已准备' if data['server_prepared'] else '未准备'}（{data['entry']}）")
            print(f"服务探测（{data['url']}）：{'运行中' if data['running'] else '未运行'}")
    elif 'avatarUrl' in data:
        for key, label in [('channelName', '频道'), ('channelId', '频道 ID'), ('channelUrl', '网址'),
                           ('avatarUrl', '头像'), ('bannerUrl', '横幅'), ('subscriberCount', '订阅人数'),
                           ('description', '简介')]:
            print(f"{label}：{data[key] if data[key] is not None else '未提供'}")
    elif not display_content(data):
        print(data['title'] or data['id'])
        if type(data.get('part_count')) is int and data['part_count'] > 1:
            print(f"分 P：共 {data['part_count']} 集")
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
        detail = getattr(exc, 'code', None)
        detail = detail if isinstance(detail, str) and detail else None
        if detail == 'cancelled':
            status, code = 130, 'CANCELLED'
        elif isinstance(exc, (DependencyError, ImportError)) or detail in ('dependency_unavailable', 'model_unavailable'):
            status, code = 3, 'MISSING_DEPENDENCY'
        elif isinstance(exc, ValueError):
            status, code = 2, 'INVALID_ARGUMENT'
        else:
            status, code = 1, 'EXECUTION_FAILED'
        message = str(exc)
        if isinstance(exc, ModuleNotFoundError) and exc.name == 'dotenv':
            message = '缺少 python-dotenv，请运行 ytd setup'
        if machine:
            error = {'code': code, 'message': message}
            if detail:
                error['detail'] = detail
            print(json.dumps({'ok': False, 'error': error}, ensure_ascii=False))
        else:
            print(f'错误：{message}', file=sys.stderr)
        return status


if __name__ == '__main__':
    sys.exit(main())
