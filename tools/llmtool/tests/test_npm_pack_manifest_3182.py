"""#3182: pack_manifest writes the canonical manifest into a built tree.

Every tree is synthetic and built in a temporary directory. The tests use no
network and assert that a refusal writes nothing.
"""

import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

from llmtool import artifact_manifest as m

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

    def write(self, relative, data=b'x'):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def manifest_path(self):
        return self.root / pack_manifest.MANIFEST_NAME

    def metadata_path(self):
        return self.root / 'python' / pack_manifest.METADATA_NAME


class WriteManifestTests(_TreeTestCase):
    def setUp(self):
        super().setUp()
        self.write('package.json',
                   b'{"name":"example-pkg","version":"1.2.3"}')
        self.write('python/llmtool/__init__.py', b'')

    def test_manifest_names_every_file_but_itself_with_its_digest(self):
        self.write('a.txt', b'alpha')
        self.write('sub/b.bin', b'beta\x00')
        digest = pack_manifest.write_manifest(self.root)
        self.assertEqual(len(digest), 64)
        manifest_bytes = self.manifest_path().read_bytes()
        entries = json.loads(manifest_bytes.decode('utf-8'))
        expected = []
        for relative in (
                'a.txt', 'package.json', 'python/llmtool/__init__.py',
                'sub/b.bin'):
            data = (self.root / relative).read_bytes()
            expected.append({
                'path': relative,
                'sha256': hashlib.sha256(data).hexdigest(),
                'size': len(data),
            })
        self.assertEqual(entries, expected)
        self.assertEqual(
            manifest_bytes,
            json.dumps(expected, sort_keys=True, separators=(',', ':'),
                       ensure_ascii=False).encode('utf-8'))
        self.assertEqual([entry['path'] for entry in entries],
                         ['a.txt', 'package.json',
                          'python/llmtool/__init__.py', 'sub/b.bin'])
        self.assertNotIn(pack_manifest.MANIFEST_NAME,
                         [entry['path'] for entry in entries])
        self.assertNotIn(pack_manifest.METADATA_RELATIVE_PATH,
                         [entry['path'] for entry in entries])

    def test_reported_digest_is_sha256_of_manifest_bytes_as_written(self):
        self.write('a.txt', b'alpha')
        digest = pack_manifest.write_manifest(self.root)
        self.assertEqual(
            digest, hashlib.sha256(self.manifest_path().read_bytes()).hexdigest())

    def test_second_run_writes_the_same_manifest_bytes(self):
        self.write('a.txt', b'alpha')
        first_digest = pack_manifest.write_manifest(self.root)
        first_bytes = self.manifest_path().read_bytes()
        second_digest = pack_manifest.write_manifest(self.root)
        self.assertEqual(second_digest, first_digest)
        self.assertEqual(self.manifest_path().read_bytes(), first_bytes)


class RefusalTests(_TreeTestCase):
    def test_link_is_refused_and_no_manifest_is_written(self):
        self.write('a.txt', b'alpha')
        outside = self.base / 'outside.txt'
        outside.write_bytes(b'outside')
        try:
            (self.root / 'link').symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks are unavailable')
        result = pack_manifest.write_manifest(self.root)
        self.assertEqual(result, m.ARTIFACT_MANIFEST_NOT_REGULAR)
        self.assertFalse(self.manifest_path().exists())
        self.assertFalse(self.metadata_path().exists())

    def test_refused_name_is_refused_and_no_manifest_is_written(self):
        if os.sep != '/':
            self.skipTest('the backslash-name case needs a POSIX file system')
        self.write('bad\\name', b'value')
        result = pack_manifest.write_manifest(self.root)
        self.assertEqual(result, m.ARTIFACT_MANIFEST_PATH_INVALID)
        self.assertFalse(self.manifest_path().exists())
        self.assertFalse(self.metadata_path().exists())


class PackageFileListTests(unittest.TestCase):
    def test_package_file_list_includes_the_manifest_name(self):
        package = json.loads((_NPM / 'package.json').read_text(encoding='utf-8'))
        self.assertIn(pack_manifest.MANIFEST_NAME, package['files'])


if __name__ == '__main__':
    unittest.main()
