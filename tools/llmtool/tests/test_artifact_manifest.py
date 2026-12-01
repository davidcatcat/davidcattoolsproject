"""Tests for artifact_manifest: canonical bytes, digests and tree checks.

Every tree is synthetic and built in a temporary directory. The tests use no
network and assert that building or verifying a manifest writes nothing.
"""

import base64
import hashlib
import json
import os
from pathlib import Path
import socket
import tempfile
import unittest
from unittest import mock

from llmtool import artifact_manifest as m
from llmtool.npm_integrity import parse_npm_integrity


def _snapshot(root):
    """Return every file path and its bytes under ``root``."""
    found = {}
    for path in sorted(Path(root).rglob('*')):
        if path.is_file() and not path.is_symlink():
            found[path.relative_to(root).as_posix()] = path.read_bytes()
    return found


class _TreeTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def write(self, relative, data):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path


class BuildManifestTests(_TreeTestCase):
    def setUp(self):
        super().setUp()
        self.write('a.txt', b'alpha')
        self.write('sub/b.bin', b'beta\x00')
        self.write('empty', b'')

    def test_same_tree_gives_same_bytes_and_digests(self):
        paths = ['a.txt', 'sub/b.bin', 'empty']
        first = m.build_manifest(self.root, paths)
        second = m.build_manifest(self.root, list(reversed(paths)))
        self.assertEqual(first, second)
        self.assertEqual(m.manifest_digests(first), m.manifest_digests(second))

    def test_manifest_is_canonical_json(self):
        manifest = m.build_manifest(self.root, ['sub/b.bin', 'a.txt', 'empty'])
        entries = json.loads(manifest.decode('utf-8'))
        self.assertEqual([entry['path'] for entry in entries],
                         ['a.txt', 'empty', 'sub/b.bin'])
        self.assertEqual(
            manifest,
            json.dumps(entries, sort_keys=True, separators=(',', ':'),
                       ensure_ascii=False).encode('utf-8'))
        for entry in entries:
            self.assertEqual(set(entry), {'path', 'sha256', 'size'})
            self.assertEqual(entry['sha256'],
                             hashlib.sha256((self.root / entry['path']).read_bytes()).hexdigest())
            self.assertEqual(entry['size'], (self.root / entry['path']).stat().st_size)

    def test_empty_list_builds_empty_manifest(self):
        self.assertEqual(m.build_manifest(self.root, []), b'[]')

    def test_invalid_paths_are_refused(self):
        for paths in (['../outside'], ['/absolute'], ['a/../b'], ['a//b'],
                      [''], ['C:/windows'], ['a\\b'], ['\ud800'], [None],
                      'not-a-list'):
            with self.subTest(paths=paths):
                self.assertEqual(m.build_manifest(self.root, paths),
                                 m.ARTIFACT_MANIFEST_PATH_INVALID
                                 if paths != 'not-a-list'
                                 else m.ARTIFACT_MANIFEST_INVALID)

    def test_duplicate_paths_are_refused(self):
        self.assertEqual(m.build_manifest(self.root, ['a.txt', 'a.txt']),
                         m.ARTIFACT_MANIFEST_DUPLICATE_PATH)

    def test_missing_file_is_unreadable(self):
        self.assertEqual(m.build_manifest(self.root, ['missing']),
                         m.ARTIFACT_MANIFEST_UNREADABLE)

    def test_directory_is_not_regular(self):
        self.write('dir/inner', b'x')
        self.assertEqual(m.build_manifest(self.root, ['dir']),
                         m.ARTIFACT_MANIFEST_NOT_REGULAR)

    def test_symlink_is_not_regular(self):
        link = self.root / 'link'
        try:
            link.symlink_to(self.root / 'a.txt')
        except (OSError, NotImplementedError):
            self.skipTest('symlinks are unavailable')
        self.assertEqual(m.build_manifest(self.root, ['link']),
                         m.ARTIFACT_MANIFEST_NOT_REGULAR)

    def test_symlinked_parent_directory_is_not_regular(self):
        with tempfile.TemporaryDirectory() as outside:
            outside_path = Path(outside)
            (outside_path / 'b.bin').write_bytes(b'beta\x00')
            try:
                (self.root / 'linked').symlink_to(outside_path,
                                                  target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest('symlinks are unavailable')
            self.assertEqual(m.build_manifest(self.root, ['linked/b.bin']),
                             m.ARTIFACT_MANIFEST_NOT_REGULAR)

    def test_listed_files_are_read_without_a_path_open(self):
        with mock.patch('builtins.open',
                        side_effect=AssertionError('path open follows symlinks')):
            manifest = m.build_manifest(self.root, ['a.txt', 'sub/b.bin'])
            self.assertEqual(m.verify_manifest(self.root, manifest),
                             m.ARTIFACT_VERIFY_MATCH)

    def test_bad_root_is_refused(self):
        self.assertEqual(m.build_manifest(None, ['a.txt']),
                         m.ARTIFACT_MANIFEST_INVALID)


class ManifestDigestTests(_TreeTestCase):
    def test_digests_are_sha256_hex_and_sha512_sri(self):
        self.write('a.txt', b'alpha')
        manifest = m.build_manifest(self.root, ['a.txt'])
        artifact_digest, integrity = m.manifest_digests(manifest)
        self.assertEqual(artifact_digest, hashlib.sha256(manifest).hexdigest())
        self.assertEqual(len(artifact_digest), 64)
        self.assertEqual(artifact_digest, artifact_digest.lower())
        self.assertTrue(integrity.startswith('sha512-'))
        self.assertEqual(parse_npm_integrity(integrity), ('sha512', 64))
        self.assertEqual(len(base64.b64decode(integrity.split('-', 1)[1])), 64)

    def test_non_bytes_manifest_is_refused(self):
        for value in (None, 'text', 1, bytearray(b'[]')):
            with self.subTest(value=value):
                self.assertEqual(m.manifest_digests(value),
                                 m.ARTIFACT_MANIFEST_INVALID)


class VerifyManifestTests(_TreeTestCase):
    def setUp(self):
        super().setUp()
        self.write('a.txt', b'alpha')
        self.write('sub/b.bin', b'beta\x00')
        self.manifest = m.build_manifest(self.root, ['a.txt', 'sub/b.bin'])

    def test_matching_tree(self):
        self.assertEqual(m.verify_manifest(self.root, self.manifest),
                         m.ARTIFACT_VERIFY_MATCH)
        self.assertEqual(m.verify_manifest(self.root, self.manifest,
                                           include_unlisted=True),
                         m.ARTIFACT_VERIFY_MATCH)

    def test_empty_manifest_requires_readable_root_directory(self):
        empty = m.build_manifest(self.root, [])
        self.assertEqual(m.verify_manifest(self.root, empty),
                         m.ARTIFACT_VERIFY_MATCH)
        self.assertEqual(m.verify_manifest(self.root / 'absent', empty),
                         m.ARTIFACT_VERIFY_MISSING)
        not_a_directory = self.write('not-a-directory', b'x')
        self.assertEqual(m.verify_manifest(not_a_directory, empty),
                         m.ARTIFACT_VERIFY_UNREADABLE)
        self.assertEqual(m.verify_manifest(None, empty),
                         m.ARTIFACT_MANIFEST_INVALID)

    def test_missing_file(self):
        (self.root / 'a.txt').unlink()
        self.assertEqual(m.verify_manifest(self.root, self.manifest),
                         m.ARTIFACT_VERIFY_MISSING)

    def test_renamed_file(self):
        (self.root / 'a.txt').rename(self.root / 'renamed.txt')
        self.assertEqual(m.verify_manifest(self.root, self.manifest),
                         m.ARTIFACT_VERIFY_MISSING)

    def test_changed_content_same_size(self):
        (self.root / 'a.txt').write_bytes(b'ALPHA')
        self.assertEqual(m.verify_manifest(self.root, self.manifest),
                         m.ARTIFACT_VERIFY_CHANGED)

    def test_wrong_size(self):
        (self.root / 'a.txt').write_bytes(b'alpha plus more')
        self.assertEqual(m.verify_manifest(self.root, self.manifest),
                         m.ARTIFACT_VERIFY_WRONG_SIZE)

    def test_unreadable_file(self):
        (self.root / 'a.txt').unlink()
        (self.root / 'a.txt').mkdir()
        self.assertEqual(m.verify_manifest(self.root, self.manifest),
                         m.ARTIFACT_VERIFY_UNREADABLE)

    def test_symlink_replacing_listed_file(self):
        (self.root / 'a.txt').unlink()
        try:
            (self.root / 'a.txt').symlink_to(self.root / 'sub/b.bin')
        except (OSError, NotImplementedError):
            self.skipTest('symlinks are unavailable')
        self.assertEqual(m.verify_manifest(self.root, self.manifest),
                         m.ARTIFACT_VERIFY_UNREADABLE)

    def test_symlinked_parent_directory_is_not_followed(self):
        with tempfile.TemporaryDirectory() as outside:
            outside_path = Path(outside)
            (outside_path / 'b.bin').write_bytes(b'beta\x00')
            (self.root / 'sub' / 'b.bin').unlink()
            (self.root / 'sub').rmdir()
            try:
                (self.root / 'sub').symlink_to(outside_path,
                                               target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest('symlinks are unavailable')
            self.assertEqual(m.verify_manifest(self.root, self.manifest),
                             m.ARTIFACT_VERIFY_UNREADABLE)

    def test_unlisted_file_is_optional(self):
        self.write('extra.txt', b'extra')
        self.assertEqual(m.verify_manifest(self.root, self.manifest),
                         m.ARTIFACT_VERIFY_MATCH)
        self.assertEqual(m.verify_manifest(self.root, self.manifest,
                                           include_unlisted=True),
                         m.ARTIFACT_VERIFY_UNLISTED)

    def test_unlisted_scan_nested_error_is_unreadable(self):
        self.write('hidden/extra.txt', b'extra')
        hidden = self.root / 'hidden'
        real_scandir = os.scandir
        reached = []

        def failing_scandir(path='.'):
            if Path(path) == hidden:
                reached.append(Path(path))
                raise PermissionError('synthetic traversal failure')
            return real_scandir(path)

        with mock.patch('os.scandir', side_effect=failing_scandir):
            result = m.verify_manifest(self.root, self.manifest,
                                       include_unlisted=True)
        self.assertTrue(reached)
        self.assertEqual(result, m.ARTIFACT_VERIFY_UNREADABLE)

    def test_unlisted_scan_root_error_is_unreadable(self):
        reached = []

        def failing_scandir(path='.'):
            reached.append(Path(path))
            raise PermissionError('synthetic traversal failure')

        with mock.patch('os.scandir', side_effect=failing_scandir):
            result = m.verify_manifest(self.root, self.manifest,
                                       include_unlisted=True)
        self.assertTrue(reached)
        self.assertEqual(result, m.ARTIFACT_VERIFY_UNREADABLE)

    def test_unlisted_scan_is_optional_on_error(self):
        calls = []

        def failing_scandir(path='.'):
            calls.append(Path(path))
            raise PermissionError('synthetic traversal failure')

        with mock.patch('os.scandir', side_effect=failing_scandir):
            result = m.verify_manifest(self.root, self.manifest)
        self.assertEqual(result, m.ARTIFACT_VERIFY_MATCH)
        self.assertEqual(calls, [])

    def test_malformed_manifest_is_refused(self):
        for value in (b'not json', b'{}', b'[] trailing', None,
                      b'[{"path":"a.txt"}]', b'[{"path":"a.txt","sha256":"x","size":1}]',
                      b'[{"path":"a.txt","sha256":"' + b'a' * 64 + b'","size":-1}]'):
            with self.subTest(value=value):
                self.assertEqual(m.verify_manifest(self.root, value),
                                 m.ARTIFACT_MANIFEST_INVALID)

    def test_invalid_manifest_path_is_refused(self):
        manifest = json.dumps([
            {'path': '../a.txt', 'sha256': 'a' * 64, 'size': 5},
        ], sort_keys=True, separators=(',', ':')).encode('utf-8')
        self.assertEqual(m.verify_manifest(self.root, manifest),
                         m.ARTIFACT_MANIFEST_PATH_INVALID)
        surrogate = (b'[{"path":"\\ud800","sha256":"' + b'a' * 64
                     + b'","size":5}]')
        self.assertEqual(m.verify_manifest(self.root, surrogate),
                         m.ARTIFACT_MANIFEST_PATH_INVALID)

    def test_duplicate_manifest_path_is_refused(self):
        manifest = json.dumps([
            {'path': 'a.txt', 'sha256': 'a' * 64, 'size': 5},
            {'path': 'a.txt', 'sha256': 'a' * 64, 'size': 5},
        ], sort_keys=True, separators=(',', ':')).encode('utf-8')
        self.assertEqual(m.verify_manifest(self.root, manifest),
                         m.ARTIFACT_MANIFEST_DUPLICATE_PATH)

    def test_refusals_show_no_paths_or_contents(self):
        (self.root / 'a.txt').write_bytes(b'ALPHA')
        result = m.verify_manifest(self.root, self.manifest)
        self.assertEqual(result, m.ARTIFACT_VERIFY_CHANGED)
        for name in ('a.txt', 'sub', 'ALPHA', 'alpha'):
            self.assertNotIn(name, result)

    def test_building_and_verifying_write_nothing_and_use_no_network(self):
        before = _snapshot(self.root)
        with mock.patch.object(socket, 'socket',
                               side_effect=AssertionError('network used')):
            manifest = m.build_manifest(self.root, ['a.txt', 'sub/b.bin'])
            m.manifest_digests(manifest)
            m.verify_manifest(self.root, manifest, include_unlisted=True)
        self.assertEqual(_snapshot(self.root), before)


class CodeCoverageTests(unittest.TestCase):
    def test_every_code_is_exercised(self):
        expected = {
            m.ARTIFACT_MANIFEST_INVALID,
            m.ARTIFACT_MANIFEST_PATH_INVALID,
            m.ARTIFACT_MANIFEST_DUPLICATE_PATH,
            m.ARTIFACT_MANIFEST_UNREADABLE,
            m.ARTIFACT_MANIFEST_NOT_REGULAR,
            m.ARTIFACT_VERIFY_MATCH,
            m.ARTIFACT_VERIFY_MISSING,
            m.ARTIFACT_VERIFY_UNREADABLE,
            m.ARTIFACT_VERIFY_WRONG_SIZE,
            m.ARTIFACT_VERIFY_CHANGED,
            m.ARTIFACT_VERIFY_UNLISTED,
        }
        codes = {name for name in dir(m)
                 if name.startswith(('ARTIFACT_MANIFEST_', 'ARTIFACT_VERIFY_'))}
        self.assertEqual(codes, expected)


if __name__ == '__main__':
    unittest.main()
