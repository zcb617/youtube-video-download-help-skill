"""B 站的脱敏样例：不访问外网，也不读取用户的登录文件。"""
import io
import json
from email.message import Message
from pathlib import Path
import sys
from urllib.error import HTTPError, URLError

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import bilibili


BV = 'BV1aa111a1aa'
VIDEO = f'https://www.bilibili.com/video/{BV}'
SHORT = 'https://b23.tv/aBc123'
SRT = '1\r\n00:00:00,125 --> 00:00:02,750\r\n你好，世界\r\n第二行\r\n\r\n'


@pytest.mark.parametrize(('url', 'kind', 'normalized', 'part'), [
    (VIDEO + '/?spm_id_from=1', 'video', VIDEO + '?p=1', 1),
    ('http://m.bilibili.com/video/av12/?p=2', 'video', 'https://www.bilibili.com/video/av12?p=2', 2),
    ('https://space.bilibili.com/123/', 'space', 'https://space.bilibili.com/123/video', 1),
    ('https://space.bilibili.com/123/upload/video', 'space', 'https://space.bilibili.com/123/video', 1),
    ('https://space.bilibili.com/123/channel/collectiondetail?spm=foo&sid=456', 'collection',
     'https://space.bilibili.com/123/lists/456?type=season', 1),
    ('https://space.bilibili.com/123/channel/seriesdetail?sid=456&ctype=0', 'series',
     'https://space.bilibili.com/123/lists/456?type=series', 1),
    ('https://space.bilibili.com/123/lists/456?type=series', 'series',
     'https://space.bilibili.com/123/lists/456?type=series', 1),
    (SHORT + '?share_source=copy_web', 'short', SHORT, 1),
])
def test_supported_urls(url, kind, normalized, part):
    resource = bilibili.parse_url(url)
    assert (resource.kind, resource.url, resource.part) == (kind, normalized, part)


@pytest.mark.parametrize('url', [
    f'https://bilibili.com.evil.invalid/video/{BV}', f'https://evil.invalid/bilibili.com/video/{BV}',
    f'https://bilibili.com@evil.invalid/video/{BV}', 'https://space.bilibili.com.evil.invalid/123',
    'https://b23.tv.evil.invalid/aBc123', 'https://www.youtube.com/watch?v=QCBiAL7Y4gE',
])
def test_unrelated_sites_are_not_bilibili(url):
    assert bilibili.parse_url(url) is None


@pytest.mark.parametrize('url', [
    VIDEO + '?p=0', VIDEO + '?p=-1', VIDEO + '?p=', VIDEO + '?p=2&p=3', VIDEO + '?p=1.1', VIDEO + '?p=abc',
    VIDEO + '?p=２', VIDEO + '?p=99999999999999999999', VIDEO + '/extra', 'https://www.bilibili.com/video/av12?%70=0',
    f'https://evil.invalid@www.bilibili.com/video/{BV}', f'https://www.bilibili.com:443/video/{BV}',
    f'https://www.bilibili.com/video/{BV}\tA', 'ftp://b23.tv/aBc123',
    'https://space.bilibili.com/123/channel/seriesdetail?sid=0', 'https://space.bilibili.com/123/lists/456?type=other',
])
def test_bad_bilibili_urls_are_rejected(url):
    with pytest.raises(ValueError):
        bilibili.parse_url(url)


def short_opener(monkeypatch, locations):
    requests = []

    class Opener:
        def open(self, request, timeout):
            assert timeout <= 10
            assert request.full_url.startswith('https://b23.tv/')
            assert not request.has_header('Cookie') and not request.has_header('Authorization')
            requests.append(request.full_url)
            headers = Message()
            location = locations[request.full_url]
            if location is None:
                return io.BytesIO(b'<html>not an HTTP redirect</html>')
            for value in location if isinstance(location, list) else [location]:
                headers.add_header('Location', value)
            raise HTTPError(request.full_url, 302, 'redirect', headers, io.BytesIO())

    def fake_build(proxy, redirect, *handlers):
        assert isinstance(redirect, bilibili.NoRedirect)
        assert not handlers  # 不能有 Cookie 处理器。
        return Opener()

    monkeypatch.setattr(bilibili, 'build_opener', fake_build)
    return requests


def test_short_chain_validates_terminal_resource_without_visiting_it(monkeypatch):
    requests = short_opener(monkeypatch, {SHORT: '/second123?tracking=1',
                                        'https://b23.tv/second123': '//space.bilibili.com/123/lists/456?type=series'})
    resource = bilibili.resolve_short(bilibili.parse_url(SHORT))
    assert resource.kind == 'series'
    assert requests == [SHORT, 'https://b23.tv/second123']


@pytest.mark.parametrize('destination', [
    'http://www.bilibili.com/video/' + BV, 'https://evil.invalid/target', 'https://b23.tv.evil.invalid/another',
    'https://localhost:4443/', 'https://www.bilibili.com:8443/video/' + BV,
    'https://evil.invalid@www.bilibili.com/video/' + BV, 'https://www.bilibili.com/not-a-supported-resource',
    'https://b23.tv/another\\evil.invalid', SHORT, [VIDEO, 'https://evil.invalid/target'], None,
])
def test_short_does_not_follow_untrusted_or_ambiguous_targets(monkeypatch, destination):
    requests = short_opener(monkeypatch, {SHORT: destination})
    with pytest.raises(RuntimeError, match='粘贴完整网址'):
        bilibili.resolve_short(bilibili.parse_url(SHORT))
    assert requests == [SHORT]


def test_short_stops_at_hop_limit(monkeypatch):
    links = {f'https://b23.tv/{i}': f'/{i + 1}' for i in range(bilibili.MAX_REDIRECTS)}
    requests = short_opener(monkeypatch, links)
    with pytest.raises(RuntimeError, match='粘贴完整网址'):
        bilibili.resolve_short(bilibili.parse_url('https://b23.tv/0'))
    assert len(requests) == bilibili.MAX_REDIRECTS


def test_profile_maps_public_fields_and_scopes_cookie(monkeypatch, tmp_path):
    cookie = tmp_path / 'fake.txt'
    cookie.write_text('# Netscape HTTP Cookie File\n.bilibili.com\tTRUE\t/\tTRUE\t0\tSESSDATA\tFAKE\n'
                      '.youtube.com\tTRUE\t/\tTRUE\t0\tSESSDATA\tNOT_FOR_BILI\n')
    payload = {'code': 0, 'data': {'card': {'mid': '123', 'name': 'UP 主名', 'sign': '简介',
                                          'face': '//i0.hdslb.com/bfs/face/avatar.png?secret=x', 'fans': 42},
                                  'space': {'l_img': 'https://i0.hdslb.com/bfs/space/banner.png'}, 'follower': 0}}

    def fake_build(proxy, redirect, cookies):
        assert isinstance(redirect, bilibili.NoRedirect)

        class ProfileOpener:
            def open(self, request, timeout):
                assert request.full_url == 'https://api.bilibili.com/x/web-interface/card?mid=123&photo=true'
                cookies.cookiejar.add_cookie_header(request)
                assert request.get_header('Cookie') == 'SESSDATA=FAKE'
                return io.BytesIO(json.dumps(payload).encode())

        return ProfileOpener()

    monkeypatch.setattr(bilibili, 'build_opener', fake_build)
    assert bilibili.fetch_profile(bilibili.parse_url('https://space.bilibili.com/123'), str(cookie)) == {
        'channelId': '123', 'channelName': 'UP 主名', 'channelUrl': 'https://space.bilibili.com/123',
        'avatarUrl': 'https://i0.hdslb.com/bfs/face/avatar.png',
        'bannerUrl': 'https://i0.hdslb.com/bfs/space/banner.png', 'description': '简介', 'subscriberCount': 0}


@pytest.mark.parametrize(('payload', 'expected_error'), [
    ({'code': -101, 'message': 'SECRET'}, '登录'), ({'code': -403}, '权限'), ({'code': -352}, '访问频繁'),
    ({'code': -404}, '不存在'), ({'code': 0, 'data': {'card': {'mid': '234', 'name': 'wrong'}}}, '身份'),
    ({'code': 0, 'data': {}}, '身份'), (URLError('https://cdna.example/movie?sign=SECRET'), '网络'),
])
def test_profile_errors_are_not_empty_or_raw(monkeypatch, payload, expected_error):
    class Opener:
        def open(self, request, timeout):
            if isinstance(payload, Exception):
                raise payload
            return io.BytesIO(json.dumps(payload).encode())

    monkeypatch.setattr(bilibili, 'build_opener', lambda *args: Opener())
    with pytest.raises(RuntimeError, match=expected_error) as exc:
        bilibili.fetch_profile(bilibili.parse_url('https://space.bilibili.com/123'))
    assert 'SECRET' not in str(exc.value)


def test_profile_optional_fields_are_null_and_never_reuse_video_cover(monkeypatch):
    class Opener:
        def open(self, request, timeout):
            raw = {'code': 0, 'data': {'card': {'mid': 123, 'name': 'demo', 'thumbnail': 'not-an-avatar'}}}
            return io.BytesIO(json.dumps(raw).encode())

    monkeypatch.setattr(bilibili, 'build_opener', lambda *args: Opener())
    data = bilibili.fetch_profile(bilibili.parse_url('https://space.bilibili.com/123'))
    assert all(data[key] is None for key in ('avatarUrl', 'bannerUrl', 'description', 'subscriberCount'))


def test_srt_to_vtt_keeps_timestamps_unicode_and_lines(tmp_path):
    source = tmp_path / 'a.srt'
    source.write_bytes(SRT.encode('utf-8-sig'))
    assert bilibili.subtitle_vtt(source) == 'WEBVTT\n\n00:00:00.125 --> 00:00:02.750\n你好，世界\n第二行\n'


@pytest.mark.parametrize('content', ['', '<xml>弹幕</xml>', '1\n00:00:03,000 --> 00:00:02,750\n坏时间',
                                     '1\n00:00:01,010 --> 00:00:02,750\n   '])
def test_unusable_subtitles_rejected(tmp_path, content):
    source = tmp_path / 'a.srt'
    source.write_text(content)
    with pytest.raises(ValueError):
        bilibili.subtitle_vtt(source)
