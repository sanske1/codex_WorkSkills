"""Maintain task SVN files during work; prepare only ledger-listed files on request."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from urllib.parse import quote, unquote, urlsplit
import uuid

from ledger_store import Ledger, atomic_text, fingerprint, now, safe_path, status, xml_query, property_hashes, EMPTY_PROPERTIES, node_info, reject_existing_directories, properties_digest
from prepare_commit import prepare, launch_prepared


def start(ledger, title, task_id=None):
    task_id = task_id or now()[:19].replace(':', '').replace('T', '-') + '-' + uuid.uuid4().hex[:6]
    existing = ledger.db.execute('SELECT title FROM tasks WHERE id=?', (task_id,)).fetchone()
    if existing:
        if existing['title'] != title:
            raise ValueError('任务 ID 已被其他任务使用')
        return {'task_id': task_id, 'resumed': True, 'table': str(ledger.directory / 'tasks.md')}
    baseline = status(ledger.svn, ledger.root)
    for name, state in baseline.items():
        state['sha256'] = fingerprint(ledger.root / name)
    with ledger.db:
        ledger.db.execute('INSERT INTO tasks(id,title,created_at,baseline) VALUES(?,?,?,?)', (task_id, title, now(), json.dumps(baseline)))
        ledger.render()
    return {'task_id': task_id, 'table': str(ledger.directory / 'tasks.md')}


def track(ledger, task_id, names, reason, adopt=False):
    task = ledger.task(task_id)
    baseline = json.loads(task['baseline'])
    names = list(dict.fromkeys(safe_path(ledger.root, name, True)[0] for name in names))
    reject_existing_directories(ledger.svn, ledger.root, names)
    states = status(ledger.svn, ledger.root, names)
    properties = property_hashes(ledger.svn, ledger.root)
    records = []
    for name in names:
        state = states.get(name, {'item': 'normal', 'props': 'none'})
        if state.get('conflict') or state['item'] in ('external', 'ignored', 'obstructed', 'incomplete'):
            raise ValueError('文件状态不能归入待提交任务：' + name)
        if (ledger.root / name).is_dir() and state['item'] != 'added':
            raise ValueError('目录只允许登记已明确 svn add --depth empty 的新增父目录')
        preexisting = name in baseline or any(name.startswith(old + '/') and row['item'] == 'unversioned' for old, row in baseline.items())
        operation = {'unversioned': 'add', 'added': 'add', 'modified': 'modify', 'deleted': 'delete', 'missing': 'missing', 'replaced': 'replace'}.get(state['item'], 'modify' if state['props'] == 'modified' else 'none')
        if (ledger.root / name).is_dir(): operation = 'add-directory'
        records.append((task_id, name, operation, reason, fingerprint(ledger.root / name), 'pending' if operation != 'none' else 'clean_unverified', int(preexisting), int(adopt), now(), properties.get(name, EMPTY_PROPERTIES)))
    with ledger.db:
        for record in records:
            ledger.db.execute('''INSERT INTO files(task_id,path,operation,reason,sha256,status,preexisting,adopted,recorded_at,properties_sha256)
                VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(task_id,path) DO UPDATE SET
                operation=excluded.operation,reason=excluded.reason,sha256=excluded.sha256,status=excluded.status,
                adopted=MAX(files.adopted,excluded.adopted),recorded_at=excluded.recorded_at,properties_sha256=excluded.properties_sha256,revision=NULL''', record)
        ledger.render()
    return {'task_id': task_id, 'recorded': names, 'table': str(ledger.directory / 'tasks.md')}


def note(ledger, task_id, message=None, validation=None):
    ledger.task(task_id)
    with ledger.db:
        if message is not None:
            ledger.db.execute('UPDATE tasks SET message=? WHERE id=?', (message, task_id))
        if validation is not None:
            ledger.db.execute('UPDATE tasks SET validation=? WHERE id=?', (validation, task_id))
        ledger.render()
    return {'task_id': task_id, 'updated': True}


def export_batch(ledger, task_ids, output=None):
    with ledger.transaction():
        return _export_batch(ledger, task_ids, output)


def _export_batch(ledger, task_ids, output=None):
    rows = [dict(row) for row in ledger.rows(task_ids) if row['status'] in ('pending', 'clean_unverified')]
    names = list(dict.fromkeys(row['path'] for row in rows))
    entries = reject_existing_directories(ledger.svn, ledger.root, names) if names else []
    states = status(ledger.svn, ledger.root, names)
    properties = property_hashes(ledger.svn, ledger.root)
    selected, clean = [], []
    for row in rows:
        name = row['path']
        safe_path(ledger.root, name, row['operation'] == 'add-directory')
        state = states.get(name, {'item': 'normal', 'props': 'none'})
        if state['item'] == 'normal' and state['props'] != 'modified':
            clean.append((row['task_id'], name))
            continue
        if state.get('conflict') or state['item'] not in ('modified', 'added', 'deleted', 'replaced', 'normal'):
            raise ValueError('准备前须处理该台账文件的 SVN 状态（新增文件按显式路径 svn add）：' + name)
        if row['preexisting'] and not row['adopted']:
            raise ValueError('文件包含任务开始前的改动，先核对归属再 track --adopt-existing：' + name)
        if fingerprint(ledger.root / name) != row['sha256']:
            raise ValueError('文件登记后又有变化，先核对并更新 track：' + name)
        if properties.get(name, EMPTY_PROPERTIES) != row['properties_sha256']:
            raise ValueError('SVN 属性登记后又有变化，先核对并更新 track：' + name)
        others = ledger.db.execute("SELECT task_id FROM files WHERE path=? AND status IN ('pending','clean_unverified')", (name,)).fetchall()
        if any(other['task_id'] not in task_ids for other in others):
            raise ValueError('同一文件还有未选任务的待提交内容，先明确合并任务或拆分改动：' + name)
        selected.append(row)
    for row in selected:
        if row['operation'] == 'add-directory':
            selected_names = {entry['path'] for entry in selected}
            children = status(ledger.svn, ledger.root)
            if any(name.startswith(row['path'] + '/') and name not in selected_names for name in children):
                raise ValueError('新增父目录下还有未选择的改动，先明确任务范围：' + row['path'])
    ledger.db.executemany("UPDATE files SET status='clean_unverified' WHERE task_id=? AND path=?", clean)
    ledger.render()
    if not selected:
        return {'state': 'no_pending_changes', 'selected_count': 0, 'table': str(ledger.directory / 'tasks.md')}
    directory = Path(output).resolve() if output else ledger.directory / 'batches' / (now()[:19].replace(':', '') + '-' + uuid.uuid4().hex[:6])
    if directory.is_relative_to(ledger.root):
        raise ValueError('提交材料必须位于工作副本外')
    if (directory / 'batch.json').exists():
        raise ValueError('该提交批次已存在；使用新目录，避免覆盖既有提交证据')
    tasks = [ledger.task(task_id) for task_id in task_ids]
    message = '\n\n'.join(task['message'].strip() or ('fix: ' + task['title'] + '\n\n' + '\n'.join('- ' + row['path'] + '：' + row['reason'] for row in selected if row['task_id'] == task['id'])) for task in tasks)
    validations = [task['validation'] for task in tasks if task['validation']]
    if validations:
        message += '\n\n验证：\n' + '\n'.join(validations)
    manifest = list(dict.fromkeys(row['path'] for row in selected))
    base_revisions = {}
    for entry in entries:
        path = Path(entry.get('path')).resolve().relative_to(ledger.root).as_posix()
        revision = entry.get('revision') or '0'
        base_revisions[path] = int(revision) if revision.isdigit() else 0
    for row in selected:
        row['base_revision'] = base_revisions.get(row['path'], 0)
    batch = {'version': 1, 'working_copy': str(ledger.root), 'url': ledger.url, 'uuid': ledger.uuid,
             'created_at': now(), 'task_ids': task_ids, 'files': selected}
    atomic_text(directory / 'manifest.json', json.dumps(manifest, ensure_ascii=False, indent=2))
    atomic_text(directory / 'message-source.txt', message + '\n')
    atomic_text(directory / 'batch.json', json.dumps(batch, ensure_ascii=False, indent=2))
    return {'state': 'exported', 'selected_count': len(manifest), 'directory': str(directory), 'batch': str(directory / 'batch.json')}


def prepare_task(ledger, task_ids, output=None, launch=True, tortoise=r'C:\Program Files\TortoiseSVN\bin\TortoiseProc.exe'):
    exported = export_batch(ledger, task_ids, output)
    if exported['state'] == 'no_pending_changes':
        return exported
    folder = Path(exported['directory'])
    result = prepare(ledger.root, folder / 'manifest.json', folder / 'message-source.txt', folder / 'prepared', ledger.svn, tortoise)
    batch = json.loads((folder / 'batch.json').read_text(encoding='utf-8'))
    if any(result['content_sha256'].get(row['path']) != row['sha256'] for row in batch['files'] if row['path'] in result['selected']):
        raise ValueError('导出后文件再次变化；核对并更新台账后重新准备')
    if any(result['properties_sha256'].get(row['path']) != row['properties_sha256'] for row in batch['files'] if row['path'] in result['selected']):
        raise ValueError('导出后 SVN 属性再次变化；核对并更新台账后重新准备')
    result['ledger_batch'] = exported['batch']
    with ledger.transaction():
        for row in batch['files']:
            current = ledger.db.execute('SELECT recorded_at,status FROM files WHERE task_id=? AND path=?', (row['task_id'], row['path'])).fetchone()
            others = ledger.db.execute("SELECT task_id FROM files WHERE path=? AND status IN ('pending','clean_unverified')", (row['path'],)).fetchall()
            if not current or current['recorded_at'] != row['recorded_at'] or current['status'] != 'pending' or any(other['task_id'] not in task_ids for other in others):
                raise ValueError('提交准备期间任务归属发生变化，请重新核对台账')
        fresh = prepare(ledger.root, folder / 'manifest.json', folder / 'message-source.txt', folder / 'prepared', ledger.svn, tortoise)
        if any(fresh[key] != result[key] for key in ('selected', 'content_sha256', 'properties_sha256')):
            raise ValueError('窗口启动前文件、属性或状态再次变化，请更新台账并重新准备')
        launch_prepared(result, ledger.root, folder / 'prepared', tortoise, launch)
    return result


def reconcile(ledger, batch_file, revision):
    batch_file = Path(batch_file).resolve()
    batch = json.loads(batch_file.read_text(encoding='utf-8-sig'))
    if batch['working_copy'] != str(ledger.root) or batch['uuid'] != ledger.uuid:
        raise ValueError('提交批次不属于当前工作副本')
    for row in batch['files']:
        safe_path(ledger.root, row['path'], row['operation'] == 'add-directory')
        ledger.task(row['task_id'])
    info = xml_query(ledger.svn, ledger.root, 'info', '--xml').find('entry')
    prefix = unquote(urlsplit(ledger.url).path[len(urlsplit(info.findtext('repository/root')).path):]).rstrip('/')
    log = xml_query(ledger.svn, ledger.root, 'log', '-r', str(revision), '-v', '--xml', ledger.url).find('logentry')
    if log is None:
        raise ValueError('仓库未返回指定修订')
    committed = {row.text: row.get('action') for row in log.findall('paths/path')}
    repository = {}
    for row in batch['files']:
        name = row['path']
        if prefix + '/' + name not in committed or committed[prefix + '/' + name] == 'D':
            continue
        url = quote(ledger.url.rstrip('/'), safe=':/%') + '/' + quote(name, safe='/') + '@' + str(revision)
        target = xml_query(ledger.svn, ledger.root, 'proplist', '--xml', '--verbose', '-r', str(revision), url).find('target')
        digest = None
        if row['operation'] != 'add-directory':
            content = subprocess.run([ledger.svn, '--non-interactive', 'cat', '-r', str(revision), url], cwd=ledger.root, capture_output=True, check=True, timeout=30).stdout
            digest = hashlib.sha256(content).hexdigest()
        repository[name] = {'sha256': digest, 'properties_sha256': properties_digest(target) if target is not None else EMPTY_PROPERTIES}
    names = list(dict.fromkeys(row['path'] for row in batch['files']))
    states = status(ledger.svn, ledger.root, names)
    properties = property_hashes(ledger.svn, ledger.root)
    verified, remaining = [], []
    with ledger.transaction():
        for row in batch['files']:
            name, reason = row['path'], None
            state = states.get(name, {'item': 'normal', 'props': 'none'})
            current = ledger.db.execute('SELECT * FROM files WHERE task_id=? AND path=?', (row['task_id'], name)).fetchone()
            if prefix + '/' + name not in committed:
                reason = '该修订未包含此文件'
            elif row['operation'] != 'delete' and repository.get(name) != {'sha256': row['sha256'], 'properties_sha256': row['properties_sha256']}:
                reason = '仓库该修订的内容或属性与提交批次不一致，保留待核对'
            elif not current or current['recorded_at'] != row['recorded_at'] or fingerprint(ledger.root / name) != row['sha256'] or (row['operation'] != 'delete' and properties.get(name, EMPTY_PROPERTIES) != row['properties_sha256']):
                reason = '导出后已有新改动或登记，保留待核对'
            elif state['item'] != 'normal' or state['props'] == 'modified':
                reason = '工作副本仍有改动'
            elif row['operation'] == 'delete':
                if revision <= row['base_revision'] or committed[prefix + '/' + name] != 'D' or (ledger.root / name).exists():
                    reason = '删除回执与当前文件不一致'
            else:
                local = node_info(ledger.svn, ledger.root, [name], ledger.directory)[0]
                if int(local.find('commit').get('revision')) != revision:
                    reason = '工作副本文件尚未核实到该提交修订'
            if reason:
                remaining.append({'task_id': row['task_id'], 'path': name, 'reason': reason})
            else:
                ledger.db.execute("UPDATE files SET status='committed',revision=? WHERE task_id=? AND path=?", (revision, row['task_id'], name))
                verified.append({'task_id': row['task_id'], 'path': name})
        ledger.render()
    report = {'revision': revision, 'author': log.findtext('author'), 'date_utc': log.findtext('date'), 'verified': verified, 'remaining': remaining,
              'extra_repository_paths': sorted(set(committed) - {prefix + '/' + name for name in names})}
    atomic_text(batch_file.parent / ('audit-r' + str(revision) + '.json'), json.dumps(report, ensure_ascii=False, indent=2))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--working-copy', required=True)
    parser.add_argument('--svn')
    parser.add_argument('--store', help='台账目录；必须在工作副本外，默认 ~/.codex/svn-tasks')
    commands = parser.add_subparsers(dest='command', required=True)
    begin = commands.add_parser('start'); begin.add_argument('--title', required=True); begin.add_argument('--task-id')
    record = commands.add_parser('track'); record.add_argument('--task', required=True); record.add_argument('--path', action='append', default=[]); record.add_argument('--files-from'); record.add_argument('--reason', required=True); record.add_argument('--adopt-existing', action='store_true')
    notes = commands.add_parser('note'); notes.add_argument('--task', required=True); notes.add_argument('--message-file'); notes.add_argument('--validation')
    show = commands.add_parser('show'); show.add_argument('--task', action='append')
    drop = commands.add_parser('exclude'); drop.add_argument('--task', required=True); drop.add_argument('--path', required=True); drop.add_argument('--reason', required=True)
    for name in ('export', 'prepare'):
        export = commands.add_parser(name); export.add_argument('--task', action='append', required=True); export.add_argument('--output')
        if name == 'prepare':
            export.add_argument('--no-launch', action='store_true'); export.add_argument('--tortoise', default=r'C:\Program Files\TortoiseSVN\bin\TortoiseProc.exe')
    audit = commands.add_parser('reconcile'); audit.add_argument('--batch', required=True); audit.add_argument('--revision', required=True, type=int)
    args = parser.parse_args()
    ledger = Ledger(args.working_copy, args.svn, args.store)
    try:
        if args.command == 'start':
            result = start(ledger, args.title, args.task_id)
        elif args.command == 'track':
            names = args.path
            if args.files_from:
                names += [row['path'] if isinstance(row, dict) else row for row in json.loads(Path(args.files_from).read_text(encoding='utf-8-sig'))]
            if not names:
                raise ValueError('至少指定一个实际改动文件')
            result = track(ledger, args.task, names, args.reason, args.adopt_existing)
        elif args.command == 'note':
            result = note(ledger, args.task, Path(args.message_file).read_text(encoding='utf-8-sig') if args.message_file else None, args.validation)
        elif args.command == 'show':
            ledger.render()
            result = {'table': str(ledger.directory / 'tasks.md'), 'tasks': [dict(row) for row in ledger.db.execute('SELECT id,title,created_at FROM tasks ORDER BY created_at')], 'files': [dict(row) for row in ledger.rows(args.task)]}
        elif args.command == 'exclude':
            ledger.task(args.task); name, _ = safe_path(ledger.root, args.path, True)
            with ledger.db:
                changed = ledger.db.execute("UPDATE files SET status='excluded',reason=? WHERE task_id=? AND path=?", (args.reason, args.task, name)).rowcount
                if not changed: raise ValueError('该文件未登记在此任务中')
                ledger.render()
            result = {'excluded': name, 'task_id': args.task}
        elif args.command == 'reconcile':
            result = reconcile(ledger, args.batch, args.revision)
        elif args.command == 'export':
            result = export_batch(ledger, args.task, args.output)
        else:
            result = prepare_task(ledger, args.task, args.output, not args.no_launch, args.tortoise)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 2 if result.get('remaining') or result.get('extra_repository_paths') else 0
    finally:
        ledger.close()


if __name__ == '__main__':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stderr.reconfigure(encoding='utf-8')
        sys.exit(main())
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
