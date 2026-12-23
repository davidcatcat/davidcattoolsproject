"""Tests for packaged_session_bind (#2793).

Covers source checkout and no-project non-applicability, input validation,
package/script integrity refusals, and recorded subprocess starts against a
small made-up packed tree in a temporary folder. All values are synthetic; no
credential-shaped data is used.
"""

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import llmtool
from llmtool import packaged_session_bind as psb


_TOOLS = Path(__file__).resolve().parents[1]
_PACK_MANIFEST = _TOOLS / 'npm' / 'pack_manifest.py'
_LIFECYCLE_REL = 'python/llmtool/scripts/d6_worktree_lifecycle.py'
_NAME = 'packaged-session-bind-fixture'
_VERSION = '1.2.3'
_SCRIPT_BYTES = b'print("synthetic lifecycle placeholder")\n'
_PROJECT = 'example-project'
_TASK_ID = 'task-fixture-1'
_SESSION_ID = 'ses_synthetic_123'


def _load_pack_manifest():
    spec = importlib.util.spec_from_file_location(
        '_pack_manifest_packaged_session_bind_2793', _PACK_MANIFEST
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pack_manifest = _load_pack_manifest()


class PackagedSessionBindTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()

    def _make_packed_tree(self, script_bytes=_SCRIPT_BYTES, *, include_script=True):
        tree = self.base / 'tree'
        package = tree / 'python' / 'llmtool'
        package.mkdir(parents=True)
        (package / '__init__.py').write_text('VALUE = 1\n', encoding='utf-8')
        if include_script:
            script = tree / _LIFECYCLE_REL
            script.parent.mkdir(parents=True, exist_ok=True)
            script.write_bytes(script_bytes)
        (tree / 'package.json').write_text(
            json.dumps({'name': _NAME, 'version': _VERSION}), encoding='utf-8'
        )
        pack_manifest.write_manifest(str(tree))
        return tree

    def _use_tree(self, tree):
        return patch.object(
            llmtool,
            '__file__',
            str(tree / 'python' / 'llmtool' / '__init__.py'),
        )

    def test_source_checkout_returns_none_without_starting_script(self):
        source_package = self.base / 'repo' / 'tools' / 'llmtool' / 'llmtool'
        source_package.mkdir(parents=True)
        (source_package / '__init__.py').write_text('VALUE = 1\n', encoding='utf-8')
        with patch.object(llmtool, '__file__', str(source_package / '__init__.py')), \
                patch('llmtool.packaged_session_bind.subprocess.run') as run:
            answer = psb.bind_session(_PROJECT, _TASK_ID, _SESSION_ID)
        self.assertIsNone(answer)
        run.assert_not_called()

    def test_no_project_returns_none_without_starting_script(self):
        tree = self._make_packed_tree()
        with self._use_tree(tree), \
                patch('llmtool.packaged_session_bind.subprocess.run') as run:
            answer = psb.bind_session(None, _TASK_ID, _SESSION_ID)
        self.assertIsNone(answer)
        run.assert_not_called()

    def test_invalid_inputs_refused_before_any_start(self):
        tree = self._make_packed_tree()
        bad_values = (
            '',
            '-leading-dash',
            'has space',
            'has\ttab',
            'has\nnewline',
            'has\x00nul',
            'has\x7fdel',
            'has\u00a0nbsp',
            123,
        )
        with self._use_tree(tree), \
                patch('llmtool.packaged_session_bind.subprocess.run') as run:
            for bad in bad_values:
                with self.subTest(field='project_key', value=bad):
                    self.assertEqual(
                        psb.bind_session(bad, _TASK_ID, _SESSION_ID),
                        psb.D6_BIND_NATIVE_SESSION_INPUT_INVALID,
                    )
                with self.subTest(field='task_id', value=bad):
                    self.assertEqual(
                        psb.bind_session(_PROJECT, bad, _SESSION_ID),
                        psb.D6_BIND_NATIVE_SESSION_INPUT_INVALID,
                    )
                with self.subTest(field='session_id', value=bad):
                    self.assertEqual(
                        psb.bind_session(_PROJECT, _TASK_ID, bad),
                        psb.D6_BIND_NATIVE_SESSION_INPUT_INVALID,
                    )
            for missing in (None, ''):
                with self.subTest(field='task_id', value=missing):
                    self.assertEqual(
                        psb.bind_session(_PROJECT, missing, _SESSION_ID),
                        psb.D6_BIND_NATIVE_SESSION_INPUT_INVALID,
                    )
                with self.subTest(field='session_id', value=missing):
                    self.assertEqual(
                        psb.bind_session(_PROJECT, _TASK_ID, missing),
                        psb.D6_BIND_NATIVE_SESSION_INPUT_INVALID,
                    )
        run.assert_not_called()

    def test_package_in_doubt_is_never_started(self):
        tree = self._make_packed_tree()
        (tree / 'python' / 'llmtool' / '__init__.py').write_text(
            'VALUE = 2\n', encoding='utf-8'
        )
        with self._use_tree(tree), \
                patch('llmtool.packaged_session_bind.subprocess.run') as run:
            answer = psb.bind_session(_PROJECT, _TASK_ID, _SESSION_ID)
        self.assertEqual(answer, psb.D6_BIND_NATIVE_SESSION_HELPER_UNTRUSTED)
        run.assert_not_called()

    def test_missing_script_is_never_started(self):
        tree = self._make_packed_tree(include_script=False)
        with self._use_tree(tree), \
                patch('llmtool.packaged_session_bind.subprocess.run') as run:
            answer = psb.bind_session(_PROJECT, _TASK_ID, _SESSION_ID)
        self.assertEqual(answer, psb.D6_BIND_NATIVE_SESSION_HELPER_UNTRUSTED)
        run.assert_not_called()

    def test_changed_script_is_never_started(self):
        tree = self._make_packed_tree()
        script = tree / _LIFECYCLE_REL
        script.write_bytes(b'print("tampered")\n')
        with self._use_tree(tree), \
                patch('llmtool.packaged_session_bind.subprocess.run') as run:
            answer = psb.bind_session(_PROJECT, _TASK_ID, _SESSION_ID)
        self.assertEqual(answer, psb.D6_BIND_NATIVE_SESSION_HELPER_UNTRUSTED)
        run.assert_not_called()

    def test_linked_script_is_never_started(self):
        tree = self._make_packed_tree()
        outside = self.base / 'outside.py'
        outside.write_bytes(_SCRIPT_BYTES)
        script = tree / _LIFECYCLE_REL
        script.unlink()
        script.symlink_to(outside)
        with self._use_tree(tree), \
                patch('llmtool.packaged_session_bind.subprocess.run') as run:
            answer = psb.bind_session(_PROJECT, _TASK_ID, _SESSION_ID)
        self.assertEqual(answer, psb.D6_BIND_NATIVE_SESSION_HELPER_UNTRUSTED)
        run.assert_not_called()

    def test_non_utf8_script_is_never_started(self):
        tree = self._make_packed_tree(script_bytes=b'\xff\xfe\xfd')
        with self._use_tree(tree), \
                patch('llmtool.packaged_session_bind.subprocess.run') as run:
            answer = psb.bind_session(_PROJECT, _TASK_ID, _SESSION_ID)
        self.assertEqual(answer, psb.D6_BIND_NATIVE_SESSION_HELPER_UNTRUSTED)
        run.assert_not_called()

    def test_verified_package_runs_packed_script_and_returns_bound(self):
        tree = self._make_packed_tree()
        recorded = []

        def fake_run(argv, **kwargs):
            recorded.append((argv, kwargs))
            return subprocess.CompletedProcess(argv, 0, b'D6_NATIVE_SESSION_BOUND\n', b'')

        with self._use_tree(tree), \
                patch('llmtool.packaged_session_bind.subprocess.run', side_effect=fake_run):
            answer = psb.bind_session(_PROJECT, _TASK_ID, _SESSION_ID)

        self.assertEqual(answer, psb.BOUND)
        self.assertEqual(len(recorded), 1)
        argv, kwargs = recorded[0]
        self.assertEqual(
            argv,
            [
                sys.executable,
                '-B',
                '-I',
                str(tree / _LIFECYCLE_REL),
                '--project',
                _PROJECT,
                '--bind-native-session-task-id',
                _TASK_ID,
                '--native-session-id',
                _SESSION_ID,
            ],
        )
        self.assertEqual(kwargs['cwd'], tree)
        self.assertIs(kwargs['stdin'], subprocess.DEVNULL)
        self.assertEqual(kwargs['stdout'], subprocess.PIPE)
        self.assertEqual(kwargs['stderr'], subprocess.PIPE)
        self.assertIs(kwargs['check'], False)
        self.assertEqual(kwargs['timeout'], 120)
        self.assertEqual(
            kwargs['env'],
            {
                'PATH': '/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin',
                'HOME': os.path.expanduser('~'),
                'LC_ALL': 'C',
                'LANG': 'C',
                'GIT_CONFIG_NOSYSTEM': '1',
                'GIT_CONFIG_GLOBAL': os.devnull,
                'GIT_ATTR_NOSYSTEM': '1',
                'GIT_OPTIONAL_LOCKS': '0',
                'GIT_NO_LAZY_FETCH': '1',
                'GIT_TERMINAL_PROMPT': '0',
            },
        )

    def test_script_rejection_code_is_returned_without_output_or_path(self):
        tree = self._make_packed_tree()
        stderr = (
            b'noise /secret/path\n'
            b'STOP: D6 lifecycle rejected (D6_BIND_NATIVE_SESSION_ALREADY_SET)\n'
        )
        with self._use_tree(tree), \
                patch(
                    'llmtool.packaged_session_bind.subprocess.run',
                    return_value=subprocess.CompletedProcess([], 1, b'', stderr),
                ):
            answer = psb.bind_session(_PROJECT, _TASK_ID, _SESSION_ID)
        self.assertEqual(answer, 'D6_BIND_NATIVE_SESSION_ALREADY_SET')

    def test_unclassified_script_failure_returns_fixed_refused_code(self):
        tree = self._make_packed_tree()
        with self._use_tree(tree), \
                patch(
                    'llmtool.packaged_session_bind.subprocess.run',
                    return_value=subprocess.CompletedProcess(
                        [], 1, b'stdout /path', b'unexpected stderr /other/path\n'
                    ),
                ):
            answer = psb.bind_session(_PROJECT, _TASK_ID, _SESSION_ID)
        self.assertEqual(answer, psb.D6_BIND_NATIVE_SESSION_REFUSED)

    def test_start_error_or_timeout_returns_unavailable(self):
        tree = self._make_packed_tree()
        for exc in (OSError('cannot start'), subprocess.TimeoutExpired(['python'], 120)):
            with self.subTest(exc=type(exc).__name__), \
                    self._use_tree(tree), \
                    patch('llmtool.packaged_session_bind.subprocess.run', side_effect=exc):
                answer = psb.bind_session(_PROJECT, _TASK_ID, _SESSION_ID)
            self.assertEqual(answer, psb.D6_BIND_NATIVE_SESSION_HELPER_UNAVAILABLE)


if __name__ == '__main__':
    unittest.main()
