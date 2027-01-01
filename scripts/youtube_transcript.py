"""单个 YouTube 普通视频的逐字稿；不下载视频或混合流。"""

import html
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

if __package__:
    from .utils import classify_youtube_url, runtime_python_flags, runtime_tool, transcription_device_args
    from .whisper_cache import MODEL_SIZES, find_cached_model
else:
    from utils import classify_youtube_url, runtime_python_flags, runtime_tool, transcription_device_args
    from whisper_cache import MODEL_SIZES, find_cached_model


VIDEO_ID = re.compile(r'[A-Za-z0-9_-]{11}')
CHANNEL_ID = re.compile(r'UC[A-Za-z0-9_-]{22}')
LANGUAGE = re.compile(r'[a-zA-Z]{2,3}(?:-[a-zA-Z0-9]{2,8})*')
TASK_PREFIX = 'youtube-transcript-v1-'
TASK_NAME = re.compile(TASK_PREFIX + r'([1-9][0-9]{0,9})-[a-z0-9_]{8}')
AUDIO_FORMAT = 'bestaudio[vcodec=none][acodec!=none]'
CAPTION_FIELDS = ('subtitles', 'automatic_captions')


class TranscriptError(Exception):
    def __init__(self, code, reason):
        super().__init__(reason)
        self.code = code


class SubtitleError(TranscriptError):
    """已核实身份后，允许改走原声纯音频的字幕错误。"""


def pid_alive(pid):
    if os.name == 'nt':
        # Windows 的 os.kill(pid, 0) 不是存活检测。
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            return ctypes.get_last_error() != 87  # ERROR_INVALID_PARAMETER: no such PID
        try:
            return kernel.WaitForSingleObject(handle, 0) != 0
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (PermissionError, OverflowError):
        pass
    return True


@contextmanager
def task_directory(root=None):
    root = Path(tempfile.gettempdir()) if root is None else root
    for path in root.glob(f'{TASK_PREFIX}*'):
        match = TASK_NAME.fullmatch(path.name)
        if not match or path.is_symlink() or not path.is_dir():
            continue
        try:
            if os.name != 'nt' and path.stat().st_uid != os.getuid():
                continue
            if not pid_alive(int(match[1])):
                shutil.rmtree(path)
        except OSError:
            # 其他并行实例可能已清理；仍占用的残留留待下次回收。
            continue
    with tempfile.TemporaryDirectory(prefix=f'{TASK_PREFIX}{os.getpid()}-', dir=root) as path:
        yield Path(path)


def run(command, directory, stage, timeout, *, data=None):
    stage_name = {'metadata': '视频及字幕查询', 'subtitle': '字幕下载',
                  'audio': '纯音频下载', 'model_preparation': '转写模型准备',
                  'transcription': '本地转写'}[stage]
    try:
        with subprocess.Popen(
            command, cwd=directory, text=True, encoding='utf-8', errors='replace',
            env={**os.environ, **dict.fromkeys(('TMPDIR', 'TMP', 'TEMP'), str(directory))},
            stdin=subprocess.PIPE if data is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=os.name == 'posix',
        ) as process:
            try:
                stdout, stderr = process.communicate(data, timeout=timeout)
                return process.returncode, stdout, stderr
            except (subprocess.TimeoutExpired, KeyboardInterrupt):
                try:
                    if os.name == 'posix':
                        os.killpg(process.pid, signal.SIGKILL)
                    else:
                        process.kill()
                except ProcessLookupError:
                    pass
                raise
    except FileNotFoundError:
        raise TranscriptError('dependency_unavailable', f'{stage_name}所需的程序不可用。') from None
    except subprocess.TimeoutExpired:
        error_type = SubtitleError if stage == 'subtitle' else TranscriptError
        raise error_type(f'{stage}_timeout', f'{stage_name}超时。') from None


def platform_error(stage, diagnostics):
    # 只根据诊断分类，绝不转发原始文本、命令、配置或响应。
    text = diagnostics.lower()
    name = {'metadata': '查询视频及字幕', 'subtitle': '下载原语言字幕',
            'audio': '下载纯音频'}[stage]
    error_type = SubtitleError if stage == 'subtitle' else TranscriptError
    if re.search(r'\b(?:401|403|429)\b|sign in|login required|private video|members.only|'
                 r'not available in your country|po token|forbidden|rate.limit|access denied', text):
        return error_type(f'{stage}_restricted', f'平台限制了访问，无法{name}。')
    if re.search(r'timed? out|timeout', text):
        return error_type(f'{stage}_timeout', f'{name}超时。')
    return error_type(f'{stage}_failed', f'{name}失败或结果不完整。')


def metadata(build_info_command, url, directory, *, error_factory=None):
    command = build_info_command(url, ignore_config=True)
    command.remove('--no-warnings')  # 缺失字幕的访问告警必须保留给本入口判断。
    command[-1:-1] = ['--no-cache-dir', '--no-check-formats', '--ignore-no-formats-error',
                     '--socket-timeout', '20']
    status, body, diagnostics = run(command, directory, 'metadata', 120)
    if 'live event will begin' in diagnostics.lower() or 'premieres in' in diagnostics.lower():
        raise TranscriptError('not_published', '该视频尚未发布。')
    if status:
        errors = re.findall(r'^ERROR:.*$', diagnostics, re.I | re.M)
        if not errors or not all(re.search(r'\b(?:subtitles?|captions?)\b', line, re.I) for line in errors):
            raise (error_factory or platform_error)('metadata', diagnostics)
    try:
        info = json.loads(body)
    except ValueError:
        info = None
    if not isinstance(info, dict):
        raise TranscriptError('metadata_failed', '视频查询未返回完整的单条元数据。')
    # 下载阶段沿用同一次查询使用的代理、Cookie；不读取 yt-dlp 的用户配置。
    options = []
    for flag in ('--proxy', '--cookies'):
        if flag in command:
            options.extend([flag, command[command.index(flag) + 1]])
    return info, options, diagnostics, now_ms()


def now_ms():
    return time.time_ns() // 1_000_000


def number(value):
    return (type(value) is int and value >= 0) or (type(value) is float and math.isfinite(value) and value >= 0)


def video_details(info, video_id, channel_id, url, observed_ms):
    if info.get('_type', 'video') != 'video' or info.get('extractor_key') != 'Youtube':
        raise TranscriptError('unsupported_video', '目标不是 YouTube 单个普通视频。')
    returned_id, returned_channel = info.get('id'), info.get('channel_id')
    if (returned_id and returned_id != video_id) or (channel_id is not None and returned_channel
                                                     and returned_channel != channel_id):
        raise TranscriptError('identity_mismatch', '实际视频或所属频道与请求不符。')
    if info.get('live_status') == 'is_upcoming':
        raise TranscriptError('not_published', '该视频尚未发布。')
    if info.get('live_status') in ('is_live', 'was_live', 'post_live') or info.get('media_type') in ('short', 'livestream'):
        raise TranscriptError('unsupported_video', '仅支持普通视频，不支持 Shorts、直播或直播回放。')
    if (not returned_id or not isinstance(returned_channel, str) or not CHANNEL_ID.fullmatch(returned_channel)
            or info.get('live_status') != 'not_live' or info.get('media_type') != 'video'):
        raise TranscriptError('video_unconfirmed', '无法确认视频身份或普通视频类型。')
    channel = info.get('channel') or info.get('uploader')
    title = info.get('title')
    published_ms = next((int(info[k] * 1000) for k in ('release_timestamp', 'timestamp')
                         if number(info.get(k))), None)
    try:
        uploaded = info.get('upload_date') or ''
        published_date = datetime.strptime(uploaded, '%Y%m%d').date().isoformat() if re.fullmatch(r'[0-9]{8}', uploaded) else None
    except (TypeError, ValueError):
        published_date = None
    if published_ms is not None and published_ms > observed_ms:
        raise TranscriptError('not_published', '该视频尚未发布。')
    if (not all(isinstance(s, str) and s.strip() for s in (channel, title))
            or (published_ms is None and published_date is None)):
        raise TranscriptError('video_unconfirmed', '无法确认频道名称、标题或发布时间。')
    details = {'videoId': video_id, 'channelId': returned_channel, 'channelName': channel,
               'title': title, 'url': url, 'observedMs': observed_ms}
    if published_ms is not None:
        details['publishedMs'] = published_ms
    if published_date is not None:
        details['publishedDate'] = published_date  # 只有日期时不补造零点时间戳。
    for source, dest in (('duration', 'durationSeconds'), ('view_count', 'viewCount'),
                         ('like_count', 'likeCount'), ('comment_count', 'commentCount')):
        value = info.get(source)
        if number(value) and (source == 'duration' or type(value) is int):
            details[dest] = value
    try:
        thumb = urlsplit(info.get('thumbnail') or '')
        if (thumb.scheme == 'https' and thumb.netloc in ('i.ytimg.com', 'img.youtube.com')
                and re.fullmatch(rf'/vi(?:_webp)?/{re.escape(video_id)}/[\w.-]+\.(?:jpg|webp|png)', thumb.path)):
            details['thumbnailUrl'] = f'https://{thumb.netloc}{thumb.path}'
    except (TypeError, ValueError):
        pass
    return details


def language_code(value):
    return value if isinstance(value, str) and LANGUAGE.fullmatch(value) and value.lower() not in ('und', 'mul', 'zxx') else None


def primary(code):
    return code.lower().split('-')[0] if code else None


def audio_formats(info):
    return [fmt for fmt in info.get('formats') or [] if isinstance(fmt, dict)
            and fmt.get('vcodec') == 'none' and isinstance(fmt.get('acodec'), str)
            and fmt['acodec'] not in ('', 'none', 'unknown')]


def direct_audio(fmt):
    # 只传递明确声明为纯音频的直连格式，拒绝可能再解析出画面或组合流的清单。
    if (fmt.get('requested_formats') or fmt.get('requested_downloads') or fmt.get('fragments')
            or fmt.get('has_drm') or fmt.get('protocol') not in (None, 'http', 'https')):
        return False
    url = fmt.get('url')
    try:
        parts = urlsplit(url) if isinstance(url, str) else None
        return (parts is not None and parts.scheme in ('http', 'https') and bool(parts.hostname)
                and not parts.path.lower().endswith(('.m3u8', '.mpd')))
    except ValueError:
        return False


def alternate_audio(fmt):
    return (re.search(r'\b(?:dubbed|descriptive)\b', str(fmt.get('format_note')), re.I) is not None
            or str(fmt.get('language')).lower().endswith('-desc'))


def marked_original(fmt):
    return not alternate_audio(fmt) and re.search(r'\boriginal\b', str(fmt.get('format_note')), re.I) is not None


def original_language(info, formats, original_captions):
    # -orig 也可能标在自动配音的字幕上，原声格式标记优先于字幕别名。
    marked = {code for fmt in formats if marked_original(fmt)
              if (code := language_code(fmt.get('language')))}
    if marked:
        return (min(marked), False) if len({primary(code) for code in marked}) == 1 else (None, True)
    dubbed = {primary(language_code(fmt.get('language'))) for fmt in formats if alternate_audio(fmt)}
    evidence = {code for fmt in formats if (code := language_code(fmt.get('language')))}
    evidence.update(code for key, code, _ in original_captions if key.endswith('-orig'))
    if default := language_code(info.get('language')):
        evidence.add(default)
    candidates = {code for code in evidence if primary(code) not in dubbed}
    languages = {primary(code) for code in candidates}
    if len(languages) == 1:
        return (default if default in candidates else min(candidates)), False
    return None, len(languages) > 1  # 不把有争议的语言当成原声。


def select_caption(info, formats, diagnostics):
    tracks = {key: [] for key in CAPTION_FIELDS}
    issue = None
    for field in CAPTION_FIELDS:
        values = info.get(field)
        if not isinstance(values, dict):
            issue = SubtitleError('subtitle_unconfirmed', '平台返回的字幕列表不完整。')
            continue
        for key, entries in values.items():
            if key in ('live_chat', 'replay_chat'):
                continue  # yt-dlp 返回的非字幕数据。
            if not isinstance(entries, list) or not entries:
                issue = SubtitleError('subtitle_unconfirmed', '平台返回的字幕列表不完整。')
                continue
            for entry in entries:
                url = entry.get('url') if isinstance(entry, dict) else None
                try:
                    if not isinstance(url, str) or not url:
                        raise ValueError('missing caption URL')
                    parsed = urlsplit(url)
                    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
                        raise ValueError('invalid caption URL')
                    query = parse_qs(parsed.query, keep_blank_values=True)
                except ValueError:
                    issue = SubtitleError('subtitle_unconfirmed', '平台返回的字幕轨道不完整。')
                    continue
                if 'tlang' in query:  # 即使目标语种相同，也不选机器翻译的轨道。
                    continue
                code = language_code(query.get('lang', [key.removesuffix('-orig')])[0])
                if not code or len(query.get('lang', [])) > 1:
                    issue = SubtitleError('subtitle_language_unconfirmed', '无法确认字幕轨道的语言。')
                    continue
                tracks[field].append((key, code, entry))
    original, ambiguous = original_language(info, formats, tracks['automatic_captions'])
    choices = []
    seen = set()
    for field in CAPTION_FIELDS:
        matching = [item for item in tracks[field] if primary(item[1]) == primary(original)]
        supported = sorted((item for item in matching if item[2].get('ext') in ('json3', 'vtt')),
                           key=lambda x: (x[1].lower() != original.lower(), not x[0].endswith('-orig'),
                                          x[2]['ext'] != 'json3'))
        for _, code, entry in supported:
            identity = (entry['url'], entry['ext'])
            if identity not in seen:
                seen.add(identity)
                choices.append((code, entry, 'manual' if field == 'subtitles' else 'automatic'))
        if matching and not supported:
            issue = SubtitleError('subtitle_format_unsupported', '原语言字幕的文件格式无法读取。')
    other = re.sub(r'(?m)^WARNING: (?:Requested format is not available|No video formats found!)[^\n]*$',
                   '', diagnostics)
    if re.search(r'subtitle|caption|player.*(?:fail|error)|unable to download|incomplete data|'
                 r'incomplete response|not available|unavailable|unable to extract|sign in|'
                 r'\b(?:401|403|429)\b|HTTP Error [45]\d\d|timed? out|timeout', other, re.I):
        issue = platform_error('subtitle', other)
    elif not original and any(tracks.values()):
        issue = SubtitleError('subtitle_language_unconfirmed', '有字幕，但无法判断哪条与视频原声语言一致。')
    return choices, original, ambiguous, issue


def media_command(options, template):
    return [runtime_tool('YT_DLP', 'yt-dlp'), '--ignore-config', '--no-cache-dir', '--no-check-formats',
            '--fixup', 'never', '--abort-on-unavailable-fragments', '--socket-timeout', '20', '--retries', '2',
            '--fragment-retries', '2', '-o', template, *options, '--load-info-json', '-']


def download_caption(info, entry, options, directory, *, parser=None):
    # 只携带一条字幕，不传任何媒体格式或网页地址，失败不能重新提取页面。
    ext = entry['ext']
    data = {'id': info['id'], 'title': 'transcript', 'ext': ext,
            'subtitles': {'original': [entry]}, 'http_headers': info.get('http_headers')}
    # 失败的候选可能留下文件，不能被下一次尝试误用。
    with tempfile.TemporaryDirectory(dir=directory, prefix='caption-') as attempt:
        path = Path(attempt) / f'caption.original.{ext}'
        command = media_command(options, f'{path.parent.name}/caption.%(ext)s') + [
            '--skip-download', '--ignore-no-formats-error', '--write-subs',
            '--sub-langs', 'original', '--sub-format', ext,
        ]
        status, _, diagnostics = run(command, directory, 'subtitle', 120, data=json.dumps(data))
        if (status or not path.is_file() or not path.stat().st_size
                or re.search(r'^ERROR:|unable to download.*subtitles|incomplete download|skipping fragment', diagnostics, re.I | re.M)):
            raise platform_error('subtitle', diagnostics)
        try:
            body = path.read_text(encoding='utf-8-sig')
            result = parser(body, ext) if parser else (parse_json3(body) if ext == 'json3' else parse_vtt(body))
            duration = info.get('duration')
            if number(duration) and any(value is not None and value > (duration + 2) * 1000
                                        for seg in result['segments'] for value in (seg['startMs'], seg['endMs'])):
                raise ValueError('caption falls outside video timeline')
            return result
        except (ValueError, TypeError, OSError):
            raise SubtitleError('subtitle_incomplete', '字幕为空、损坏或不完整。') from None


def transcript(segments):
    if not segments:
        raise ValueError('missing text')
    text = ''.join(seg['text'] if i == 0 or seg.get('append') else '\n' + seg['text']
                   for i, seg in enumerate(segments))
    return {'text': text, 'segments': segments}


def parse_json3(body):
    document = json.loads(body)
    if not isinstance(document, dict) or document.get('wireMagic') != 'pb3' or not isinstance(document.get('events'), list):
        raise ValueError('invalid JSON3')
    segments = []
    for event in document['events']:
        parts = event.get('segs', []) if isinstance(event, dict) else None
        if not isinstance(parts, list) or any(not isinstance(p, dict) for p in parts):
            raise ValueError('invalid caption event')
        text = ''.join(part.get('utf8', '') for part in parts)
        if not text.strip():
            continue  # 设置窗口和清屏事件没有正文。
        start, duration = event.get('tStartMs'), event.get('dDurationMs')
        for value in (start, duration, *(part.get('tOffsetMs') for part in parts)):
            if value is not None and (type(value) is not int or value < 0):
                raise ValueError('invalid caption timestamp')
        cue = {'startMs': start, 'endMs': start + duration if start is not None and duration is not None else None,
               'text': text}
        if event.get('aAppend'):
            cue['append'] = True
        offsets = [{'offsetMs': p['tOffsetMs'], 'text': p.get('utf8', '')}
                   for p in parts if p.get('tOffsetMs') is not None]
        if offsets:
            cue['offsets'] = offsets  # 相对于本段 startMs，不为缺失的字词时间补零。
        segments.append(cue)
    return transcript(segments)


VTT_TIME = r'(?:\d{2,}:)?[0-5]\d:[0-5]?\d\.\d{3}'
VTT_CUE = re.compile(rf'({VTT_TIME})\s+-->\s+({VTT_TIME})(?:[ \t].*)?')
VTT_TAG = re.compile(rf'</?(?:[biu]|c|v|lang|ruby|rt)(?:[ .][^<>]*)?>|<{VTT_TIME}>')


def vtt_ms(stamp):
    whole, millis = stamp.split('.')
    return int(millis) + sum(int(part) * (60 ** i) * 1000 for i, part in enumerate(reversed(whole.split(':'))))


def parse_vtt(body):
    blocks = re.split(r'\n[ \t]*\n', body.strip())
    if not re.fullmatch(r'WEBVTT(?:[ \t].*)?', blocks[0].split('\n')[0]):
        raise ValueError('missing VTT header')
    segments = []
    for block in blocks[1:]:
        lines = block.splitlines()
        if not lines or re.fullmatch(r'(?:STYLE|REGION|NOTE)(?:[ \t].*)?', lines[0]):
            continue
        if '-->' not in lines[0] and len(lines) > 1:
            lines = lines[1:]  # 可选的 cue ID。
        match = VTT_CUE.fullmatch(lines[0])
        if not match:
            raise ValueError('invalid VTT cue')
        start, end = map(vtt_ms, match.groups())
        text = html.unescape(VTT_TAG.sub('', '\n'.join(lines[1:])))
        if end < start or not text.strip():
            raise ValueError('incomplete VTT cue')
        segments.append({'startMs': start, 'endMs': end, 'text': text})
    return transcript(segments)


def download_audio(info, formats, language, options, directory):
    if not any(direct_audio(fmt) for fmt in formats):
        raise TranscriptError('no_audio_only', '没有可用的纯音频直连流；不会改下视频或混合流。')
    alternate_languages = {primary(language_code(fmt.get('language'))) for fmt in formats if alternate_audio(fmt)}
    formats = [fmt for fmt in formats if direct_audio(fmt) and not alternate_audio(fmt)
               and (language or primary(language_code(fmt.get('language'))) not in alternate_languages)]
    if language:
        matching = [fmt for fmt in formats if primary(language_code(fmt.get('language'))) == primary(language)]
        unlabelled = [fmt for fmt in formats if not fmt.get('language')]
        confirmed = [fmt for fmt in matching + unlabelled if marked_original(fmt)]
        formats = confirmed or (matching if primary(language) not in alternate_languages else []) or (
            unlabelled if len(unlabelled) == len(formats) and not alternate_languages else [])
    elif marked := [fmt for fmt in formats if marked_original(fmt)]:
        formats = marked
    if not formats:
        raise TranscriptError('audio_language_unconfirmed', '无法确认哪条纯音频流是视频原声。')
    data = {'id': info['id'], 'title': 'transcript', 'formats': formats,
            'http_headers': info.get('http_headers')}
    command = media_command(options, 'audio.%(ext)s') + ['--format', AUDIO_FORMAT]
    limit = os.getenv('YT_DLP_RATE_LIMIT', '').strip()
    if limit:
        command.extend(['--limit-rate', limit])
    status, _, diagnostics = run(command, directory, 'audio', 900, data=json.dumps(data))
    paths = list(directory.glob('audio.*'))
    if (any(path.suffix in ('.part', '.ytdl') for path in paths)
            or re.search(r'incomplete|skipping fragment', diagnostics, re.I)):
        raise TranscriptError('audio_incomplete', '纯音频下载未完成，不能交付残缺逐字稿。')
    if (status or len(paths) != 1 or not paths[0].is_file() or not paths[0].stat().st_size
            or paths[0].suffix in ('.part', '.ytdl')
            or re.search(r'^ERROR:|incomplete|skipping fragment', diagnostics, re.I | re.M)):
        raise platform_error('audio', diagnostics)
    sizes = [fmt.get('filesize') for fmt in formats]
    # yt-dlp 从候选中挑一个。仅在每个候选都有精确字节数时做额外校验，不用估算值。
    if all(type(size) is int and size > 0 for size in sizes) and paths[0].stat().st_size not in sizes:
        raise TranscriptError('audio_incomplete', '纯音频文件大小与平台记录不符，不能交付残缺逐字稿。')
    return paths[0]


def recognize(audio, directory, duration, *, local_only=False, model=None, cpu=False, gpu=None, min_memory=None):
    # sys.executable 就是启动器配置的解释器，保留原来的库隔离策略。
    whisper = [sys.executable, *runtime_python_flags(), str(Path(__file__).resolve().with_name('whisper_gpu.py'))]
    command = whisper + [audio.name, '--local-only', '-l', 'auto', '-o', 'transcript.vtt',
                         '--transcript-report', 'report.json', '--audio-only-input']
    if local_only:
        try:
            cached = find_cached_model(model)
        except (ValueError, RuntimeError):
            cached = None
        if not cached:
            hint = (f'请先运行 ytd setup --model {model} --yes' if model in MODEL_SIZES
                    else '请检查 --model-path 或 WHISPER_MODEL 指定的本地模型')
            raise TranscriptError('model_unavailable', f'本地模型缺失或不完整；{hint}。')
        command.extend(['--model-path', str(cached.path), '--no-install'])
        command.extend(transcription_device_args(cpu, gpu, min_memory))
    else:
        # 旧工作台协议不增加参数，保留原来按需下载模型但不安装软件的约定。
        status, _, stderr = run(whisper + ['--prepare-model', '--no-install'], directory, 'model_preparation', None)
        if status:
            if status == 3 or 'faster_whisper 导入失败' in stderr:
                raise TranscriptError('dependency_unavailable', '本地语音识别组件不可用。')
            raise TranscriptError('model_preparation_failed', '转写模型准备失败，请检查 WHISPER_MODEL、网络和磁盘空间。')

    status, stdout, _ = run(command, directory, 'transcription', 600)
    if status == 5:
        raise TranscriptError('transcription_failed', '转写设备选择失败，请检查 config.ini 的 [whisper]、显卡和空闲显存。')
    if status == 4:
        raise TranscriptError('audio_incomplete', '下载的文件不是可读取的单轨纯音频。')
    if status:
        if status == 3 or 'faster_whisper 导入失败' in stdout:
            example = model if model in MODEL_SIZES else 'base'
            raise TranscriptError('dependency_unavailable', f'本地语音识别组件不可用，可用 ytd setup --model {example} --yes 准备。')
        raise TranscriptError('transcription_failed', '本地语音识别失败或中断。')
    try:
        report = json.loads((directory / 'report.json').read_text(encoding='utf-8'))
        result = parse_vtt((directory / 'transcript.vtt').read_text(encoding='utf-8'))
        language = language_code(report['language'])
        audio_seconds = report['durationSeconds']
        if not language or not number(audio_seconds) or not audio_seconds:
            raise ValueError('incomplete transcription report')
    except (ValueError, TypeError, KeyError, OSError):
        raise TranscriptError('transcription_incomplete', '本地转写为空或未完成。') from None
    # YouTube 时长可能按秒取整；允许流末尾小幅对齐差异，不接受缺段音频。
    if abs(audio_seconds - duration) > min(2, max(1, duration / 100)):
        raise TranscriptError('audio_incomplete', '纯音频时长与视频时长不一致，不能交付残缺逐字稿。')
    end_ms = max(seg['endMs'] for seg in result['segments'])
    if end_ms > audio_seconds * 1000 + 2000:
        raise TranscriptError('transcription_incomplete', '转写时间超过音频长度，不能交付不完整结果。')
    if audio_seconds * 1000 - end_ms > 2000 and tail_has_speech(audio, end_ms):
        raise TranscriptError('transcription_incomplete', '音频尾部检测到未覆盖的人声，不能交付残缺逐字稿。')
    return result, language


def tail_has_speech(audio, end_ms):
    """只在转写末段明显提前结束时，用现有组件区分尾部静音与疑似漏句。"""
    from faster_whisper.audio import decode_audio
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    # 留半秒识别边界容差，避免刚好落在尾音上的短片段触发误判。
    tail = decode_audio(str(audio))[(end_ms + 500) * 16:]
    if not len(tail):
        return False
    speech = get_speech_timestamps(tail, VadOptions(min_speech_duration_ms=400, speech_pad_ms=0))
    return any(span['end'] - span['start'] >= 16000 for span in speech)


def handle(request, build_info_command):
    if not isinstance(request, dict) or set(request) != {'op', 'videoId', 'channelId'} or request['op'] != 'transcript':
        raise TranscriptError('invalid_request', '仅接受包含 op=transcript、videoId 和 channelId 的请求。')
    video_id, channel_id = request['videoId'], request['channelId']
    if (not isinstance(video_id, str) or not VIDEO_ID.fullmatch(video_id)
            or not isinstance(channel_id, str) or not CHANNEL_ID.fullmatch(channel_id)):
        raise TranscriptError('invalid_request', '视频 ID 或频道 ID 的格式无效。')
    return fetch_transcript(video_id, build_info_command, channel_id=channel_id)


def video_id_from_url(url):
    if classify_youtube_url(url) == 'video':
        parts = urlsplit(url)
        host = parts.hostname.lower().rstrip('.')
        short_link = host == 'youtu.be' or host.endswith('.youtu.be')
        youtube = any(host == domain or host.endswith('.' + domain)
                      for domain in ('youtube.com', 'youtube-nocookie.com'))
        if ((short_link or youtube) and parts.username is None and parts.password is None
                and parts.port in (None, 443 if parts.scheme == 'https' else 80)):
            path = parts.path.removesuffix('/')
            if short_link or path.startswith('/embed/'):
                return path.rsplit('/', 1)[1]
            if path == '/watch':
                ids = parse_qs(parts.query, keep_blank_values=True).get('v', [])
                if len(ids) == 1 and VIDEO_ID.fullmatch(ids[0]):
                    return ids[0]
    raise ValueError('--transcript-only 需要单个 YouTube 普通视频网址，不支持 Shorts、直播、频道或播放列表')


def fetch_transcript(video_id, build_info_command, *, channel_id=None, local_only=False, model=None, cpu=False, gpu=None, min_memory=None):
    # 只提交已校验的 ID，忽略列表、起止时间、跟踪参数和用户输入的主机。
    url = f'https://www.youtube.com/watch?v={video_id}'
    with task_directory() as directory:
        info, options, diagnostics, observed = metadata(build_info_command, url, directory)
        if (not info.get('channel_id') or not info.get('live_status')) and diagnostics.strip():
            raise platform_error('metadata', diagnostics)
        details = video_details(info, video_id, channel_id, url, observed)
        formats = audio_formats(info)
        choices, original, ambiguous, subtitle_issue = select_caption(info, formats, diagnostics)
        for language, entry, source in choices:
            try:
                result = download_caption(info, entry, options, directory)
            except SubtitleError as exc:
                subtitle_issue = exc
            else:
                return {**details, **result, 'language': language, 'source': source}
        try:
            if formats and ambiguous:
                raise TranscriptError('audio_language_unconfirmed', '无法确认哪条纯音频流是视频原声。')
            duration = info.get('duration')
            if not number(duration) or not duration:
                raise TranscriptError('audio_duration_unconfirmed', '无法确认原视频时长，不能校验纯音频是否完整。')
            audio = download_audio(info, formats, original, options, directory)
            result, language = recognize(audio, directory, duration, local_only=local_only, model=model, cpu=cpu,
                                         gpu=gpu, min_memory=min_memory)
            if original and primary(language) != primary(original):
                raise TranscriptError('transcription_language_mismatch', '转写检测到的语言与已确认的原声不符。')
        except TranscriptError as exc:
            if subtitle_issue is None:
                raise
            raise TranscriptError(exc.code, f'字幕不可用：{subtitle_issue} 纯音频转写未完成：{exc}') from None
        return {**details, **result, 'language': language, 'source': 'whisper'}


@contextmanager
def cancellation_signals():
    def cancel(*_):
        for signum in signals:
            signal.signal(signum, signal.SIG_IGN)
        raise KeyboardInterrupt

    signals = [signal.SIGINT, signal.SIGTERM]
    if hasattr(signal, 'SIGHUP'):
        signals.append(signal.SIGHUP)
    handlers = {signum: signal.signal(signum, cancel) for signum in signals}
    try:
        yield
    finally:
        for signum, handler in handlers.items():
            signal.signal(signum, handler)


def main(build_info_command):
    try:
        with cancellation_signals():
            try:
                request = json.load(sys.stdin)
            except (ValueError, RecursionError):
                raise TranscriptError('invalid_request', '标准输入必须为一份 JSON。') from None
            status, result = 0, handle(request, build_info_command)
    except TranscriptError as exc:
        status, result = 1, {'error': exc.code, 'reason': str(exc)}
    except KeyboardInterrupt:
        status, result = 130, {'error': 'cancelled', 'reason': '已取消本次逐字稿任务。'}
    except Exception:
        status, result = 1, {'error': 'transcript_failed', 'reason': '处理逐字稿时发生本地错误。'}
    # 不截断；转义所有非 ASCII 字符以适应不同系统的管道编码。
    print(json.dumps(result, allow_nan=False))
    return status
