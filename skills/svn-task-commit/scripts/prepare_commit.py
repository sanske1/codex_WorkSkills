"""Prepare exact SVN targets and open TortoiseSVN by default; never commit."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET
from ledger_store import property_hashes, EMPTY_PROPERTIES, status, reject_existing_directories


def prepare(working, manifest, message_file, output, svn, tortoise):
    working = Path(working).resolve()
    output = Path(output).resolve()
    rows = json.loads(Path(manifest).read_text(encoding='utf-8-sig'))
    if not isinstance(rows, list) or not rows:
        raise ValueError('清单必须是非空路径数组')
    targets = []
    for row in rows:
        relative = row['path'] if isinstance(row, dict) else row
        if not isinstance(relative, str) or not relative or any(c in relative for c in ('*', '"', '\n', '\r')):
            raise ValueError('清单路径无效')
        if relative.startswith(('/', '\\')) or ':' in relative:
            raise ValueError('清单路径必须相对工作副本')
        target = (working / relative).resolve()
        target.relative_to(working)
        if target not in targets:
            targets.append(target)

    def query(*command):
        result = subprocess.run([svn, '--non-interactive', *command], cwd=working, capture_output=True, check=True)
        return ET.fromstring(result.stdout)

    info = query('info', '--xml').find('entry')
    reject_existing_directories(svn, working, [path.relative_to(working).as_posix() for path in targets])
    statuses = status(svn, working, [path.relative_to(working).as_posix() for path in targets])
    pending = set()
    for name, state in statuses.items():
        item, props = state['item'], state['props']
        if item in ('conflicted', 'missing', 'obstructed', 'unversioned', 'incomplete') or state.get('conflict'):
            raise ValueError(f"文件状态须先处理：{name} ({item}/{props})")
        if (working / name).is_dir() and item != 'added':
            raise ValueError('只能显式加入必要的新增父目录')
        if item in ('modified', 'added', 'deleted', 'replaced') or props == 'modified':
            pending.add((working / name).resolve())
    selected = [path for path in targets if path in pending]
    for path in selected:
        if path.is_dir():
            all_states = status(svn, working)
            if any((working / name).resolve().is_relative_to(path) and (working / name).resolve() not in targets for name in all_states):
                raise ValueError('新增目录下还有清单外改动，不能扩大窗口范围')
    if pending - set(targets):
        raise ValueError('SVN返回了清单外的文件，停止准备')
    message = Path(message_file).read_text(encoding='utf-8-sig')
    if not message.strip():
        raise ValueError('提交说明不能为空')
    output.mkdir(parents=True, exist_ok=True)
    description = output / 'message.txt'
    description.write_bytes(message.replace('\r\n', '\n').replace('\n', '\r\n').encode('utf-8-sig'))
    (output / 'selected-targets.txt').write_text('\n'.join(map(str, selected)) + ('\n' if selected else ''), encoding='utf-8')
    arguments = [str(tortoise), '/command:commit', '/path:' + '*'.join(map(str, selected)), '/logmsgfile:' + str(description)] if selected else None
    if arguments and len(subprocess.list2cmdline(arguments)) > 30000:
        raise ValueError('目标超出Windows命令行安全长度；须拆分明确的提交范围')
    properties = property_hashes(svn, working)
    result = {
        'repository_url': info.findtext('url'), 'requested_count': len(targets),
        'selected_count': len(selected), 'selected': [path.relative_to(working).as_posix() for path in selected],
        'state': 'prepared' if selected else 'no_pending_changes',
        'launch_state': 'not_requested', 'arguments': arguments,
        'content_sha256': {path.relative_to(working).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest() for path in selected if path.is_file()},
        'properties_sha256': {path.relative_to(working).as_posix(): properties.get(path.relative_to(working).as_posix(), EMPTY_PROPERTIES) for path in selected},
    }
    return result


def launch_prepared(result, working_copy, output, tortoise, launch=True):
    record = Path(output, 'preparation.json')
    record.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    if launch and result['arguments']:
        try:
            if os.name != 'nt' or not Path(tortoise).is_file():
                raise ValueError('TortoiseSVN入口不可用')
            process = subprocess.Popen(result['arguments'], cwd=working_copy, creationflags=subprocess.CREATE_NO_WINDOW)
            result.update(launch_state='started_unverified', process_id=process.pid)
        except (OSError, ValueError) as error:
            result.update(launch_state='failed', launch_error=str(error))
            record.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
            raise
    record.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--working-copy', required=True)
    parser.add_argument('--manifest', required=True)
    parser.add_argument('--message-file', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--svn', default='svn')
    parser.add_argument('--tortoise', default=r'C:\Program Files\TortoiseSVN\bin\TortoiseProc.exe')
    launch = parser.add_mutually_exclusive_group()
    launch.add_argument('--launch', dest='launch', action='store_true', help='Open the prepared GUI (default); no final commit')
    launch.add_argument('--no-launch', dest='launch', action='store_false', help='Prepare files only when explicitly requested; do not open a window')
    parser.set_defaults(launch=True)
    args = parser.parse_args()
    result = prepare(args.working_copy, args.manifest, args.message_file, args.output, args.svn, args.tortoise)
    launch_prepared(result, args.working_copy, args.output, args.tortoise, args.launch)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, ET.ParseError, subprocess.CalledProcessError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
