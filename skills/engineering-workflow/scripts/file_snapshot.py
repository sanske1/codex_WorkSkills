"""Compare explicitly listed file contents; never run checks or infer test validity."""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON key: ' + key)
        result[key] = value
    return result


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'), object_pairs_hook=unique_object)


def validate_names(names):
    if not isinstance(names, list) or not names:
        raise ValueError('Expected a non-empty JSON array of relative file paths')
    for name in names:
        if not isinstance(name, str) or not name or any(c in name for c in ('\\', ':', '\0', '\n', '\r')):
            raise ValueError('Paths must be non-empty relative strings using /')
        path = PurePosixPath(name)
        if path.is_absolute() or '..' in path.parts or path.as_posix() != name or name == '.':
            raise ValueError('Unsafe or non-canonical path: ' + name)
    return sorted(set(names))


def file_state(root, name):
    target = root / name
    current = root
    for part in PurePosixPath(name).parts:
        current = current / part
        if current.is_symlink():
            raise ValueError('Symbolic links are not supported: ' + name)
    if not target.resolve().is_relative_to(root):
        raise ValueError('Path escapes root: ' + name)
    try:
        before = target.stat()
    except FileNotFoundError:
        return {'state': 'missing'}
    if not stat.S_ISREG(before.st_mode):
        raise ValueError('Expected a regular file: ' + name)
    with target.open('rb') as handle:
        opened = os.fstat(handle.fileno())
        digest = hashlib.sha256()
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
        after = os.fstat(handle.fileno())
        path_after = target.stat()
    identity = lambda item: (item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns)
    if any(identity(item) != identity(before) for item in (opened, after, path_after)):
        raise ValueError('File changed during reading: ' + name)
    return {'state': 'file', 'sha256': digest.hexdigest()}


def capture(root, names):
    root = Path(root).resolve(strict=True)
    if not root.is_dir():
        raise ValueError('Root must be an existing directory')
    return {'version': 1, 'scope': 'file-content', 'root': str(root),
            'files': {name: file_state(root, name) for name in validate_names(names)}}


def validate_snapshot(snapshot):
    if not isinstance(snapshot, dict) or type(snapshot.get('version')) is not int or snapshot['version'] != 1:
        raise ValueError('Unsupported or missing snapshot version')
    if snapshot.get('scope') != 'file-content' or not isinstance(snapshot.get('root'), str):
        raise ValueError('Invalid snapshot scope or root')
    files = snapshot.get('files')
    if not isinstance(files, dict):
        raise ValueError('Invalid snapshot files')
    validate_names(list(files))
    for name, state in files.items():
        if state == {'state': 'missing'}:
            continue
        if (not isinstance(state, dict) or set(state) != {'state', 'sha256'}
                or state['state'] != 'file' or not isinstance(state['sha256'], str)
                or re.fullmatch('[0-9a-f]{64}', state['sha256']) is None):
            raise ValueError('Invalid file state: ' + name)
    return files


def compare(root, snapshot):
    before = validate_snapshot(snapshot)
    after = capture(root, list(before))['files']
    changed = [name for name in after if before[name] != after[name]]
    return {'scope': 'file-content', 'unchanged': not changed,
            'file_count': len(after), 'changed': changed}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    take = commands.add_parser('capture')
    take.add_argument('--root', required=True)
    take.add_argument('--manifest', required=True)
    take.add_argument('--output', required=True)
    diff = commands.add_parser('compare')
    diff.add_argument('--root', required=True)
    diff.add_argument('--snapshot', required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == 'capture':
            output = Path(args.output).resolve()
            names = read_json(args.manifest)
            snapshot = capture(args.root, names)
            # Never create a baseline over a tracked input, even if that input is missing.
            if output in {(Path(args.root).resolve() / name).resolve() for name in snapshot['files']}:
                raise ValueError('Snapshot output must differ from every input file')
            with output.open('x', encoding='utf-8', newline='\n') as handle:
                handle.write(json.dumps(snapshot, ensure_ascii=False, indent=2) + '\n')
            result = {'captured': True, 'file_count': len(snapshot['files']), 'scope': 'file-content'}
        else:
            result = compare(args.root, read_json(args.snapshot))
        print(json.dumps(result, ensure_ascii=False))
        return 1 if result.get('unchanged') is False else 0
    except (OSError, ValueError) as error:
        print(json.dumps({'error': str(error)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
