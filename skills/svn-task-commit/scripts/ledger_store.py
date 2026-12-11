"""Persistent per-working-copy task ledger; SVN access is read-only here."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
from datetime import datetime, timezone
from contextlib import contextmanager
import xml.etree.ElementTree as ET


def now():
    return datetime.now(timezone.utc).isoformat()


def svn_binary(value=None):
    if value:
        return value
    found = shutil.which('svn')
    portable = Path.home() / '.codex/tools/svn-1.15.0/bin/svn.exe'
    if found:
        return found
    if portable.is_file():
        return str(portable)
    raise ValueError('未找到 SVN CLI；请用 --svn 指定已有 svn.exe')


def xml_query(svn, cwd, *args):
    result = subprocess.run([svn, '--non-interactive', *args], cwd=cwd, capture_output=True, check=True, timeout=30)
    return ET.fromstring(result.stdout)


def identity(svn, cwd):
    entry = xml_query(svn, cwd, 'info', '--xml').find('entry')
    root = Path(entry.findtext('wc-info/wcroot-abspath')).resolve()
    if root != Path(cwd).resolve():
        entry = xml_query(svn, root, 'info', '--xml').find('entry')
    return root, entry.findtext('url'), entry.findtext('repository/uuid')


def safe_path(root, name, allow_directory=False):
    name = str(name).replace('\\', '/')
    if not name or name.startswith('/') or any(c in name for c in (':', '*', '"', '\n', '\r')):
        raise ValueError('文件路径必须是工作副本内的相对路径')
    target = (root / name).resolve()
    relative = target.relative_to(root).as_posix()
    if relative == '.' or (target.is_dir() and not allow_directory):
        raise ValueError('台账逐文件登记，不接受目录')
    if any(p.lower() in ('.svn', '.cache', 'node_modules') for p in Path(relative).parts):
        raise ValueError('不能登记 SVN 元数据、缓存或依赖')
    return relative, target


def fingerprint(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def status(svn, root, names=None):
    if names == []:
        return {}
    result = {}
    # 不将中文文件名交给本机 SVN 的 ANSI argv；只读枚举后按台账精确筛选。
    for entry in xml_query(svn, root, 'status', '--xml').findall('.//entry'):
        file = Path(entry.get('path'))
        file = (file if file.is_absolute() else root / file).resolve()
        name = file.relative_to(root).as_posix()
        state = entry.find('wc-status')
        result[name] = {'item': state.get('item'), 'props': state.get('props'),
                        'conflict': state.get('tree-conflicted') == 'true' or state.get('item') == 'conflicted' or state.get('props') == 'conflicted'}
    if names is None:
        return result
    selected = {}
    for name in names:
        if name in result:
            selected[name] = result[name]
        elif any(name.startswith(parent + '/') and row['item'] == 'unversioned' for parent, row in result.items()):
            selected[name] = {'item': 'unversioned', 'props': 'none', 'conflict': False}
    return selected


EMPTY_PROPERTIES = hashlib.sha256(b'{}').hexdigest()


def properties_digest(target):
    properties = {p.get('name'): {'encoding': p.get('encoding'), 'value': p.text or ''} for p in target.findall('property')}
    return hashlib.sha256(json.dumps(properties, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()


def property_hashes(svn, root):
    result = {}
    for target in xml_query(svn, root, 'proplist', '--xml', '--verbose', '--depth', 'infinity').findall('target'):
        path = Path(target.get('path'))
        path = (path if path.is_absolute() else root / path).resolve()
        result[path.relative_to(root).as_posix()] = properties_digest(target)
    return result


def node_info(svn, root, names, directory):
    wanted, result = set(names), []
    for entry in xml_query(svn, root, 'info', '--xml', '--depth', 'infinity').findall('entry'):
        path = Path(entry.get('path'))
        path = (path if path.is_absolute() else root / path).resolve()
        if path.relative_to(root).as_posix() in wanted:
            entry.set('path', str(path))
            result.append(entry)
    return result


def reject_existing_directories(svn, root, names):
    entries = node_info(svn, root, names, None)
    states = status(svn, root, names)
    for entry in entries:
        name = Path(entry.get('path')).relative_to(root).as_posix()
        if entry.get('kind') == 'dir' and states.get(name, {}).get('item') != 'added':
            raise ValueError('不能以目录代替逐文件清单（含已删除或缺失目录）：' + name)
    return entries


def atomic_text(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.name + '.', dir=path.parent)
    with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as stream:
        stream.write(text)
    os.replace(temporary, path)


class Ledger:
    def __init__(self, working, svn=None, store=None):
        self.svn = svn_binary(svn)
        self.root, self.url, self.uuid = identity(self.svn, working)
        base = Path(store).resolve() if store else Path.home() / '.codex/svn-tasks'
        key = hashlib.sha256((os.path.normcase(str(self.root)) + '\n' + self.uuid).encode()).hexdigest()[:16]
        self.directory = base / key
        if self.directory.is_relative_to(self.root):
            raise ValueError('任务台账必须保存在工作副本外')
        self.directory.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.directory / 'ledger.sqlite3', timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA foreign_keys=ON')
        self.db.executescript('''
          CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY,title TEXT NOT NULL,created_at TEXT NOT NULL,
            baseline TEXT NOT NULL,message TEXT NOT NULL DEFAULT '',validation TEXT NOT NULL DEFAULT '');
          CREATE TABLE IF NOT EXISTS files(task_id TEXT NOT NULL REFERENCES tasks(id),path TEXT NOT NULL,
            operation TEXT NOT NULL,reason TEXT NOT NULL,sha256 TEXT,status TEXT NOT NULL,
            preexisting INTEGER NOT NULL,adopted INTEGER NOT NULL,recorded_at TEXT NOT NULL,revision INTEGER,
            properties_sha256 TEXT,
            PRIMARY KEY(task_id,path));
        ''')
        if 'properties_sha256' not in {row[1] for row in self.db.execute('PRAGMA table_info(files)')}:
            self.db.execute('ALTER TABLE files ADD COLUMN properties_sha256 TEXT')
        for key, value in {'working_copy': str(self.root), 'url': self.url, 'uuid': self.uuid}.items():
            old = self.db.execute('SELECT value FROM metadata WHERE key=?', (key,)).fetchone()
            if old and old[0] != value:
                raise ValueError('工作副本身份与既有台账不一致')
            self.db.execute('INSERT OR IGNORE INTO metadata VALUES(?,?)', (key, value))
        self.db.commit()

    def task(self, task_id):
        row = self.db.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone()
        if not row:
            raise ValueError('任务不存在：' + task_id)
        return row

    @contextmanager
    def transaction(self):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            yield
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    def rows(self, task_ids=None):
        if task_ids:
            for task_id in task_ids:
                self.task(task_id)
            where, args = ' WHERE f.task_id IN (' + ','.join('?' * len(task_ids)) + ')', task_ids
        else:
            where, args = '', []
        return self.db.execute('SELECT f.*,t.title FROM files f JOIN tasks t ON t.id=f.task_id' + where + ' ORDER BY t.created_at,f.path', args).fetchall()

    def render(self):
        owns_transaction = not self.db.in_transaction
        if owns_transaction:
            self.db.execute('BEGIN IMMEDIATE')
        try:
            self._render()
            if owns_transaction:
                self.db.commit()
        except Exception:
            if owns_transaction:
                self.db.rollback()
            raise

    def _render(self):
        def cell(value):
            return str(value if value is not None else '').replace('|', '\\|').replace('\n', '<br>')
        lines = ['# SVN 任务台账', '', f'工作副本：`{self.root}`', '',
                 '本表从 ledger.sqlite3 自动生成；不要手动编辑。时间为 UTC。', '',
                 '| 任务 ID / 名称 | 文件名称 | 相对路径 | 变更 | 原因 | 状态 | 已有改动 | 修订 |',
                 '| --- | --- | --- | --- | --- | --- | --- | --- |']
        for row in self.rows():
            operation = {'add': '新增', 'add-directory': '新增父目录', 'modify': '修改', 'delete': '删除', 'missing': '缺失待处理', 'replace': '替换', 'none': '无变化'}.get(row['operation'], row['operation'])
            state = {'pending': '待提交', 'clean_unverified': '已干净，待核验', 'committed': '已提交', 'excluded': '不提交'}.get(row['status'], row['status'])
            values = [row['task_id'] + ' / ' + row['title'], Path(row['path']).name, row['path'], row['operation'],
                      row['reason'], state, '已核对归属' if row['adopted'] else '需核对' if row['preexisting'] else '', row['revision']]
            values[3] = operation
            lines.append('| ' + ' | '.join(map(cell, values)) + ' |')
        empty = self.db.execute('SELECT id,title FROM tasks WHERE id NOT IN (SELECT task_id FROM files)').fetchall()
        if empty:
            lines += ['', '尚无文件记录的任务：' + '；'.join(cell(r['id'] + ' / ' + r['title']) for r in empty)]
        lines += ['', '## 任务说明与验证']
        for task in self.db.execute('SELECT id,title,message,validation FROM tasks ORDER BY created_at'):
            lines += ['', '### ' + cell(task['id'] + ' / ' + task['title'])]
            for label, text in [('提交说明', task['message']), ('验证记录', task['validation'])]:
                lines += ['', label + '：', '', '> ' + (text or '尚未填写').replace('\n', '\n> ')]
        atomic_text(self.directory / 'tasks.md', '\n'.join(lines) + '\n')

    def close(self):
        self.db.close()
