"""05–08 的统一入口和旧辅助脚本回归；只用本地合成字幕。"""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
VTT = ('\ufeffWEBVTT\n\nSTYLE\n::cue { color: white; }\n\n'
       'first\n00:00:59.125 --> 00:03:01.875 line:80%\n<v Speaker>Hello\nthere.\n\n'
       'NOTE ignore this note\n\n00:01:02.005 --> 00:02:00.300\nKeep going.\n')
SRT = ('\ufeff1\r\n00:00:00,125 --> 00:00:00,950\r\nFirst\r\nline.\r\n\r\n'
       '2\r\n00:00:00,900 --> 00:00:01,250 X1:0 X2:100 Y1:0 Y2:100\r\nSecond line.\r\n')


class ContentTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cwd = Path(folder.name)
        self.bin = self.cwd / 'bin'
        self.bin.mkdir()
        (self.bin / 'python3').symlink_to(sys.executable)
        self.env = dict(os.environ, PATH=str(self.bin), PYTHON_DOTENV_DISABLED='1',
                        PO_TOKEN_ENABLED='false', PYTHONUTF8='1', HF_HUB_OFFLINE='1',
                        HF_HUB_CACHE=str(self.cwd / 'hf'), MODELSCOPE_CACHE=str(self.cwd / 'ms'))

    def file(self, name, value):
        path = self.cwd / name
        path.write_bytes(value.encode('utf-8'))
        return path

    def run_ytd(self, *args, status=0, machine=True):
        run = subprocess.run([str(ROOT / 'ytd'), *args, *(['--json'] if machine else [])],
                             capture_output=True, encoding='utf-8', env=self.env, cwd=self.cwd, timeout=10)
        self.assertEqual(run.returncode, status, run.stdout + run.stderr)
        if not machine:
            return run.stdout
        result = json.loads(run.stdout)
        self.assertEqual(result['ok'], status == 0)
        if status:
            self.assertEqual(result['error']['code'], 'INVALID_ARGUMENT')
            return result['error']['message']
        return result['data']

    def legacy(self, script, *args):
        run = subprocess.run([sys.executable, str(ROOT / 'scripts' / script), *args],
                             capture_output=True, encoding='utf-8', env=self.env, cwd=self.cwd, timeout=10)
        self.assertEqual(run.returncode, 0, run.stderr + run.stdout)
        return run.stdout

    def test_analyze_full_text_segments_and_estimate(self):
        self.file('原文.vtt', VTT)
        data = self.run_ytd('subtitle', 'analyze', '原文.vtt', '--target-duration', '60', '-o', 'out/analysis.json')
        self.assertEqual(data.pop('analysis_path'), str(self.cwd / 'out/analysis.json'))
        self.assertEqual(data, {
            'subtitle_text': '[00:00:59.125] Hello there.\n[00:01:02.005] Keep going.',
            'subtitles_raw': [{'start': 59.125, 'end': 181.875, 'text': 'Hello there.'},
                              {'start': 62.005, 'end': 120.3, 'text': 'Keep going.'}],
            'total_duration': 181.875, 'subtitle_count': 2,
            'target_chapter_duration': 60, 'estimated_chapters': 3,
        })
        self.assertEqual(json.loads((self.cwd / 'out/analysis.json').read_text()), data)
        self.assertEqual(self.run_ytd('subtitle', 'analyze', '原文.vtt')['target_chapter_duration'], 180)
        stdout = self.run_ytd('subtitle', 'analyze', '原文.vtt', machine=False)
        self.assertIn('估算', stdout)
        self.assertIn('[00:01:02.005] Keep going.', stdout)
        self.legacy('analyze_subtitles.py', '原文.vtt', '60', 'old.json')
        self.assertEqual(json.loads((self.cwd / 'old.json').read_text()), data)

    def test_analyze_rejects_bad_target_and_empty_vtt(self):
        self.file('empty.vtt', 'WEBVTT\n\n00:00:00.000 --> NaN\nBad\n')
        self.file('sub.vtt', VTT)
        self.run_ytd('subtitle', 'analyze', 'sub.vtt', '--target-duration', '0', status=2)
        self.run_ytd('subtitle', 'analyze', 'empty.vtt', '-o', 'out.json', status=2)
        self.assertFalse((self.cwd / 'out.json').exists())

    def test_prepare_srt_bom_overlaps_positions_and_default_batch(self):
        # 即使运行环境没有安装 pysrt，也能处理本地 SRT。
        self.file('pysrt.py', 'raise AssertionError("不应加载 pysrt")')
        self.env['PYTHONPATH'] = str(self.cwd)
        self.file('sample.srt', SRT + '\r\n' + '\r\n'.join(
            f'{i}\r\n00:00:{i:02d},000 --> 00:00:{i:02d},250\r\nTest {i}.\r\n' for i in range(3, 23)))
        data = self.run_ytd('subtitle', 'prepare-translation', 'sample.srt', '-o', 'out/to-translate.json')
        self.assertEqual(data.pop('translation_input_path'), str(self.cwd / 'out/to-translate.json'))
        self.assertEqual(json.loads((self.cwd / 'out/to-translate.json').read_text()), data)
        self.assertEqual((data['target_language'], data['batch_size'], data['subtitle_count']), ('中文', 20, 22))
        self.assertEqual([len(group) for group in data['batches']], [20, 2])
        self.assertEqual(data['batches'][0][:2], [
            {'start': 0.125, 'end': 0.95, 'text': 'First\nline.'},
            {'start': 0.9, 'end': 1.25, 'text': 'Second line.'},
        ])
        self.assertEqual(data['batches'][1][1]['text'], 'Test 22.')
        self.assertNotIn('translation', data['batches'][0][0])
        custom = self.run_ytd('subtitle', 'prepare-translation', 'sample.srt', '--batch-size', '3',
                              '--target-language', '日语')
        self.assertEqual((custom['batch_size'], custom['target_language']), (3, '日语'))
        self.assertEqual([len(group) for group in custom['batches']], [3] * 7 + [1])
        self.assertFalse(list(self.cwd.glob('*bilingual.srt')))

    def test_prepare_rejects_invalid_srt_and_nonpositive_batch(self):
        self.file('broken.srt', SRT + '\r\n3\r\nnot a timestamp\r\nBad\r\n')
        self.file('sample.srt', SRT)
        for source, size in [('sample.srt', '0'), ('sample.srt', '-2'), ('broken.srt', '20')]:
            self.run_ytd('subtitle', 'prepare-translation', source, '--batch-size', size, '-o', 'out.json', status=2)
        self.assertFalse((self.cwd / 'out.json').exists())

    def test_bilingual_preserves_translation_records_and_timeline(self):
        data = [{'start': 59.9999, 'end': 62.125, 'text': 'Second\nline.', 'translation': '第二\n行。'},
                {'start': 59.75, 'end': 60.875, 'text': 'Overlapping.', 'translation': '重叠行。'}]
        self.file('finished.json', json.dumps(data, ensure_ascii=False))
        first = self.run_ytd('subtitle', 'bilingual', 'finished.json', '-o', 'out/source-first.srt')
        self.assertEqual(first['count'], 2)
        self.assertEqual(Path(first['subtitle_path']).read_text(encoding='utf-8'),
                         '1\n00:01:00,000 --> 00:01:02,125\nSecond\nline.\n第二\n行。\n\n'
                         '2\n00:00:59,750 --> 00:01:00,875\nOverlapping.\n重叠行。\n\n')
        second = self.run_ytd('subtitle', 'bilingual', 'finished.json', '--translation-first', '-o', 'translated-first.srt')
        self.assertEqual(Path(second['subtitle_path']).read_text(encoding='utf-8'),
                         '1\n00:01:00,000 --> 00:01:02,125\n第二\n行。\nSecond\nline.\n\n'
                         '2\n00:00:59,750 --> 00:01:00,875\n重叠行。\nOverlapping.\n\n')

    def test_bilingual_rejects_placeholders_and_malformed_rows_before_writing(self):
        expected = '已有成果\n'
        output = self.file('both.srt', expected)
        row = {'start': 0.5, 'end': 1.2, 'text': 'A test.', 'translation': '测试。'}
        for wrong in ({'translation': '[待翻译]'}, {'translation': '[未翻译]'}, {'translation': None},
                      {'translation': ' '}, {'translation': '坏\n\n行'}, {'start': True}, {'start': -1},
                      {'start': 1.2}, {'end': float('nan')}, {'end': 1e308}, {'text': ''}):
            with self.subTest(wrong=wrong):
                self.file('bad.json', json.dumps([row, dict(row, **wrong)]))
                self.run_ytd('subtitle', 'bilingual', 'bad.json', '-o', 'both.srt', status=2)
                self.assertEqual(output.read_text(), expected)
        del row['translation']
        for payload in ([row], [], {'batches': [[row]]}):
            self.file('bad.json', json.dumps(payload))
            self.run_ytd('subtitle', 'bilingual', 'bad.json', '-o', 'both.srt', status=2)

    def test_summary_json_and_manual_draft(self):
        payload = {'title': '测试章节', 'time_range': '00:00 - 00:05', 'summary': '手填摘要',
                   'keywords': ['用例', '测试'], 'generated_at': '2026-01-02'}
        self.file('chapter.json', '\ufeff' + json.dumps(payload, ensure_ascii=False))
        data = self.run_ytd('summary-template', 'chapter.json', '-o', 'out/draft.md')
        self.assertEqual(data['template_path'], str(self.cwd / 'out/draft.md'))
        draft = Path(data['template_path']).read_text(encoding='utf-8')
        self.assertTrue(draft.startswith('# 测试章节\n'))
        for text in ('00:00 - 00:05', '手填摘要', '#用例 #测试', '2026-01-02', '小红书', '抖音', '微信公众号', '[待生成]'):
            self.assertIn(text, draft)
        self.assertIn('模板', self.run_ytd('summary-template', '--create', '手填标题', '00:00 - 00:10',
                                         '手填摘要', '字幕, 本地', machine=False))
        created = (self.cwd / 'summary.md').read_text(encoding='utf-8')
        self.assertIn('# 手填标题\n', created)
        self.assertIn('#字幕 #本地', created)
        self.legacy('generate_summary.py', 'chapter.json', 'old.md')
        self.assertEqual((self.cwd / 'old.md').read_text(encoding='utf-8'), draft)
        self.legacy('generate_summary.py', '--create', '旧输入', '00:00-00:01', '旧摘要', '本地,样片', 'old.md')
        self.assertIn('# 旧输入\n', (self.cwd / 'old.md').read_text(encoding='utf-8'))

    def test_summary_rejects_bad_modes_and_json(self):
        self.file('bad.json', '{"keywords":"test"}')
        self.run_ytd('summary-template', 'bad.json', status=2)
        self.run_ytd('summary-template', status=2)
        self.run_ytd('summary-template', 'bad.json', '--create', '标题', '时间', '摘要', '关键词', status=2)
        self.assertFalse((self.cwd / 'summary.md').exists())

    def test_output_protects_input_through_alias(self):
        source = self.file('sample.srt', SRT)
        alias = self.cwd / 'alias.json'
        alias.hardlink_to(source)
        self.assertIn('不能覆盖', self.run_ytd('subtitle', 'prepare-translation', 'sample.srt', '-o', 'alias.json', status=2))
        alias.unlink()
        alias.symlink_to(source)
        self.assertIn('不能覆盖', self.run_ytd('subtitle', 'prepare-translation', 'sample.srt', '-o', 'alias.json', status=2))
        self.assertEqual(source.read_bytes(), SRT.encode('utf-8'))

    def test_doctor_reports_content_tools_without_ffmpeg_or_downloader(self):
        report = self.run_ytd('doctor')
        for key in ('subtitle analyze', 'subtitle prepare-translation', 'subtitle bilingual', 'summary-template'):
            self.assertTrue(report['features'][key], key)
        self.assertFalse(report['features']['info'])
        self.assertFalse(report['features']['clip'])

    def test_legacy_bilingual_renderer_rejects_pending_translation(self):
        self.env['PYTHONPATH'] = str(ROOT / 'scripts')
        # 仍保留旧函数和旧翻译准备结果，但不把待译结果当成 SRT 写出。
        code = ('from translate_subtitles import create_bilingual_subtitles as render\n'
                'row = dict(start=0, end=1, text="Test", translation="[待翻译]")\n'
                'try:\n    render([row], "legacy.srt")\n'
                'except ValueError:\n    pass\n'
                'else:\n    raise AssertionError("wrote a placeholder")\n'
                'from pathlib import Path\n'
                'assert not Path("legacy.srt").exists()\n'
                'row["translation"] = "测试"\n'
                'render([row], "legacy.srt", english_first=False)')
        subprocess.run([sys.executable, '-c', code], env=self.env, cwd=self.cwd,
                       capture_output=True, check=True, timeout=10)
        self.assertIn('测试\nTest', (self.cwd / 'legacy.srt').read_text(encoding='utf-8'))

    @unittest.skipUnless(importlib.util.find_spec('pysrt'), '旧独立脚本需要 pysrt')
    def test_legacy_translation_script_still_prepares_without_creating_srt(self):
        self.file('sample.srt', SRT)
        logs = self.legacy('translate_subtitles.py', 'sample.srt', 'old.srt', '1')
        self.assertIn('分为 2 批', logs)
        self.assertIn('仅输出待翻译数据', logs)
        self.assertFalse((self.cwd / 'old.srt').exists())
