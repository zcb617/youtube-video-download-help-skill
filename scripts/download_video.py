#!/usr/bin/env python3
"""查询和下载视频，保留 YouTube 与 B 站的字幕处理流程。"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from dotenv import load_dotenv

# 从 skill 目录的 .env 文件加载配置；已有进程环境变量优先。
script_dir = Path(__file__).parent
skill_dir = script_dir.parent
env_path = skill_dir / '.env'
if sys.argv[1:] != ['--x-workspace'] and os.getenv('PYTHON_DOTENV_DISABLED') != '1':
    load_dotenv(dotenv_path=env_path)

import bilibili
from utils import (
    DependencyError,
    platform_cookies,
    runtime_python_flags, transcription_device_args,
    runtime_tool,
    run_tool,
    classify_youtube_url,
    ensure_directory,
    format_file_size,
    get_video_duration_display,
)


VIDEO_INFO_FIELDS = (
    'id', 'title', 'duration', 'upload_date', 'timestamp', 'view_count',
    'like_count', 'comment_count', 'channel', 'channel_id', 'channel_url',
    'uploader', 'uploader_id', 'thumbnail', 'thumbnails', 'language',
    'webpage_url', 'live_status',
)
YTDLP_DATE_PATTERN = re.compile(r'^(\d{4})\.(\d{2})\.(\d{2})$')
URL_AUTHORITY_PATTERN = re.compile(r'(?i)(\b[a-z][a-z0-9+.-]*://)([^\s/?#]+)')
VIDEO_PATH_MARKER = '__YT_DLP_VIDEO_PATH__'


def require_single_video_info(raw_info: dict) -> dict:
    """拒绝 yt-dlp 将输入解析成播放列表或合集的结果。"""
    if not isinstance(raw_info, dict):
        raise ValueError('yt-dlp 返回的元数据不是视频对象')
    if raw_info.get('_type') in ('playlist', 'multi_video'):
        raise ValueError('该 URL 返回了播放列表/合集元数据，拒绝作为单视频处理')
    return raw_info


def sanitize_sensitive_text(text: str) -> str:
    """隐藏 URL 中的用户名和密码。"""
    def redact_authority(match):
        authority = match.group(2)
        if '@' not in authority:
            return match.group(0)
        host = authority.rsplit('@', 1)[-1]
        return f'{match.group(1)}***@{host}'

    return URL_AUTHORITY_PATTERN.sub(redact_authority, str(text))


def is_web_url(url: str) -> bool:
    """只检查网址格式；具体网站是否支持由 yt-dlp 判断。"""
    try:
        parsed = urlsplit(url.strip())
        port = parsed.port
    except (AttributeError, TypeError, ValueError):
        return False
    return (parsed.scheme in ('http', 'https') and bool(parsed.hostname)
            and (port is None or 1 <= port <= 65535))


def is_youtube_url(url: str) -> bool:
    """仅用于选择 YouTube 专属字幕和登录配置，不限制其他网站。"""
    try:
        host = (urlsplit(url.strip()).hostname or '').lower().rstrip('.')
    except (AttributeError, TypeError, ValueError):
        return False
    return any(host == domain or host.endswith('.' + domain)
               for domain in ('youtube.com', 'youtu.be', 'youtube-nocookie.com'))


def configured_proxy():
    proxy = os.getenv('YT_DLP_PROXY', '').strip()
    return validate_proxy(proxy) if proxy else ''


def resolve_bilibili(url):
    resource = bilibili.parse_url(url)
    if resource and resource.kind == 'short':
        return bilibili.resolve_short(resource, proxy=configured_proxy())
    return resource


def require_video_url(url: str) -> None:
    if not is_web_url(url):
        raise ValueError(f"需要有效的视频网址: {sanitize_sensitive_text(url)}")
    resource = bilibili.parse_url(url)
    if resource:
        bilibili.require_kind(resource, 'video')
    if is_youtube_url(url) and classify_youtube_url(url) in ('channel', 'playlist'):
        raise ValueError('需要单个视频网址；YouTube 频道或播放列表请使用 --limit')


def validate_proxy(proxy: str) -> str:
    """校验代理 URL，错误信息不回显可能含凭据的原值。"""
    try:
        parsed = urlsplit(proxy)
        port = parsed.port
    except ValueError as exc:
        raise ValueError('YT_DLP_PROXY 必须包含合法主机和端口') from exc

    valid_schemes = {'http', 'https', 'socks4', 'socks4a', 'socks5', 'socks5h'}
    if parsed.netloc.count('@') > 1:
        raise ValueError('YT_DLP_PROXY 用户名/密码中的 @ 必须编码为 %40')
    if (parsed.scheme.lower() not in valid_schemes or not parsed.hostname
            or any(char.isspace() for char in proxy)
            or parsed.path not in ('', '/') or parsed.query or parsed.fragment
            or parsed.netloc.rsplit('@', 1)[-1].endswith(':')
            or (port is not None and not 1 <= port <= 65535)):
        raise ValueError('YT_DLP_PROXY 必须是 scheme/host/port 合法的代理 URL')
    return proxy


DEFAULT_PO_TOKEN_URL = "http://127.0.0.1:4416"


def _po_token_provider_url() -> str:
    return (os.getenv('PO_TOKEN_PROVIDER_URL', DEFAULT_PO_TOKEN_URL).strip().rstrip('/') or DEFAULT_PO_TOKEN_URL)


def check_po_token_server(url: str = DEFAULT_PO_TOKEN_URL) -> bool:
    """检查 PO Token 服务是否运行。"""
    base = (url or DEFAULT_PO_TOKEN_URL).strip().rstrip('/')
    if not base:
        return False
    try:
        import urllib.request
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"{base}/ping", timeout=2) as response:
            return 200 <= getattr(response, 'status', 200) < 300
    except Exception:
        return False


def get_max_video_height() -> int:
    """读取并校验最高下载分辨率。"""
    value = os.getenv('MAX_VIDEO_HEIGHT', '1080').strip()
    try:
        height = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"MAX_VIDEO_HEIGHT 必须为正整数，当前值: {value!r}") from exc
    if height <= 0:
        raise ValueError(f"MAX_VIDEO_HEIGHT 必须为正整数，当前值: {value!r}")
    return height


def _append_common_args(command: list, ignore_config: bool = False) -> list:
    if ignore_config:
        # ytd doctor, not a business command, owns the version-age reminder.
        command.extend(['--ignore-config', '--no-update'])
    if proxy := configured_proxy():
        command.extend(['--proxy', proxy])
    return command


def _append_po_token_args(command: list, enabled: bool, provider_url: str = '',
                          *, disable: bool = False) -> list:
    if enabled:
        command.extend([
            '--remote-components', 'ejs:github',
            '--extractor-args', 'youtube:player_client=mweb',
        ])
        normalized = provider_url.strip().rstrip('/')
        if normalized and normalized != DEFAULT_PO_TOKEN_URL:
            command.extend([
                '--extractor-args', f'youtubepot-bgutilhttp:base_url={normalized}',
            ])
    elif disable:
        command.extend(['--extractor-args', 'youtube:fetch_pot=never'])
    return command


def _node_runtime():
    node = runtime_tool('NODE', 'node')
    return f'node:{node}' if os.path.isabs(node) else node


def _bilibili_args(command, extractor, cookies_path):
    # 不继承本机 yt-dlp 凭证；只允许本次资源对应的解析器。
    _append_common_args(command, ignore_config=True)
    command.extend(['--use-extractors', extractor])
    if cookies_path:
        command.extend(['--cookies', cookies_path])
    return command


def _bilibili_command(url, options, extractor, cookies_path):
    command = [runtime_tool('YT_DLP', 'yt-dlp'), *options]
    return _bilibili_args(command, extractor, cookies_path) + [url]


def _bilibili_json(command, operation):
    result = run_tool(command, capture_output=True, text=True, encoding='utf-8', errors='replace')
    if result.returncode:
        reason = bilibili.error_reason(result.stderr) or '平台或下载工具未返回所请求的数据'
        raise bilibili.BilibiliError(bilibili.error_detail(result.stderr), f'{operation}失败：{reason}')
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        raise RuntimeError(f'{operation}失败：yt-dlp 未返回有效 JSON') from None


def _bilibili_part_resource(resource, cookies_path, query=None):
    """共用分 P 边界校验；逐字稿入口可传入支持取消和超时的查询器。"""
    query = query or _bilibili_json
    if resource.part > 1:
        # 不依赖 yt-dlp 对越界 p 的处理：某些客户端仍可能拿到默认 P 的播放数据。
        # 仅用平铺模式查看第 N 个分 P 的网址，不解析或下载整套，也不解析该 P 的媒体。
        probe = query(_bilibili_command(
            resource.archive_url, ['--simulate', '--yes-playlist', '--flat-playlist',
                                   '--playlist-items', str(resource.part), '--ignore-no-formats-error',
                                   '--dump-single-json', '--no-warnings'], 'BiliBili', cookies_path),
            '校验 B 站分 P')
        if not isinstance(probe, dict):
            raise RuntimeError('B 站未返回可校验的分 P 数据')
        if probe.get('_type') != 'playlist' or probe.get('entries') == []:
            raise ValueError(f'B 站分 P p={resource.part} 超出范围或不存在')
        parts = probe.get('entries')
        target = None
        if isinstance(parts, list) and len(parts) == 1 and isinstance(parts[0], dict):
            target = bilibili.reported_resource(parts[0].get('url'))
        if (target is None or target.kind != 'video' or target.part != resource.part
                or target.key != probe.get('id') or (resource.key.startswith('BV') and resource.key != target.key)):
            raise RuntimeError('yt-dlp 未返回指定的 B 站分 P，拒绝继续')
        # av 和 BV 入口都用底层实际解析的 BV 号；防止分 P 校验和下载串到不同稿件。
        resource = target
    return resource


def _bilibili_video_info(resource, cookies_path, *, include_parts=True):
    # 目录仅用于 info；download 保留原查询路径，transcript 的边界校验也不变。
    parts = None
    if include_parts:
        # 平铺列表缺少分集标题/时长；一次官方目录查询同时确认 BV、全部分 P 和边界。
        resource, parts = bilibili.fetch_parts(resource, cookies_path, proxy=configured_proxy())
    else:
        resource = _bilibili_part_resource(resource, cookies_path)
    raw = _bilibili_json(build_info_command(resource.url, cookies_path=cookies_path), '获取 B 站视频信息')
    require_single_video_info(raw)
    archive = bilibili.video_identity(raw, resource)
    info = {field: raw.get(field) for field in VIDEO_INFO_FIELDS}
    info['webpage_url'] = f'https://www.bilibili.com/video/{archive}?p={resource.part}'
    if parts is not None:
        info.update(part_count=len(parts), parts=parts)
    info['thumbnail'] = bilibili.image_url(info['thumbnail'])
    info['thumbnails'] = bilibili.thumbnails(info['thumbnails'])
    uid = info['uploader_id']
    info['channel_url'] = f'https://space.bilibili.com/{uid}' if isinstance(uid, str) and uid.isascii() and uid.isdecimal() else None
    return info


def build_info_command(url: str, no_po_token: bool = False,
                       ignore_config: bool = False,
                       use_po_token: bool = None, *, cookies_path: str = None) -> list:
    """构造单视频元数据查询命令。"""
    command = [runtime_tool('YT_DLP', 'yt-dlp'), '--simulate', '--no-playlist', '--dump-single-json',
               '--no-warnings']
    resource = bilibili.parse_url(url)
    if resource:
        bilibili.require_kind(resource, 'video')
        cookies_path = platform_cookies('bilibili') if cookies_path is None else cookies_path
        return _bilibili_args(command, 'BiliBili', cookies_path) + [resource.url]
    youtube = is_youtube_url(url)
    if youtube:
        command.extend(['--no-js-runtimes', '--js-runtimes', _node_runtime()])
    _append_common_args(command, ignore_config=ignore_config)

    if youtube:
        po_token_enabled = os.getenv('PO_TOKEN_ENABLED', 'true').lower() == 'true'
        po_token_url = _po_token_provider_url()
        if use_po_token is None:
            use_po_token = (
                not no_po_token and po_token_enabled and check_po_token_server(po_token_url)
            )
        _append_po_token_args(
            command, use_po_token, po_token_url,
            disable=(no_po_token or not po_token_enabled),
        )
        if cookies_path is None:
            cookies_path = os.getenv('YOUTUBE_COOKIES_PATH', '').strip()
        if cookies_path and Path(cookies_path).is_file():
            command.extend(['--cookies', cookies_path])
    command.append(url)
    return command


def fetch_video_info(url: str, no_po_token: bool = False,
                     ignore_config: bool = False, *, cookies_path: str = None) -> dict:
    """只查询视频元数据，不创建输出目录或下载视频文件。"""
    if resource := resolve_bilibili(url):
        bilibili.require_kind(resource, 'video')
        cookies = platform_cookies('bilibili') if cookies_path is None else cookies_path
        return _bilibili_video_info(resource, cookies)
    require_video_url(url)
    url = url.strip()

    result = run_tool(
        build_info_command(url, no_po_token=no_po_token,
                           ignore_config=ignore_config, cookies_path=cookies_path),
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"获取视频信息失败: {sanitize_sensitive_text(result.stderr.strip())}")

    try:
        raw_info = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"yt-dlp 返回了无效 JSON: {exc}") from exc
    require_single_video_info(raw_info)
    return {**{field: raw_info.get(field) for field in VIDEO_INFO_FIELDS},
            'part_count': None, 'parts': None}


def build_download_command(url: str, output_template: str,
                           use_po_token: bool = False,
                           cookies_path: str = '',
                           ignore_config: bool = False, *, download_subtitles: bool = True,
                           po_token_url: str = '', disable_po_token: bool = False,
                           expected_bilibili_id: str = None) -> list:
    """构造下载命令，便于复用和单测验证配置注入。"""
    max_height = get_max_video_height()
    youtube = is_youtube_url(url)
    resource = bilibili.parse_url(url)
    command = [runtime_tool('YT_DLP', 'yt-dlp'), '--no-playlist']
    if youtube:
        command.extend(['--no-js-runtimes', '--js-runtimes', _node_runtime()])
    if os.getenv('YTD_NATIVE_RUNTIME') == '1':
        ffmpeg = Path(runtime_tool('FFMPEG', 'ffmpeg'))
        ffprobe = Path(runtime_tool('FFPROBE', 'ffprobe'))
        if ffmpeg.parent == ffprobe.parent:
            command.extend(['--ffmpeg-location', str(ffmpeg)])
        # yt-dlp accepts one location, not a separate path for each tool.
        # When installed in different directories its internal lookup uses PATH.
    if resource:
        bilibili.require_kind(resource, 'video')
        _bilibili_args(command, 'BiliBili', cookies_path)
        if expected_bilibili_id:
            command.extend(['--match-filters', f'id={expected_bilibili_id}'])
        url = resource.url
    else:
        _append_common_args(command, ignore_config=ignore_config)
    if youtube:
        _append_po_token_args(command, use_po_token, po_token_url, disable=disable_po_token)

    command.extend([
        '--format',
        f'bestvideo[height<=?{max_height}][ext=mp4]+bestaudio[ext=m4a]/'
        f'best[height<=?{max_height}][ext=mp4]/'
        f'bestvideo[height<=?{max_height}]+bestaudio/best[height<=?{max_height}]',
        '-o', output_template,
    ])
    if youtube and download_subtitles:
        command.extend([
            '--write-subs', '--write-auto-subs',
            '--sub-langs', 'zh,zh-CN,zh-Hans,zh-TW,zh-Hant,en',
            '--sub-format', 'vtt',
        ])
    elif not youtube:
        command.append('--abort-on-unavailable-fragments')
    command.extend(['--print', f'after_move:{VIDEO_PATH_MARKER}%(filepath)j',
                    '--no-write-thumbnail', '--progress'])

    rate_limit = os.getenv('YT_DLP_RATE_LIMIT', '').strip()
    if rate_limit:
        command.extend(['--limit-rate', rate_limit])
    if youtube and cookies_path and Path(cookies_path).is_file():
        command.extend(['--cookies', cookies_path])
    command.append(url)
    return command


def build_channel_list_command(url: str, limit: int,
                               ignore_config: bool = False, *, cookies_path: str = None) -> list:
    """构造只模拟、不下载频道/播放列表条目的 yt-dlp 命令。"""
    if limit <= 0:
        raise ValueError("--limit 必须是正整数")
    if resource := bilibili.parse_url(url):
        bilibili.require_kind(resource, 'space', 'collection', 'series')
        extractor = {'space': 'BilibiliSpaceVideo', 'collection': 'BilibiliCollectionList',
                     'series': 'BilibiliSeriesList'}[resource.kind]
        cookies = platform_cookies('bilibili') if cookies_path is None else cookies_path
        return _bilibili_command(resource.url, ['--simulate', '--flat-playlist', '--playlist-end', str(limit),
                                               '--dump-single-json', '--no-warnings'], extractor, cookies)
    if not is_youtube_url(url) or classify_youtube_url(url) not in ('channel', 'playlist'):
        raise ValueError('list 需要 YouTube 频道、播放列表或 B 站 UP 主空间、合集、系列网址')
    return _flat_command(url, ['--playlist-end', str(limit), '--dump-json'], ignore_config, cookies_path)


def _flat_command(url: str, options: list, ignore_config: bool, cookies_path: str) -> list:
    command = [runtime_tool('YT_DLP', 'yt-dlp'), '--simulate', '--flat-playlist', *options, '--no-warnings']
    if os.getenv('YTD_NATIVE_RUNTIME') == '1':
        command.extend(['--no-js-runtimes', '--js-runtimes', _node_runtime()])
    _append_common_args(command, ignore_config=ignore_config)
    if os.getenv('PO_TOKEN_ENABLED', 'true').lower() != 'true':
        command.extend(['--extractor-args', 'youtube:fetch_pot=never'])
    if cookies_path and is_youtube_url(url):
        command.extend(['--cookies', cookies_path])
    return command + [url]


def fetch_channel_info(url: str, ignore_config: bool = False, *, cookies_path: str = None) -> dict:
    """只取频道本身的资料；空范围避免展开视频或子栏目。"""
    if resource := resolve_bilibili(url):
        bilibili.require_kind(resource, 'space')
        cookies = platform_cookies('bilibili') if cookies_path is None else cookies_path
        return bilibili.fetch_profile(resource, cookies, proxy=configured_proxy())
    if not is_youtube_url(url) or classify_youtube_url(url) != 'channel':
        raise ValueError('查询频道资料需要 YouTube 频道或 B 站 UP 主空间网址')
    command = _flat_command(url, ['--playlist-items', '1:0', '--dump-single-json'], ignore_config, cookies_path)
    result = run_tool(command, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f'查询频道失败: {sanitize_sensitive_text(result.stderr.strip())}')
    try:
        info = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError('yt-dlp 返回了无效的频道 JSON') from exc
    if not isinstance(info, dict) or not info.get('channel_id'):
        raise RuntimeError('yt-dlp 未返回频道 ID，无法确认频道资料')

    # 图片列表混有横幅和头像，不能把默认缩略图当作头像。
    images = {item.get('id'): item['url'] for item in info.get('thumbnails') or []
              if isinstance(item, dict) and is_web_url(item.get('url'))}
    return {
        'channelId': info['channel_id'],
        'channelName': info.get('channel') or info.get('uploader') or info.get('title'),
        'channelUrl': info.get('channel_url') or f"https://www.youtube.com/channel/{info['channel_id']}",
        'avatarUrl': images.get('avatar_uncropped'),
        'bannerUrl': images.get('banner_uncropped'),
        'description': info.get('description'),
        'subscriberCount': info.get('channel_follower_count'),
    }


def enumerate_videos(url: str, limit: int, ignore_config: bool = False, *, cookies_path: str = None) -> dict:
    """用 flat-playlist 枚举频道或播放列表中的视频条目。"""
    if resource := resolve_bilibili(url):
        command = build_channel_list_command(resource.url, limit, ignore_config=ignore_config, cookies_path=cookies_path)
        raw = _bilibili_json(command, '枚举 B 站列表')
        entries = bilibili.checked_entries(raw, resource, limit)
        return {'url': resource.url, 'count': len(entries), 'entries': entries}
    command = build_channel_list_command(url, limit, ignore_config=ignore_config, cookies_path=cookies_path)
    result = run_tool(command, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"枚举视频失败: {sanitize_sensitive_text(result.stderr.strip())}")

    entries = []
    for line in result.stdout.splitlines():
        if not line.strip():
            continue
        try:
            raw_entry = json.loads(line)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"yt-dlp 返回了无效条目 JSON: {exc}") from exc
        video_id = raw_entry.get('id')
        entry_url = raw_entry.get('webpage_url') or raw_entry.get('url')
        if video_id and (not entry_url or entry_url == video_id):
            entry_url = f'https://www.youtube.com/watch?v={video_id}'
        entries.append({
            'id': video_id,
            'url': entry_url,
            'title': raw_entry.get('title'),
            'duration': raw_entry.get('duration'),
            'thumbnails': raw_entry.get('thumbnails'),
        })

    return {'url': url, 'count': len(entries), 'entries': entries}


def get_ytdlp_version() -> str:
    """返回 yt-dlp 当前版本；命令不可用时返回空字符串。"""
    try:
        result = subprocess.run(
            ['yt-dlp', '--version'], capture_output=True, text=True, timeout=10
        )
    except (OSError, subprocess.TimeoutExpired):
        return ''
    return result.stdout.strip() if result.returncode == 0 else ''


def warn_if_ytdlp_outdated(today: date = None) -> str:
    """版本日期超过 90 天时提示升级，不自动改动用户环境。"""
    version = get_ytdlp_version()
    match = YTDLP_DATE_PATTERN.fullmatch(version)
    if match:
        try:
            released = datetime.strptime(version, '%Y.%m.%d').date()
            age = ((today or date.today()) - released).days
            if age > 90:
                print(
                    f"⚠️  yt-dlp 版本 {version} 已有 {age} 天；可运行 "
                    "--upgrade-ytdlp 或 pip install -U yt-dlp 升级。",
                    file=sys.stderr,
                )
        except ValueError:
            pass
    return version


def upgrade_ytdlp() -> bool:
    """显式升级 yt-dlp，并报告升级后的版本。"""
    try:
        result = subprocess.run(
            [sys.executable, '-m', 'pip', 'install', '-U', 'yt-dlp'],
            capture_output=True,
            text=True,
        )
    except OSError as exc:
        print(f"❌ yt-dlp 升级失败: {exc}", file=sys.stderr)
        return False
    if result.returncode != 0:
        details = result.stderr.strip() or result.stdout.strip()
        print(f"❌ yt-dlp 升级失败: {sanitize_sensitive_text(details)}", file=sys.stderr)
        print("请检查 pip 和网络，或手动运行: pip install -U yt-dlp", file=sys.stderr)
        return False

    version = get_ytdlp_version()
    if not version:
        print("⚠️  升级命令已完成，但无法读取 yt-dlp --version。", file=sys.stderr)
        return False
    print(f"✅ yt-dlp 已升级/确认版本: {version}")
    return True


def _download_bilibili_subtitle(url, video_path, identifier, cookies_path):
    # 单独获取字幕：字幕接口错误不应阻止视频下载，且不能串用磁盘上的旧字幕。
    try:
        with TemporaryDirectory(prefix='.ytd-sub-', dir=video_path.parent) as temp:
            directory = Path(temp)
            template = str(directory).replace('%', '%%') + os.sep + '%(id)s.%(ext)s'
            command = _bilibili_command(url, [
                '--skip-download', '--no-simulate', '--no-playlist', '--match-filters', f'id={identifier}',
                '--write-subs', '--write-auto-subs', '--sub-langs', bilibili.SUB_LANGS, '--sub-format', 'srt/vtt',
                '--no-write-thumbnail', '-o', template,
            ], 'BiliBili', cookies_path)
            result = run_tool(command, capture_output=True, text=True, encoding='utf-8', errors='replace')
            subtitle, tried_conversion = bilibili.publish_subtitle(directory, video_path, identifier)
            if subtitle:
                return subtitle
            reason = bilibili.error_reason(result.stderr)
            if tried_conversion:
                reason = '字幕格式无效或 VTT 转换失败'
            elif not reason:
                reason = '字幕请求失败' if result.returncode else '未提供可用的中英文字幕（弹幕不是字幕）'
    except OSError:
        reason = '无法保存或转换字幕文件'
    print(f'⚠️  B 站字幕不可用：{reason}；视频已保存：{video_path}', file=sys.stderr)
    return None


def download_video(url: str, output_dir: str = None,
                   no_po_token: bool = False,
                   ignore_config: bool = False, *, auto_transcribe: bool = None,
                   download_subtitles: bool = True, transcriber=None, cookies_path: str = None) -> dict:
    """没有平台字幕时，才按照本次下载策略决定是否转写。"""
    resource = resolve_bilibili(url)
    url = resource.url if resource else url.strip()
    require_video_url(url)
    youtube = is_youtube_url(url)
    if auto_transcribe is None:
        if resource and download_subtitles:
            value = os.getenv('AUTO_TRANSCRIBE', 'false').strip().lower()
            if value not in ('true', 'false'):
                raise ValueError('AUTO_TRANSCRIBE 必须为 true 或 false')
            auto_transcribe = value == 'true'
        else:
            auto_transcribe = youtube and download_subtitles
    if not download_subtitles:
        auto_transcribe = False
    if resource and cookies_path is None:
        cookies_path = platform_cookies('bilibili')

    # 在创建输出目录或查询视频前拒绝错误配置。
    get_max_video_height()
    configured_proxy()

    if output_dir is None:
        output_dir = Path.cwd()
    else:
        output_dir = Path(output_dir)

    print("🎬 开始下载视频...")
    print(f"   URL: {sanitize_sensitive_text(url)}")
    print(f"   输出目录: {output_dir}")

    po_token_enabled = os.getenv('PO_TOKEN_ENABLED', 'true').lower() == 'true'
    po_token_url = _po_token_provider_url()
    use_po_token = (
        youtube and not no_po_token and po_token_enabled and check_po_token_server(po_token_url)
    )
    if use_po_token:
        print(f"   ✅ PO Token 服务已启用: {po_token_url}")
    elif youtube and po_token_enabled and not no_po_token:
        print("   ⚠️  PO Token 服务未运行，尝试其他方式...")

    print("\n📊 获取视频信息...")
    if resource:
        info = _bilibili_video_info(resource, cookies_path, include_parts=False)
        url = info['webpage_url']
        output_dir = output_dir.expanduser().resolve()
    else:
        info_result = run_tool(
            build_info_command(url, no_po_token=no_po_token, ignore_config=ignore_config,
                               use_po_token=use_po_token, cookies_path=cookies_path),
            capture_output=True, text=True,
        )
        if info_result.returncode != 0:
            raise RuntimeError(f"获取视频信息失败: {sanitize_sensitive_text(info_result.stderr.strip())}")
        try:
            raw_info = json.loads(info_result.stdout)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"yt-dlp 返回了无效 JSON: {exc}") from exc
        require_single_video_info(raw_info)
        info = {field: raw_info.get(field) for field in VIDEO_INFO_FIELDS}

    output_dir = ensure_directory(output_dir)
    title = info.get('title') or 'Unknown'
    duration = info.get('duration')
    video_id = info.get('id') or 'unknown'
    print(f"   标题: {title}")
    print(f"   时长: {get_video_duration_display(duration or 0)}")
    print(f"   视频ID: {video_id}")

    print("\n📥 开始下载...")
    if resource:
        # yt-dlp 的旧返回有时不带 _p1；文件名始终带稿件实际 BV 号和分 P。
        archive = urlsplit(url).path.rsplit('/', 1)[-1]
        stem = f'{archive}_p{resource.part}'
        filename = f'{stem}.%(ext)s'
    elif youtube:
        filename = f'{video_id}.%(ext)s'
    else:
        url_hash = hashlib.sha256(url.encode('utf-8')).hexdigest()[:16]
        filename = f'%(id)s-{url_hash}.%(ext)s'
    output_template = str(output_dir / filename)
    if cookies_path is None:
        cookies_path = os.getenv('YOUTUBE_COOKIES_PATH', '').strip()
    # yt-dlp 将目录里的 % 也当作模板转义字符。
    if resource:
        output_template = str(output_dir).replace('%', '%%') + os.sep + filename
    download_cmd = build_download_command(
        url, output_template, use_po_token=use_po_token,
        cookies_path=cookies_path, ignore_config=ignore_config,
        download_subtitles=download_subtitles,
        po_token_url=po_token_url,
        disable_po_token=(no_po_token or not po_token_enabled),
        expected_bilibili_id=video_id if resource else None,
    )
    encoding = {'encoding': 'utf-8', 'errors': 'replace'} if resource else {}
    download_result = run_tool(download_cmd, capture_output=True, text=True, **encoding)
    if download_result.returncode != 0:
        if resource:
            reason = bilibili.error_reason(download_result.stderr) or '下载工具未能保存指定视频'
            raise RuntimeError(f'B 站视频下载失败：{reason}')
        safe_stderr = sanitize_sensitive_text(download_result.stderr or '').strip()
        detail = f": {safe_stderr}" if safe_stderr else ''
        raise RuntimeError(f"视频下载失败，yt-dlp 退出码 {download_result.returncode}{detail}")
    video_path = None
    visible_lines = []
    for line in download_result.stdout.splitlines(keepends=True):
        if not line.startswith(VIDEO_PATH_MARKER):
            visible_lines.append(line)
            continue
        try:
            path = json.loads(line[len(VIDEO_PATH_MARKER):])
        except json.JSONDecodeError as exc:
            raise RuntimeError('yt-dlp 返回了无效的视频路径') from exc
        if not isinstance(path, str) or not path:
            raise RuntimeError('yt-dlp 未返回有效的视频路径')
        if resource and video_path is not None:
            raise RuntimeError('yt-dlp 返回了多个 B 站视频路径，拒绝继续')
        video_path = Path(path)
    if resource and video_path and (video_path.parent != output_dir or video_path.stem != stem or video_path.is_symlink()):
        raise RuntimeError('yt-dlp 未返回当前 B 站分 P 的保存路径')
    visible_stdout = ''.join(visible_lines)
    if youtube and video_path is None:  # 兼容未报告最终路径的旧版本
        for ext in ('.mp4', '.webm', '.mkv'):
            potential = output_dir / f'{video_id}{ext}'
            if potential.is_file():
                video_path = potential
                break
    if not resource:
        if visible_stdout:
            print(sanitize_sensitive_text(visible_stdout), end='')
        if download_result.stderr:
            print(sanitize_sensitive_text(download_result.stderr), end='', file=sys.stderr)
    if not video_path or not video_path.is_file() or not video_path.stat().st_size:
        raise RuntimeError('下载后未找到有效的视频文件')

    subtitle_path = None
    if resource and download_subtitles:
        subtitle_path = _download_bilibili_subtitle(url, video_path, video_id, cookies_path)
    elif youtube and download_subtitles:
        for lang in ('.zh', '.zh-CN', '.zh-Hans', '.zh-TW', '.zh-Hant', '.en'):
            potential = output_dir / f'{video_id}{lang}.vtt'
            if potential.is_file() and potential.stat().st_size:
                subtitle_path = potential
                break

    file_size = video_path.stat().st_size
    print(f"\n✅ 视频下载完成: {video_path.name}")
    print(f"   大小: {format_file_size(file_size)}")
    if subtitle_path and subtitle_path.exists():
        print(f"✅ 字幕下载完成: {subtitle_path.name}")
    elif auto_transcribe:
        print("⚠️  未找到字幕，将使用 Whisper 生成...")
        generate = transcriber or generate_subtitle_with_whisper
        if resource:
            try:
                with TemporaryDirectory(prefix='.ytd-transcribe-', dir=output_dir) as temp:
                    staging = Path(temp)
                    whisper_result = generate(str(video_path), staging)
                    generated = Path(whisper_result) if whisper_result else None
                    if (not generated or generated.parent != staging or generated.is_symlink()
                            or not generated.is_file() or not generated.stat().st_size):
                        raise RuntimeError('转写未返回当前任务的有效字幕')
                    subtitle_path = video_path.with_suffix('.whisper.vtt')
                    generated.replace(subtitle_path)
            except (DependencyError, RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
                error = DependencyError if isinstance(exc, DependencyError) else RuntimeError
                # 保留本地转写的错误类别与提示，但不回显子进程命令或模型下载链接。
                if isinstance(exc, (DependencyError, ValueError, RuntimeError)):
                    detail = re.sub(r'https?://[^\s<>"\']+', '[网址已隐藏]', str(exc))
                    detail = detail.removesuffix(f'；视频已保存：{video_path}')
                    detail = detail.removesuffix(f'，视频已保存：{video_path}')
                    raise error(f'{detail}；视频已保存：{video_path}') from None
                raise error(f'语音转写失败；视频已保存：{video_path}') from None
        else:
            whisper_result = generate(str(video_path), output_dir)
            if whisper_result:
                subtitle_path = Path(whisper_result)
        if subtitle_path:
            print(f"✅ Whisper 字幕生成完成: {subtitle_path.name}")

    return {
        'video_path': str(video_path),
        'subtitle_path': str(subtitle_path) if subtitle_path else None,
        'title': title,
        'duration': duration,
        'file_size': file_size,
        'video_id': video_id,
    }


def generate_subtitle_with_whisper(video_path: str, output_dir: Path,
                                   language: str = None, *, model: str = None,
                                   cpu: bool = False, local_only: bool = False,
                                   allow_install: bool = True, source: str = 'huggingface',
                                   gpu: int = None, min_memory: int = None) -> str:
    """准备和转写使用同一模型；下载模型不计入转写时限。"""
    try:
        whisper_script = Path(__file__).parent / 'whisper_gpu.py'
        if allow_install and not whisper_script.exists():
            print("   ⚠️  whisper_gpu.py 脚本不存在，跳过自动生成字幕")
            return None

        video_name = Path(video_path).stem
        output_path = output_dir / f'{video_name}.whisper.vtt'
        whisper = [sys.executable]
        if os.getenv('YTD_NATIVE_RUNTIME') == '1':
            whisper.extend(runtime_python_flags())
        whisper.append(str(whisper_script))
        if not allow_install:
            whisper.append('--no-install')
        if model:
            whisper.extend(['--model-path' if Path(model).is_absolute() else '--model', model])
        if not local_only:
            print("   🤖 正在检查本地 Whisper 模型，缺失时才下载...")
            prepare = whisper + ['--prepare-model', '--source', source]
            prepared = subprocess.run(prepare, capture_output=True, text=True)
            if prepared.returncode:
                detail = sanitize_sensitive_text(prepared.stderr.strip() or prepared.stdout.strip())
                if not allow_install:
                    error = DependencyError if prepared.returncode == 3 else RuntimeError
                    raise error(f'模型 {model} 准备失败：{detail}；视频已保存：{video_path}')
                print(f"   ⚠️  Whisper 模型准备失败: {detail}")
                return None

        command = whisper + [video_path, '--local-only', '-o', str(output_path)]
        command.extend(transcription_device_args(cpu, gpu, min_memory))
        if language and re.fullmatch(r'(?:[a-zA-Z]{2,3}|auto)', language.strip()):
            command.extend(['-l', language.strip().lower()])

        print("   🤖 正在使用 Whisper 生成字幕...")
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=600
        )
        if result.returncode == 0 and output_path.exists():
            return str(output_path)
        if not allow_install:
            error = DependencyError if result.returncode == 3 else RuntimeError
            detail = sanitize_sensitive_text(result.stderr.strip() or result.stdout.strip())
            raise error(f'语音转写未生成字幕：{detail}；视频已保存：{video_path}')
        print(f"   ⚠️  Whisper 生成失败: {sanitize_sensitive_text(result.stderr)}")
        return None
    except Exception as exc:
        if not allow_install:
            raise
        print(f"   ⚠️  Whisper 生成出错: {sanitize_sensitive_text(str(exc))}")
        return None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description='查询或下载单个视频；原有 URL 和输出目录位置参数仍可使用。',
        allow_abbrev=False,
    )
    parser.add_argument('url', nargs='?', help='视频网址；--limit 可用于 YouTube 频道/播放列表、B 站空间/合集/系列')
    parser.add_argument('output_dir', nargs='?', help='下载输出目录（默认当前目录）')
    parser.add_argument('--output-dir', dest='output_dir_option',
                        help=argparse.SUPPRESS)
    parser.add_argument('--info-only', action='store_true',
                        help='只查询单视频元数据，并将 JSON 写到标准输出')
    parser.add_argument('--channel-info', action='store_true',
                        help='只查询 YouTube 频道或 B 站 UP 主资料（含头像和横幅），输出 JSON')
    parser.add_argument('--limit', type=int,
                        help='枚举频道/播放列表的前 N 条视频，输出 JSON')
    parser.add_argument('--no-po-token', action='store_true',
                        help='不连接配置的 PO Token 服务')
    parser.add_argument('--ignore-config', action='store_true',
                        help='让 yt-dlp 忽略本机全局配置')
    parser.add_argument('--upgrade-ytdlp', action='store_true',
                        help='显式使用当前 Python 的 pip 升级 yt-dlp')
    return parser


def parse_cli_args(argv=None):
    """解析 CLI，同时保护旧调用中以 ``-`` 开头的第二个位置参数。"""
    raw_args = list(sys.argv[1:] if argv is None else argv)
    help_or_option = {
        '-h', '--help', '--info-only', '--channel-info', '--limit', '--no-po-token',
        '--ignore-config', '--output-dir',
    }
    second_is_known_option = (
        len(raw_args) >= 2
        and (raw_args[1] in help_or_option
             or raw_args[1].startswith('--limit=')
             or raw_args[1].startswith('--output-dir='))
    )
    if (len(raw_args) >= 2
            and is_web_url(raw_args[0])
            and raw_args[1].startswith('-')
            and not second_is_known_option):
        raw_args[1] = f'--output-dir={raw_args[1]}'
    parser = build_parser()
    args = parser.parse_args(raw_args)
    if args.output_dir and args.output_dir_option:
        parser.error('output_dir 位置参数与 --output-dir 不能同时使用')
    args.output_dir = args.output_dir_option or args.output_dir
    return parser, args, raw_args


def main() -> int:
    if sys.argv[1:] == ['--x-workspace']:
        # Private JSON stdin/stdout protocol for the desktop workbench.
        from x_workspace_download import main as workspace_main
        return workspace_main()

    if sys.argv[1:] == ['--youtube-workspace']:
        from youtube_transcript import main as transcript_main
        return transcript_main(build_info_command)

    parser, args, raw_args = parse_cli_args()

    if args.upgrade_ytdlp:
        if len(raw_args) != 1:
            parser.error('--upgrade-ytdlp 必须作为唯一参数独立调用')
        return 0 if upgrade_ytdlp() else 1
    if not args.url:
        parser.error('请提供视频网址，或使用 --upgrade-ytdlp')
    if args.channel_info and (args.info_only or args.limit is not None or args.output_dir is not None):
        parser.error('--channel-info 不能与 --info-only、--limit 或输出目录同时使用')
    if args.info_only and args.limit is not None:
        parser.error('--info-only 与 --limit 不能同时使用')
    if args.limit is not None and args.output_dir is not None:
        parser.error('--limit 模式不接受 output_dir')

    try:
        if not is_web_url(args.url):
            raise ValueError(f"无效的视频网址: {sanitize_sensitive_text(args.url)}")
        if args.channel_info:
            result = fetch_channel_info(args.url, ignore_config=args.ignore_config)
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return 0
        if args.limit is not None:
            result = enumerate_videos(args.url, args.limit,
                                      ignore_config=args.ignore_config)
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return 0
        if args.info_only:
            result = fetch_video_info(args.url, no_po_token=args.no_po_token,
                                      ignore_config=args.ignore_config)
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return 0

        result = download_video(
            args.url, args.output_dir,
            no_po_token=args.no_po_token,
            ignore_config=args.ignore_config,
        )
        print("\n" + "=" * 60)
        print("下载结果 (JSON):")
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(f"❌ 错误: {sanitize_sensitive_text(str(exc))}", file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
