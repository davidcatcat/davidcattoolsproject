"""Installed-artifact branch of require_fresh_source (A13.4, #3094).

Each test builds a small packed tree (package.json, python/llmtool/...,
artifact-manifest.json written by the real npm pack step) and install
metadata in a temporary directory, and points llmtool.__file__ at it.
"""

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import warnings

import llmtool.source_freshness as freshness
from llmtool.errors import LLMToolError


_PACK_MANIFEST = Path(__file__).resolve().parents[1] / 'npm' / 'pack_manifest.py'
_NAME = 'llmtool-fixture'
_VERSION = '1.2.3'


def _load_pack_manifest():
    spec = importlib.util.spec_from_file_location('_pack_manifest_3094', _PACK_MANIFEST)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pack_manifest = _load_pack_manifest()


def _snapshot(root):
    return {path.relative_to(root).as_posix(): path.read_bytes()
            for path in sorted(Path(root).rglob('*')) if path.is_file()}


class InstalledFreshnessTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        # <temp>/pkg/python/llmtool/__init__.py: parents[3] is <temp>, no Git there.
        self.root = Path(temp.name).resolve() / 'pkg'
        self.package_dir = self.root / 'python' / 'llmtool'
        self.package_dir.mkdir(parents=True)
        (self.package_dir / '__init__.py').write_text('VALUE = 1\n')
        (self.package_dir / 'entrypoint.py').write_text('VALUE = 2\n')
        (self.root / 'package.json').write_text(
            json.dumps({'name': _NAME, 'version': _VERSION}))
        self.digest = pack_manifest.write_manifest(str(self.root))
        self.assertEqual(len(self.digest), 64)
        (self.root / 'python' / freshness._METADATA_NAME).unlink()
        patcher = patch.object(freshness.llmtool, '__file__',
                               str(self.package_dir / '__init__.py'))
        patcher.start()
        self.addCleanup(patcher.stop)
        env = patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop('LLMTOOL_ALLOW_STALE_SOURCE', None)

    def _metadata(self, **updates):
        value = {'schema_version': 1, 'mode': 'installed', 'package_name': _NAME,
                 'package_version': _VERSION, 'artifact_digest': self.digest}
        value.update(updates)
        return {key: item for key, item in value.items() if item is not None}

    def _write_metadata(self, value, place=None):
        # Written after the manifest, as the install step does; it is unlisted.
        path = (place or self.package_dir) / freshness._METADATA_NAME
        path.write_text(json.dumps(value))
        return path

    def _refusal(self):
        """Run the gate expecting a refusal; return its code after checking the message."""
        with patch.object(freshness, 'source_freshness',
                          side_effect=AssertionError('source check must not run')):
            with self.assertRaises(LLMToolError) as caught:
                freshness.require_fresh_source()
        code = caught.exception.completion_code
        self.assertEqual(str(caught.exception), code)
        for value in (_NAME, _VERSION, self.digest, str(self.root)):
            self.assertNotIn(value, str(caught.exception))
        return code

    def test_source_checkout_without_metadata_is_checked_as_on_main(self):
        for status, expected in (('STALE', 'LLMTOOL_SOURCE_STALE'),
                                 ('UNAPPROVED', 'LLMTOOL_SOURCE_UNAPPROVED'),
                                 ('DIRTY', 'LLMTOOL_SOURCE_DIRTY'),
                                 ('UNKNOWN', 'LLMTOOL_SOURCE_UNKNOWN'),
                                 ('OTHER', 'LLMTOOL_SOURCE_UNKNOWN')):
            with self.subTest(status=status), \
                    patch.object(freshness, 'source_freshness', return_value=status):
                with self.assertRaises(LLMToolError) as caught:
                    freshness.require_fresh_source()
                self.assertEqual(caught.exception.completion_code, expected)
                self.assertEqual(str(caught.exception), expected)
        with patch.object(freshness, 'source_freshness', return_value='OK') as check:
            self.assertEqual(freshness.require_fresh_source(), 'OK')
        check.assert_called_once_with()

    def test_source_mode_metadata_keeps_the_source_check(self):
        (self.root / '.git').mkdir()
        self._write_metadata({'schema_version': 1, 'mode': 'source'})
        with patch.object(freshness, 'source_freshness', return_value='STALE') as check:
            with self.assertRaises(LLMToolError) as caught:
                freshness.require_fresh_source()
        check.assert_called_once_with()
        self.assertEqual(caught.exception.completion_code, 'LLMTOOL_SOURCE_STALE')

    def test_installed_and_verified_runs_without_writing(self):
        for place in (self.package_dir, self.package_dir.parent):
            with self.subTest(place=place.name):
                path = self._write_metadata(self._metadata(), place)
                self.addCleanup(path.unlink, missing_ok=True)
                before = _snapshot(self.root)
                with patch.object(freshness, 'source_freshness',
                                  side_effect=AssertionError('source check must not run')):
                    self.assertEqual(freshness.require_fresh_source(), 'FRESH')
                self.assertEqual(_snapshot(self.root), before)
                path.unlink()

    def _refusal_cases(self):
        def missing_fields():
            self._write_metadata(self._metadata(package_version=None, artifact_digest=None))

        def unreadable_metadata():
            (self.package_dir / freshness._METADATA_NAME).write_text('{')

        def git_directory():
            self._write_metadata(self._metadata())
            (self.root / '.git').mkdir()

        def changed_file():
            self._write_metadata(self._metadata())
            (self.package_dir / 'entrypoint.py').write_text('VALUE = 3\n')

        def missing_file():
            self._write_metadata(self._metadata())
            (self.package_dir / 'entrypoint.py').unlink()

        def other_recorded_digest():
            self._write_metadata(self._metadata(
                artifact_digest=hashlib.sha256(b'another manifest').hexdigest()))

        def no_manifest():
            self._write_metadata(self._metadata())
            (self.root / freshness._MANIFEST_NAME).unlink()

        def other_name():
            self._write_metadata(self._metadata(package_name='another-package'))

        def other_version():
            self._write_metadata(self._metadata(package_version='9.9.9'))

        return (
            ('metadata missing fields', missing_fields, 'LLMTOOL_ARTIFACT_METADATA_MISSING'),
            ('metadata unreadable', unreadable_metadata, 'LLMTOOL_ARTIFACT_METADATA_INVALID'),
            ('git directory', git_directory, 'LLMTOOL_ARTIFACT_METADATA_CONFLICT'),
            ('manifest file changed', changed_file, 'LLMTOOL_ARTIFACT_IDENTITY_MISMATCH'),
            ('manifest file missing', missing_file, 'LLMTOOL_ARTIFACT_IDENTITY_MISMATCH'),
            ('manifest digest not recorded', other_recorded_digest,
             'LLMTOOL_ARTIFACT_IDENTITY_MISMATCH'),
            ('manifest absent', no_manifest, 'LLMTOOL_ARTIFACT_IDENTITY_MISMATCH'),
            ('identity name', other_name, 'LLMTOOL_ARTIFACT_IDENTITY_MISMATCH'),
            ('identity version', other_version, 'LLMTOOL_ARTIFACT_IDENTITY_MISMATCH'),
        )

    def _fresh_case(self):
        """Reset the packed tree to its built state for the next case."""
        for path in (self.package_dir / freshness._METADATA_NAME, self.root / '.git'):
            if path.is_dir():
                path.rmdir()
            elif os.path.lexists(path):
                path.unlink()
        (self.package_dir / 'entrypoint.py').write_text('VALUE = 2\n')
        self.assertEqual(pack_manifest.write_manifest(str(self.root)), self.digest)

    def test_each_refusal_stops_with_its_fixed_code(self):
        for label, make, expected in self._refusal_cases():
            with self.subTest(case=label):
                self._fresh_case()
                make()
                before = _snapshot(self.root)
                self.assertEqual(self._refusal(), expected)
                self.assertEqual(_snapshot(self.root), before)

    def test_override_warns_and_returns_the_refusal_code(self):
        os.environ['LLMTOOL_ALLOW_STALE_SOURCE'] = '1'
        for label, make, expected in self._refusal_cases():
            with self.subTest(case=label):
                self._fresh_case()
                make()
                with patch.object(freshness, 'source_freshness',
                                  side_effect=AssertionError('source check must not run')), \
                        warnings.catch_warnings(record=True) as caught:
                    warnings.simplefilter('always')
                    self.assertEqual(freshness.require_fresh_source(), expected)
                self.assertEqual([str(item.message) for item in caught],
                                 [f'{expected}: source freshness check overridden'])
                self.assertEqual([item.category for item in caught], [RuntimeWarning])


if __name__ == '__main__':
    unittest.main()
