"""脱敏 B 站逐字稿样例；不联网、不读取本机 Cookies 或模型。"""
import json
import os
from functools import partial
from pathlib import Path
import signal
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import bilibili
import bilibili_transcript as bili
import download_video as backend
import youtube_transcript as transcript
import whisper_gpu
import ytd_cli
from types import SimpleNamespace

BV = 'BV1aa111a1aa'
URL = f'https://www.bilibili.com/video/{BV}?p=1'
SRT = '1\n00:00:00,125 --> 00:00:02,750\n你好，世界\n第二行\n'
VTT = 'WEBVTT\n\n00:00:00.125 --> 00:00:02.750\n你好，世界\n'


def caption(ext='srt', data=SRT, **kwargs):
    return {'ext': ext, 'data': data, **kwargs}


def audio(**kwargs):
    return {'format_id': '30280', 'vcodec': 'none', 'acodec': 'mp4a.40.2', 'ext': 'm4a',
            'url': 'https://audio.example.invalid/track?sign=REDACTED', 'protocol': 'https', **kwargs}


@pytest.fixture
def pipeline(monkeypatch, tmp_path):
    info = {'id': BV + '_p1', 'extractor_key': 'BiliBili', 'uploader_id': '123', 'uploader': '测试 UP',
            'title': '测试技术讲解', 'duration': 3, 'timestamp': 1577923200,
            '_old_archive_ids': ['bilibili 12_part1'], 'subtitles': {'zh-CN': [caption()]},
            'formats': [audio(), audio(format_id='mixed', vcodec='h264')]}
    calls, recognitions = [], []
    directory_context = transcript.task_directory
    monkeypatch.setattr(transcript, 'task_directory', lambda: directory_context(tmp_path))
    monkeypatch.setattr(backend, 'check_po_token_server', lambda *a: pytest.fail('B 站不得调用 PO Token'))
    monkeypatch.setenv('PO_TOKEN_ENABLED', 'true')

    def run(command, directory, stage, timeout, *, data=None):
        calls.append((stage, command, json.loads(data) if data else None))
        assert '--ignore-config' in command
        assert '--extractor-args' not in command and '--js-runtimes' not in command
        if stage == 'metadata':
            assert '--simulate' in command and '--no-playlist' in command
            assert '--write-subs' in command and '--write-auto-subs' in command
            return 0, json.dumps(info), ''
        if stage == 'subtitle':
            assert '--skip-download' in command
            payload = json.loads(data)
            assert not any(key in payload for key in ('formats', 'url', 'webpage_url'))
            entry = payload['subtitles']['original'][0]
            target = command[command.index('-o') + 1].replace('%(ext)s', 'original.' + entry['ext'])
            (directory / target).write_text(entry.get('data', SRT), encoding='utf-8')
            return 0, '', ''
        assert stage == 'audio'
        payload = json.loads(data)
        assert len(payload['formats']) == 1
        assert payload['formats'][0]['vcodec'] == 'none' and payload['formats'][0]['acodec'] != 'none'
        assert not any(key in payload for key in ('url', 'webpage_url'))
        assert command[command.index('--format') + 1] == transcript.AUDIO_FORMAT
        (directory / 'audio.m4a').write_bytes(b'fixture')
        return 0, '', ''

    def recognize(path, directory, duration, **kwargs):
        recognitions.append(kwargs)
        assert duration == 3 and path.read_bytes() == b'fixture'
        return transcript.parse_vtt(VTT), 'zh'

    monkeypatch.setattr(transcript, 'run', run)
    monkeypatch.setattr(transcript, 'recognize', recognize)
    monkeypatch.setattr(whisper_gpu, 'is_single_audio', lambda path, expected_duration: expected_duration == 3)
    build = partial(backend.build_info_command, cookies_path='bili-cookies.txt')

    def fetch(url=URL, **kwargs):
        return bili.fetch_transcript(bilibili.parse_url(url), build, cookies_path='bili-cookies.txt',
                                     model='base', **kwargs)
    return info, calls, recognitions, fetch


@pytest.mark.parametrize(('tracks', 'expected_source', 'expected_language'), [
    ({'zh-CN': [caption()], 'ai-zh': [caption()], 'en': [caption()]}, 'manual', 'zh-cn'),
    ({'en': [caption()], 'ai-zh': [caption()]}, 'automatic', 'zh'),
    ({'danmaku': [{'ext': 'xml', 'url': 'https://comment.bilibili.com/1.xml'}], 'ai-en': [caption()]}, 'automatic', 'en'),
    ({'en-US': [caption('json', '{"body":[{"from":0.125,"to":2.75,"content":"你好"}]}')]}, 'manual', 'en-us'),
    ({'zh': [caption('vtt', VTT)]}, 'manual', 'zh'),
    ({'zh': [{'ext': 'srt', 'url': 'https://subtitle.example.invalid/s.srt?sign=REDACTED'}]}, 'manual', 'zh'),
])
def test_platform_subtitles_never_download_media_or_probe_model(pipeline, tmp_path, tracks, expected_source, expected_language):
    info, calls, recognitions, fetch = pipeline
    info['subtitles'] = tracks
    result = fetch(cpu=True, gpu=None, min_memory=2048)
    assert (result['source'], result['language']) == (expected_source, expected_language)
    assert result['segments'][0]['startMs'] == 125 and result['segments'][0]['endMs'] == 2750
    assert [stage for stage, *_ in calls] == ['metadata', 'subtitle']
    assert not recognitions and list(tmp_path.iterdir()) == []
    assert result['videoId'] == BV and result['channelId'] == '123' and result['url'] == URL
    assert all(result[key] is None for key in ('viewCount', 'likeCount', 'commentCount', 'thumbnailUrl'))
    assert all('bili-cookies.txt' in command for _, command, _ in calls)
    assert not any(secret in json.dumps(result) for secret in ('sign=', 'cookies.txt'))


@pytest.mark.parametrize('tracks', [
    {}, {'danmaku': [{'ext': 'xml', 'url': 'https://comment.bilibili.com/1.xml'}]},
    {'zh': [caption('srt', '')]}, {'zh': [caption('vtt', 'WEBVTT\n\n')]},
    {'zh': [caption('json', '{"body":[]}') ]},
    {'zh': [caption('srt', '1\n00:00:02,000 --> 00:00:01,000\n错误\n')]},
    {'zh': [caption('vtt', 'WEBVTT\n\n00:00:00.000 --> 00:00:00.000\n零时长\n')]},
    {'zh': [caption('srt', '1\n00:00:01,000 --> 00:00:20,000\n超出时长\n')]},
])
def test_invalid_or_danmaku_only_subtitles_fall_back_to_one_audio_track(pipeline, tmp_path, tracks):
    info, calls, recognitions, fetch = pipeline
    info['subtitles'] = tracks
    result = fetch(cpu=True, min_memory=3072)
    assert result['source'] == 'whisper'
    assert [stage for stage, *_ in calls].count('audio') == 1
    assert recognitions == [dict(local_only=True, model='base', cpu=True, gpu=None, min_memory=3072)]
    assert list(tmp_path.iterdir()) == []


def test_subtitle_download_failure_falls_back_and_never_leaks_diagnostics(pipeline, monkeypatch, tmp_path):
    _, calls, _, fetch = pipeline
    run = transcript.run

    def fail(command, directory, stage, timeout, **kwargs):
        if stage == 'subtitle':
            (directory / 'failed.part').write_text('temporary')
            return 1, '', 'ERROR 403: https://example.invalid/?sign=PRIVATE_COOKIE'
        return run(command, directory, stage, timeout, **kwargs)
    monkeypatch.setattr(transcript, 'run', fail)
    result = fetch()
    assert result['source'] == 'whisper' and list(tmp_path.iterdir()) == []
    assert 'PRIVATE_COOKIE' not in json.dumps(result)


@pytest.mark.parametrize('formats', [[], [audio(vcodec='h264')], [audio(acodec='none')],
                                     [audio(protocol='m3u8_native')], [audio(fragments=[{}])]])
def test_no_confirmed_audio_never_downloads_video(pipeline, tmp_path, formats):
    info, calls, recognitions, fetch = pipeline
    info.update(subtitles={}, formats=formats)
    with pytest.raises(transcript.TranscriptError) as exc:
        fetch()
    assert exc.value.code == 'no_audio_only'
    assert [stage for stage, *_ in calls] == ['metadata'] and not recognitions
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize('update', [
    {'id': 'BV1bb222b2bb_p1'}, {'id': BV + '_p2'}, {'_type': 'playlist', 'entries': []},
    {'extractor_key': 'Youtube'}, {'uploader_id': None}, {'uploader': ''}, {'title': None},
])
def test_rejects_wrong_identity_before_media(pipeline, update):
    info, calls, _, fetch = pipeline
    info.update(update)
    with pytest.raises(transcript.TranscriptError):
        fetch()
    assert [stage for stage, *_ in calls] == ['metadata']


def test_av_identity_is_confirmed_and_output_uses_bv(pipeline):
    info, _, _, fetch = pipeline
    assert fetch('https://www.bilibili.com/video/av12')['videoId'] == BV
    info['_old_archive_ids'] = ['bilibili 13_part1']
    with pytest.raises(transcript.TranscriptError, match='av'):
        fetch('https://www.bilibili.com/video/av12')


@pytest.mark.parametrize(('probe', 'error'), [
    ({'_type': 'playlist', 'id': BV, 'entries': []}, ValueError),
    ({'_type': 'video', 'id': BV}, ValueError),
    ({'_type': 'playlist', 'id': BV, 'entries': [{'url': URL}]}, transcript.TranscriptError),
    ({'_type': 'playlist', 'id': BV, 'entries': [{'url': URL.replace('?p=1', '?p=2')}]}, None),
])
def test_multipart_probe_reuses_download_validation(pipeline, monkeypatch, probe, error):
    info, calls, _, fetch = pipeline
    run = transcript.run
    info['id'] = BV + '_p2'

    def probe_run(command, directory, stage, timeout, **kwargs):
        if '--flat-playlist' in command:
            assert '--playlist-items' in command and command[command.index('--playlist-items') + 1] == '2'
            return 0, json.dumps(probe), ''
        return run(command, directory, stage, timeout, **kwargs)
    monkeypatch.setattr(transcript, 'run', probe_run)
    if error:
        with pytest.raises(error):
            fetch(URL.replace('?p=1', '?p=2'))
        assert not calls
    else:
        result = fetch(URL.replace('?p=1', '?p=2'))
        assert result['videoId'] == BV + '_p2' and result['url'].endswith('?p=2')


@pytest.mark.parametrize(('diagnostics', 'expected'), [
    ('ERROR: HTTP Error 401 login required https://media.invalid/?sign=PRIVATE', 'metadata_restricted'),
    ('ERROR: HTTP Error 412 risk control https://media.invalid/?sign=PRIVATE', 'metadata_restricted'),
    ('ERROR: HTTP Error 403 forbidden https://media.invalid/?sign=PRIVATE', 'private_or_members_only'),
    ('ERROR: request failed: (-403) https://media.invalid/?sign=PRIVATE', 'private_or_members_only'),
    ('ERROR: HTTP Error 451 https://media.invalid/?sign=PRIVATE', 'private_or_members_only'),
    ('ERROR: supporter-only video https://media.invalid/?sign=PRIVATE', 'private_or_members_only'),
    ('ERROR: 充电专属，当前账号权限不足 https://media.invalid/?sign=PRIVATE', 'private_or_members_only'),
    ('ERROR: 无权观看 https://media.invalid/?sign=PRIVATE', 'private_or_members_only'),
    ('ERROR: HTTP Error 404 https://media.invalid/?sign=PRIVATE', 'video_unavailable'),
    ('ERROR: request failed: (-404) https://media.invalid/?sign=PRIVATE', 'video_unavailable'),
    ('ERROR: video deleted https://media.invalid/?sign=PRIVATE', 'video_unavailable'),
    ('ERROR: video not found https://media.invalid/?sign=PRIVATE', 'video_unavailable'),
    ('ERROR: 资源不存在 https://media.invalid/?sign=PRIVATE', 'video_unavailable'),
    ('ERROR: 视频已删除 https://media.invalid/?sign=PRIVATE', 'video_unavailable'),
    ('ERROR: 登录失效 https://media.invalid/?sign=PRIVATE', 'metadata_restricted'),
    ('ERROR: 访问频繁 https://media.invalid/?sign=PRIVATE', 'metadata_restricted'),
    ('ERROR: unknown failure https://media.invalid/?sign=PRIVATE&reason=not-found-404', 'metadata_failed'),
    ('ERROR: connection timed out https://media.invalid/?sign=PRIVATE', 'metadata_failed'),
])
def test_platform_restrictions_are_classified_without_leaking_diagnostics(diagnostics, expected):
    error = bili.metadata_error(diagnostics)
    assert error.code == expected and 'PRIVATE' not in str(error) and 'http' not in str(error)


def test_cli_error_preserves_model_detail_and_exit_status(pipeline, monkeypatch, capsys):
    info, _, _, _ = pipeline
    info['subtitles'] = {}
    def unavailable(*args, **kwargs):
        raise transcript.TranscriptError('model_unavailable', '本地模型缺失或不完整。')
    monkeypatch.setattr(transcript, 'recognize', unavailable)
    monkeypatch.setattr(ytd_cli, 'platform_cookies', lambda *a: '')
    status = ytd_cli.main(['download', URL, '--transcript-only', '-m', 'base', '--json'])
    response = json.loads(capsys.readouterr().out)
    assert status == 3 and response == {'ok': False, 'error': {
        'code': 'MISSING_DEPENDENCY', 'message': '本地模型缺失或不完整。', 'detail': 'model_unavailable'}}


def test_cli_credential_precedence_platform_isolation_and_safe_short(monkeypatch, tmp_path):
    config = tmp_path / 'config/ytd/config.ini'
    config.parent.mkdir(parents=True)
    monkeypatch.setenv('XDG_CONFIG_HOME', str(config.parent.parent))
    monkeypatch.setenv('BILIBILI_COOKIES_PATH', str(tmp_path / 'env.txt'))
    monkeypatch.setenv('YOUTUBE_COOKIES_PATH', str(tmp_path / 'youtube.txt'))
    for path in (tmp_path / 'env.txt', tmp_path / 'cli.txt', tmp_path / 'youtube.txt', config.parent / 'configured.txt'):
        path.touch()
    monkeypatch.setattr(backend, 'check_po_token_server', lambda *a: pytest.fail('不得访问 YouTube 令牌'))
    observed = []

    def capture(args, builder, url, *, resource, cookies_path):
        command = builder(url, ignore_config=True)
        cookie = command[command.index('--cookies') + 1] if '--cookies' in command else ''
        assert cookie == cookies_path
        assert '--extractor-args' not in command
        observed.append((cookie, resource))
        return {}
    monkeypatch.setattr(ytd_cli, 'download_transcript', capture)

    def invoke(*flags, url=URL):
        return ytd_cli.remote(ytd_cli.build_parser().parse_args(['download', url, '--transcript-only', *flags]))
    invoke()
    assert observed[-1][0] == str(tmp_path / 'env.txt')
    config.write_text('[bilibili]\ncookies=configured.txt\n[youtube]\ncookies=not-for-bili\n')
    invoke()
    assert observed[-1][0] == str(config.parent / 'configured.txt')
    invoke('--cookies', str(tmp_path / 'cli.txt'))
    assert observed[-1][0] == str(tmp_path / 'cli.txt')
    with pytest.raises(ValueError, match='文件不存在'):
        invoke('--cookies', str(tmp_path / 'missing'))
    config.write_text('[youtube]\ncookies=not-for-bili\n')
    monkeypatch.delenv('BILIBILI_COOKIES_PATH')
    invoke()
    assert observed[-1][0] == ''

    def safe_resolve(resource, proxy=''):
        assert resource.kind == 'short' and resource.url == 'https://b23.tv/test123'
        return bilibili.parse_url(URL.replace('?p=1', '?p=2'))
    monkeypatch.setattr(bilibili, 'resolve_short', safe_resolve)
    invoke(url='https://b23.tv/test123?tracking=ignored')
    assert observed[-1][1].part == 2 and observed[-1][0] == ''


@pytest.mark.parametrize('decoded_duration', [None, 0, 10_000_000, float('nan')])
def test_audio_track_and_container_duration_checked_before_model(monkeypatch, decoded_duration):
    class Container:
        duration = decoded_duration
        streams = [SimpleNamespace(type='audio')]
        def __enter__(self): return self
        def __exit__(self, *args): pass
    monkeypatch.setitem(sys.modules, 'av', SimpleNamespace(open=lambda *a, **k: Container(), FFmpegError=RuntimeError))
    assert not whisper_gpu.is_single_audio('fixture.m4a', expected_duration=3)
    Container.duration = 3_000_000
    assert whisper_gpu.is_single_audio('fixture.m4a', expected_duration=3)
    Container.streams.append(SimpleNamespace(type='video'))
    assert not whisper_gpu.is_single_audio('fixture.m4a', expected_duration=3)


@pytest.mark.parametrize('dependency', [False, True])
def test_invalid_audio_or_missing_decoder_stops_before_recognition(pipeline, monkeypatch, tmp_path, dependency):
    info, _, recognitions, fetch = pipeline
    info['subtitles'] = {}
    def validate(*args, **kwargs):
        if dependency:
            raise ImportError('PRIVATE local diagnostic')
        return False
    monkeypatch.setattr(whisper_gpu, 'is_single_audio', validate)
    with pytest.raises(transcript.TranscriptError) as exc:
        fetch()
    assert exc.value.code == ('dependency_unavailable' if dependency else 'audio_incomplete')
    assert not recognitions and list(tmp_path.iterdir()) == []
    assert 'PRIVATE' not in str(exc.value)


@pytest.mark.parametrize(('diagnostics', 'part'), [('ERROR incomplete download', False), ('ERROR interrupted', True)])
def test_partial_audio_is_not_sent_to_model(pipeline, monkeypatch, tmp_path, diagnostics, part):
    info, _, recognitions, fetch = pipeline
    info['subtitles'] = {}
    run = transcript.run
    def partial_audio(command, directory, stage, timeout, **kwargs):
        if stage == 'audio':
            (directory / ('audio.m4a.part' if part else 'audio.m4a')).touch()
            return 1, '', diagnostics
        return run(command, directory, stage, timeout, **kwargs)
    monkeypatch.setattr(transcript, 'run', partial_audio)
    with pytest.raises(transcript.TranscriptError) as exc:
        fetch()
    assert exc.value.code == 'audio_incomplete' and not recognitions and list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(('diagnostics', 'detail'), [
    ('ERROR: HTTP Error 403 https://media.invalid/?sign=PRIVATE', 'private_or_members_only'),
    ('ERROR: HTTP Error 404 https://media.invalid/?sign=PRIVATE', 'video_unavailable'),
])
@pytest.mark.parametrize('part', [1, 2])
def test_metadata_failure_keeps_resource_detail_and_never_downloads(pipeline, monkeypatch, tmp_path, diagnostics, detail, part):
    _, calls, recognitions, fetch = pipeline
    metadata_calls = []

    def unavailable(command, directory, stage, timeout, **kwargs):
        assert stage == 'metadata'
        metadata_calls.append(command)
        return 1, '', diagnostics

    monkeypatch.setattr(transcript, 'run', unavailable)
    with pytest.raises(transcript.TranscriptError) as exc:
        fetch(URL.replace('?p=1', f'?p={part}'))
    assert exc.value.code == detail and 'PRIVATE' not in str(exc.value)
    assert len(metadata_calls) == (2 if part == 1 else 1)
    assert not calls and not recognitions and list(tmp_path.iterdir()) == []


@pytest.mark.parametrize('status', [403, 404])
def test_subtitle_extraction_failure_requeries_metadata_without_subtitles(pipeline, monkeypatch, status):
    info, _, _, fetch = pipeline
    info['subtitles'] = {}
    run = transcript.run

    def failing_captions(command, directory, stage, timeout, **kwargs):
        if stage == 'metadata':
            if '--write-subs' in command:
                return 1, '', f'ERROR: HTTP Error {status} https://media.invalid/?sign=PRIVATE'
            return 0, json.dumps(info), ''
        return run(command, directory, stage, timeout, **kwargs)
    monkeypatch.setattr(transcript, 'run', failing_captions)
    assert fetch()['source'] == 'whisper'


@pytest.mark.parametrize(('body', 'ext'), [
    ('{"body":[{"from":false,"to":2,"content":"text"}]}', 'json'),
    ('{"body":[{"from":0,"to":0,"content":"text"}]}', 'json'),
    ('{"body":[{"from":0,"to":1,"content":" "}]}', 'json'),
    ('{"body":[{"from":0,"to":NaN,"content":"text"}]}', 'json'),
    ('{"body":[null]}', 'json'), ('WEBVTT\n\n', 'vtt'), ('1\nheader', 'srt'),
])
def test_caption_parser_strictly_rejects_empty_or_invalid_timeline(body, ext):
    with pytest.raises(ValueError):
        bili.parse_caption(body, ext)


@pytest.mark.parametrize('code', ['model_unavailable', 'audio_incomplete', 'transcription_failed', 'transcription_incomplete'])
def test_recognition_errors_preserve_detail_and_clean_files(pipeline, monkeypatch, tmp_path, code):
    info, _, _, fetch = pipeline
    info['subtitles'] = {}

    def fail(*args, **kwargs):
        raise transcript.TranscriptError(code, '脱敏错误')
    monkeypatch.setattr(transcript, 'recognize', fail)
    with pytest.raises(transcript.TranscriptError) as exc:
        fetch()
    assert exc.value.code == code and list(tmp_path.iterdir()) == []


@pytest.mark.skipif(os.name != 'posix', reason='需要 POSIX 信号')
@pytest.mark.parametrize('signum', [signal.SIGINT, signal.SIGTERM])
def test_cancel_cleans_partial_files_and_recovers_dead_tasks(pipeline, monkeypatch, tmp_path, signum):
    _, _, _, fetch = pipeline
    dead = tmp_path / (transcript.TASK_PREFIX + '999999999-abcdefgh')
    dead.mkdir()
    (dead / 'old-audio.part').touch()
    run = transcript.run

    def cancel(command, directory, stage, timeout, **kwargs):
        if stage == 'subtitle':
            (directory / 'pending.part').touch()
            os.kill(os.getpid(), signum)
        return run(command, directory, stage, timeout, **kwargs)
    monkeypatch.setattr(transcript, 'run', cancel)
    with pytest.raises(KeyboardInterrupt), transcript.cancellation_signals():
        fetch()
    assert list(tmp_path.iterdir()) == []
