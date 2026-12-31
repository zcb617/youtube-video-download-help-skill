#!/usr/bin/env python3
"""
通用工具函数
提供时间格式转换、文件名清理、路径处理等功能
"""

import argparse
import configparser
import re
import os
import subprocess
import sys
from pathlib import Path
from datetime import datetime
from urllib.parse import parse_qs, urlparse


class DependencyError(RuntimeError):
    pass


# GPU 编号只能是非负整数；区分未指定设备（None）和只传 --gpu。
AUTO_GPU = -1


def user_config():
    windows = os.name == 'nt'
    root = Path(os.getenv('APPDATA' if windows else 'XDG_CONFIG_HOME', ''))
    if not root.is_absolute():
        root = Path.home() / ('AppData/Roaming' if windows else '.config')
    path = root / 'ytd/config.ini'
    config = configparser.ConfigParser(interpolation=None, strict=False, delimiters=('=',),
                                       default_section='__ytd_no_defaults__')
    try:
        config.read(path, encoding='utf-8-sig')
    except configparser.Error as exc:
        raise ValueError(f'无法解析配置文件：{path}') from exc
    return path, config


def platform_cookies(platform, value=None):
    """命令行 > 当前平台配置 > 当前平台环境变量；不为其他网站加载凭证。"""
    if value is None:
        config_path, config = user_config()
        value = config.get(platform, 'cookies', fallback='')
        if value:
            file = Path(value).expanduser()
            value = config_path.parent / file if not file.is_absolute() else file
        else:
            value = os.getenv(f'{platform.upper()}_COOKIES_PATH', '').strip()
            if not value:
                return ''
    file = Path(value).expanduser().absolute()
    if not file.is_file() or not os.access(file, os.R_OK):
        raise ValueError(f'Cookies 文件不存在或不可读：{file}')
    return str(file)


def non_negative_int(value):
    try:
        number = int(value)
        if number >= 0:
            return number
    except ValueError:
        pass
    raise argparse.ArgumentTypeError('必须为非负整数')


def transcription_device_args(cpu, gpu, min_memory):
    args = []
    if cpu:
        args.append('--cpu')
    elif gpu is not None:
        args.append('--gpu')
        if gpu != AUTO_GPU:
            args.append(str(gpu))
    if min_memory is not None:
        args.extend(['--min-memory', str(min_memory)])
    return args


def runtime_python_flags():
    """子进程沿用启动器的库加载策略；系统 Python 不屏蔽用户安装的库。"""
    flags = ['-B', '-X', 'utf8']
    if sys.flags.ignore_environment:
        flags.append('-E')
    if sys.flags.no_user_site:
        flags.append('-s')
    return flags


def runtime_tool(name, fallback):
    """Use the configured tool without checking it or searching PATH."""
    if os.getenv('YTD_NATIVE_RUNTIME') == '1':
        path = os.getenv('YTD_RUNTIME_' + name, '')
        if not os.path.isabs(path):
            raise DependencyError(f'运行配置未记录 {fallback} 的绝对路径')
        return path
    return fallback


def run_tool(command, **kwargs):
    """Report a missing executable only after the requested operation failed."""
    try:
        return subprocess.run(command, **kwargs)
    except FileNotFoundError as exc:
        raise DependencyError(f'无法启动 {command[0]}：{exc}') from exc


def time_to_seconds(time_str: str) -> float:
    """
    将时间字符串转换为秒数

    支持格式:
    - HH:MM:SS.mmm
    - MM:SS.mmm
    - SS.mmm

    Args:
        time_str: 时间字符串

    Returns:
        float: 秒数

    Examples:
        >>> time_to_seconds("01:23:45.678")
        5025.678
        >>> time_to_seconds("23:45.678")
        1425.678
        >>> time_to_seconds("45.678")
        45.678
    """
    # 移除空格
    time_str = time_str.strip()

    # 分割时间部分
    parts = time_str.split(':')

    if len(parts) == 3:
        # HH:MM:SS.mmm
        hours, minutes, seconds = parts
        return int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    elif len(parts) == 2:
        # MM:SS.mmm
        minutes, seconds = parts
        return int(minutes) * 60 + float(seconds)
    else:
        # SS.mmm
        return float(parts[0])


def seconds_to_time(seconds: float, include_hours: bool = True, use_comma: bool = False) -> str:
    """
    将秒数转换为时间字符串

    Args:
        seconds: 秒数
        include_hours: 是否包含小时（即使为0）
        use_comma: 使用逗号分隔毫秒（SRT 格式需要）

    Returns:
        str: 时间字符串

    Examples:
        >>> seconds_to_time(5025.678)
        '01:23:45.678'
        >>> seconds_to_time(1425.678, include_hours=False)
        '23:45.678'
        >>> seconds_to_time(5025.678, use_comma=True)
        '01:23:45,678'
    """
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = seconds % 60

    separator = ',' if use_comma else '.'

    if include_hours or hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:06.3f}".replace('.', separator)
    else:
        return f"{minutes:02d}:{secs:06.3f}".replace('.', separator)


def sanitize_filename(filename: str, max_length: int = 100) -> str:
    """
    清理文件名，移除非法字符

    Args:
        filename: 原始文件名
        max_length: 最大长度

    Returns:
        str: 清理后的文件名

    Examples:
        >>> sanitize_filename("Hello: World?")
        'Hello_World'
        >>> sanitize_filename("AGI 不是时间点，是指数曲线")
        'AGI_不是时间点_是指数曲线'
    """
    # 移除或替换非法字符
    # Windows/Mac/Linux 通用的非法字符
    illegal_chars = r'[<>:"/\\|?*，]'
    filename = re.sub(illegal_chars, '_', filename)

    # 移除开头和结尾的空格和点
    filename = filename.strip('. ')

    # 替换空格为下划线
    filename = filename.replace(' ', '_')

    # 移除连续的下划线
    filename = re.sub(r'_+', '_', filename)
    filename = filename.strip('._ ')
    if not filename:
        filename = 'untitled'

    # 限制长度
    if len(filename) > max_length:
        # 保留扩展名
        name, ext = os.path.splitext(filename)
        if ext:
            max_name_length = max_length - len(ext)
            filename = name[:max_name_length] + ext
        else:
            filename = filename[:max_length]

    return filename or 'untitled'


def create_output_dir(base_dir: str = None) -> Path:
    """
    创建输出目录（带时间戳）

    Args:
        base_dir: 基础目录，默认为当前工作目录下的 youtube-clips

    Returns:
        Path: 输出目录路径

    Examples:
        >>> create_output_dir()
        PosixPath('/path/to/current/dir/youtube-clips/20260121_143022')
    """
    if base_dir is None:
        base_dir = Path.cwd() / "youtube-clips"
    else:
        base_dir = Path(base_dir)

    # 创建带时间戳的子目录
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_dir = base_dir / timestamp

    # 创建目录
    output_dir.mkdir(parents=True, exist_ok=True)

    return output_dir


def format_file_size(size_bytes: int) -> str:
    """
    格式化文件大小为人类可读格式

    Args:
        size_bytes: 文件大小（字节）

    Returns:
        str: 格式化后的大小

    Examples:
        >>> format_file_size(1024)
        '1.0 KB'
        >>> format_file_size(1536)
        '1.5 KB'
        >>> format_file_size(1048576)
        '1.0 MB'
    """
    for unit in ['B', 'KB', 'MB', 'GB', 'TB']:
        if size_bytes < 1024.0:
            return f"{size_bytes:.1f} {unit}"
        size_bytes /= 1024.0
    return f"{size_bytes:.1f} PB"


def parse_time_range(time_range: str) -> tuple:
    """
    解析时间范围字符串

    Args:
        time_range: 时间范围字符串，如 "00:00 - 03:15" 或 "00:00-03:15"

    Returns:
        tuple: (start_seconds, end_seconds)

    Examples:
        >>> parse_time_range("00:00 - 03:15")
        (0.0, 195.0)
        >>> parse_time_range("01:30:00-01:33:15")
        (5400.0, 5595.0)
    """
    # 移除空格并分割
    parts = time_range.replace(' ', '').split('-')
    if len(parts) != 2:
        raise ValueError(f"Invalid time range format: {time_range}")

    start_time = time_to_seconds(parts[0])
    end_time = time_to_seconds(parts[1])

    if start_time >= end_time:
        raise ValueError(f"Start time must be before end time: {time_range}")

    return start_time, end_time


def adjust_subtitle_time(time_seconds: float, offset: float) -> float:
    """
    调整字幕时间戳（用于剪辑后的字幕）

    Args:
        time_seconds: 原始时间（秒）
        offset: 偏移量（秒），通常是剪辑起始时间

    Returns:
        float: 调整后的时间

    Examples:
        >>> adjust_subtitle_time(125.5, 120.0)
        5.5
    """
    adjusted = time_seconds - offset
    return max(0.0, adjusted)  # 确保不为负数


def get_video_duration_display(seconds: float) -> str:
    """
    获取视频时长的显示格式

    Args:
        seconds: 时长（秒）

    Returns:
        str: 格式化的时长

    Examples:
        >>> get_video_duration_display(125.5)
        '02:05'
        >>> get_video_duration_display(3725.5)
        '1:02:05'
    """
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = int(seconds % 60)

    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    else:
        return f"{minutes:02d}:{secs:02d}"


def classify_youtube_url(url: str) -> str:
    """分类 YouTube 视频、播放列表和频道 URL；不支持的地址返回 ``invalid``。"""
    try:
        parsed = urlparse(url.strip())
        port = parsed.port
    except (AttributeError, ValueError):
        return 'invalid'

    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        return 'invalid'
    if port is not None and not 1 <= port <= 65535:
        return 'invalid'

    host = parsed.hostname.lower().rstrip('.')
    path = [part for part in parsed.path.split('/') if part]
    normalized_path = parsed.path[:-1] if parsed.path.endswith('/') else parsed.path
    if host == 'youtu.be' or host.endswith('.youtu.be'):
        if (len(path) == 1 and normalized_path == f'/{path[0]}'
                and re.fullmatch(r'[A-Za-z0-9_-]{11}', path[0])):
            return 'video'
        return 'invalid'
    # if host != 'youtube.com' and not host.endswith('.youtube.com'):
    #     return 'invalid'

    if normalized_path == '/watch':
        video_id = parse_qs(parsed.query).get('v', [None])[0]
        return 'video' if video_id and re.fullmatch(r'[A-Za-z0-9_-]{11}', video_id) else 'invalid'
    if len(path) == 2 and normalized_path == f'/{path[0]}/{path[1]}' and path[0] == 'embed':
        video_id = path[1]
        if video_id == 'videoseries':
            return 'invalid'
        return 'video' if re.fullmatch(r'[A-Za-z0-9_-]{11}', video_id) else 'invalid'
    if len(path) == 2 and normalized_path == f'/{path[0]}/{path[1]}' and path[0] == 'shorts':
        return 'video' if re.fullmatch(r'[A-Za-z0-9_-]{11}', path[1]) else 'invalid'
    if len(path) == 1 and normalized_path == '/playlist' and path[0] == 'playlist':
        return 'playlist' if parse_qs(parsed.query).get('list', [None])[0] else 'invalid'

    if path and path[0].startswith('@'):
        if not path[0][1:] or normalized_path != '/' + '/'.join(path):
            return 'invalid'
        return 'channel' if len(path) == 1 or (len(path) == 2 and path[1] in ('videos', 'shorts')) else 'invalid'
    if len(path) >= 2 and path[0] in ('channel', 'c', 'user'):
        if normalized_path != '/' + '/'.join(path):
            return 'invalid'
        if path[0] == 'channel' and len(path) == 2:
            return 'channel'
        if len(path) == 3 and path[2] in ('videos', 'shorts'):
            return 'channel'

    return 'invalid'


def validate_url(url: str) -> bool:
    """验证 YouTube 视频、频道或播放列表 URL。"""
    return classify_youtube_url(url) != 'invalid'


def ensure_directory(path: Path) -> Path:
    """
    确保目录存在，不存在则创建

    Args:
        path: 目录路径

    Returns:
        Path: 目录路径
    """
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    return path


if __name__ == "__main__":
    # 测试代码
    print("Testing utils.py...")

    # 测试时间转换
    assert abs(time_to_seconds("01:23:45.678") - 5025.678) < 1e-6
    assert abs(time_to_seconds("23:45.678") - 1425.678) < 1e-6
    assert abs(time_to_seconds("45.678") - 45.678) < 1e-6

    # 测试文件名清理
    assert sanitize_filename("Hello: World?") == "Hello_World"
    assert sanitize_filename("AGI 不是时间点，是指数曲线") == "AGI_不是时间点_是指数曲线"
    assert sanitize_filename("///") == "untitled"
    assert sanitize_filename("..") == "untitled"
    assert sanitize_filename("_.._") == "untitled"

    # 测试时间范围解析
    assert parse_time_range("00:00 - 03:15") == (0.0, 195.0)
    assert parse_time_range("01:30:00-01:33:15") == (5400.0, 5595.0)

    # 测试 URL 验证
    assert validate_url("https://youtube.com/watch?v=Ckt1cj0xjRM") == True
    assert validate_url("https://youtu.be/Ckt1cj0xjRM") == True
    assert validate_url("https://youtu.be/Ckt1cj0xjRM/") == True
    assert validate_url("https://youtube.com/embed/Ckt1cj0xjRM") == True
    assert validate_url("https://www.youtube.com/embed/Ckt1cj0xjRM/") == True
    assert validate_url("https://youtube.com/shorts/Ckt1cj0xjRM") == True
    assert validate_url("https://www.youtube.com/shorts/Ckt1cj0xjRM/") == True
    assert validate_url("https://youtu.be/abcdefghijk/extra") == False
    assert validate_url("https://youtube.com/shorts/x") == False
    assert validate_url("https://youtube.com:bad/watch?v=Ckt1cj0xjRM") == False
    assert validate_url("https://youtube.com/embed/videoseries") == False
    assert validate_url("https://youtube.com/playlist/extra?list=PL123") == False
    assert validate_url("https://youtube.com/@") == False
    assert validate_url("https://youtube.com/watch?v=Ckt1cj0xjRM&list=PL123") == True
    assert classify_youtube_url("https://youtube.com/@handle/videos") == 'channel'
    assert classify_youtube_url("https://youtube.com/@handle/shorts") == 'channel'
    assert classify_youtube_url("https://youtube.com/playlist?list=PL123") == 'playlist'
    assert validate_url("invalid_url") == False

    print("✅ All tests passed!")
