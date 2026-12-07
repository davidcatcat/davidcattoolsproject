"""Tests for the standalone SHA-256 backup manifest module (issue #2787).

The tests use only the standard library.  Every file and directory they create
lives under a temporary directory made in ``setUp`` and removed by ``cleanup``;
they never write in the source tree or the home directory.  Import caches that
the interpreter writes while discovering this module are left untouched: the
tests neither create nor delete anything beside the source files, and no switch
that changes interpreter bytecode writing is set.
"""

import ast
import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from treeguard import backup_manifest
from treeguard.backup_manifest import (  # noqa: E402
    CHUNK_SIZE,
    DIGEST_CHANGED,
    INVALID_NAME,
    MALFORMED_DIGEST,
    MISSING,
    NOT_REGULAR_FILE,
    SIZE_CHANGED,
    SYMLINK,
    UNKNOWN_FIELD,
    UNKNOWN_SCHEMA_VERSION,
    UNREADABLE,
    ManifestError,
    build_manifest,
    manifest_from_json,
    manifest_to_json,
    verify_manifest,
)


def _source_tree_entries():
    """Every path below the source tree, relative to its root."""
    return {path.relative_to(PROJECT_ROOT)
            for path in PROJECT_ROOT.rglob('*')}


class BackupManifestTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(
            dir='/private/tmp' if sys.platform == 'darwin' else None)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.backup = self.root / 'backup'
        self.backup.mkdir()

    def write(self, name, data):
        path = self.backup / name
        path.write_bytes(data)
        return path

    def reason_for(self, text):
        with self.assertRaises(ManifestError) as caught:
            manifest_from_json(text)
        return caught.exception.reason

    def test_build_records_digest_and_size_and_verifies_unchanged_directory(self):
        self.write('alpha.bin', b'alpha data')
        self.write('empty.bin', b'')
        manifest = build_manifest(self.backup, ['alpha.bin', 'empty.bin'])

        self.assertEqual(set(manifest.files), {'alpha.bin', 'empty.bin'})
        self.assertEqual(manifest.files['alpha.bin'].size, len(b'alpha data'))
        self.assertEqual(manifest.files['alpha.bin'].digest,
                         hashlib.sha256(b'alpha data').hexdigest())
        self.assertEqual(manifest.files['empty.bin'].size, 0)
        self.assertEqual(manifest.files['empty.bin'].digest,
                         hashlib.sha256(b'').hexdigest())

        result = verify_manifest(self.backup, manifest)
        self.assertTrue(result.verified)
        self.assertEqual(result.differences, ())

    def test_build_refuses_directory_part_and_parent_directory_component(self):
        for name in ('sub/alpha.bin', 'sub\\alpha.bin', '../alpha.bin',
                     'alpha/../beta.bin', '..', '.', ''):
            with self.subTest(name=name):
                with self.assertRaises(ManifestError) as caught:
                    build_manifest(self.backup, [name])
                self.assertEqual(caught.exception.reason, INVALID_NAME)

    def test_build_refuses_missing_symlink_and_non_regular_file(self):
        with self.assertRaises(ManifestError) as caught:
            build_manifest(self.backup, ['missing.bin'])
        self.assertEqual(caught.exception.reason, MISSING)

        target = self.write('target.bin', b'target')
        link = self.backup / 'link.bin'
        os.symlink(target, link)
        with self.assertRaises(ManifestError) as caught:
            build_manifest(self.backup, ['link.bin'])
        self.assertEqual(caught.exception.reason, SYMLINK)

        (self.backup / 'folder').mkdir()
        with self.assertRaises(ManifestError) as caught:
            build_manifest(self.backup, ['folder'])
        self.assertEqual(caught.exception.reason, NOT_REGULAR_FILE)

    def test_build_refuses_symlink_swapped_in_after_lstat(self):
        self.write('victim.bin', b'expected bytes')
        outside = self.root / 'outside.bin'
        outside.write_bytes(b'expected bytes')
        real_opener = backup_manifest._no_follow_opener

        def swapping_opener(path, flags):
            (self.backup / 'victim.bin').unlink()
            os.symlink(outside, self.backup / 'victim.bin')
            return real_opener(path, flags)

        with mock.patch.object(backup_manifest, '_no_follow_opener',
                               swapping_opener):
            with self.assertRaises(ManifestError) as caught:
                build_manifest(self.backup, ['victim.bin'])
        self.assertEqual(caught.exception.reason, SYMLINK)

    def test_build_refuses_read_error_with_a_module_reason(self):
        self.write('broken.bin', b'data')
        real_open = open

        class FailingRead:
            def __init__(self, handle):
                self._handle = handle

            def __enter__(self):
                self._handle.__enter__()
                return self

            def __exit__(self, *exc_info):
                return self._handle.__exit__(*exc_info)

            def fileno(self):
                return self._handle.fileno()

            def read(self, size=-1):
                raise OSError('synthetic read failure')

        def failing_open(*args, **kwargs):
            return FailingRead(real_open(*args, **kwargs))

        with mock.patch('treeguard.backup_manifest.open', create=True,
                        side_effect=failing_open):
            with self.assertRaises(ManifestError) as caught:
                build_manifest(self.backup, ['broken.bin'])
        self.assertEqual(caught.exception.reason, UNREADABLE)

    def test_verify_reports_read_error_with_a_module_reason(self):
        self.write('broken.bin', b'data')
        manifest = build_manifest(self.backup, ['broken.bin'])
        real_open = open

        class FailingRead:
            def __init__(self, handle):
                self._handle = handle

            def __enter__(self):
                self._handle.__enter__()
                return self

            def __exit__(self, *exc_info):
                return self._handle.__exit__(*exc_info)

            def fileno(self):
                return self._handle.fileno()

            def read(self, size=-1):
                raise OSError('synthetic read failure')

        def failing_open(*args, **kwargs):
            return FailingRead(real_open(*args, **kwargs))

        with mock.patch('treeguard.backup_manifest.open', create=True,
                        side_effect=failing_open):
            result = verify_manifest(self.backup, manifest)
        self.assertFalse(result.verified)
        self.assertEqual(
            [(difference.name, difference.reason)
             for difference in result.differences],
            [('broken.bin', UNREADABLE)])

    def test_verify_refuses_symlink_swapped_in_after_lstat(self):
        self.write('item.bin', b'same bytes')
        manifest = build_manifest(self.backup, ['item.bin'])
        outside = self.root / 'outside.bin'
        outside.write_bytes(b'same bytes')
        real_opener = backup_manifest._no_follow_opener

        def swapping_opener(path, flags):
            (self.backup / 'item.bin').unlink()
            os.symlink(outside, self.backup / 'item.bin')
            return real_opener(path, flags)

        with mock.patch.object(backup_manifest, '_no_follow_opener',
                               swapping_opener):
            result = verify_manifest(self.backup, manifest)
        self.assertFalse(result.verified)
        self.assertEqual(
            [(difference.name, difference.reason)
             for difference in result.differences],
            [('item.bin', NOT_REGULAR_FILE)])

    def test_verify_reports_every_difference(self):
        for name, data in (('changed.bin', b'abcdef'),
                           ('truncated.bin', b'0123456789'),
                           ('deleted.bin', b'deleted'),
                           ('linked.bin', b'target')):
            self.write(name, data)
        manifest = build_manifest(
            self.backup, ['changed.bin', 'truncated.bin', 'deleted.bin',
                          'linked.bin'])

        self.write('changed.bin', b'abcdXf')
        self.write('truncated.bin', b'0123')
        (self.backup / 'deleted.bin').unlink()
        replacement = self.write('replacement.bin', b'target')
        (self.backup / 'linked.bin').unlink()
        os.symlink(replacement, self.backup / 'linked.bin')

        result = verify_manifest(self.backup, manifest)
        self.assertFalse(result.verified)
        self.assertEqual(
            {(difference.name, difference.reason)
             for difference in result.differences},
            {('changed.bin', DIGEST_CHANGED),
             ('truncated.bin', SIZE_CHANGED),
             ('deleted.bin', MISSING),
             ('linked.bin', NOT_REGULAR_FILE)})
        self.assertEqual(len(result.differences), 4)

    def test_json_round_trip_keeps_schema_version(self):
        self.write('alpha.bin', b'alpha data')
        manifest = build_manifest(self.backup, ['alpha.bin'])
        text = manifest_to_json(manifest)

        self.assertEqual(json.loads(text)['schema_version'], 1)
        loaded = manifest_from_json(text)
        self.assertEqual(loaded.schema_version, 1)
        self.assertEqual(loaded, manifest)

    def test_json_refuses_unknown_schema_version_unknown_field_and_bad_digest(self):
        self.assertEqual(
            self.reason_for(json.dumps({'schema_version': 99, 'files': {}})),
            UNKNOWN_SCHEMA_VERSION)
        self.assertEqual(
            self.reason_for(json.dumps(
                {'schema_version': 1, 'files': {}, 'extra': True})),
            UNKNOWN_FIELD)
        self.assertEqual(
            self.reason_for(json.dumps({
                'schema_version': 1,
                'files': {'alpha.bin': {'sha256': 'not-a-digest',
                                        'size': 1}}})),
            MALFORMED_DIGEST)
        self.assertEqual(
            self.reason_for(json.dumps({
                'schema_version': 1,
                'files': {'alpha.bin': {'sha256': '0' * 64, 'size': 1,
                                        'extra': True}}})),
            UNKNOWN_FIELD)

    def test_digest_reads_are_bounded_chunks(self):
        length = CHUNK_SIZE * 2 + 123
        data = (bytes(range(256)) * (length // 256 + 1))[:length]
        self.write('large.bin', data)

        sizes = []
        real_open = open

        class RecordingFile:
            def __init__(self, handle):
                self._handle = handle

            def __enter__(self):
                self._handle.__enter__()
                return self

            def __exit__(self, *exc_info):
                return self._handle.__exit__(*exc_info)

            def read(self, size=-1):
                sizes.append(size)
                return self._handle.read(size)

            def fileno(self):
                return self._handle.fileno()

        def recording_open(*args, **kwargs):
            return RecordingFile(real_open(*args, **kwargs))

        with mock.patch('treeguard.backup_manifest.open', create=True,
                        side_effect=recording_open):
            manifest = build_manifest(self.backup, ['large.bin'])

        self.assertGreater(len(sizes), 1)
        self.assertTrue(all(size == CHUNK_SIZE for size in sizes))
        self.assertEqual(manifest.files['large.bin'].size, length)
        self.assertEqual(manifest.files['large.bin'].digest,
                         hashlib.sha256(data).hexdigest())

    def test_tests_write_only_under_their_temporary_directory(self):
        # The temporary root is outside the source tree, and building and
        # verifying must not add a file or directory beside the sources.
        self.assertNotIn(PROJECT_ROOT, self.root.parents, self.root)
        before = _source_tree_entries()
        self.write('alpha.bin', b'alpha data')
        manifest = build_manifest(self.backup, ['alpha.bin'])
        self.assertTrue(verify_manifest(self.backup, manifest).verified)
        self.assertEqual(_source_tree_entries(), before)

    def test_module_is_standalone_and_has_no_bytecode_switch(self):
        source = Path(
            sys.modules['treeguard.backup_manifest'].__file__).read_text(
                encoding='utf-8')
        tree = ast.parse(source)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split('.')[0]
                                for alias in node.names)
            elif (isinstance(node, ast.ImportFrom) and node.level == 0
                    and node.module):
                imported.add(node.module.split('.')[0])

        self.assertTrue(imported)
        self.assertTrue(imported <= {
            '__future__', 'errno', 'hashlib', 'json', 'os', 'stat',
            'dataclasses', 'typing'})
        marker = 'dont_write' + '_bytecode'
        self.assertNotIn(marker, source)
        test_source = Path(__file__).resolve().read_text(encoding='utf-8')
        self.assertNotIn(marker, test_source)


if __name__ == '__main__':
    unittest.main()
