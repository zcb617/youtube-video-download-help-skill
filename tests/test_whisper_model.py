import contextlib
import importlib.util
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import wave
from unittest.mock import Mock, call, patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import download_video as downloader
import whisper_gpu as whisper
from whisper_cache import find_cached_model


class WhisperModelTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.download = Mock(return_value=str(self.root))
        module = Mock(download_model=self.download)
        self.hf = self.root / 'hf'
        self.ms = self.root / '魔搭 缓存'
        env = patch.dict(os.environ, MODELSCOPE_CACHE=str(self.ms))
        env.start()
        self.addCleanup(env.stop)
        self.snapshot = Mock()
        modules = patch.dict(sys.modules, {
            'faster_whisper': module,
            'huggingface_hub.constants': Mock(HF_HUB_CACHE=str(self.hf)),
            'modelscope.hub.snapshot_download': Mock(snapshot_download=self.snapshot),
        })
        modules.start()
        self.addCleanup(modules.stop)
        for name in ('model.bin', 'config.json', 'tokenizer.json', 'vocabulary.txt'):
            (self.root / name).write_bytes(b'test')

    @unittest.skipUnless(importlib.util.find_spec('av'), '需要本地 PyAV 解码库，不安装新依赖')
    def test_audio_probe_accepts_local_wave_but_rejects_invalid_media(self):
        audio = self.root / '生成的静音.wav'
        with wave.open(str(audio), 'wb') as fixture:
            fixture.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
            fixture.writeframes(b'\x00\x00' * 1600)
        self.assertTrue(whisper.is_single_audio(str(audio)))
        malformed = self.root / 'corrupt.webm'
        malformed.write_bytes(b'not media')
        self.assertFalse(whisper.is_single_audio(str(malformed)))
        self.assertEqual(whisper.vtt_time(59.9999), '00:01:00.000')

    def test_cached_model_never_contacts_server(self):
        self.assertEqual(whisper.prepare_model('base'), self.root)
        self.download.assert_called_once_with('base', local_files_only=True)

    def test_first_use_downloads_configured_model_without_video(self):
        self.download.side_effect = [FileNotFoundError(), str(self.root)]
        with patch.dict(os.environ, {'WHISPER_MODEL': 'medium'}), \
                patch.object(sys, 'argv', ['whisper_gpu.py', '--prepare-model', '--no-install']), \
                patch.object(whisper, 'transcribe') as transcribe, contextlib.redirect_stdout(io.StringIO()):
            whisper.main()
        self.assertEqual(self.download.call_args_list, [call('medium', local_files_only=True), call('medium')])
        transcribe.assert_not_called()

    def test_partial_download_is_rechecked_after_retry(self):
        (self.root / 'model.bin').unlink()
        with self.assertRaises(RuntimeError), contextlib.redirect_stdout(io.StringIO()):
            whisper.prepare_model('medium')
        self.assertEqual(self.download.call_args_list, [call('medium', local_files_only=True), call('medium')])

    def test_local_only_never_repairs_missing_files_during_transcription(self):
        (self.root / 'tokenizer.json').write_bytes(b'')
        with self.assertRaises(RuntimeError):
            whisper.prepare_model('base', local_only=True)
        self.download.assert_called_once_with('base', local_files_only=True)

    def cached_files(self, folder):
        folder.mkdir(parents=True)
        for name in ('model.bin', 'config.json', 'tokenizer.json', 'vocabulary.json'):
            (folder / name).write_bytes(b'test')
        return folder

    def test_hf_snapshot_without_main_and_local_priority_over_download_source(self):
        self.download.side_effect = FileNotFoundError()
        hf = self.cached_files(self.hf / 'models--Systran--faster-whisper-base/snapshots/abc')
        ms = self.cached_files(self.ms / 'models/Systran/faster-whisper-base')
        self.assertEqual(whisper.prepare_model('base', source='modelscope'), hf)
        (hf / 'tokenizer.json').unlink()
        self.assertEqual(whisper.prepare_model('base'), ms)
        self.assertTrue(all(c == call('base', local_files_only=True) for c in self.download.call_args_list))
        self.snapshot.assert_not_called()

    def test_modelscope_legacy_and_large_alias_require_complete_files(self):
        self.download.side_effect = FileNotFoundError()
        ms = self.cached_files(self.ms / 'pengzhendong/faster-whisper-large-v3')
        self.cached_files(self.ms / 'models/Systran/faster-whisper-base.en')
        with self.assertRaises(RuntimeError):
            whisper.prepare_model('large', local_only=True)
        (ms / 'preprocessor_config.json').write_text('{}')
        for size in ('large', 'large-v3'):
            self.assertEqual(find_cached_model(size), ('modelscope', ms))
        self.assertIsNone(find_cached_model('base'))
        self.assertFalse((self.ms / 'models/pengzhendong').exists())
        self.snapshot.assert_not_called()

    def test_hf_home_without_python_libraries_and_incomplete_large_file(self):
        hf = self.cached_files(self.hf / 'hub/models--Systran--faster-whisper-base/snapshots/abc')
        ms = self.cached_files(self.ms / 'models/Systran/faster-whisper-base')
        with patch.dict(sys.modules, {'faster_whisper': None, 'huggingface_hub.constants': None}), \
                patch.dict(os.environ, HF_HOME=str(self.hf), HF_HUB_CACHE='', HUGGINGFACE_HUB_CACHE=''):
            self.assertEqual(find_cached_model('base'), ('huggingface', hf))
            (hf / 'model.bin').write_text('version https://git-lfs.github.com/spec/v1')
            self.assertEqual(find_cached_model('base'), ('modelscope', ms))

    def test_modelscope_download_uses_official_cache_only_after_both_miss(self):
        self.download.side_effect = FileNotFoundError()
        target = self.ms / 'models/Systran/faster-whisper-large-v3'
        def download(repo):
            self.cached_files(target)
            (target / 'preprocessor_config.json').write_text('{}')
            return str(target)
        self.snapshot.side_effect = download
        with self.assertRaises(RuntimeError):
            whisper.prepare_model('large', source='modelscope', local_only=True)
        self.snapshot.assert_not_called()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(whisper.prepare_model('large', source='modelscope'), target)
        self.assertEqual(whisper.prepare_model('large-v3'), target)
        self.snapshot.assert_called_once_with('Systran/faster-whisper-large-v3')

    def test_explicit_directory_never_falls_back(self):
        self.assertEqual(find_cached_model(str(self.root)), ('local', self.root))
        with self.assertRaises(RuntimeError):
            whisper.prepare_model(str(self.root / 'missing'))
        self.download.assert_not_called()
        self.snapshot.assert_not_called()

    def test_video_subtitles_start_timeout_only_after_successful_preparation(self):
        video = str(self.root / 'sample.mp4')
        output = self.root / 'sample.whisper.vtt'
        for code in (0, 1):
            with self.subTest(code=code), patch.object(subprocess, 'run') as run, \
                    contextlib.redirect_stdout(io.StringIO()):
                run.side_effect = [subprocess.CompletedProcess([], code), subprocess.CompletedProcess([], 0)]
                output.touch()
                result = downloader.generate_subtitle_with_whisper(video, self.root)
                prepare = run.call_args_list[0]
                self.assertIn('--prepare-model', prepare.args[0])
                self.assertIsNone(prepare.kwargs.get('timeout'))
                if code:
                    self.assertIsNone(result)
                    self.assertEqual(run.call_count, 1)
                else:
                    self.assertEqual(result, str(output))
                    transcribe = run.call_args_list[1]
                    self.assertIn('--local-only', transcribe.args[0])
                    self.assertEqual(transcribe.kwargs['timeout'], 600)

    def test_transcribe_enables_vad_and_clamps_segments_within_audio_duration(self):
        from types import SimpleNamespace

        recorded = {}

        class FakeModel:
            def __init__(self, *args, **kwargs):
                pass

            def transcribe(self, path, language=None, beam_size=5, vad_filter=False):
                recorded['vad_filter'] = vad_filter
                return [
                    SimpleNamespace(start=0.0, end=2.5, text='  '),
                    SimpleNamespace(start=1.0, end=9.5, text='正常片段'),
                    SimpleNamespace(start=8.0, end=29.98, text='尾段超出总时长'),
                    SimpleNamespace(start=10.5, end=30.0, text='总时长外幻觉'),
                ], SimpleNamespace(language='zh', language_probability=0.99, duration=10.0)

        sys.modules['faster_whisper'].WhisperModel = FakeModel
        output = self.root / 'out.vtt'
        report = self.root / 'report.json'
        with contextlib.redirect_stdout(io.StringIO()):
            ok = whisper.transcribe(
                str(self.root / 'audio.webm'), str(output), 'cpu', -1,
                str(self.root), 'auto', transcript_report=str(report), local_only=True,
            )
        self.assertTrue(ok)
        self.assertTrue(recorded['vad_filter'])
        vtt = output.read_text(encoding='utf-8')
        self.assertIn('00:00:01.000 --> 00:00:09.500\n正常片段', vtt)
        self.assertIn('00:00:08.000 --> 00:00:10.000\n尾段超出总时长', vtt)
        self.assertNotIn('总时长外幻觉', vtt)
        self.assertNotIn('00:00:00.000 --> 00:00:02.500', vtt)
