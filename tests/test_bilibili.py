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


def view_data(count=3):
    return {'aid': 42, 'bvid': BV, 'videos': count, 'title': '稿件总标题',
            'pages': [{'page': p, 'part': f'独立分集 {p}', 'duration': p * 10.5}
                      for p in range(count, 0, -1)]}


@pytest.mark.parametrize(('code', 'detail', 'message'), [
    (-404, 'video_unavailable', '资源不存在、已删除或当前地区不可用'),
    (404, 'video_unavailable', '资源不存在、已删除或当前地区不可用'),
    (-403, 'private_or_members_only', '当前账号权限不足或内容受访问限制'),
    (403, 'private_or_members_only', '当前账号权限不足或内容受访问限制'),
    (451, 'private_or_members_only', '当前账号权限不足或内容受访问限制'),
    (-352, None, '访问频繁'),
    (-101, None, '登录'),
    (-999, None, '平台未返回公开资料'),
])
def test_parts_api_error_details_are_structured_and_sanitized(monkeypatch, code, detail, message):
    requests = []

    class Opener:
        def open(self, request, timeout):
            requests.append(request.full_url)
            return io.BytesIO(json.dumps({'code': code, 'message': 'SECRET'}).encode())

    monkeypatch.setattr(bilibili, '_cookie_opener', lambda *args: Opener())
    with pytest.raises(bilibili.BilibiliError, match=message) as exc:
        bilibili.fetch_parts(bilibili.parse_url(VIDEO))
    assert exc.value.code == detail and 'SECRET' not in str(exc.value)
    assert len(requests) == 1


@pytest.mark.parametrize('status', [403, 404, 451])
def test_parts_http_error_details(monkeypatch, status):
    class Opener:
        def open(self, request, timeout):
            raise HTTPError(request.full_url, status, 'SECRET', Message(), io.BytesIO())

    monkeypatch.setattr(bilibili, '_cookie_opener', lambda *args: Opener())
    with pytest.raises(bilibili.BilibiliError) as exc:
        bilibili.fetch_parts(bilibili.parse_url(VIDEO))
    assert exc.value.code == ('video_unavailable' if status == 404 else 'private_or_members_only')
    assert 'SECRET' not in str(exc.value)


@pytest.mark.parametrize(('update', 'detail', 'message'), [
    ({'redirect_url': 'https://www.bilibili.com/bangumi/play/ep123'}, 'unsupported_video', '不是普通投稿视频'),
    ({'redirect_url': 'https://www.bilibili.com/cheese/play/ss123'}, 'unsupported_video', '不是普通投稿视频'),
    ({'redirect_url': '/bangumi/play/ep123'}, 'unsupported_video', '不是普通投稿视频'),
    ({'is_upower_exclusive': True, 'is_upower_play': False}, 'private_or_members_only', '当前账号无权观看完整内容'),
    ({'is_upower_exclusive': True}, 'private_or_members_only', '当前账号无权观看完整内容'),
])
def test_parts_reject_redirected_or_unplayable_exclusive_video(monkeypatch, update, detail, message):
    calls = []

    def api(*args):
        calls.append(args)
        return {**view_data(), **update}

    monkeypatch.setattr(bilibili, '_api_data', api)
    with pytest.raises(bilibili.BilibiliError, match=message) as exc:
        bilibili.fetch_parts(bilibili.parse_url(VIDEO))
    assert exc.value.code == detail and len(calls) == 1


@pytest.mark.parametrize('update', [
    {'is_upower_exclusive': True, 'is_upower_play': True},
    {'is_upower_exclusive': False, 'is_upower_play': False},
    {'redirect_url': ''}, {'redirect_url': None},
    {'redirect_url': VIDEO}, {'redirect_url': '/video/' + BV},
])
def test_parts_keep_accessible_exclusive_and_normal_video(monkeypatch, update):
    monkeypatch.setattr(bilibili, '_api_data', lambda *args: {**view_data(1), **update})
    resource, parts = bilibili.fetch_parts(bilibili.parse_url(VIDEO))
    assert resource.key == BV and len(parts) == 1


def test_parts_api_scopes_cookie_and_reuses_proxy(monkeypatch, tmp_path):
    cookie = tmp_path / 'cookie.txt'
    cookie.write_text('# Netscape HTTP Cookie File\n'
                      '.bilibili.com\tTRUE\t/\tTRUE\t0\tSESSDATA\tFAKE\n'
                      '.youtube.com\tTRUE\t/\tTRUE\t0\tSESSDATA\tNOT_FOR_BILI\n')
    requests = []

    def fake_build(proxy, redirect, cookies):
        assert proxy.proxies == {'https': 'http://127.0.0.1:1234'}
        assert isinstance(redirect, bilibili.NoRedirect)

        class Opener:
            def open(self, request, timeout):
                cookies.cookiejar.add_cookie_header(request)
                assert request.get_header('Cookie') == 'SESSDATA=FAKE'
                assert request.full_url == 'https://api.bilibili.com/x/web-interface/view?aid=42'
                assert timeout == bilibili.HTTP_TIMEOUT
                requests.append(request.full_url)
                return io.BytesIO(json.dumps({'code': 0, 'data': view_data()}).encode())

        return Opener()

    monkeypatch.setattr(bilibili, 'build_opener', fake_build)
    target, parts = bilibili.fetch_parts(bilibili.parse_url('https://www.bilibili.com/video/av42?p=2'),
                                         str(cookie), proxy='http://127.0.0.1:1234')
    assert target.key == BV and target.part == 2
    assert [p['part'] for p in parts] == [1, 2, 3]
    assert [p['title'] for p in parts] == ['独立分集 1', '独立分集 2', '独立分集 3']
    assert [p['duration'] for p in parts] == [10.5, 21, 31.5]
    assert [p['url'] for p in parts] == [VIDEO + f'?p={p}' for p in (1, 2, 3)]
    assert len(requests) == 1


@pytest.mark.parametrize(('url', 'count', 'part'), [
    (VIDEO, 1, 1), (VIDEO, 3, 1), (VIDEO + '?p=2', 3, 2),
    ('https://www.bilibili.com/video/av42', 3, 1),
    ('https://www.bilibili.com/video/av42?p=2', 3, 2), (SHORT, 3, 2),
    (VIDEO + '?p=100', 100, 100),
])
def test_info_complete_parts_with_one_current_part_query(monkeypatch, url, count, part):
    import download_video as backend
    api_calls, tool_calls = [], []

    def api(*args):
        api_calls.append(args)
        return view_data(count)

    def metadata(command, operation):
        tool_calls.append(command)
        assert command[-1] == VIDEO + f'?p={part}'
        assert '--simulate' in command and '--no-playlist' in command
        assert '--flat-playlist' not in command
        assert '--write-subs' not in command and '--write-thumbnail' not in command
        assert command[command.index('--cookies') + 1] == 'fake-bili-cookie.txt'
        return {'id': f'{BV}_p{part}', 'title': f'当前分 P {part}', 'duration': 12,
                'webpage_url': 'must-be-normalized', 'uploader_id': '123'}

    monkeypatch.setattr(bilibili, '_api_data', api)
    monkeypatch.setattr(backend, '_bilibili_json', metadata)
    monkeypatch.setattr(backend, 'configured_proxy', lambda: '')
    if url == SHORT:
        short_opener(monkeypatch, {SHORT: VIDEO + '?p=2'})
    data = backend.fetch_video_info(url, cookies_path='fake-bili-cookie.txt')
    assert data['part_count'] == len(data['parts']) == count
    assert data['parts'] == [
        {'part': p, 'title': f'独立分集 {p}', 'duration': p * 10.5, 'url': VIDEO + f'?p={p}'}
        for p in range(1, count + 1)]
    assert data['title'] == f'当前分 P {part}' and data['duration'] == 12
    assert data['webpage_url'] == VIDEO + f'?p={part}'
    assert data['channel_url'] == 'https://space.bilibili.com/123'
    assert set(backend.VIDEO_INFO_FIELDS) <= data.keys()
    assert len(api_calls) == len(tool_calls) == 1
    assert api_calls[0][-2:] == ('fake-bili-cookie.txt', '')


@pytest.mark.parametrize('url', [VIDEO + '?p=9999', 'https://www.bilibili.com/video/av42?p=9999'])
def test_info_out_of_range_never_queries_default_part(monkeypatch, url):
    import download_video as backend
    monkeypatch.setattr(bilibili, '_api_data', lambda *args: view_data())
    monkeypatch.setattr(backend, 'configured_proxy', lambda: '')
    monkeypatch.setattr(backend, '_bilibili_json', lambda *args: pytest.fail('越界不得查询默认 P'))
    with pytest.raises(ValueError, match='p=9999.*超出范围'):
        backend.fetch_video_info(url, cookies_path='')


@pytest.mark.parametrize('update', [
    {'bvid': 'BV1bb222b2bb'}, {'bvid': 'invalid'}, {'aid': None},
    {'videos': None}, {'videos': True}, {'videos': 0}, {'videos': 4},
    {'pages': None}, {'pages': []}, {'pages': [None, {}, {}]},
    {'pages': [{'page': 1}, {'page': 1}, {'page': 3}]},
    {'pages': [{'page': True}, {'page': 2}, {'page': 3}]},
    {'pages': [{'page': 0}, {'page': 2}, {'page': 3}]},
    {'pages': [{'page': 1}, {'page': 2}, {'page': 4}]},
    {'pages': [{'page': '1'}, {'page': 2}, {'page': 3}]},
    {'pages': [{'page': 1, 'part': 123}, {'page': 2}, {'page': 3}]},
    {'title': None, 'pages': [{'page': 1}, {'page': 2}, {'page': 3}]},
])
def test_parts_reject_malformed_or_incomplete_catalog(monkeypatch, update):
    data = {**view_data(), **update}
    monkeypatch.setattr(bilibili, '_api_data', lambda *args: data)
    with pytest.raises(RuntimeError):
        bilibili.fetch_parts(bilibili.parse_url(VIDEO))


@pytest.mark.parametrize('payload', [None, [], 'invalid', 123])
def test_parts_require_object(monkeypatch, payload):
    monkeypatch.setattr(bilibili, '_api_data', lambda *args: payload)
    with pytest.raises(RuntimeError, match='目录'):
        bilibili.fetch_parts(bilibili.parse_url(VIDEO))


@pytest.mark.parametrize('duration', [0, 12, 0.25])
def test_parts_preserve_valid_non_negative_duration(monkeypatch, duration):
    data = view_data(1)
    data['pages'][0]['duration'] = duration
    monkeypatch.setattr(bilibili, '_api_data', lambda *args: data)
    _, parts = bilibili.fetch_parts(bilibili.parse_url(VIDEO))
    assert parts[0]['duration'] == duration


def test_parts_verify_av_identity(monkeypatch):
    monkeypatch.setattr(bilibili, '_api_data', lambda *args: view_data())
    with pytest.raises(RuntimeError, match='身份'):
        bilibili.fetch_parts(bilibili.parse_url('https://www.bilibili.com/video/av43'))


@pytest.mark.parametrize('duration', [None, -1, True, '12', float('nan'), float('inf')])
@pytest.mark.parametrize('title', [None, '', '   '])
def test_parts_title_fallback_and_unknown_duration(monkeypatch, title, duration):
    data = view_data(1)
    data['pages'][0].update(part=title, duration=duration)
    monkeypatch.setattr(bilibili, '_api_data', lambda *args: data)
    _, parts = bilibili.fetch_parts(bilibili.parse_url(VIDEO))
    assert parts == [{'part': 1, 'title': '稿件总标题', 'duration': None, 'url': VIDEO + '?p=1'}]


@pytest.mark.parametrize('payload', [
    {'code': -101, 'message': 'SECRET'}, {'code': -352, 'message': 'SECRET'},
    {'code': -404}, {'code': 0, 'data': None}, {'code': True, 'data': view_data()},
    b'not-json', URLError('https://secret.invalid/?sign=SECRET'),
])
def test_parts_api_errors_are_sanitized(monkeypatch, payload):
    class Opener:
        def open(self, request, timeout):
            if isinstance(payload, Exception):
                raise payload
            return io.BytesIO(payload if isinstance(payload, bytes) else json.dumps(payload).encode())

    monkeypatch.setattr(bilibili, 'build_opener', lambda *args: Opener())
    with pytest.raises(RuntimeError) as exc:
        bilibili.fetch_parts(bilibili.parse_url(VIDEO))
    assert 'SECRET' not in str(exc.value)


def test_single_part_info_accepts_legacy_id_without_p_suffix(monkeypatch):
    import download_video as backend
    monkeypatch.setattr(bilibili, '_api_data', lambda *args: view_data(1))
    monkeypatch.setattr(backend, 'configured_proxy', lambda: '')
    monkeypatch.setattr(backend, '_bilibili_json', lambda *args: {'id': BV, 'title': '单 P'})
    data = backend.fetch_video_info(VIDEO, cookies_path='')
    assert data['part_count'] == len(data['parts']) == 1
    assert data['id'] == BV and data['webpage_url'] == VIDEO + '?p=1'


def test_info_rejects_mismatched_current_part(monkeypatch):
    import download_video as backend
    monkeypatch.setattr(bilibili, '_api_data', lambda *args: view_data())
    monkeypatch.setattr(backend, 'configured_proxy', lambda: '')
    monkeypatch.setattr(backend, '_bilibili_json', lambda *args: {'id': BV + '_p1'})
    with pytest.raises(RuntimeError, match='稿件或分 P'):
        backend.fetch_video_info(VIDEO + '?p=2', cookies_path='')


@pytest.mark.parametrize('url', ['https://www.youtube.com/watch?v=Ckt1cj0xjRM',
                                  'https://example.org/video'])
def test_other_platform_info_adds_null_fields_only(monkeypatch, url):
    import subprocess
    import download_video as backend
    raw = {key: f'value-{key}' for key in backend.VIDEO_INFO_FIELDS}
    monkeypatch.setattr(backend, 'run_tool', lambda *a, **kw: subprocess.CompletedProcess([], 0, json.dumps(raw), ''))
    monkeypatch.setattr(backend, 'check_po_token_server', lambda *args: False)
    monkeypatch.setattr(bilibili, 'fetch_parts', lambda *args: pytest.fail('非 B 站不得查询目录'))
    data = backend.fetch_video_info(url, cookies_path='')
    assert data == {**raw, 'part_count': None, 'parts': None}


@pytest.mark.parametrize('count', [None, 1, 3])
def test_info_text_only_adds_multi_part_count(capsys, count):
    import ytd_cli
    ytd_cli.display({'id': BV, 'title': '当前分 P', 'duration': 12,
                     'webpage_url': VIDEO + '?p=1', 'part_count': count})
    output = capsys.readouterr().out
    assert '当前分 P' in output and '时长（秒）：12' in output
    assert ('分 P：共 3 集' in output) == (count == 3)
