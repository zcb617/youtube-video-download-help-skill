"""B 站单视频逐字稿：平台字幕优先，仅以已确认的单轨纯音频兜底。"""

from datetime import datetime, timezone
import html
import json
import re
from urllib.parse import urlsplit

import bilibili
import youtube_transcript as transcript
from youtube_transcript import SubtitleError, TranscriptError


def video_details(info, resource, observed):
    if info.get('_type', 'video') != 'video' or info.get('extractor_key') != 'BiliBili':
        raise TranscriptError('unsupported_video', '目标不是 B 站单个普通视频，不能处理列表或合集。')
    try:
        archive = bilibili.video_identity(info, resource)
    except RuntimeError:
        raise TranscriptError('identity_mismatch', '实际 B 站稿件或分 P 与请求不符。') from None
    # av 入口由解析器给出的旧归档编号确认，不凭标题或请求网址猜测对应 BV。
    if resource.key.startswith('av') and f'bilibili {resource.key[2:]}_part{resource.part}' not in (
            info.get('_old_archive_ids') or []):
        raise TranscriptError('identity_mismatch', '无法确认 av 号与实际 B 站稿件对应。')
    uid, uploader, title = info.get('uploader_id'), info.get('uploader'), info.get('title')
    if (not isinstance(uid, str) or not re.fullmatch(r'[1-9][0-9]*', uid)
            or not all(isinstance(value, str) and value.strip() for value in (uploader, title))):
        raise TranscriptError('video_unconfirmed', '无法确认 B 站 UP 主编号、名称或视频标题。')
    published = info.get('timestamp')
    published_ms = int(published * 1000) if transcript.number(published) else None
    try:
        published_date = datetime.fromtimestamp(published, timezone.utc).date().isoformat() if published_ms is not None else None
    except (ValueError, OverflowError, OSError):
        raise TranscriptError('video_unconfirmed', 'B 站视频发布时间无效。') from None
    if published_ms is not None and published_ms > observed:
        raise TranscriptError('not_published', '该 B 站视频尚未发布。')
    details = {'videoId': archive if resource.part == 1 else f'{archive}_p{resource.part}',
               'channelId': uid, 'channelName': uploader, 'title': title,
               'url': f'https://www.bilibili.com/video/{archive}?p={resource.part}',
               'observedMs': observed, 'publishedMs': published_ms, 'publishedDate': published_date,
               'thumbnailUrl': bilibili.image_url(info.get('thumbnail'))}
    for field, target in (('duration', 'durationSeconds'), ('view_count', 'viewCount'),
                          ('like_count', 'likeCount'), ('comment_count', 'commentCount')):
        value = info.get(field)
        details[target] = value if transcript.number(value) and (field == 'duration' or type(value) is int) else None
    return details


def caption_choices(info):
    choices = []
    for field in ('subtitles', 'automatic_captions'):
        tracks = info.get(field)
        if not isinstance(tracks, dict):
            continue
        for key, entries in tracks.items():
            if not isinstance(key, str) or not re.fullmatch(bilibili.SUB_LANGS, key) or not isinstance(entries, list):
                continue  # danmaku 是 XML 弹幕，永远不能当字幕。
            language = key.lower().replace('_', '-')
            automatic = field == 'automatic_captions' or language.startswith('ai-')
            language = language.removeprefix('ai-')
            for entry in entries:
                if not isinstance(entry, dict) or entry.get('ext') not in ('srt', 'vtt', 'json'):
                    continue
                if not isinstance(entry.get('data'), str) or not entry['data'].strip():
                    try:
                        parts = urlsplit(entry.get('url') or '')
                        if parts.scheme not in ('https', 'http') or not parts.hostname or parts.username or parts.password:
                            continue
                    except (TypeError, ValueError):
                        continue
                priority = (language.split('-')[0] != 'zh', automatic)
                choices.append((priority, language, entry, 'automatic' if automatic else 'manual'))
    return [(language, entry, source) for _, language, entry, source in sorted(choices, key=lambda item: item[0])]


def parse_caption(body, ext):
    if ext == 'json':
        document = json.loads(body)
        rows = document.get('body') if isinstance(document, dict) else None
        if not isinstance(rows, list):
            raise ValueError('invalid Bilibili subtitle JSON')
        segments = []
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError('invalid subtitle row')
            start, end, text = row.get('from'), row.get('to'), row.get('content')
            if (not transcript.number(start) or not transcript.number(end) or end <= start
                    or not isinstance(text, str) or not text.strip()):
                raise ValueError('invalid subtitle timeline or text')
            segments.append({'text': html.unescape(text), 'startMs': round(start * 1000), 'endMs': round(end * 1000)})
        result = transcript.transcript(segments)
    else:
        if ext == 'srt':
            # 与普通 B 站下载共用 SRT/VTT 严格校验和转换逻辑。
            body = bilibili.subtitle_text_vtt(body, is_vtt=False)
        result = transcript.parse_vtt(body)
    if any(seg['startMs'] >= seg['endMs'] or not seg['text'].strip() for seg in result['segments']):
        raise ValueError('invalid subtitle timeline or text')
    return result


def metadata_error(diagnostics):
    # 媒体签名里的任意单词不能改变错误分类，更不能流入提示信息。
    diagnostics = re.sub(r'https?://\S+', '', diagnostics, flags=re.I)
    reason = bilibili.error_reason(diagnostics)
    code = bilibili.error_detail(diagnostics)
    if code is None:
        code = 'metadata_restricted' if reason and any(word in reason for word in ('登录', '拦截')) else 'metadata_failed'
    return TranscriptError(code, '查询 B 站视频失败：' + (reason or '平台未返回完整的单视频信息。'))


def fetch_transcript(resource, build_info_command, *, cookies_path='', local_only=True,
                     model=None, cpu=False, gpu=None, min_memory=None):
    import download_video as backend

    bilibili.require_kind(resource, 'video')
    with transcript.task_directory() as directory:
        def query(command, _operation):
            command[-1:-1] = ['--no-cache-dir', '--socket-timeout', '20']
            status, body, diagnostics = transcript.run(command, directory, 'metadata', 120)
            if status:
                raise metadata_error(diagnostics)
            try:
                return json.loads(body)
            except ValueError:
                raise TranscriptError('metadata_failed', 'B 站分 P 查询未返回有效 JSON。') from None

        # 与普通下载共用分 P 边界检查；不展开整套媒体，也不接受越界后返回的第 1 P。
        try:
            backend._bilibili_part_resource(resource, cookies_path, query=query)
        except RuntimeError:
            raise TranscriptError('identity_mismatch', 'B 站未返回可确认的指定稿件或分 P，拒绝继续。') from None

        def caption_info_command(url, **kwargs):
            command = build_info_command(url, **kwargs)
            # B 站解析器仅在要求字幕时查询字幕列表，实际返回的 SRT 常以内联 data 提供。
            # --simulate 保证查询时不落盘、不下载媒体，字幕失败再单独获取无字幕元数据。
            command[-1:-1] = ['--write-subs', '--write-auto-subs', '--sub-langs', bilibili.SUB_LANGS]
            return command

        try:
            info, options, diagnostics, observed = transcript.metadata(
                caption_info_command, resource.url, directory, error_factory=lambda stage, text: metadata_error(text))
        except TranscriptError as exc:
            if exc.code not in ('metadata_failed', 'metadata_restricted', 'metadata_timeout',
                                'private_or_members_only', 'video_unavailable'):
                raise
            info, options, diagnostics, observed = transcript.metadata(
                build_info_command, resource.url, directory, error_factory=lambda stage, text: metadata_error(text))
        details = video_details(info, resource, observed)
        for language, entry, source in caption_choices(info):
            try:
                result = transcript.download_caption(info, entry, options, directory, parser=parse_caption)
            except SubtitleError:
                continue  # 受限、下载失败、损坏的字幕都允许尝试下一条或纯音频。
            return {**details, **result, 'language': language, 'source': source}
        formats = [fmt for fmt in transcript.audio_formats(info) if transcript.direct_audio(fmt)]
        if not formats:
            raise TranscriptError('no_audio_only', '没有可用的纯音频直连流；不会改下视频或混合流。')
        duration = details['durationSeconds']
        if not duration:
            raise TranscriptError('audio_duration_unconfirmed', '无法确认 B 站分 P 时长，不能校验纯音频完整性。')
        # yt-dlp 的格式按质量递增；只把选定的一条已确认纯音频交给下载器，禁止重新提取页面。
        audio = transcript.download_audio(info, [formats[-1]], None, options, directory)
        from whisper_gpu import is_single_audio
        try:
            complete = is_single_audio(str(audio), expected_duration=duration)
        except ImportError:
            raise TranscriptError('dependency_unavailable', '纯音频校验所需的本地解码组件不可用，请运行 ytd setup --model base --yes。') from None
        if not complete:
            raise TranscriptError('audio_incomplete', '下载结果不是完整的单轨纯音频，或时长与 B 站分 P 不符。')
        result, language = transcript.recognize(audio, directory, duration, local_only=local_only,
                                                model=model, cpu=cpu, gpu=gpu, min_memory=min_memory)
        return {**details, **result, 'language': language, 'source': 'whisper'}
