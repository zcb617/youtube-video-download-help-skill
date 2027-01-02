"""B 站资源识别、公开资料与字幕；音视频和列表仍由 yt-dlp 处理。"""

from dataclasses import dataclass
from http.cookiejar import LoadError, MozillaCookieJar
import json
import math
import re
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urljoin, urlsplit
from urllib.request import HTTPCookieProcessor, HTTPRedirectHandler, ProxyHandler, Request, build_opener

from utils import time_to_seconds


VIDEO_HOSTS = {'bilibili.com', 'www.bilibili.com', 'm.bilibili.com'}
SPACE_HOST = 'space.bilibili.com'
SHORT_HOST = 'b23.tv'
HOSTS = VIDEO_HOSTS | {SPACE_HOST, SHORT_HOST}
BV = r'BV[A-Za-z0-9]{10}'
ARCHIVE = rf'(?:{BV}|av[1-9][0-9]*)'
SUB_LANGUAGE_PATTERN = r'(?:ai[-_])?(?:zh|en)(?:[-_][a-z0-9]+)*'
SUB_LANGS = f'(?i){SUB_LANGUAGE_PATTERN}'
MAX_REDIRECTS = 5
HTTP_TIMEOUT = 8


class BilibiliError(RuntimeError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Resource:
    kind: str
    url: str
    key: str = ''
    part: int = 1

    @property
    def archive_url(self):
        return f'https://www.bilibili.com/video/{self.key}'


def parse_url(url):
    """只认明确的主机和路径，不把其他站点当成 B 站。"""
    try:
        parsed = urlsplit(url.strip())
        host = (parsed.hostname or '').rstrip('.')
    except (AttributeError, ValueError):
        return None
    if host not in HOSTS:
        return None
    if (parsed.scheme not in ('http', 'https') or parsed.username is not None
            or parsed.netloc.lower().rstrip('.') != host
            or re.search(r'[\x00-\x20\x7f\\]', url.strip())):
        raise ValueError('B 站网址不能包含账号、端口、空白或反斜杠，且必须使用 HTTP(S)')
    path = parsed.path.removesuffix('/')
    query = parse_qs(parsed.query, keep_blank_values=True)
    if host == SHORT_HOST and re.fullmatch(r'/[A-Za-z0-9]+', path):
        # 分享码在路径内，不转发来源追踪参数。
        return Resource('short', f'https://{SHORT_HOST}{path}')
    if host in VIDEO_HOSTS and (match := re.fullmatch(rf'/video/({ARCHIVE})', path)):
        raw = query.get('p', ['1'])
        if len(raw) != 1 or not re.fullmatch(r'[1-9][0-9]{0,8}', raw[0]):
            raise ValueError('B 站分 P 参数 p 必须是一个正整数')
        key = match[1]
        return Resource('video', f'https://www.bilibili.com/video/{key}?p={raw[0]}', key, int(raw[0]))
    if host == SPACE_HOST:
        if match := re.fullmatch(r'/([1-9][0-9]*)(?:/(?:upload/)?video)?', path):
            return Resource('space', f'https://{SPACE_HOST}/{match[1]}/video', match[1])
        if match := re.fullmatch(r'/([1-9][0-9]*)/(?:channel/(collection|series)detail|lists/([1-9][0-9]*))', path):
            uid, kind, sid = match.groups()
            if kind:
                values = query.get('sid', [])
                if len(values) != 1 or not re.fullmatch(r'[1-9][0-9]*', values[0]):
                    raise ValueError('B 站合集或系列网址需要有效的 sid 参数')
                sid = values[0]
            else:
                types = query.get('type', ['season'])
                if types not in (['season'], ['series']):
                    raise ValueError('只支持 B 站合集或系列网址')
                kind = 'series' if types == ['series'] else 'collection'
            kind_arg = 'series' if kind == 'series' else 'season'
            return Resource(kind, f'https://{SPACE_HOST}/{uid}/lists/{sid}?type={kind_arg}', f'{uid}_{sid}')
    raise ValueError('不支持此 B 站网址；请使用普通视频、UP 主空间、合集或系列的完整网址')


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _opener(proxy, *handlers):
    if proxy and urlsplit(proxy).scheme not in ('http', 'https'):
        raise ValueError('B 站短链、UP 主资料及 info 分 P 目录查询仅支持 HTTP(S) 代理；视频下载及列表仍支持 yt-dlp 代理')
    return build_opener(ProxyHandler({'https': proxy} if proxy else None), NoRedirect(), *handlers)


def resolve_short(resource, proxy=''):
    """每次只请求已验证的短链，长网址只校验、不在解析阶段访问。"""
    opener = _opener(proxy)
    seen = set()
    hint = '无法确认 B 站短链的目标，请粘贴完整网址'
    for _ in range(MAX_REDIRECTS):
        if resource.url in seen:
            break
        seen.add(resource.url)
        try:
            with opener.open(Request(resource.url, headers={'User-Agent': 'Mozilla/5.0'}), timeout=HTTP_TIMEOUT):
                break  # HTTP 200 / HTML 或脚本跳转不是可信长网址。
        except HTTPError as exc:
            with exc:
                if exc.code not in (301, 302, 303, 307, 308):
                    break
                locations = exc.headers.get_all('Location') or []
                if len(locations) != 1:
                    break
                location = locations[0]
                if re.search(r'[\x00-\x20\x7f\\]', location):
                    break
            try:
                target = urljoin(resource.url, location)
                if urlsplit(target).scheme != 'https':
                    break
                resource = parse_url(target)
            except ValueError:
                break
            if resource is None:
                break
            if resource.kind != 'short':
                return resource
        except (URLError, OSError, ValueError):
            break
    raise RuntimeError(hint)


def require_kind(resource, *kinds):
    if resource.kind not in kinds:
        if resource.kind == 'video':
            raise ValueError('此命令需要 UP 主空间、合集或系列网址；单个视频请用 info 或 download')
        if kinds == ('space',):
            raise ValueError('channel 需要 B 站 UP 主空间网址；合集或系列请用 list')
        raise ValueError('此命令需要单个 B 站视频网址；UP 主投稿、合集或系列请用 list')


def error_reason(text='', code=None):
    """只报告能识别的原因，不回显底层含签名网址或登录内容的日志。"""
    msg = (text or '').lower()
    if code is None and (status := re.search(
            r'(?:request (?:failed|is rejected by server|is blocked by server)|http error|could not access playlist:)\s*\(?(-?\d{3})\b', msg)):
        code = int(status[1])
    if (code in (-352, -401, -412, -509, 352, 412, 429)
            or any(word in msg for word in ('rate limit', 'blocked by server', 'risk control', '访问频繁'))):
        return '访问频繁或请求被平台拦截，请稍后重试'
    if (code in (-101, -111, 401)
            or any(word in msg for word in ('not logged in', 'login required', 'log in', 'logged in',
                                            'need to login', 'cookie has expired', 'cookies are no longer valid', '未登录', '登录失效'))):
        return '需要登录或登录已失效，请检查 B 站 Cookies'
    if (code in (-403, 403, 451)
            or any(word in msg for word in ('private', 'supporter-only', 'premium', '403', 'permission', 'forbidden',
                                            '无权', '权限不足', '充电专属'))):
        return '当前账号权限不足或内容受访问限制'
    if (code in (-404, 404) or any(word in msg for word in ('404', 'deleted', 'not found', '不存在', '已删除'))):
        return '资源不存在、已删除或当前地区不可用'
    if (isinstance(code, int) and 500 <= code <= 599
            or any(word in msg for word in ('timed out', 'timeout', 'network', 'connection', 'certificate',
                                            'unable to download', 'http error 5', 'proxy', '网络'))):
        return '网络请求失败，请检查网络或代理'
    if 'cookie' in msg:
        return '无法使用 B 站 Cookies 文件，请检查是否为有效的 Netscape 格式'
    return None


def error_detail(text='', code=None):
    """沿用同一原因判定，只为已确认的资源/权限错误提供细分码。"""
    return {'资源不存在、已删除或当前地区不可用': 'video_unavailable',
            '当前账号权限不足或内容受访问限制': 'private_or_members_only'}.get(error_reason(text, code))


def _network_error(exc):
    return error_reason(str(exc), getattr(exc, 'code', None)) or '网络请求失败，请检查网络或代理'


def _cookie_opener(cookies_path, proxy):
    """公开元数据请求共用平台 Cookie 加载和代理规则。"""
    handlers = []
    if cookies_path:
        jar = MozillaCookieJar(cookies_path)
        try:
            jar.load(ignore_discard=True, ignore_expires=True)
            # 与 yt-dlp 一致：导出工具常用 0 表示会话 Cookie，而非 1970 年过期。
            for cookie in jar:
                if cookie.expires == 0:
                    cookie.expires = None
                    cookie.discard = True
            jar.clear_expired_cookies()
        except (LoadError, OSError, ValueError):
            raise RuntimeError('无法读取 B 站 Cookies 文件，请检查是否为有效的 Netscape 格式') from None
        handlers.append(HTTPCookieProcessor(jar))
    return _opener(proxy, *handlers)


def _api_data(url, referer, operation, cookies_path, proxy):
    opener = _cookie_opener(cookies_path, proxy)
    request = Request(url, headers={'User-Agent': 'Mozilla/5.0', 'Referer': referer})
    try:
        with opener.open(request, timeout=HTTP_TIMEOUT) as response:
            payload = json.loads(response.read(4 * 1024 * 1024))
    except (URLError, OSError) as exc:
        raise BilibiliError(error_detail(str(exc), getattr(exc, 'code', None)),
                            f'{operation}失败：{_network_error(exc)}') from None
    except ValueError:
        raise RuntimeError(f'{operation}失败：B 站未返回有效的公开资料，请稍后重试') from None
    if not isinstance(payload, dict) or type(payload.get('code')) is not int or payload['code'] != 0:
        code = payload.get('code') if isinstance(payload, dict) else None
        reason = error_reason(code=code) or '平台未返回公开资料'
        raise BilibiliError(error_detail(code=code), f'{operation}失败：{reason}')
    return payload.get('data')


def fetch_parts(resource, cookies_path='', proxy=''):
    """一次 view 查询获取全目录并校验边界，不逐 P 请求或获取媒体文件。"""
    query = f'bvid={resource.key}' if resource.key.startswith('BV') else f'aid={resource.key[2:]}'
    data = _api_data(f'https://api.bilibili.com/x/web-interface/view?{query}',
                     resource.archive_url, '查询 B 站分 P 目录', cookies_path, proxy)
    if not isinstance(data, dict):
        raise RuntimeError('B 站未返回有效的分 P 目录')
    redirect = data.get('redirect_url')
    if isinstance(redirect, str) and redirect and not urlsplit(redirect).path.startswith('/video/'):
        raise BilibiliError('unsupported_video', '该 B 站内容为番剧、电影或课堂，不是普通投稿视频')
    if data.get('is_upower_exclusive') is True and not data.get('is_upower_play'):
        raise BilibiliError('private_or_members_only', '该 B 站视频为充电专属视频，当前账号无权观看完整内容')
    archive, aid = data.get('bvid'), data.get('aid')
    if (not isinstance(archive, str) or not re.fullmatch(BV, archive)
            or type(aid) is not int or aid <= 0
            or (resource.key.startswith('BV') and archive != resource.key)
            or (resource.key.startswith('av') and aid != int(resource.key[2:]))):
        raise RuntimeError('B 站分 P 目录的稿件身份与请求不符')
    count, pages = data.get('videos'), data.get('pages')
    if type(count) is not int or count < 1 or not isinstance(pages, list) or len(pages) != count:
        raise RuntimeError('B 站分 P 目录缺失或总数不一致')
    parts = {}
    for page in pages:
        if not isinstance(page, dict):
            raise RuntimeError('B 站返回了无效的分 P 目录条目')
        number = page.get('page')
        if type(number) is not int or not 1 <= number <= count or number in parts:
            raise RuntimeError('B 站分 P 目录序号重复或不完整')
        title = page.get('part')
        if title is None or (isinstance(title, str) and not title.strip()):
            title = data.get('title')
        if not isinstance(title, str) or not title.strip():
            raise RuntimeError('B 站未返回有效的分集标题或稿件标题')
        duration = page.get('duration')
        parts[number] = {
            'part': number, 'title': title,
            'duration': duration if type(duration) in (int, float) and 0 <= duration < math.inf else None,
            'url': f'https://www.bilibili.com/video/{archive}?p={number}',
        }
    if resource.part > count:
        raise ValueError(f'B 站分 P p={resource.part} 超出范围或不存在')
    target = Resource('video', f'https://www.bilibili.com/video/{archive}?p={resource.part}', archive, resource.part)
    return target, [parts[number] for number in range(1, count + 1)]


def fetch_profile(resource, cookies_path='', proxy=''):
    """yt-dlp 的投稿解析器只确认投稿列表 ID，公开名片另行补足。"""
    uid = resource.key
    data = _api_data(f'https://api.bilibili.com/x/web-interface/card?mid={uid}&photo=true',
                     f'https://{SPACE_HOST}/{uid}/', '查询 B 站 UP 主资料', cookies_path, proxy)
    card = data.get('card') if isinstance(data, dict) else None
    if not isinstance(card, dict) or str(card.get('mid')) != uid or not optional_text(card.get('name')):
        raise RuntimeError('B 站未返回相符的用户编号和昵称，无法确认 UP 主身份')
    space = data.get('space')
    followers = data.get('follower')
    if type(followers) is not int or followers < 0:
        followers = card.get('fans')
    return {'channelId': uid, 'channelName': card['name'], 'channelUrl': f'https://{SPACE_HOST}/{uid}',
            'avatarUrl': image_url(card.get('face')),
            'bannerUrl': image_url(space.get('l_img')) if isinstance(space, dict) else None,
            'description': optional_text(card.get('sign')),
            'subscriberCount': followers if type(followers) is int and followers >= 0 else None}


def optional_text(value):
    return value if isinstance(value, str) else None


def image_url(value):
    # B 站公开图片 CDN；避免把任意带签名的直链或用户信息输出为头像/缩略图。
    if not isinstance(value, str):
        return None
    try:
        parsed = urlsplit('https:' + value if value.startswith('//') else value)
        host = parsed.hostname or ''
        if (parsed.scheme in ('http', 'https') and parsed.netloc == host
                and any(host.endswith('.' + domain) for domain in ('hdslb.com', 'biliimg.com', 'bilivideo.com'))
                and parsed.path.startswith('/bfs/')):
            return f'https://{host}{parsed.path}'
    except ValueError:
        pass
    return None


def thumbnails(values):
    if not isinstance(values, list):
        return None
    result = []
    for value in values:
        if isinstance(value, dict) and (url := image_url(value.get('url'))):
            item = {key: value[key] for key in ('width', 'height') if type(value.get(key)) is int}
            result.append({'url': url, **item})
    return result or None


def video_identity(info, resource):
    identifier = info.get('id')
    match = re.fullmatch(rf'({BV})(?:_p([1-9][0-9]*))?', identifier or '') if isinstance(identifier, str) else None
    if (not match or (resource.key.startswith('BV') and match[1] != resource.key)
            or (match[2] or '1') != str(resource.part)):
        raise RuntimeError('yt-dlp 未返回指定的 B 站稿件或分 P，拒绝继续')
    return match[1]


def reported_resource(url):
    """底层报告的不支持/畸形网址，不属于用户参数错误。"""
    try:
        return parse_url(url) if isinstance(url, str) else None
    except ValueError:
        return None


def checked_entries(raw, resource, limit):
    if (not isinstance(raw, dict) or raw.get('_type') != 'playlist' or str(raw.get('id')) != resource.key
            or not isinstance(raw.get('entries'), list)):
        raise RuntimeError('yt-dlp 未返回所请求的 B 站列表，无法确认条目')
    entries = []
    for entry in raw['entries']:
        if not isinstance(entry, dict):
            raise RuntimeError('yt-dlp 返回了无效的 B 站列表条目')
        # 投稿页有时夹有隐藏式合集，不把合集伪装成一条可下载视频。
        if resource.kind == 'space' and entry.get('ie_key') == 'BilibiliCollectionList':
            continue
        target = reported_resource(entry.get('webpage_url') or entry.get('url'))
        if target is None or target.kind != 'video':
            raise RuntimeError('yt-dlp 未返回有效的 B 站列表视频网址')
        duration = entry.get('duration')
        entries.append({'id': target.key, 'url': target.url, 'title': optional_text(entry.get('title')),
                        'duration': duration if type(duration) in (float, int) and 0 <= duration < math.inf else None,
                        'thumbnails': thumbnails(entry.get('thumbnails'))})
        if len(entries) == limit:
            break
    return entries


SRT_TIME = r'\d{2,}:[0-5]\d:[0-5]\d,\d{3}'
VTT_TIME = r'(?:\d{2,}:)?[0-5]\d:[0-5]\d\.\d{3}'


def subtitle_vtt(source):
    """验证至少有一条可用字幕；转换 SRT 时只改时间行，不改字幕文本。"""
    return subtitle_text_vtt(source.read_text(encoding='utf-8-sig'), is_vtt=source.suffix == '.vtt')


def subtitle_text_vtt(data, *, is_vtt):
    """给文件转换和仅逐字稿下载共用同一套格式校验。"""
    data = data.replace('\r\n', '\n').strip('\n')
    blocks = re.split(r'\n[ \t]*\n', data)
    if is_vtt and not re.match(r'^WEBVTT(?:$|[ \t\n])', blocks.pop(0)):
        raise ValueError('无效的 VTT 文件头')
    time_pattern = VTT_TIME if is_vtt else SRT_TIME
    timing = re.compile(rf'({time_pattern})[ \t]+-->[ \t]+({time_pattern})(?:[ \t].*)?')
    cues = []
    for block in blocks:
        lines = block.split('\n')
        if is_vtt and (lines[0] in ('STYLE', 'REGION', 'NOTE') or lines[0].startswith(('NOTE ', 'NOTE\t'))):
            continue
        index = 0 if timing.fullmatch(lines[0]) else 1
        match = timing.fullmatch(lines[index]) if index < len(lines) else None
        if not match or not any(line.strip() for line in lines[index + 1:]):
            raise ValueError('字幕块没有有效的时间或正文')
        start, end = (value.replace(',', '.') for value in match.groups())
        if time_to_seconds(start) >= time_to_seconds(end):
            raise ValueError('字幕起止时间无效')
        cues.append('\n'.join([f'{start} --> {end}', *lines[index + 1:]]))
    if not cues:
        raise ValueError('字幕没有可用片段')
    return data + '\n' if is_vtt else 'WEBVTT\n\n' + '\n\n'.join(cues) + '\n'


def publish_subtitle(directory, video_path, identifier):
    """只从当前任务暂存目录取候选；原子写入最终 VTT。"""
    pattern = re.compile(rf'{re.escape(identifier)}\.({SUB_LANGUAGE_PATTERN})\.(srt|vtt)', re.I)
    candidates = []
    for source in directory.iterdir():
        match = pattern.fullmatch(source.name)
        if not match or not source.is_file() or source.is_symlink():
            continue
        language = match[1].lower().replace('_', '-')
        automatic = language.startswith('ai-')
        group = language.removeprefix('ai-').split('-')[0]
        candidates.append((group != 'zh', automatic, language, match[2] != 'srt', source))
    pending = directory / 'converted.vtt'
    for *_, source in sorted(candidates):
        try:
            pending.write_text(subtitle_vtt(source), encoding='utf-8', newline='\n')
            target = video_path.with_suffix('.platform.vtt')
            pending.replace(target)
            return target, bool(candidates)
        except (ValueError, OSError):
            continue
    return None, bool(candidates)
