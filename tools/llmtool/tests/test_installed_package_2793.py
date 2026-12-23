"""Tests for installed_package (A13, #2793).

Every test builds a small packed tree in a temporary folder and points
llmtool.__file__ at it; the installed package of the machine is never changed.
"""

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import llmtool
from llmtool import installed_package as ip
from llmtool import source_freshness
from llmtool.errors import LLMToolError


_TOOLS = Path(__file__).resolve().parents[1]
_PACK_MANIFEST = _TOOLS / 'npm' / 'pack_manifest.py'
_NAME = 'installed-package-fixture'
_VERSION = '1.2.3'
_SKILL_PATH = 'python/llmtool/skills/example/SKILL.md'
_SKILL_BYTES = b'synthetic role card body\n'


def _load_pack_manifest():
    spec = importlib.util.spec_from_file_location(
        '_pack_manifest_installed_package_2793', _PACK_MANIFEST
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pack_manifest = _load_pack_manifest()


def _snapshot(root):
    """Every path under ``root`` with its type, mode and file bytes."""
    found = {}
    for path in sorted(Path(root).rglob('*')):
        info = os.lstat(path)
        content = (
            path.read_bytes()
            if path.is_file() and not path.is_symlink()
            else None
        )
        found[path.relative_to(root).as_posix()] = (info.st_mode, content)
    return found


class InstalledPackageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()

    def _make_packed_tree(self, label='tree'):
        tree = self.base / label
        package = tree / 'python' / 'llmtool'
        skill = tree / _SKILL_PATH
        skill.parent.mkdir(parents=True)
        (package / '__init__.py').write_text('VALUE = 1\n', encoding='utf-8')
        skill.write_bytes(_SKILL_BYTES)
        (tree / 'package.json').write_text(
            json.dumps({'name': _NAME, 'version': _VERSION}), encoding='utf-8'
        )
        digest = pack_manifest.write_manifest(str(tree))
        self.assertEqual(type(digest), str)
        self.assertEqual(len(digest), 64)
        return tree, digest

    def _use_tree(self, tree):
        return patch.object(
            llmtool,
            '__file__',
            str(tree / 'python' / 'llmtool' / '__init__.py'),
        )

    def _fresh_package(self, label='tree'):
        tree, digest = self._make_packed_tree(label)
        with self._use_tree(tree):
            package = ip.installed_package()
        self.assertIsInstance(package, ip.InstalledPackage)
        return tree, digest, package

    def _refusal(self, code, call):
        with self.assertRaises(LLMToolError) as caught:
            call()
        self.assertEqual(caught.exception.completion_code, code)
        self.assertEqual(str(caught.exception), code)
        for forbidden in (str(self.base), 'SKILL.md', 'package.json'):
            self.assertNotIn(forbidden, str(caught.exception))
        return caught.exception

    def test_source_checkout_answers_none(self):
        source_package = self.base / 'repo' / 'tools' / 'llmtool' / 'llmtool'
        source_package.mkdir(parents=True)
        (source_package / '__init__.py').write_text('VALUE = 1\n')
        with patch.object(
            llmtool, '__file__', str(source_package / '__init__.py')
        ):
            self.assertIsNone(source_freshness.install_state())
            self.assertIsNone(ip.installed_package())

    def test_verified_packed_tree_gives_folder_name_version_and_digest(self):
        tree, digest = self._make_packed_tree()
        with self._use_tree(tree):
            self.assertEqual(source_freshness.install_state(), 'FRESH')
            package = ip.installed_package()
        self.assertEqual(
            (package.folder, package.name, package.version, package.manifest_digest),
            (tree, _NAME, _VERSION, digest),
        )
        self.assertEqual(
            package.manifest_digest,
            hashlib.sha256((tree / 'artifact-manifest.json').read_bytes()).hexdigest(),
        )

    def test_damaged_copy_refuses_with_install_state_code(self):
        tree, _digest = self._make_packed_tree()
        (tree / _SKILL_PATH).write_bytes(b'changed\n')
        with self._use_tree(tree):
            state = source_freshness.install_state()
            self.assertTrue(
                type(state) is str and state.startswith('LLMTOOL_ARTIFACT_'),
                state,
            )
            self.assertNotEqual(state, 'FRESH')
            self.assertIsNotNone(state)
            self._refusal(state, ip.installed_package)

    def test_every_other_install_state_answer_refuses_with_its_code(self):
        with patch.object(
            source_freshness,
            'install_state',
            return_value='LLMTOOL_ARTIFACT_IDENTITY_MISMATCH',
        ):
            self._refusal(
                'LLMTOOL_ARTIFACT_IDENTITY_MISMATCH', ip.installed_package
            )
        with patch.object(source_freshness, 'install_state', return_value='UNKNOWN'):
            self._refusal(
                ip.LLMTOOL_ARTIFACT_FRESHNESS_UNKNOWN, ip.installed_package
            )

    def test_good_listed_file_is_returned(self):
        tree, _digest, package = self._fresh_package()
        with self._use_tree(tree):
            data = ip.read_packed_file(package, _SKILL_PATH, len(_SKILL_BYTES))
        self.assertEqual(data, _SKILL_BYTES)

    def test_unlisted_path_is_refused(self):
        tree, _digest, package = self._fresh_package()
        (tree / 'python' / 'unlisted.txt').write_bytes(b'extra')
        with self._use_tree(tree):
            self._refusal(
                ip.PACKED_FILE_UNLISTED,
                lambda: ip.read_packed_file(
                    package, 'python/unlisted.txt', 1024
                ),
            )

    def test_missing_listed_file_is_refused(self):
        tree, _digest, package = self._fresh_package()
        (tree / _SKILL_PATH).unlink()
        self._refusal(
            ip.PACKED_FILE_MISSING,
            lambda: ip.read_packed_file(package, _SKILL_PATH, 1024),
        )

    def test_linked_listed_file_is_refused(self):
        tree, _digest, package = self._fresh_package()
        outside = self.base / 'outside.txt'
        outside.write_bytes(b'synthetic outside bytes')
        target = tree / _SKILL_PATH
        target.unlink()
        target.symlink_to(outside)
        self._refusal(
            ip.PACKED_FILE_LINK,
            lambda: ip.read_packed_file(package, _SKILL_PATH, 1024),
        )

    def test_file_over_the_size_limit_is_refused(self):
        tree, _digest, package = self._fresh_package()
        self._refusal(
            ip.PACKED_FILE_TOO_LARGE,
            lambda: ip.read_packed_file(package, _SKILL_PATH, len(_SKILL_BYTES) - 1),
        )

    def test_content_changed_after_first_answer_is_refused(self):
        tree, _digest, package = self._fresh_package()
        (tree / _SKILL_PATH).write_bytes(b'X' * len(_SKILL_BYTES))
        self._refusal(
            ip.PACKED_FILE_CHANGED,
            lambda: ip.read_packed_file(package, _SKILL_PATH, 1024),
        )

    def test_manifest_changed_after_first_answer_is_refused(self):
        tree, _digest, package = self._fresh_package()
        manifest = tree / 'artifact-manifest.json'
        manifest.write_bytes(manifest.read_bytes() + b' ')
        self._refusal(
            ip.PACKED_FILE_CHANGED,
            lambda: ip.read_packed_file(package, _SKILL_PATH, 1024),
        )

    def test_module_reads_only_starts_no_program_uses_no_network_and_writes_nothing(self):
        tree, _digest, package = self._fresh_package()
        before = _snapshot(self.base)
        with self._use_tree(tree), \
                patch('subprocess.run', side_effect=AssertionError('program started')), \
                patch('subprocess.Popen', side_effect=AssertionError('program started')), \
                patch('socket.socket', side_effect=AssertionError('network used')):
            self.assertEqual(ip.installed_package().manifest_digest,
                             package.manifest_digest)
            self.assertEqual(
                ip.read_packed_file(package, _SKILL_PATH, len(_SKILL_BYTES)),
                _SKILL_BYTES,
            )
        self.assertEqual(_snapshot(self.base), before)


if __name__ == '__main__':
    unittest.main()
