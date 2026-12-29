"""本地字幕与文案辅助：只处理数据与模板，不调用翻译或写作服务。"""
import argparse
import json
from pathlib import Path
import re


CONTENT_FEATURES = ('subtitle analyze', 'subtitle prepare-translation', 'subtitle bilingual', 'summary-template')
SRT_TIME = r'[0-9]{2,}:[0-5][0-9]:[0-5][0-9][,.][0-9]{3}'
SRT_RANGE = re.compile(rf'({SRT_TIME})\s*-->\s*({SRT_TIME})(?:[ \t]+.*)?')


def add_content_commands(commands, subtitles, command):
    """复用统一入口的中文帮助与参数约定。"""
    p = command(subtitles, 'analyze', '整理 VTT 带时间的全文并估算章节数', analyze,
                ['subtitle analyze input.vtt --target-duration 180 -o analysis.json'],
                '保留原始分段、字幕数及覆盖时长。只按时长估算章节数，不自动理解内容或划分章节。')
    p.add_argument('vtt', type=Path, metavar='VTT', help='本地 VTT 字幕文件')
    p.add_argument('--target-duration', type=int, default=180, metavar='SECONDS',
                   help='估算用的目标章节时长（秒），正整数，默认 180')
    p.add_argument('-o', '--output', type=Path, metavar='JSON', help='也将分析数据保存到此 JSON 文件')

    p = command(subtitles, 'prepare-translation', '从 SRT 整理分批待译数据', prepare_translation,
                ['subtitle prepare-translation original.srt --batch-size 20 -o to-translate.json'],
                '只输出每批的原文和时间轴，不自动翻译，也不生成字幕文件。')
    p.add_argument('srt', type=Path, metavar='SRT', help='本地原文 SRT 字幕文件')
    p.add_argument('--batch-size', type=int, default=20, metavar='N', help='每批最多多少条，正整数，默认 20')
    p.add_argument('--target-language', default='中文', metavar='LANG', help='注明目标语言，默认中文')
    p.add_argument('-o', '--output', type=Path, metavar='JSON', help='也将待译数据保存到此 JSON 文件')

    p = command(subtitles, 'bilingual', '从带实际译文的 JSON 生成双语 SRT', bilingual,
                ['subtitle bilingual translated.json -o bilingual.srt'],
                '按输入顺序、时间轴输出。每条须有 start、end（秒）、text（原文）、translation（译文）。\n'
                '不翻译，不写入空译文或待译占位符；已有两份 SRT 时请改用 subtitle merge。')
    p.add_argument('translated', type=Path, metavar='JSON', help='已翻译的字幕条目数组所在的 JSON 文件')
    p.add_argument('--translation-first', action='store_true', help='同一条译文在上、原文在下；默认原文在上')
    p.add_argument_group('必填选项').add_argument('-o', '--output', required=True, type=Path, metavar='SRT',
                                                  help='输出双语 SRT 文件，不能覆盖输入文件')

    p = command(commands, 'summary-template', '根据章节信息生成 Markdown 文案模板', summary_template,
                ['summary-template chapter.json -o draft.md',
                 'summary-template --create "章节标题" "00:00 - 03:15" "核心摘要" "关键词一,关键词二"'],
                '从章节 JSON 或手填信息创建模板，只填入已有信息，不自动撰写实际文案。')
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument('chapter_json', nargs='?', type=Path, metavar='CHAPTER_JSON',
                      help='单个章节的 JSON 文件，可包含 title、time_range、summary、keywords')
    mode.add_argument('--create', nargs=4, metavar=('TITLE', 'TIME_RANGE', 'SUMMARY', 'KEYWORDS'),
                      help='直接传入标题、时间范围、摘要和关键词；关键词以逗号分隔')
    p.add_argument('-o', '--output', type=Path, metavar='MD', help='输出 Markdown 模板，默认当前目录 summary.md')


def _input(path):
    if not path.is_file():
        raise ValueError(f'找不到输入文件：{path}')
    return path


def _output(path, source):
    if path is None:
        return None
    path = path.resolve()
    if path.is_dir():
        raise ValueError('-o 必须是文件路径')
    if source is not None and path.exists() and path.samefile(source):
        raise ValueError('输出不能覆盖输入文件')
    return path


def analyze(args):
    from analyze_subtitles import parse_vtt, prepare_analysis_data, save_analysis_data

    if args.target_duration < 1:
        raise ValueError('--target-duration 必须是正整数')
    source = _input(args.vtt)
    output = _output(args.output, source)
    data = prepare_analysis_data(parse_vtt(source), args.target_duration)
    if output:
        save_analysis_data(data, output)
        data['analysis_path'] = str(output)
    return data


def _srt_seconds(stamp):
    clock, milliseconds = stamp.replace(',', '.').split('.')
    hour, minute, second = map(int, clock.split(':'))
    return ((hour * 3600 + minute * 60 + second) * 1000 + int(milliseconds)) / 1000


def _read_srt(source):
    """按文件顺序读 SRT，保留多行文字和重叠时间，不依赖旧脚本的第三方库。"""
    content = source.read_text(encoding='utf-8-sig').strip()
    if not content:
        raise ValueError('SRT 未找到有效字幕')
    cues = []
    for number, block in enumerate(re.split(r'\n(?:[ \t]*\n)+', content), 1):
        lines = block.split('\n')
        if re.fullmatch(r'[0-9]+', lines[0].strip()):
            lines = lines[1:]
        match = SRT_RANGE.fullmatch(lines[0].strip()) if lines else None
        text = '\n'.join(lines[1:]).strip()
        if not match or not text:
            raise ValueError(f'SRT 第 {number} 条字幕缺少有效时间轴或文字')
        try:
            start, end = map(_srt_seconds, match.groups())
        except OverflowError as exc:
            raise ValueError(f'SRT 第 {number} 条字幕时间超出范围') from exc
        if end <= start:
            raise ValueError(f'SRT 第 {number} 条字幕的结束时间必须大于开始时间')
        cues.append({'start': start, 'end': end, 'text': text})
    return cues


def prepare_translation(args):
    if args.batch_size < 1:
        raise ValueError('--batch-size 必须是正整数')
    language = args.target_language.strip()
    if not language:
        raise ValueError('--target-language 不能为空')
    source = _input(args.srt)
    output = _output(args.output, source)
    subtitles = _read_srt(source)
    data = {
        'target_language': language, 'batch_size': args.batch_size, 'subtitle_count': len(subtitles),
        'batches': [subtitles[i:i + args.batch_size] for i in range(0, len(subtitles), args.batch_size)],
    }
    if output:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        data['translation_input_path'] = str(output)
    return data


def _bilingual_row(row, number):
    from translate_subtitles import is_pending_translation, srt_milliseconds

    def invalid(reason):
        return ValueError(f'第 {number} 条字幕：{reason}')

    if not isinstance(row, dict):
        raise invalid('必须是包含原文、译文和时间轴的对象')
    start, end = row.get('start'), row.get('end')
    if any(type(value) not in (int, float) or value < 0 for value in (start, end)):
        raise invalid('start 和 end 必须是非负秒数')
    try:
        start_ms, end_ms = srt_milliseconds(start), srt_milliseconds(end)
    except (OverflowError, ValueError) as exc:
        raise invalid('start 或 end 不是可用的秒数') from exc
    if end_ms <= start_ms:
        raise invalid('结束时间必须大于开始时间（精确到毫秒）')

    result = {'start': start, 'end': end}
    for key, label in [('text', '原文 text'), ('translation', '译文 translation')]:
        text = row.get(key)
        if not isinstance(text, str) or not text.strip():
            raise invalid(f'{label}不能为空')
        text = text.strip()
        lines = text.splitlines()
        if any(not line.strip() for line in lines):
            raise invalid(f'{label}中不能有分隔字幕条目的空行')
        if key == 'translation' and is_pending_translation(text):
            raise invalid('请提供实际译文，不要使用待译占位符')
        result[key] = '\n'.join(lines)
    return result


def bilingual(args):
    from translate_subtitles import create_bilingual_subtitles

    source = _input(args.translated)
    output = _output(args.output, source)
    records = json.loads(source.read_text(encoding='utf-8-sig'))
    if not isinstance(records, list) or not records:
        raise ValueError('输入必须是非空的已翻译字幕条目数组')
    # 整份输入都验证通过后才写文件，避免坏数据覆盖已有成果。
    cues = [_bilingual_row(row, number) for number, row in enumerate(records, 1)]
    path = create_bilingual_subtitles(cues, output, english_first=not args.translation_first)
    return {'subtitle_path': path, 'count': len(cues)}


def summary_template(args):
    from generate_summary import create_chapter_info, generate_summary, load_chapter_info

    source = _input(args.chapter_json) if args.chapter_json else None
    output = _output(args.output or Path('summary.md'), source)
    if source:
        chapter = load_chapter_info(source)
        if not isinstance(chapter, dict):
            raise ValueError('章节 JSON 必须是单个章节对象')
        for key in ('title', 'time_range', 'summary', 'generated_at'):
            if key in chapter and not isinstance(chapter[key], str):
                raise ValueError(f'章节的 {key} 必须是文字')
        keywords = chapter.get('keywords', [])
        if not isinstance(keywords, list) or not all(isinstance(word, str) for word in keywords):
            raise ValueError('章节的 keywords 必须是关键词字符串数组')
    else:
        title, time_range, summary, raw_keywords = args.create
        chapter = create_chapter_info(title, time_range, summary,
                                      [word.strip() for word in re.split('[,，]', raw_keywords) if word.strip()])
    generate_summary(chapter, output)
    return {'template_path': str(output)}


def display_content(data):
    """输出人读结果，机器模式仍统一由主入口封装。"""
    if 'subtitle_text' in data:
        print(data['subtitle_text'])
        print(f"\n字幕 {data['subtitle_count']} 条，覆盖至 {data['total_duration']} 秒；"
              f"目标每章 {data['target_chapter_duration']} 秒，估算 {data['estimated_chapters']} 章（不是语义分章）。")
        if 'analysis_path' in data:
            print('分析数据：' + data['analysis_path'])
    elif 'batches' in data:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    elif 'template_path' in data:
        print('文案模板（未撰写成稿）：' + data['template_path'])
    else:
        return False
    return True
