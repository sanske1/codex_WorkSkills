import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest

from file_snapshot import capture, compare, main, read_json, validate_snapshot


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def call(self, *args):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return main(list(args))

    def test_same_bytes_in_another_checkout_and_unicode(self):
        (self.root / '文件.bin').write_bytes(b'\x00\xff\x01')
        before = capture(self.root, ['文件.bin', '文件.bin'])
        other = self.root / 'other'
        other.mkdir()
        (other / '文件.bin').write_bytes(b'\x00\xff\x01')
        self.assertEqual(compare(other, before)['changed'], [])
        self.assertEqual(len(before['files']), 1)

    def test_edit_create_and_delete_are_detected(self):
        (self.root / 'old').write_text('before')
        (self.root / 'edit').write_text('before')
        before = capture(self.root, ['old', 'edit', 'new'])
        (self.root / 'old').unlink()
        (self.root / 'edit').write_text('after')
        (self.root / 'new').write_text('created')
        self.assertEqual(compare(self.root, before)['changed'], ['edit', 'new', 'old'])

    def test_scope_does_not_claim_unlisted_files(self):
        (self.root / 'listed').write_text('same')
        before = capture(self.root, ['listed'])
        (self.root / 'unlisted').write_text('new input outside scope')
        self.assertTrue(compare(self.root, before)['unchanged'])
        self.assertEqual(before['scope'], 'file-content')

    def test_rejects_escape_absolute_alias_and_directory(self):
        for name in ('../outside', '/etc/passwd', 'C:/example', 'a/../b', '.', 'a//b', 'a\\b'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                capture(self.root, [name])
        (self.root / 'directory').mkdir()
        with self.assertRaises((OSError, ValueError)):
            capture(self.root, ['directory'])

    def test_rejects_symbolic_links_when_platform_permits(self):
        (self.root / 'file').write_text('data')
        try:
            (self.root / 'link').symlink_to(self.root / 'file')
        except OSError as error:
            self.skipTest('OS does not permit creating symlinks: ' + str(error))
        with self.assertRaises(ValueError):
            capture(self.root, ['link'])

    def test_rejects_unknown_versions_and_corrupt_states(self):
        before = capture(self.root, ['absent'])
        for version in (2, True, '1'):
            with self.subTest(version=version), self.assertRaises(ValueError):
                validate_snapshot(dict(before, version=version))
        with self.assertRaises(ValueError):
            validate_snapshot(dict(before, files={'absent': {'state': 'file', 'sha256': 'invalid'}}))
        duplicate = self.root / 'duplicate.json'
        duplicate.write_text('{"version":1,"version":2}')
        with self.assertRaises(ValueError):
            read_json(duplicate)

    def test_cli_exit_codes_and_preserves_existing_output(self):
        manifest = self.root / 'manifest.json'
        manifest.write_text(json.dumps(['input']))
        (self.root / 'input').write_text('one')
        output = self.root / 'snapshot.json'
        args = ('capture', '--root', str(self.root), '--manifest', str(manifest), '--output', str(output))
        self.assertEqual(self.call(*args), 0)
        baseline = output.read_bytes()
        self.assertEqual(self.call(*args), 2)
        self.assertEqual(output.read_bytes(), baseline)
        diff = ('compare', '--root', str(self.root), '--snapshot', str(output))
        self.assertEqual(self.call(*diff), 0)
        (self.root / 'input').write_text('two')
        self.assertEqual(self.call(*diff), 1)
        self.assertEqual(output.read_bytes(), baseline)

    def test_output_cannot_be_a_missing_input(self):
        manifest = self.root / 'manifest.json'
        manifest.write_text(json.dumps(['absent']))
        output = self.root / 'absent'
        self.assertEqual(self.call('capture', '--root', str(self.root), '--manifest', str(manifest), '--output', str(output)), 2)
        self.assertFalse(output.exists())


if __name__ == '__main__':
    unittest.main()
