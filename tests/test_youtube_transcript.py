import contextlib
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch


SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import download_video as downloader
import youtube_transcript as yt


VIDEO = 'TestVideo01'
CHANNEL = 'UC' + 'x' * 22
REQUEST = {'op': 'transcript', 'videoId': VIDEO, 'channelId': CHANNEL}
COOKIE = 'secret-cookie-placeholder'
AUDIO = {'format_id': 'audio', 'url': 'https://example.invalid/audio?signature=private',
         'ext': 'webm', 'vcodec': 'none', 'acodec': 'opus'}
MIXED = {**AUDIO, 'format_id': 'mixed', 'vcodec': 'avc1', 'acodec': 'mp4a'}


def track(language, ext='json3', translated=None):
    url = f'https://www.youtube.com/api/timedtext?lang={language}&sig=private'
    if translated:
        url += f'&tlang={translated}'
    return {'url': url, 'ext': ext}


def caption(text='原文。', start=5):
    event = {'tStartMs': start, 'dDurationMs': 1200,
             'segs': [{'utf8': text, 'tOffsetMs': 10}]}
    return json.dumps({'wireMagic': 'pb3', 'events': [event]}, ensure_ascii=False)


def info(**changes):
    return {'id': VIDEO, 'channel_id': CHANNEL, 'channel': '示例频道', 'title': '示例讲解',
            'extractor_key': 'Youtube', 'live_status': 'not_live', 'media_type': 'video',
            'upload_date': '20200102', 'timestamp': 1577923200, 'duration': 3,
            'thumbnail': f'https://i.ytimg.com/vi/{VIDEO}/hqdefault.jpg?sig=private',
            'subtitles': {}, 'automatic_captions': {}, 'formats': [MIXED, AUDIO], **changes}


class TranscriptTests(unittest.TestCase):
    def invoke(self, *, raw=None, meta=None, responses=None, body=None, request=REQUEST, speech=False,
               detected='zh', decoded_duration=None):
        calls = []
        responses = responses or {}

        def fake_child(command, directory, stage, timeout, *, data=None):
            calls.append((stage, directory, command, json.loads(data) if data else None))
            if stage == 'model_preparation':
                self.assertIsNone(timeout)
            if stage == 'transcription':
                self.assertEqual(timeout, 600)
            if stage in responses:
                (directory / 'incomplete.part').touch()
                out = responses[stage]
                if callable(out):
                    out = out(command, directory, json.loads(data))
                if isinstance(out, BaseException):
                    raise out
                return out
            if stage == 'metadata':
                return 0, json.dumps(meta if meta is not None else info()), ''
            if stage == 'subtitle':
                ext = command[command.index('--sub-format') + 1]
                template = command[command.index('-o') + 1]
                path = directory / template.replace('.%(ext)s', f'.original.{ext}')
                path.write_text(body if body is not None else caption(), encoding='utf-8')
            if stage == 'audio':
                (directory / 'audio.webm').write_text('fake audio', encoding='utf-8')
            if stage == 'transcription':
                (directory / 'transcript.vtt').write_text('WEBVTT\n\n00:00:0.000 --> 00:00:3.000\n测试文本。\n\n', encoding='utf-8')
                duration = decoded_duration if decoded_duration is not None else (meta or {}).get('duration', 3)
                (directory / 'report.json').write_text(json.dumps({'language': detected, 'durationSeconds': duration}))
            return 0, '', ''

        output = io.StringIO()
        with patch.object(yt, 'run', side_effect=fake_child), patch.object(yt, 'tail_has_speech', return_value=speech), \
                patch.object(sys, 'argv', ['download_video.py', '--youtube-workspace']), \
                patch.object(sys, 'stdin', io.StringIO(raw if raw is not None else json.dumps(request))), \
                patch.dict(os.environ, {'PO_TOKEN_ENABLED': 'false'}, clear=True), contextlib.redirect_stdout(output):
            status = downloader.main()
        for _, directory, _, _ in calls:
            self.assertFalse(directory.exists())
        self.assertEqual(len(output.getvalue().splitlines()), 1)
        self.assertNotIn('private', output.getvalue())
        self.assertNotIn(COOKIE, output.getvalue())
        return status, json.loads(output.getvalue()), calls

    def test_author_original_has_priority_and_preserves_long_tail(self):
        text = '重复的测试内容。' * 1100 + '最后一句。'
        status, result, calls = self.invoke(body=caption(text), meta=info(
            language='ja', subtitles={'en': [track('en')], 'ja': [track('ja')]},
            automatic_captions={'ja-orig': [track('ja')]}, view_count=0, comment_count=None,
        ))
        self.assertEqual(status, 0)
        self.assertEqual([x[0] for x in calls], ['metadata', 'subtitle'])
        self.assertEqual(result['source'], 'manual')
        self.assertEqual(result['language'], 'ja')
        self.assertGreater(len(result['text'].encode()), 16384)
        self.assertEqual(result['text'], text)
        self.assertEqual(result['segments'][-1]['endMs'], 1205)
        self.assertEqual(result['segments'][-1]['offsets'][0]['offsetMs'], 10)
        self.assertEqual(result['publishedMs'], 1577923200000)
        self.assertEqual(result['viewCount'], 0)
        self.assertNotIn('likeCount', result)
        self.assertNotIn('commentCount', result)
        self.assertTrue(result['thumbnailUrl'].endswith('/hqdefault.jpg'))
        self.assertIn('--simulate', calls[0][2])
        self.assertIn('--no-check-formats', calls[0][2])
        _, _, cmd, payload = calls[1]
        self.assertIn('--skip-download', cmd)
        self.assertNotIn('formats', payload)
        self.assertNotIn('webpage_url', payload)
        self.assertEqual(payload['subtitles'], {'original': [track('ja')]})

    def test_automatic_track_is_not_translation_or_dub(self):
        status, result, calls = self.invoke(meta=info(language='en-US', formats=[
            {**AUDIO, 'language': 'fr-FR', 'format_note': 'French (FR) original (default), medium'},
            {**AUDIO, 'language': 'en-US', 'format_note': 'American English - dubbed-auto'},
        ], automatic_captions={'fr': [track('en', translated='fr')], 'en-orig': [track('en')],
                              'fr-orig': [track('fr')]}))
        self.assertEqual((status, result['language'], result['source']), (0, 'fr', 'automatic'))
        self.assertEqual(calls[-1][3]['subtitles'], {'original': [track('fr')]})

    def test_known_dub_is_not_used_when_original_is_missing(self):
        dub = {**AUDIO, 'language': 'en-US', 'format_note': 'English - dubbed-auto'}
        for captions in ({}, {'en-orig': [track('en')]}):
            with self.subTest(captions=bool(captions)):
                status, result, calls = self.invoke(meta=info(language='en-US', formats=[dub], automatic_captions=captions))
                self.assertEqual((status, result['error']), (1, 'audio_language_unconfirmed'))
                self.assertEqual('无法判断哪条与视频原声语言一致' in result['reason'], bool(captions))
                self.assertEqual([x[0] for x in calls], ['metadata'])

    def test_supported_original_caption_remains_preferred_after_bad_track_metadata(self):
        choices = [None, {'fr': [track('fr', 'srv3')]}, {'fr': [{'url': 'https://[invalid', 'ext': 'vtt'}]}]
        for manual in choices:
            with self.subTest(manual=manual):
                status, result, calls = self.invoke(meta=info(language='fr', subtitles=manual,
                                                             automatic_captions={'fr-orig': [track('fr')]}))
                self.assertEqual((status, result['source'], result['language']), (0, 'automatic', 'fr'))
                self.assertEqual([x[0] for x in calls], ['metadata', 'subtitle'])

    def test_incomplete_manual_caption_tries_original_automatic_before_any_audio(self):
        manual = track('zh', ext='vtt')
        automatic = {**track('zh', ext='vtt'), 'url': track('zh', ext='vtt')['url'] + '&kind=asr'}

        def download(command, directory, payload):
            path = directory / command[command.index('-o') + 1].replace('.%(ext)s', '.original.vtt')
            if payload['subtitles']['original'] == [manual]:
                path.write_text('WEBVTT\n\n00:00:00.000 --> 00:00:02.000\n不可使用', encoding='utf-8')
                return 1, '', 'ERROR: incomplete download'
            self.assertEqual(payload['subtitles']['original'], [automatic])
            self.assertFalse(any(file.read_text(encoding='utf-8').endswith('不可使用') for file in directory.rglob('*.vtt')))
            path.write_text('WEBVTT\n\n00:00:00.000 --> 00:00:02.000\n自动字幕全文', encoding='utf-8')
            return 0, '', ''

        status, result, calls = self.invoke(meta=info(language='zh', subtitles={'zh': [manual]},
            automatic_captions={'zh-orig': [automatic]}), responses={'subtitle': download})
        self.assertEqual((status, result['source'], result['text']), (0, 'automatic', '自动字幕全文'))
        self.assertEqual([item[0] for item in calls], ['metadata', 'subtitle', 'subtitle'])

    def test_audio_manifest_and_incomplete_duration_are_rejected(self):
        for candidate in ({**AUDIO, 'protocol': 'm3u8_native'}, {**AUDIO, 'url': 'https://example.invalid/audio.mpd'},
                          {**AUDIO, 'requested_formats': [AUDIO, MIXED]}, {**AUDIO, 'fragments': [{'path': 'part'}]}):
            status, result, calls = self.invoke(meta=info(formats=[candidate, MIXED]))
            self.assertEqual((status, result['error']), (1, 'no_audio_only'))
            self.assertEqual([item[0] for item in calls], ['metadata'])
        status, result, calls = self.invoke(meta=info(duration=None))
        self.assertEqual((status, result['error']), (1, 'audio_duration_unconfirmed'))
        self.assertEqual([item[0] for item in calls], ['metadata'])
        status, result, _ = self.invoke(meta=info(duration=10), decoded_duration=3)
        self.assertEqual((status, result['error']), (1, 'audio_incomplete'))
        self.assertNotIn('text', result)
        status, result, calls = self.invoke(meta=info(formats=[{**AUDIO, 'filesize': 100}]))
        self.assertEqual((status, result['error']), (1, 'audio_incomplete'))
        self.assertEqual([item[0] for item in calls], ['metadata', 'audio'])

    def test_no_subtitles_uses_strict_audio_and_existing_whisper(self):
        status, result, calls = self.invoke(meta=info(timestamp=None))
        self.assertEqual((status, result['source'], result['language']), (0, 'whisper', 'zh'))
        self.assertNotIn('publishedMs', result)
        self.assertEqual(result['publishedDate'], '2020-01-02')
        self.assertEqual(result['segments'][-1]['endMs'], 3000)
        self.assertEqual([x[0] for x in calls], ['metadata', 'audio', 'model_preparation', 'transcription'])
        self.assertEqual(calls[1][3]['formats'], [AUDIO])
        self.assertIn('bestaudio[vcodec=none][acodec!=none]', calls[1][2])
        self.assertIn('--ignore-config', calls[1][2])
        self.assertIn('--abort-on-unavailable-fragments', calls[1][2])
        self.assertTrue(any(arg.endswith('whisper_gpu.py') for arg in calls[2][2]))
        self.assertIn('--prepare-model', calls[2][2])
        self.assertIn('--no-install', calls[2][2])
        self.assertNotIn('--model', calls[2][2])
        self.assertIn('--local-only', calls[3][2])
        self.assertNotIn('--model', calls[3][2])

    def test_model_preparation_failure_stops_before_transcription(self):
        for response, error in [((1, '', COOKIE), 'model_preparation_failed'),
                                ((1, '', 'faster_whisper 导入失败'), 'dependency_unavailable'),
                                (KeyboardInterrupt(), 'cancelled')]:
            with self.subTest(error=error):
                status, result, calls = self.invoke(responses={'model_preparation': response})
                self.assertEqual(status, 130 if error == 'cancelled' else 1)
                self.assertEqual(result['error'], error)
                self.assertEqual([x[0] for x in calls], ['metadata', 'audio', 'model_preparation'])

    def test_metadata_failures_do_not_download(self):
        cases = [
            ({'id': 'other'}, 'identity_mismatch'), ({'channel_id': 'other'}, 'identity_mismatch'),
            ({'live_status': 'is_upcoming'}, 'not_published'), ({'media_type': 'short'}, 'unsupported_video'),
            ({'live_status': 'was_live'}, 'unsupported_video'), ({'media_type': None}, 'video_unconfirmed'),
            ({'formats': [MIXED]}, 'no_audio_only'),
        ]
        for changes, code in cases:
            with self.subTest(code=code):
                status, result, calls = self.invoke(meta=info(**changes))
                self.assertEqual((status, result['error']), (1, code))
                self.assertEqual([x[0] for x in calls], ['metadata'])

    def test_caption_query_failures_fall_back_only_after_identity_checks(self):
        for exit_code, diagnostic in [(0, 'WARNING: missing subtitles: PO token'),
                                     (1, 'ERROR: subtitles query timed out')]:
            for returned_id, expected in [(VIDEO, 'whisper'), ('other', 'identity_mismatch')]:
                with self.subTest(diagnostic=diagnostic, returned_id=returned_id):
                    responses = {'metadata': (exit_code, json.dumps(info(id=returned_id)), diagnostic)}
                    status, result, calls = self.invoke(responses=responses)
                    if returned_id == VIDEO:
                        self.assertEqual((status, result['source']), (0, expected))
                        self.assertEqual([x[0] for x in calls], ['metadata', 'audio', 'model_preparation', 'transcription'])
                    else:
                        self.assertEqual((status, result['error']), (1, expected))
                        self.assertEqual([x[0] for x in calls], ['metadata'])
        for body, code in [('', 'metadata_timeout'), (json.dumps(info()), 'metadata_timeout')]:
            status, result, calls = self.invoke(responses={'metadata': (1, body, 'ERROR: player query timed out')})
            self.assertEqual((status, result['error']), (1, code))
            self.assertEqual([x[0] for x in calls], ['metadata'])

    def test_subtitle_fetch_errors_fall_back_to_strict_original_audio(self):
        for response in [(1, '', f'ERROR: HTTP Error 403 https://example.invalid?cookie={COOKIE}'),
                         (1, '', 'ERROR: connection timed out'), (0, '', ''),
                         yt.SubtitleError('subtitle_timeout', '字幕下载超时。')]:
            with self.subTest(response=response):
                original = {**AUDIO, 'language': 'zh', 'format_note': 'Chinese original'}
                dubbed = {**AUDIO, 'language': 'en', 'format_note': 'English dubbed-auto'}
                meta = info(language='en', subtitles={'zh': [track('zh')]}, formats=[original, MIXED, dubbed])
                status, result, calls = self.invoke(meta=meta, responses={'subtitle': response})
                self.assertEqual((status, result['source'], result['language']), (0, 'whisper', 'zh'))
                self.assertEqual([x[0] for x in calls], ['metadata', 'subtitle', 'audio', 'model_preparation', 'transcription'])
                self.assertEqual(calls[2][3]['formats'], [original])
                self.assertIn(yt.AUDIO_FORMAT, calls[2][2])

    def test_unusable_caption_language_format_or_listing_falls_back(self):
        for changes in ({'subtitles': None}, {'subtitles': {'en': [track('en')]}},
                        {'language': 'zh', 'subtitles': {'zh': [track('zh', 'srv3')]}},
                        {'subtitles': {'fr': [{'url': 'https://[invalid', 'ext': 'vtt'}]}}):
            with self.subTest(changes=changes):
                status, result, calls = self.invoke(meta=info(**changes))
                self.assertEqual((status, result['source']), (0, 'whisper'))
                self.assertEqual([x[0] for x in calls], ['metadata', 'audio', 'model_preparation', 'transcription'])

    def test_two_failed_paths_preserve_final_error_and_safe_caption_reason(self):
        meta = info(language='zh', subtitles={'zh': [track('zh')]})
        denied = (1, '', f'ERROR: HTTP Error 403 https://example.invalid?cookie={COOKIE}')
        cases = [({**meta, 'formats': [MIXED]}, {}, 'no_audio_only', '没有可用的纯音频直连流'),
                 (meta, {'audio': denied}, 'audio_restricted', '无法下载纯音频'),
                 (meta, {'transcription': (1, '', COOKIE)}, 'transcription_failed', '语音识别失败')]
        for info_result, responses, code, audio_reason in cases:
            with self.subTest(code=code):
                status, result, _ = self.invoke(meta=info_result, responses={'subtitle': denied, **responses})
                self.assertEqual((status, result['error']), (1, code))
                self.assertIn('无法下载原语言字幕', result['reason'])
                self.assertIn(audio_reason, result['reason'])
                self.assertNotIn('text', result)
                self.assertNotIn('segments', result)

    def test_cancel_or_unrelated_error_during_subtitles_never_falls_back(self):
        meta = info(language='zh', subtitles={'zh': [track('zh')]})
        for failure, expected in [(KeyboardInterrupt(), (130, 'cancelled')),
                                  (RuntimeError(COOKIE), (1, 'transcript_failed')),
                                  (yt.TranscriptError('dependency_unavailable', '工具不可用。'), (1, 'dependency_unavailable'))]:
            with self.subTest(failure=failure):
                status, result, calls = self.invoke(meta=meta, responses={'subtitle': failure})
                self.assertEqual((status, result['error']), expected)
                self.assertEqual([x[0] for x in calls], ['metadata', 'subtitle'])

    def test_wrong_audio_or_recognition_language_is_never_used(self):
        fr, en = ({**AUDIO, 'language': code} for code in ('fr', 'en'))
        ambiguous = info(automatic_captions={'en-orig': [track('en')]}, formats=[fr])
        status, result, calls = self.invoke(meta=ambiguous)
        self.assertEqual((status, result['error']), (1, 'audio_language_unconfirmed'))
        self.assertEqual([x[0] for x in calls], ['metadata'])
        meta = info(language='fr', subtitles={'fr': [track('fr')]}, formats=[{**fr, 'format_note': 'original'}, en])
        denied = {'subtitle': (1, '', 'ERROR: HTTP Error 403')}
        status, result, calls = self.invoke(meta=meta, responses=denied, detected='en')
        self.assertEqual((status, result['error']), (1, 'transcription_language_mismatch'))
        self.assertNotIn('text', result)
        self.assertEqual(calls[2][3]['formats'], [meta['formats'][0]])

    def test_invalid_empty_or_truncated_subtitle_does_not_supply_final_text(self):
        for body in ('', caption()[:-10], caption(' \n '), json.dumps({'wireMagic': 'pb3', 'events': []})):
            with self.subTest(body=body[:30]):
                status, result, calls = self.invoke(body=body, meta=info(language='zh', subtitles={'zh': [track('zh')]}))
                self.assertEqual((status, result['source'], result['text']), (0, 'whisper', '测试文本。'))
                self.assertEqual([x[0] for x in calls], ['metadata', 'subtitle', 'audio', 'model_preparation', 'transcription'])
        for vtt in ('WEBVTT\n', 'WEBVTT\n\n00:00:00.000 --> 00:00:01.000\n',
                    'WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nHello\n\n00:00:01.200 -->'):
            with self.subTest(vtt=vtt), self.assertRaises(ValueError):
                yt.parse_vtt(vtt)
        self.assertEqual(yt.parse_json3(caption(start=None))['segments'][0]['startMs'], None)

    def test_interrupted_and_empty_transcription_and_uncovered_tail(self):
        for response, code in [((1, '', COOKIE), 'transcription_failed'), ((0, '', ''), 'transcription_incomplete'),
                               (KeyboardInterrupt(), 'cancelled')]:
            status, result, calls = self.invoke(responses={'transcription': response})
            self.assertEqual(status, 130 if code == 'cancelled' else 1)
            self.assertEqual(result['error'], code)
            self.assertEqual(len(calls), 4)
        status, result, _ = self.invoke(meta=info(duration=8), speech=True)
        self.assertEqual((status, result['error']), (1, 'transcription_incomplete'))
        self.assertEqual(self.invoke(meta=info(duration=8), speech=False)[0], 0)

    def test_invalid_input_is_single_json_without_query(self):
        for raw in ('{"op":"scan"}', 'null', '{"op":', '{} {}', json.dumps({**REQUEST, 'url': 'https://example.invalid'})):
            status, result, calls = self.invoke(raw=raw)
            self.assertEqual((status, result['error'], calls), (1, 'invalid_request', []))

    @unittest.skipUnless(os.name == 'posix', '需要 POSIX 进程信号')
    def test_termination_cleans_and_killed_owner_is_recovered(self):
        helper = '''
import os, sys, time
from pathlib import Path
import youtube_transcript as y

def builder(url, **opts):
    return [sys.executable, '-c',
            "import time; from pathlib import Path; Path('incomplete.part').touch(); time.sleep(45)",
            '--no-warnings', url]

if sys.argv[1] == 'use':
    sys.exit(y.main(builder))
with y.task_directory() as directory:
    (directory / 'residual.part').write_text('test')
    os.kill(os.getpid(), 9)
'''
        with tempfile.TemporaryDirectory() as base:
            env = {**os.environ, 'TMPDIR': base, 'PYTHONPATH': str(SCRIPTS), 'PYTHONDONTWRITEBYTECODE': '1'}
            unrelated = Path(base) / 'other-user-files'
            unrelated.mkdir()
            killed = subprocess.run([sys.executable, '-c', helper, 'kill'], env=env, timeout=5)
            self.assertEqual(killed.returncode, -signal.SIGKILL)
            orphan, = Path(base).glob(f'{yt.TASK_PREFIX}*')
            live = Path(base) / f'{yt.TASK_PREFIX}{os.getpid()}-aaaaaaaa'
            live.mkdir()
            with subprocess.Popen([sys.executable, '-c', helper, 'use'], env=env,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as proc:
                try:
                    proc.stdin.write(json.dumps(REQUEST))
                    proc.stdin.close()
                    proc.stdin = None
                    deadline = time.monotonic() + 5
                    while not list(Path(base).glob(f'{yt.TASK_PREFIX}*/incomplete.part')):
                        self.assertLess(time.monotonic(), deadline)
                        time.sleep(0.01)
                    self.assertFalse(orphan.exists())
                    proc.terminate()
                    stdout, _ = proc.communicate(timeout=5)
                    self.assertEqual(proc.returncode, 130)
                    self.assertEqual(json.loads(stdout)['error'], 'cancelled')
                finally:
                    if proc.poll() is None:
                        proc.kill()
            self.assertEqual(set(Path(base).iterdir()), {unrelated, live})


if __name__ == '__main__':
    unittest.main()
