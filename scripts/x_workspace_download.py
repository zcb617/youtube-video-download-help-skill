"""Bounded direct-file download for the X workspace integration only."""

import http.client
import json
import socket
import sys
from pathlib import Path
from urllib.parse import urlsplit


class MediaError(Exception):
    pass


class LimitedBody:
    def __init__(self, response, media, length):
        self.response = response
        self.media = media
        self.remaining = media.limit
        self.expected_remaining = length

    @property
    def closed(self):
        return self.response.closed

    def close(self):
        self.response.close()

    def read(self, size=None):
        # Probe at most one byte beyond the limit, without handing excess bytes to yt-dlp.
        size = self.remaining + 1 if size is None else min(size, self.remaining + 1)
        try:
            data = self.response.read(size)
            self.remaining -= len(data)
            if self.remaining < 0:
                raise MediaError('size')
            # yt-dlp may ignore Content-Length when Content-Encoding is present,
            # even for identity. Reject a short body before it can move the file.
            if self.expected_remaining is not None:
                self.expected_remaining -= len(data)
                if self.expected_remaining < 0 or (size and not data and self.expected_remaining):
                    raise MediaError('incomplete')
            return data
        except Exception as exc:
            self.media.failure = error_code(exc)
            raise


def check_headers(response, limit):
    if response.status in (401, 403, 429) or 'Retry-After' in response.headers:
        raise MediaError('blocked')
    if response.status != 200:
        raise MediaError('http')
    mime = response.headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
    if mime not in ('video/mp4', 'video/webm') or response.headers.get('Content-Encoding', 'identity') != 'identity':
        raise MediaError('type')
    length = response.headers.get('Content-Length')
    if length is None:
        return None
    if not length.isascii() or not length.isdecimal() or int(length) == 0:
        raise MediaError('incomplete')
    length = int(length)
    if length > limit:
        raise MediaError('size')
    return length


class DirectMedia:
    def __init__(self, url, limit):
        parsed = urlsplit(url)
        self.ext = Path(parsed.path).suffix.lower()[1:]
        if (parsed.scheme != 'https' or parsed.netloc != 'video.twimg.com' or parsed.fragment
                or self.ext not in ('mp4', 'webm')):
            raise MediaError('type')
        self.url = url
        self.target = parsed.path + ('?' + parsed.query if parsed.query else '')
        self.limit = limit
        self.connection = None
        self.response = None
        self.failure = None

    def open(self, request):
        from yt_dlp.networking.common import Response

        if self.connection is not None or request.url != self.url or request.method != 'GET':
            raise MediaError('http')
        # HTTPSConnection makes exactly one request: no redirects, proxies, cookies,
        # media playlists, retries or extractor-provided network destinations.
        self.connection = http.client.HTTPSConnection('video.twimg.com', timeout=20)
        self.connection.request('GET', self.target, headers={'Accept-Encoding': 'identity'})
        self.response = self.connection.getresponse()
        length = check_headers(self.response, self.limit)
        return Response(LimitedBody(self.response, self, length), self.url, self.response.headers)

    def close(self):
        if self.response is not None:
            self.response.close()
        if self.connection is not None:
            self.connection.close()


def error_code(error):
    # yt-dlp wraps file-like transport exceptions before reporting a download error.
    while error is not None:
        if isinstance(error, MediaError):
            return str(error)
        if isinstance(error, (TimeoutError, socket.timeout)):
            return 'timeout'
        error = error.__cause__
    return 'http'


def download(url, limit):
    from yt_dlp import YoutubeDL
    from yt_dlp.postprocessor.common import PostProcessor

    media = DirectMedia(url, limit)

    class QuietLogger:
        def debug(self, message):
            pass

        warning = error = debug

    class BoundedYoutubeDL(YoutubeDL):
        def urlopen(self, request):
            try:
                return media.open(request)
            except Exception as exc:
                media.failure = error_code(exc)
                raise

    paths = []

    class ReportPath(PostProcessor):
        def run(self, info):
            paths.append(info['filepath'])
            return [], info

    try:
        with BoundedYoutubeDL({
            'logger': QuietLogger(), 'quiet': True, 'noprogress': True,
            'cachedir': False, 'retries': 0, 'continuedl': False, 'fixup': 'never',
            # Rust runs this process inside its private scratch directory. An absolute
            # template would let yt-dlp expand literal $VAR and %(field)s in parent names.
            'outtmpl': 'media.%(ext)s',
        }, auto_init=False) as ydl:
            ydl.add_post_processor(ReportPath(ydl), when='after_move')
            ydl.process_ie_result({
                'id': 'media', 'title': 'media', 'url': url, 'ext': media.ext,
                'protocol': 'https',
            }, download=True)
        if len(paths) != 1:
            raise MediaError('incomplete')
        return {'video_path': str(Path(paths[0]).absolute())}
    except Exception as exc:
        raise MediaError(media.failure or error_code(exc)) from None
    finally:
        media.close()


def main():
    try:
        request = json.load(sys.stdin)
        limit = request['max_bytes']
        if not isinstance(limit, int) or not 0 < limit <= 32 * 1024 * 1024:
            raise MediaError('size')
        if Path(request['directory']) != Path.cwd():
            raise MediaError('http')
        result = download(request['url'], limit)
    except MediaError as exc:
        print(json.dumps({'error': str(exc)}))
        return 1
    except Exception:
        print(json.dumps({'error': 'http'}))
        return 1
    print(json.dumps(result))
    return 0
