import contextlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, call, patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import download_video as downloader
import whisper_gpu as whisper


class WhisperModelTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.download = Mock(return_value=str(self.root))
        module = Mock(download_model=self.download)
        modules = patch.dict(sys.modules, {'faster_whisper': module})
        modules.start()
        self.addCleanup(modules.stop)
        for name in ('model.bin', 'config.json', 'tokenizer.json', 'vocabulary.txt'):
            (self.root / name).write_bytes(b'test')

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
