"""Generate native help and version resources from the Python CLI, not another command list."""
import argparse
import json
import os
from pathlib import Path
import sys
from contextlib import redirect_stdout
from io import StringIO

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import ytd_cli
import ytd_version


def literal(value):
    if ')YTD"' in value:
        raise ValueError('invalid native resource delimiter')
    return 'R"YTD(' + value + ')YTD"'


def help_entries(parser, key=''):
    yield key, parser.format_help()
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, child in action.choices.items():
                yield from help_entries(child, (key + ' ' + name).strip())


def main():
    output, manifest, target, snapshot, *scripts = sys.argv[1:]
    os.environ['COLUMNS'] = '80'
    if snapshot:
        # The release tool is the only producer of this snapshot. The build need
        # not be running on the same OS as the target executable.
        ytd_version.BUILD_INFO = Path(snapshot)
        ytd_version.ROOT = Path(snapshot).parent
        info = ytd_version.version_info()
        if info['platform'] != target or info['arch'] != 'amd64':
            raise ValueError('打包快照与目标系统或架构不一致')
    else:
        info = {**ytd_version.version_info(), 'platform': target, 'arch': 'amd64'}
    manifest = json.loads(Path(manifest).read_text(encoding='utf-8'))
    python = manifest[target]['python']
    display = StringIO()
    with redirect_stdout(display):
        ytd_cli.display(info)
    text = ['#pragma once', 'namespace generated {', 'struct Help { const char *key, *text; };',
            'inline constexpr Help help[] = {']
    text += ['{' + literal(key) + ', ' + literal(value) + '},'
             for key, value in help_entries(ytd_cli.build_parser())]
    text += ['};']
    text.append('inline constexpr const char *script_names[] = {' +
                ', '.join(literal(Path(path).name) for path in scripts) + '};')
    values = {'version': 'ytd ' + info['version'], 'version_json': json.dumps(info, ensure_ascii=False),
              'distribution': info['distribution'], 'product_version': info['version'], 'revision': str(info['revision']),
              'version_text': display.getvalue(),
              'models': ' '.join(ytd_cli.MODEL_SIZES), 'sources': ' '.join(ytd_cli.MODEL_SOURCES)}
    values.update({f'python_{k}': python[k] for k in ('url', 'sha256', 'entry', 'version')})
    values.update({f'{k}_minimum': v for k, v in manifest['minimum'].items()})
    for key in ('yt_dlp', 'ffmpeg', 'node'):
        for field in ('entry', 'version'):
            values[f'{key}_{field}'] = manifest[target][key][field]
    values['ffprobe_entry'] = manifest[target]['ffmpeg']['ffprobe']
    text += ['inline constexpr char ' + key + '[] = ' + literal(value) + ';'
             for key, value in values.items()]
    Path(output).write_text('\n'.join(text + ['}', '']), encoding='utf-8')


if __name__ == '__main__':
    main()
