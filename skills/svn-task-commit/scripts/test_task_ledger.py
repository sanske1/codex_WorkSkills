"""Real, isolated file:// SVN repositories; never touches a customer repository."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import shutil
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from ledger_store import Ledger, safe_path
from task_ledger import start, track, note, export_batch, prepare_task, reconcile
from prepare_commit import prepare

BIN = Path.home() / '.codex/tools/svn-1.15.0/bin'
SVN = os.environ.get('SVN_TEST_EXE') or shutil.which('svn') or str(BIN / 'svn.exe')
SVNADMIN = os.environ.get('SVNADMIN_TEST_EXE') or shutil.which('svnadmin') or str(BIN / 'svnadmin.exe')


class TaskLedgerTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix='svn-ledger-test-'))
        self.wc, repo = self.folder / 'wc', self.folder / 'repo'
        self.svn = SVN
        subprocess.run([SVNADMIN, 'create', str(repo)], check=True, capture_output=True)
        subprocess.run([self.svn, 'checkout', repo.as_uri(), str(self.wc), '--non-interactive'], check=True, capture_output=True)
        for name in ('a.txt', 'b.txt'):
            (self.wc / name).write_text('original\n', encoding='utf-8')
        self.run_svn('add', 'a.txt', 'b.txt')
        self.run_svn('commit', '-m', 'isolated fixture')
        self.ledger = Ledger(self.wc, self.svn, self.folder / 'store')

    def tearDown(self):
        self.ledger.close()

    def run_svn(self, *args):
        if any(not arg.isascii() for arg in args):
            # 仅隔离仓库：该测试目录中只有这一个未版本化文件，绕开本机CLI的ANSI argv缺陷。
            assert args[0] == 'add'
            args = ('add', '--force', '--depth', 'files', '.')
        return subprocess.run([self.svn, '--non-interactive', *args], cwd=self.wc, check=True, capture_output=True, timeout=20)

    def write(self, name, value='changed\n'):
        (self.wc / name).write_text(value, encoding='utf-8')

    def task(self, task_id='A'):
        return start(self.ledger, 'Task ' + task_id, task_id)

    def test_scope_and_persistent_table(self):
        self.write('b.txt', 'unrelated')
        self.task(); self.write('a.txt')
        track(self.ledger, 'A', ['a.txt'], 'fix A')
        note(self.ledger, 'A', 'fix: A', 'isolated check passed')
        result = export_batch(self.ledger, ['A'])
        directory = Path(result['directory'])
        self.assertEqual(json.loads((directory/'manifest.json').read_text()), ['a.txt'])
        self.assertIn('isolated check passed', (directory/'message-source.txt').read_text(encoding='utf-8'))
        table = (self.ledger.directory/'tasks.md').read_text(encoding='utf-8')
        self.assertIn('a.txt', table); self.assertNotIn('b.txt', table)
        reopened = Ledger(self.wc, self.svn, self.folder/'store')
        self.assertEqual(len(reopened.rows()), 1); reopened.close()

    def test_preexisting_requires_review_and_adopt(self):
        self.write('a.txt', 'before task'); self.task(); self.write('a.txt', 'after task')
        track(self.ledger, 'A', ['a.txt'], 'mixed')
        with self.assertRaisesRegex(ValueError, '开始前'):
            export_batch(self.ledger, ['A'])
        track(self.ledger, 'A', ['a.txt'], 'reviewed full diff', True)
        self.assertEqual(export_batch(self.ledger, ['A'])['selected_count'], 1)

    def test_new_file_needs_explicit_add(self):
        self.task(); self.write('中文 文件.txt')
        track(self.ledger, 'A', ['中文 文件.txt'], 'new source')
        with self.assertRaisesRegex(ValueError, 'svn add'):
            export_batch(self.ledger, ['A'])
        self.run_svn('add', '中文 文件.txt')
        self.assertEqual(export_batch(self.ledger, ['A'])['selected_count'], 1)

    def test_stale_tracking_cannot_prepare(self):
        self.task(); self.write('a.txt'); track(self.ledger, 'A', ['a.txt'], 'first')
        self.write('a.txt', 'another edit')
        with self.assertRaisesRegex(ValueError, '又有变化'):
            export_batch(self.ledger, ['A'])
        track(self.ledger, 'A', ['a.txt'], 'followup')
        self.assertEqual(export_batch(self.ledger, ['A'])['selected_count'], 1)

    def test_shared_file_requires_both_tasks(self):
        self.task('A'); self.task('B'); self.write('a.txt')
        track(self.ledger, 'A', ['a.txt'], 'A part')
        track(self.ledger, 'B', ['a.txt'], 'B part')
        with self.assertRaisesRegex(ValueError, '未选任务'):
            export_batch(self.ledger, ['A'])
        result = export_batch(self.ledger, ['A', 'B'])
        self.assertEqual(result['selected_count'], 1)

    def test_clean_does_not_mean_committed(self):
        self.task(); self.write('a.txt'); track(self.ledger, 'A', ['a.txt'], 'A')
        self.write('a.txt', 'original\n')
        with patch('task_ledger.launch_prepared') as launch:
            result = prepare_task(self.ledger, ['A'])
        self.assertEqual(result['state'], 'no_pending_changes'); launch.assert_not_called()
        self.assertEqual(self.ledger.rows()[0]['status'], 'clean_unverified')

    def test_prepare_only_ledger_files_and_default_window_handoff(self):
        self.task(); self.write('a.txt'); self.write('b.txt')
        track(self.ledger, 'A', ['a.txt'], 'A')
        with patch('task_ledger.launch_prepared') as launch:
            result = prepare_task(self.ledger, ['A'])
        self.assertEqual(result['selected'], ['a.txt'])
        self.assertTrue(launch.call_args.args[-1])
        self.assertEqual(json.loads((Path(result['ledger_batch']).parent/'manifest.json').read_text()), ['a.txt'])

    def test_partial_commit_keeps_unsubmitted_file(self):
        self.task(); self.write('a.txt'); self.write('b.txt')
        track(self.ledger, 'A', ['a.txt', 'b.txt'], 'A')
        batch = export_batch(self.ledger, ['A'])['batch']
        self.run_svn('commit', '-m', 'partial fixture', 'a.txt')
        report = reconcile(self.ledger, batch, 2)
        self.assertEqual([r['path'] for r in report['verified']], ['a.txt'])
        self.assertEqual([r['path'] for r in report['remaining']], ['b.txt'])
        self.assertEqual([(r['path'], r['status']) for r in self.ledger.rows()], [('a.txt','committed'), ('b.txt','pending')])

    def test_commit_cannot_clear_new_registration(self):
        self.task(); self.write('a.txt'); track(self.ledger, 'A', ['a.txt'], 'first')
        batch = export_batch(self.ledger, ['A'])['batch']
        self.run_svn('commit', '-m', 'fixture', 'a.txt')
        self.write('a.txt', 'new change'); track(self.ledger, 'A', ['a.txt'], 'new work')
        report = reconcile(self.ledger, batch, 2)
        self.assertFalse(report['verified']); self.assertTrue(report['remaining'])
        self.assertEqual(self.ledger.rows()[0]['status'], 'pending')

    def test_deleted_file_commit_is_audited(self):
        self.task(); self.run_svn('delete', 'a.txt'); track(self.ledger, 'A', ['a.txt'], 'remove A')
        batch = export_batch(self.ledger, ['A'])['batch']
        self.run_svn('commit', '-m', 'deletion fixture', 'a.txt')
        report = reconcile(self.ledger, batch, 2)
        self.assertEqual(len(report['verified']), 1)
        self.assertEqual(self.ledger.rows()[0]['operation'], 'delete')

    def test_idempotent_resume_preserves_start_baseline(self):
        self.task(); self.write('a.txt')
        self.assertTrue(self.task()['resumed'])
        track(self.ledger, 'A', ['a.txt'], 'A')
        self.assertEqual(self.ledger.rows()[0]['preexisting'], 0)

    def test_paths_and_store_must_not_escape(self):
        for name in ('../outside.txt', 'node_modules/a.js', '.cache/a.js', 'a*'):
            with self.assertRaises(ValueError): safe_path(self.wc, name)
        with self.assertRaisesRegex(ValueError, '工作副本外'):
            Ledger(self.wc, self.svn, self.wc/'ledger')

    def test_exclude_preserves_source(self):
        self.task(); self.write('a.txt'); track(self.ledger, 'A', ['a.txt'], 'A')
        with self.ledger.db:
            self.ledger.db.execute("UPDATE files SET status='excluded' WHERE task_id='A'")
        self.assertEqual(export_batch(self.ledger, ['A'])['state'], 'no_pending_changes')
        self.assertEqual((self.wc/'a.txt').read_text(), 'changed\n')

    def test_concurrent_tasks_preserve_all_rows(self):
        for i in range(8): self.task(str(i)); self.write(str(i)+'.txt')
        def record(i):
            ledger = Ledger(self.wc, self.svn, self.folder/'store')
            try: track(ledger, str(i), [str(i)+'.txt'], 'parallel task')
            finally: ledger.close()
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(record, range(8)))
        self.assertEqual(len(self.ledger.rows()), 8)
        self.assertEqual((self.ledger.directory/'tasks.md').read_text(encoding='utf-8').count('parallel task'), 8)

    def test_property_edits_require_refresh_and_cannot_clear_old_batch(self):
        self.task(); self.write('a.txt'); track(self.ledger, 'A', ['a.txt'], 'A')
        self.run_svn('propset', 'task:owner', 'first', 'a.txt')
        with self.assertRaisesRegex(ValueError, '属性'):
            export_batch(self.ledger, ['A'])
        track(self.ledger, 'A', ['a.txt'], 'reviewed property')
        batch = export_batch(self.ledger, ['A'])['batch']
        self.run_svn('propset', 'task:owner', 'second', 'a.txt')
        self.run_svn('commit', '-m', 'different properties', 'a.txt')
        report = reconcile(self.ledger, batch, 2)
        self.assertFalse(report['verified']); self.assertTrue(report['remaining'])
        self.assertEqual(self.ledger.rows()[0]['status'], 'pending')

    def test_added_parent_is_explicit_and_auditable(self):
        self.task(); (self.wc/'newdir').mkdir(); self.write('newdir/file.txt')
        self.run_svn('add', '--depth', 'empty', 'newdir'); self.run_svn('add', 'newdir/file.txt')
        track(self.ledger, 'A', ['newdir','newdir/file.txt'], 'new module')
        with patch('task_ledger.launch_prepared'):
            result = prepare_task(self.ledger, ['A'])
        self.assertEqual(result['selected'], ['newdir','newdir/file.txt'])
        self.run_svn('commit', '-m', 'directory fixture', 'newdir')
        report = reconcile(self.ledger, result['ledger_batch'], 2)
        self.assertEqual(len(report['verified']), 2); self.assertFalse(report['remaining'])

    def test_added_directory_cannot_expand_to_untracked_other_file(self):
        self.task(); (self.wc/'newdir').mkdir(); self.write('newdir/file.txt')
        self.run_svn('add', '--depth', 'empty', 'newdir'); self.run_svn('add', 'newdir/file.txt')
        track(self.ledger, 'A', ['newdir','newdir/file.txt'], 'A')
        self.write('newdir/other.txt')
        with self.assertRaisesRegex(ValueError, '未选择'):
            export_batch(self.ledger, ['A'])

    def test_shared_clean_unverified_is_still_unresolved(self):
        self.task('A'); self.task('B'); self.write('a.txt'); track(self.ledger, 'B', ['a.txt'], 'B')
        self.write('a.txt', 'original\n'); export_batch(self.ledger, ['B'])
        self.write('a.txt', 'A plus possible B'); track(self.ledger, 'A', ['a.txt'], 'A')
        with self.assertRaisesRegex(ValueError, '未选任务'):
            export_batch(self.ledger, ['A'])

    def test_late_task_ownership_change_is_rechecked_before_opening(self):
        self.task(); self.write('a.txt'); track(self.ledger, 'A', ['a.txt'], 'A')
        from prepare_commit import prepare as real_prepare
        def prepare_then_track_other(*args, **kwargs):
            result = real_prepare(*args, **kwargs)
            self.task('B'); track(self.ledger, 'B', ['a.txt'], 'B', True)
            return result
        with patch('task_ledger.prepare', side_effect=prepare_then_track_other), patch('task_ledger.launch_prepared') as launch:
            with self.assertRaisesRegex(ValueError, '归属发生变化'):
                prepare_task(self.ledger, ['A'])
            launch.assert_not_called()

    def test_old_delete_revision_cannot_complete_recreated_node(self):
        self.run_svn('delete', 'a.txt'); self.run_svn('commit', '-m', 'old deletion', 'a.txt')
        self.write('a.txt', 'recreated'); self.run_svn('add', 'a.txt'); self.run_svn('commit', '-m', 'recreate', 'a.txt')
        self.task(); self.run_svn('delete', 'a.txt'); track(self.ledger, 'A', ['a.txt'], 'new deletion')
        batch = export_batch(self.ledger, ['A'])['batch']
        self.run_svn('commit', '-m', 'new deletion', 'a.txt')
        old = reconcile(self.ledger, batch, 2)
        self.assertFalse(old['verified']); self.assertTrue(old['remaining'])
        correct = reconcile(self.ledger, batch, 4)
        self.assertEqual(len(correct['verified']), 1)

    def test_deleted_directory_cannot_expand_file_scope(self):
        (self.wc/'old').mkdir(); self.write('old/child.txt')
        self.run_svn('add', 'old'); self.run_svn('commit', '-m', 'directory fixture', 'old')
        self.task(); self.run_svn('delete', 'old')
        with self.assertRaisesRegex(ValueError, '目录'):
            track(self.ledger, 'A', ['old'], 'delete subtree')
        manifest, message = self.folder/'manifest.json', self.folder/'message.txt'
        manifest.write_text('["old"]'); message.write_text('delete fixture')
        with self.assertRaisesRegex(ValueError, '目录'):
            prepare(self.wc, manifest, message, self.folder/'prepared', self.svn, 'unused')

    def test_live_content_is_rechecked_immediately_before_launch(self):
        self.task(); self.write('a.txt'); track(self.ledger, 'A', ['a.txt'], 'A')
        def prepare_then_edit(*args, **kwargs):
            result = prepare(*args, **kwargs)
            self.write('a.txt', 'unregistered concurrent edit')
            return result
        with patch('task_ledger.prepare', side_effect=prepare_then_edit), patch('task_ledger.launch_prepared') as launch:
            with self.assertRaisesRegex(ValueError, '启动前'):
                prepare_task(self.ledger, ['A'])
            launch.assert_not_called()

    def test_repository_content_must_match_even_with_stale_local_state(self):
        self.task(); self.write('a.txt'); track(self.ledger, 'A', ['a.txt'], 'A')
        batch = export_batch(self.ledger, ['A'])['batch']
        self.write('a.txt', 'different submitted content'); self.run_svn('commit', '-m', 'different content', 'a.txt')
        self.write('a.txt')
        with patch('task_ledger.status', return_value={}):
            report = reconcile(self.ledger, batch, 2)
        self.assertFalse(report['verified']); self.assertIn('仓库该修订', report['remaining'][0]['reason'])

    def test_repository_properties_must_match_even_with_stale_local_state(self):
        self.task(); self.write('a.txt'); track(self.ledger, 'A', ['a.txt'], 'A')
        batch = export_batch(self.ledger, ['A'])['batch']
        self.run_svn('propset', 'task:owner', 'different', 'a.txt'); self.run_svn('commit', '-m', 'different property', 'a.txt')
        with patch('task_ledger.status', return_value={}), patch('task_ledger.property_hashes', return_value={}):
            report = reconcile(self.ledger, batch, 2)
        self.assertFalse(report['verified']); self.assertIn('仓库该修订', report['remaining'][0]['reason'])


if __name__ == '__main__':
    unittest.main()
