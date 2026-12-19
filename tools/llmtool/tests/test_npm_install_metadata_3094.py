"""#3094: pack_manifest writes installed-mode install-metadata.json.

Every tree is synthetic and built in a temporary directory. The tests use no
network and assert that a refusal writes neither the manifest nor the metadata.
"""

import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

from llmtool import artifact_manifest as m
from llmtool.install_mode import InstallMode, decide_install_mode

_NPM = Path(__file__).resolve().parents[1] / 'npm'
if str(_NPM) not in sys.path:
    sys.path.insert(0, str(_NPM))

import pack_manifest  # noqa: E402


class _TreeTestCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(os.path.realpath(temporary.name))
        self.root = self.base / 'tree'
        self.root.mkdir()
        self.write('package.json',
                   b'{"name":"example-pkg","version":"1.2.3"}')
        self.write('python/llmtool/__init__.py', b'')
        self.write('a.txt', b'alpha')

    def write(self, relative, data=b'x'):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def manifest_path(self):
        return self.root / pack_manifest.MANIFEST_NAME

    def metadata_path(self):
        return self.root / 'python' / pack_manifest.METADATA_NAME

    def assertRefusedWritesNothing(self, result, root=None):
        self.assertTrue(
            result.startswith('ARTIFACT_MANIFEST_'), result)
        tree = self.root if root is None else root
        self.assertFalse((tree / pack_manifest.MANIFEST_NAME).exists())
        self.assertFalse(
            (tree / 'python' / pack_manifest.METADATA_NAME).exists())


class InstallMetadataTests(_TreeTestCase):
    def test_metadata_is_written_beside_package_and_accepted_installed(self):
        digest = pack_manifest.write_manifest(self.root)
        self.assertEqual(len(digest), 64)
        metadata_path = self.metadata_path()
        self.assertTrue(metadata_path.is_file())
        metadata = json.loads(metadata_path.read_text(encoding='utf-8'))
        self.assertEqual(metadata, {
            'schema_version': 1,
            'mode': 'installed',
            'package_name': 'example-pkg',
            'package_version': '1.2.3',
            'artifact_digest': digest,
        })
        self.assertEqual(
            digest,
            hashlib.sha256(self.manifest_path().read_bytes()).hexdigest())
        decision = decide_install_mode(metadata, has_git_dir=False)
        self.assertIs(decision.mode, InstallMode.INSTALLED)
        self.assertEqual(decision.package_name, 'example-pkg')
        self.assertEqual(decision.package_version, '1.2.3')
        self.assertEqual(decision.artifact_digest, digest)

    def test_metadata_is_not_in_manifest(self):
        pack_manifest.write_manifest(self.root)
        entries = json.loads(
            self.manifest_path().read_text(encoding='utf-8'))
        paths = [entry['path'] for entry in entries]
        self.assertEqual(paths, ['a.txt', 'package.json',
                                 'python/llmtool/__init__.py'])
        self.assertNotIn(pack_manifest.METADATA_RELATIVE_PATH, paths)
        self.assertNotIn(pack_manifest.MANIFEST_NAME, paths)

    def test_second_run_writes_same_bytes_and_ignores_metadata(self):
        first_digest = pack_manifest.write_manifest(self.root)
        first_manifest = self.manifest_path().read_bytes()
        first_metadata = self.metadata_path().read_bytes()
        second_digest = pack_manifest.write_manifest(self.root)
        self.assertEqual(second_digest, first_digest)
        self.assertEqual(self.manifest_path().read_bytes(), first_manifest)
        self.assertEqual(self.metadata_path().read_bytes(), first_metadata)

        self.metadata_path().unlink()
        third_digest = pack_manifest.write_manifest(self.root)
        self.assertEqual(third_digest, first_digest)
        self.assertEqual(self.manifest_path().read_bytes(), first_manifest)
        self.assertEqual(self.metadata_path().read_bytes(), first_metadata)


class RefusalTests(_TreeTestCase):
    def test_manifest_refusal_writes_neither_file(self):
        outside = self.base / 'outside.txt'
        outside.write_bytes(b'outside')
        try:
            (self.root / 'link').symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks are unavailable')
        result = pack_manifest.write_manifest(self.root)
        self.assertEqual(result, m.ARTIFACT_MANIFEST_NOT_REGULAR)
        self.assertRefusedWritesNothing(result)

    def test_missing_package_json_writes_neither_file(self):
        (self.root / 'package.json').unlink()
        result = pack_manifest.write_manifest(self.root)
        self.assertRefusedWritesNothing(result)

    def test_unreadable_package_json_writes_neither_file(self):
        self.write('package.json', b'{not json')
        result = pack_manifest.write_manifest(self.root)
        self.assertRefusedWritesNothing(result)

    def test_non_regular_package_json_writes_neither_file(self):
        package_path = self.root / 'package.json'
        package_path.unlink()
        package_path.mkdir()
        result = pack_manifest.write_manifest(self.root)
        self.assertEqual(result, m.ARTIFACT_MANIFEST_NOT_REGULAR)
        self.assertRefusedWritesNothing(result)

    def test_refused_name_or_version_writes_neither_file(self):
        bad_packages = (
            ('empty name', {'name': '', 'version': '1.2.3'}),
            ('padded name', {'name': ' example-pkg ', 'version': '1.2.3'}),
            ('missing name', {'version': '1.2.3'}),
            ('empty version', {'name': 'example-pkg', 'version': ''}),
            ('padded version', {'name': 'example-pkg', 'version': ' 1.2.3 '}),
            ('non-string version', {'name': 'example-pkg', 'version': 123}),
            ('missing version', {'name': 'example-pkg'}),
            ('not an object', ['example-pkg', '1.2.3']),
        )
        for name, package_data in bad_packages:
            with self.subTest(case=name):
                root = self.base / ('tree_' + name.replace(' ', '_'))
                root.mkdir()
                (root / 'package.json').write_text(
                    json.dumps(package_data), encoding='utf-8')
                (root / 'python' / 'llmtool').mkdir(parents=True)
                (root / 'python' / 'llmtool' / '__init__.py').write_bytes(b'')
                result = pack_manifest.write_manifest(root)
                self.assertRefusedWritesNothing(result, root)


if __name__ == '__main__':
    unittest.main()
