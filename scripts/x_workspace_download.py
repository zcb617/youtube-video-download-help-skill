"""Bounded X direct-file transfer shared by ytd and the desktop workbench."""

from contextlib import ExitStack
import http.client
import itertools
import json
import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit


HOST = 'video.twimg.com'
MAX_BYTES = 32 * 1024 * 1024
CHUNK_BYTES = 64 * 1024
MIME_TYPES = {'mp4': 'video/mp4', 'webm': 'video/webm'}


class MediaError(Exception):
    pass


def network(call, *args, **kwargs):
    try:
        return call(*args, **kwargs)
    except TimeoutError:
        raise MediaError('timeout') from None
    except http.client.IncompleteRead:
        raise MediaError('incomplete') from None
    except (OSError, http.client.HTTPException, ValueError):
        raise MediaError('http') from None


def check_headers(response, limit, ext, *, strict_type):
    if response.status in (401, 403, 429) or 'Retry-After' in response.headers:
        raise MediaError('blocked')
    if 300 <= response.status < 400:
        raise MediaError('redirect')
    if response.status != 200:
        raise MediaError('http')
    headers = response.headers
    types = headers.get_all('Content-Type', [])
    mime = types[0].split(';', 1)[0].strip().lower() if len(types) == 1 else ''
    encodings = headers.get_all('Content-Encoding', [])
    if (mime not in MIME_TYPES.values() or (strict_type and mime != MIME_TYPES[ext])
            or (encodings and [value.strip().lower() for value in encodings] != ['identity'])):
        raise MediaError('type')
    lengths = headers.get_all('Content-Length', [])
    transfers = headers.get_all('Transfer-Encoding', [])
    if transfers and (lengths or [value.lower() for value in transfers] != ['chunked']):
        raise MediaError('incomplete')
    if not lengths:
        return None
    if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdecimal():
        raise MediaError('incomplete')
    value = lengths[0].lstrip('0')
    if not value:
        raise MediaError('incomplete')
    if len(value) > len(str(limit)) or int(value) > limit:
        raise MediaError('size')
    return int(value)


class DirectMedia:
    def __init__(self, url, limit, *, strict_type=False):
        if type(limit) is not int or not 0 < limit <= MAX_BYTES:
            raise MediaError('size')
        source_error = 'source' if strict_type else 'type'
        if not isinstance(url, str) or any(not 32 < ord(char) < 127 or char in '#\\' for char in url):
            raise MediaError(source_error)
        try:
            parsed = urlsplit(url)
        except ValueError:
            raise MediaError(source_error) from None
        self.ext = Path(parsed.path.rsplit('/', 1)[-1]).suffix.lower()[1:]
        if parsed.scheme != 'https' or parsed.netloc != HOST or self.ext not in MIME_TYPES:
            raise MediaError(source_error)
        self.target = parsed.path + ('?' + parsed.query if parsed.query else '')
        self.limit = limit
        self.strict_type = strict_type
        self.connection = None
        self.response = None
        self.length = None

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        try:
            if self.response is not None:
                self.response.close()
        finally:
            if self.connection is not None:
                self.connection.close()

    def open(self):
        # Exactly one request to the fixed host: no redirects, proxies, cookies,
        # playlists, retries or extractor-provided destinations.
        self.connection = network(http.client.HTTPSConnection, HOST, timeout=20)
        network(self.connection.request, 'GET', self.target, headers={'Accept-Encoding': 'identity'})
        self.response = network(self.connection.getresponse)
        self.length = check_headers(self.response, self.limit, self.ext, strict_type=self.strict_type)

    def copy_to(self, output):
        written = 0
        while True:
            # Probe at most one byte beyond the limit, without writing excess data.
            amount = min(CHUNK_BYTES, self.limit - written + 1)
            data = network(self.response.read, amount)
            size = written + len(data)
            if size > self.limit:
                raise MediaError('size')
            if self.length is not None and (size > self.length or
                    len(data) < min(amount, self.length - written)):
                raise MediaError('incomplete')
            if not data:
                if not written:
                    raise MediaError('incomplete')
                return written
            if not written and self.strict_type and not valid_signature(data, self.ext):
                raise MediaError('type')
            output.write(data)
            written = size


def ebml_field(data, start):
    """Read one complete element within a bounded EBML header."""
    id_length = 9 - data[start].bit_length()
    if id_length > 4:
        raise ValueError
    size_at = start + id_length
    size_length = 9 - data[size_at].bit_length()
    payload = size_at + size_length
    if size_length > 8 or payload > len(data):
        raise ValueError
    mask = (1 << (size_length * 7)) - 1
    size = int.from_bytes(data[size_at:payload], 'big') & mask
    end = payload + size
    if size == mask or end > len(data):
        raise ValueError
    return data[start:size_at], payload, end


def valid_signature(data, ext):
    # Screen mislabeled bodies, not a full decoder or a guarantee of playability.
    if ext == 'mp4':
        return data[4:8] == b'ftyp' and 16 <= int.from_bytes(data[:4], 'big') <= len(data)
    if not data.startswith(b'\x1a\x45\xdf\xa3'):
        return False
    try:
        _, pos, end = ebml_field(data, 0)
        header = data[:end]
        while pos < end:
            field, payload, pos = ebml_field(header, pos)
            if field == b'\x42\x82':  # DocType: distinguish WebM from Matroska.
                return header[payload:pos] == b'webm'
    except (IndexError, ValueError):
        pass
    return False


def download(url, limit):
    """Legacy workbench contract: the caller owns a private cwd and checks the media signature."""
    try:
        with DirectMedia(url, limit) as media:
            media.open()
            path = Path.cwd() / f'media.{media.ext}'
            partial = path.with_suffix(f'.{media.ext}.part')
            output = partial.open('xb')
            try:
                with output:
                    media.copy_to(output)
                partial.replace(path)
            finally:
                partial.unlink(missing_ok=True)
        return {'video_path': str(path)}
    except MediaError as exc:
        if str(exc) == 'redirect':
            raise MediaError('http') from None  # Preserve the workbench's error vocabulary.
        raise
    except OSError:
        raise MediaError('http') from None


def publish(staged, directory):
    # Link atomically without overwriting any pre-existing destination, including
    # symlinks; staging is on the same filesystem as the destination.
    for number in itertools.count(1):
        name = staged.name if number == 1 else f'{staged.stem}-{number}{staged.suffix}'
        path = directory / name
        try:
            os.link(staged, path)
        except FileExistsError:
            continue
        return path


def download_to(url, limit, directory):
    """CLI contract: verify the media type and save a new file, never overwrite."""
    media = DirectMedia(url, limit, strict_type=True)
    try:
        directory = directory.expanduser().resolve()
        with ExitStack() as cleanup:
            with media:
                media.open()
                directory.mkdir(parents=True, exist_ok=True)
                scratch = cleanup.enter_context(tempfile.TemporaryDirectory(prefix='.x-video-download-', dir=directory))
                staged = Path(scratch) / f'media.{media.ext}'
                with staged.open('xb') as output:
                    size = media.copy_to(output)
            path = publish(staged, directory)
        return {'video_path': str(path), 'file_size': size}
    except OSError:
        raise MediaError('output') from None


def main():
    try:
        request = json.load(sys.stdin)
        limit = request['max_bytes']
        if type(limit) is not int or not 0 < limit <= MAX_BYTES:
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
