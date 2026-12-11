"""Read-only SVN commit audit against a saved relative-path manifest."""
import argparse
import json
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import unquote, urlsplit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--working-copy', required=True)
    parser.add_argument('--revision', required=True, type=int)
    parser.add_argument('--manifest', required=True)
    parser.add_argument('--svn', default='svn')
    args = parser.parse_args()
    working = Path(args.working_copy).resolve()

    def svn_xml(*command):
        result = subprocess.run(
            [args.svn, *command, '--non-interactive'], cwd=working,
            capture_output=True, check=True,
        )
        return ET.fromstring(result.stdout)

    info = svn_xml('info', '--xml').find('entry')
    url = info.findtext('url')
    repo = info.findtext('repository/root')
    prefix = unquote(urlsplit(url).path[len(urlsplit(repo).path):]).rstrip('/')
    rows = json.loads(Path(args.manifest).read_text(encoding='utf-8-sig'))
    if not isinstance(rows, list) or not rows:
        raise ValueError('提交清单必须是非空路径数组')
    expected = set()
    for row in rows:
        name = row['path'] if isinstance(row, dict) else row
        if not isinstance(name, str) or not name or name.startswith(('/', '\\')) or ':' in name:
            raise ValueError('清单路径必须相对工作副本')
        target = (working / name).resolve()
        expected.add(prefix + '/' + target.relative_to(working).as_posix())
    logs = svn_xml('log', '-r', str(args.revision), '-v', '--xml', url)
    entry = logs.find('logentry')
    if entry is None:
        raise ValueError('工作副本URL下没有该修订的提交记录')
    actual = {row.text for row in entry.findall('paths/path')}
    remaining, conflicts = [], []
    for row in svn_xml('status', '--xml').findall('.//entry'):
        state = row.find('wc-status')
        item = state.get('item')
        if item == 'conflicted' or state.get('props') == 'conflicted' or state.get('tree-conflicted') == 'true':
            conflicts.append(row.get('path'))
        file = Path(row.get('path'))
        file = file if file.is_absolute() else working / file
        try:
            key = prefix + '/' + file.resolve().relative_to(working).as_posix()
        except ValueError:
            continue
        if key in expected and (item not in ('normal', 'ignored', 'external') or state.get('props') == 'modified'):
            remaining.append({'path': row.get('path'), 'status': item, 'props': state.get('props')})
    report = {
        'revision': entry.get('revision'), 'author': entry.findtext('author'),
        'date_utc': entry.findtext('date'), 'message': entry.findtext('msg'),
        'url': url, 'working_copy_root_revision': info.get('revision'),
        'expected_count': len(expected), 'committed_count': len(actual),
        'missing': sorted(expected - actual), 'extra': sorted(actual - expected),
        'remaining_selected_changes': remaining, 'conflicts': conflicts,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 2 if report['missing'] or report['extra'] or conflicts or remaining else 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, ET.ParseError, subprocess.CalledProcessError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
