"""Tests for tools/llmtool/npm/release_preflight.py.

Every package folder is synthetic and made in a temporary directory. Each
manifest and install metadata file is written by the real
``tools/llmtool/npm/pack_manifest.py`` helper.
"""

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

_NPM = Path(__file__).resolve().parents[1] / 'npm'
if str(_NPM) not in sys.path:
    sys.path.insert(0, str(_NPM))

import pack_manifest  # noqa: E402
import release_preflight  # noqa: E402


def _snapshot(root):
    entries = {}
    for directory, directory_names, file_names in os.walk(
            root, followlinks=False):
        base = os.path.relpath(directory, root)
        prefix = '' if base == '.' else base.replace(os.sep, '/') + '/'
        for name in directory_names:
            relative = prefix + name
            full_path = os.path.join(directory, name)
            if os.path.islink(full_path):
                entries[relative] = ('link', os.readlink(full_path))
            else:
                entries[relative] = ('dir',)
        for name in file_names:
            relative = prefix + name
            full_path = os.path.join(directory, name)
            if os.path.islink(full_path):
                entries[relative] = ('link', os.readlink(full_path))
            else:
                entries[relative] = ('file', Path(full_path).read_bytes())
    return entries


class _PackageTestCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(os.path.realpath(temporary.name))
        self.root = self.base / 'package'
        self.root.mkdir()
        self.write('package.json', json.dumps({
            'name': 'example-package',
            'version': '1.2.3',
            'license': 'MIT',
        }).encode('utf-8'))
        self.write('LICENSE', b'Example synthetic licence text.\n')
        self.write('python/llmtool/__init__.py', b'VALUE = 1\n')
        self.write(
            'python/_vendor/yaml/LICENSE',
            b'Example synthetic PyYAML licence text.\n',
        )
        self.write_manifest()

    def write(self, relative, data=b'x'):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def write_manifest(self):
        result = pack_manifest.write_manifest(str(self.root))
        self.assertEqual(len(result), 64)
        return result

    def package_data(self):
        return json.loads((self.root / 'package.json').read_text(
            encoding='utf-8'))

    def write_package(self, data):
        self.write('package.json', json.dumps(data).encode('utf-8'))
        self.write_manifest()

    def metadata_path(self):
        return self.root / 'python' / pack_manifest.METADATA_NAME

    def metadata_data(self):
        return json.loads(self.metadata_path().read_text(encoding='utf-8'))

    def write_metadata(self, data):
        self.metadata_path().write_text(json.dumps(data), encoding='utf-8')

    def run_preflight(self, root=None):
        out = io.StringIO()
        with redirect_stdout(out):
            code = release_preflight.main([str(root or self.root)])
        return code, out.getvalue().splitlines()

    def assertFinding(self, expected):
        code, lines = self.run_preflight()
        self.assertEqual(code, 1)
        self.assertIn(expected, lines)
        return lines


class CompletePackageTests(_PackageTestCase):
    def test_complete_folder_prints_no_finding_and_exits_zero(self):
        code, lines = self.run_preflight()
        self.assertEqual(code, 0)
        self.assertEqual(lines, [release_preflight.NO_FINDINGS])

    def test_run_changes_no_file(self):
        before = _snapshot(self.root)
        code, _lines = self.run_preflight()
        self.assertEqual(code, 0)
        self.assertEqual(_snapshot(self.root), before)


class FindingTests(_PackageTestCase):
    def test_missing_package_json(self):
        (self.root / 'package.json').unlink()
        self.assertFinding(release_preflight.PACKAGE_JSON_MISSING)

    def test_unreadable_package_json(self):
        self.write('package.json', b'{not json')
        self.assertFinding(release_preflight.PACKAGE_JSON_UNREADABLE)

    def test_placeholder_name(self):
        data = self.package_data()
        data['name'] = 'llmtool-placeholder'
        self.write_package(data)
        self.assertFinding(release_preflight.NAME_PLACEHOLDER)

    def test_placeholder_version(self):
        data = self.package_data()
        data['version'] = '0.0.0-placeholder'
        self.write_package(data)
        self.assertFinding(release_preflight.VERSION_PLACEHOLDER)

    def test_invalid_name(self):
        data = self.package_data()
        data['name'] = 'Example-Package'
        self.write_package(data)
        self.assertFinding(release_preflight.NAME_INVALID)

    def test_invalid_version(self):
        data = self.package_data()
        data['version'] = '1.2'
        self.write_package(data)
        self.assertFinding(release_preflight.VERSION_INVALID)

    def test_private_true(self):
        data = self.package_data()
        data['private'] = True
        self.write_package(data)
        self.assertFinding(release_preflight.PRIVATE_TRUE)

    def test_missing_license_entry(self):
        data = self.package_data()
        data.pop('license')
        self.write_package(data)
        self.assertFinding(release_preflight.LICENSE_MISSING)

    def test_missing_license_text_at_folder_top(self):
        (self.root / 'LICENSE').unlink()
        self.write_manifest()
        self.assertFinding(release_preflight.LICENSE_TEXT_MISSING)

    def test_missing_pyyaml_license_text(self):
        (self.root / 'python' / '_vendor' / 'yaml' / 'LICENSE').unlink()
        self.write_manifest()
        self.assertFinding(release_preflight.PYYAML_LICENSE_MISSING)

    def test_link_inside_folder_is_reported_and_not_followed(self):
        outside = self.base / 'outside'
        outside.mkdir()
        (outside / 'secret.txt').write_text('outside content\n',
                                            encoding='utf-8')
        try:
            (self.root / 'linked_dir').symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks are unavailable')
        code, lines = self.run_preflight()
        self.assertEqual(code, 1)
        self.assertIn(release_preflight.LINK_INSIDE, lines)
        self.assertNotIn(release_preflight.MANIFEST_FILE_UNLISTED, lines)
        output = '\n'.join(lines)
        self.assertNotIn(str(outside), output)
        self.assertNotIn('outside content', output)

    def test_missing_manifest(self):
        (self.root / pack_manifest.MANIFEST_NAME).unlink()
        self.assertFinding(release_preflight.MANIFEST_MISSING)

    def test_listed_file_missing(self):
        (self.root / 'python' / 'llmtool' / '__init__.py').unlink()
        self.assertFinding(release_preflight.MANIFEST_FILE_MISSING)

    def test_listed_file_changed(self):
        self.write('python/llmtool/__init__.py', b'VALUE = 2\n')
        self.assertFinding(release_preflight.MANIFEST_FILE_CHANGED)

    def test_unlisted_file_in_folder(self):
        self.write('extra.txt', b'extra\n')
        self.assertFinding(release_preflight.MANIFEST_FILE_UNLISTED)

    def test_missing_install_metadata(self):
        self.metadata_path().unlink()
        self.assertFinding(release_preflight.INSTALL_METADATA_MISSING)

    def test_install_metadata_name_mismatch(self):
        data = self.metadata_data()
        data['package_name'] = 'other-package'
        self.write_metadata(data)
        self.assertFinding(
            release_preflight.INSTALL_METADATA_NAME_MISMATCH)

    def test_install_metadata_version_mismatch(self):
        data = self.metadata_data()
        data['package_version'] = '9.9.9'
        self.write_metadata(data)
        self.assertFinding(
            release_preflight.INSTALL_METADATA_VERSION_MISMATCH)

    def test_install_metadata_digest_mismatch(self):
        data = self.metadata_data()
        data['artifact_digest'] = '0' * 64
        self.write_metadata(data)
        self.assertFinding(
            release_preflight.INSTALL_METADATA_DIGEST_MISMATCH)


class PresentPackageJsonTests(_PackageTestCase):
    def test_present_package_json_shows_placeholder_findings_together(self):
        root = self.base / 'present'
        root.mkdir()
        (root / 'package.json').write_bytes(
            (_NPM / 'package.json').read_bytes())
        (root / 'LICENSE').write_text(
            'Example synthetic licence text.\n', encoding='utf-8')
        (root / 'python' / 'llmtool').mkdir(parents=True)
        (root / 'python' / 'llmtool' / '__init__.py').write_text(
            'VALUE = 1\n', encoding='utf-8')
        (root / 'python' / '_vendor' / 'yaml').mkdir(parents=True)
        (root / 'python' / '_vendor' / 'yaml' / 'LICENSE').write_text(
            'Example synthetic PyYAML licence text.\n', encoding='utf-8')
        self.assertEqual(
            len(pack_manifest.write_manifest(str(root))), 64)

        code, lines = self.run_preflight(root)
        self.assertEqual(code, 1)
        self.assertIn(release_preflight.NAME_PLACEHOLDER, lines)
        self.assertIn(release_preflight.VERSION_PLACEHOLDER, lines)
        self.assertIn(release_preflight.PRIVATE_TRUE, lines)


if __name__ == '__main__':
    unittest.main()
