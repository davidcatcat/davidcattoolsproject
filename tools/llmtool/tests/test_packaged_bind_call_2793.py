"""Tests for packaged_session_bind wiring in task_submission_cli (#2793).

Covers project worktrees in a verified installed copy (bound session, fixed
refusal code without fallback, single retry on helper unavailable) and when
packaged_session_bind does not apply (source checkout), plus own-repository
worktrees never asking packaged_session_bind. All values are synthetic; no
credential-shaped data is used.
"""

import dataclasses
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import llmtool
from llmtool import opencode_direct_developer
from llmtool import packaged_session_bind as psb
from llmtool import task_completion
from llmtool import task_submission_cli as submission_cli


_TOOLS = Path(__file__).resolve().parents[1]
_PACK_MANIFEST = _TOOLS / 'npm' / 'pack_manifest.py'
_PACKED_LIFECYCLE_REL = 'python/llmtool/scripts/d6_worktree_lifecycle.py'
_CHECKOUT_LIFECYCLE_REL = 'tools/llmtool/scripts/d6_worktree_lifecycle.py'
_NAME = 'packaged-bind-call-fixture'
_VERSION = '1.2.3'
_SCRIPT_BYTES = b'print("synthetic lifecycle placeholder")\n'
_PROJECT = 'example-project'
_TASK_ID = 'executor-d6'
_OPENCODE_SESSION = 'ses_synthetic123'


def _load_pack_manifest():
    spec = importlib.util.spec_from_file_location(
        '_pack_manifest_packaged_bind_call_2793', _PACK_MANIFEST
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pack_manifest = _load_pack_manifest()


@dataclasses.dataclass
class _ProjectRegistration:
    task_id: str = _TASK_ID
    common_dir: str = '/repo/.git'
    root: str = '/registered/root'
    branch: str = 'task-branch'
    trusted_agent_id: str = 'opencode-developer'
    session_ref: str = 'session-ref'
    native_session_id: str = None
    source_sha: str = 'd' * 40
    result_sha: str = 'd' * 40
    env2_approved_tooling_sha: str = None
    env2_pass_marker: str = None
    project_id: str = _PROJECT


@dataclasses.dataclass
class _OwnRegistration:
    task_id: str = _TASK_ID
    common_dir: str = '/repo/.git'
    root: str = '/registered/root'
    branch: str = 'task-branch'
    trusted_agent_id: str = 'opencode-developer'
    session_ref: str = 'session-ref'
    native_session_id: str = None
    source_sha: str = 'd' * 40
    result_sha: str = 'd' * 40
    env2_approved_tooling_sha: str = None
    env2_pass_marker: str = None


def _make_opencode_developer(session=_OPENCODE_SESSION):
    return {
        'provider_profile': 'opencode',
        'state': 'DEVELOPER_RESPONDED',
        'usage': None,
        'execution': {
            'status': 'SUCCEEDED',
            'native_session_id': session,
            'process_exit_code': 0,
            'stdout_sha256': '0' * 64,
            'elapsed_ms': 100,
            'cleanup_status': 'CONFIRMED',
            'usage_source': 'UNKNOWN',
            'source_bytes': 100,
            'source_file_count': 1,
            'source_manifest_sha256': '1' * 64,
        },
        'direct_result_callback': {
            'evidence': {
                'executor_native_session_id': None,
                'executor_native_session': 'UNKNOWN',
            }
        },
    }


def _make_completion():
    return {
        'evidence': {
            'executor_native_session_id': None,
            'executor_native_session': 'UNKNOWN',
        }
    }


class PackagedBindCallTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()

    def _make_packed_tree(self):
        tree = self.base / 'tree'
        package = tree / 'python' / 'llmtool'
        package.mkdir(parents=True)
        (package / '__init__.py').write_text('VALUE = 1\n', encoding='utf-8')
        script = tree / _PACKED_LIFECYCLE_REL
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_bytes(_SCRIPT_BYTES)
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

    def test_project_worktree_installed_copy_binds_session_without_checkout_fallback(self):
        tree = self._make_packed_tree()
        registration = _ProjectRegistration()
        developer = _make_opencode_developer()
        completion = _make_completion()
        recorded = []

        def fake_packed_run(argv, **kwargs):
            recorded.append(argv)
            return subprocess.CompletedProcess(argv, 0, b'D6_NATIVE_SESSION_BOUND\n', b'')

        def fake_read(_task_id, _common_dir):
            return dataclasses.replace(registration, native_session_id=_OPENCODE_SESSION)

        with self._use_tree(tree), \
                patch('llmtool.packaged_session_bind.subprocess.run', side_effect=fake_packed_run), \
                patch.object(submission_cli, '_bind_lifecycle_source') as checkout_source, \
                patch.object(task_completion, 'read_d6_registration', side_effect=fake_read):
            bound = submission_cli._bind_direct_native_session(
                registration, developer, completion, opencode_direct_developer._SESSION
            )

        self.assertTrue(bound)
        checkout_source.assert_not_called()
        self.assertEqual(len(recorded), 1)
        self.assertEqual(
            recorded[0],
            [
                sys.executable,
                '-B',
                '-I',
                str(tree / _PACKED_LIFECYCLE_REL),
                '--project',
                _PROJECT,
                '--bind-native-session-task-id',
                _TASK_ID,
                '--native-session-id',
                _OPENCODE_SESSION,
            ],
        )
        self.assertEqual(completion['evidence']['executor_native_session_id'], _OPENCODE_SESSION)
        self.assertEqual(completion['evidence']['executor_native_session'], 'VERIFIED')

    def test_project_worktree_installed_copy_returns_fixed_code_without_fallback(self):
        tree = self._make_packed_tree()
        registration = _ProjectRegistration()
        developer = _make_opencode_developer()
        completion = _make_completion()
        stderr = b'STOP: D6 lifecycle rejected (D6_BIND_NATIVE_SESSION_ALREADY_SET)\n'

        with self._use_tree(tree), \
                patch(
                    'llmtool.packaged_session_bind.subprocess.run',
                    return_value=subprocess.CompletedProcess([], 1, b'', stderr),
                ), \
                patch.object(submission_cli, '_bind_lifecycle_source') as checkout_source:
            answer = submission_cli._bind_codex_native_session(registration, _OPENCODE_SESSION)
            with self.assertRaises(submission_cli._D6SessionRefused) as raised:
                submission_cli._bind_direct_native_session(
                    registration, developer, completion, opencode_direct_developer._SESSION
                )

        self.assertEqual(answer, 'D6_BIND_NATIVE_SESSION_ALREADY_SET')
        self.assertEqual(raised.exception.code, 'D6_BIND_NATIVE_SESSION_ALREADY_SET')
        checkout_source.assert_not_called()

    def test_project_worktree_installed_copy_retries_once_on_helper_unavailable(self):
        tree = self._make_packed_tree()
        registration = _ProjectRegistration()
        developer = _make_opencode_developer()
        completion = _make_completion()
        attempts = []

        def fake_packed_run(argv, **kwargs):
            attempts.append(argv)
            if len(attempts) == 1:
                raise OSError('temporary start failure')
            return subprocess.CompletedProcess(argv, 0, b'D6_NATIVE_SESSION_BOUND\n', b'')

        def fake_read(_task_id, _common_dir):
            return dataclasses.replace(registration, native_session_id=_OPENCODE_SESSION)

        with self._use_tree(tree), \
                patch('llmtool.packaged_session_bind.subprocess.run', side_effect=fake_packed_run), \
                patch.object(submission_cli, '_bind_lifecycle_source') as checkout_source, \
                patch.object(task_completion, 'read_d6_registration', side_effect=fake_read):
            bound = submission_cli._bind_direct_native_session(
                registration, developer, completion, opencode_direct_developer._SESSION
            )

        self.assertTrue(bound)
        self.assertEqual(len(attempts), 2)
        checkout_source.assert_not_called()
        self.assertEqual(completion['evidence']['executor_native_session_id'], _OPENCODE_SESSION)
        self.assertEqual(completion['evidence']['executor_native_session'], 'VERIFIED')

    def test_project_worktree_source_checkout_uses_present_way_when_module_returns_none(self):
        source_package = self.base / 'repo' / 'tools' / 'llmtool' / 'llmtool'
        source_package.mkdir(parents=True)
        (source_package / '__init__.py').write_text('VALUE = 1\n', encoding='utf-8')
        dispatcher_root = self.base / 'dispatcher'
        dispatcher_root.mkdir()
        registration = _ProjectRegistration()
        recorded = []

        def fake_checkout_run(argv, **kwargs):
            recorded.append((argv, kwargs))
            return subprocess.CompletedProcess(argv, 0, b'', b'')

        with patch.object(llmtool, '__file__', str(source_package / '__init__.py')), \
                patch('llmtool.packaged_session_bind.bind_session', wraps=psb.bind_session) as bind_spy, \
                patch.object(
                    submission_cli,
                    '_bind_lifecycle_source',
                    return_value=(dispatcher_root, _SCRIPT_BYTES),
                ) as checkout_source, \
                patch.object(submission_cli.subprocess, 'run', side_effect=fake_checkout_run):
            answer = submission_cli._bind_codex_native_session(registration, _OPENCODE_SESSION)

        self.assertEqual(answer, 'BOUND')
        bind_spy.assert_called_once_with(_PROJECT, _TASK_ID, _OPENCODE_SESSION)
        checkout_source.assert_called_once_with(registration, _CHECKOUT_LIFECYCLE_REL)
        self.assertEqual(len(recorded), 1)
        argv, kwargs = recorded[0]
        self.assertEqual(
            argv,
            [
                sys.executable,
                '-B',
                '-I',
                str(dispatcher_root / _CHECKOUT_LIFECYCLE_REL),
                '--project',
                _PROJECT,
                '--bind-native-session-task-id',
                _TASK_ID,
                '--native-session-id',
                _OPENCODE_SESSION,
            ],
        )
        self.assertEqual(kwargs['cwd'], dispatcher_root)

    def test_own_worktree_never_asks_packaged_session_bind(self):
        dispatcher_root = self.base / 'dispatcher'
        dispatcher_root.mkdir()
        registration = _OwnRegistration()
        recorded = []

        def fake_checkout_run(argv, **kwargs):
            recorded.append(argv)
            return subprocess.CompletedProcess(argv, 0, b'', b'')

        with patch.object(submission_cli.packaged_session_bind, 'bind_session') as bind_mock, \
                patch.object(
                    submission_cli,
                    '_bind_lifecycle_source',
                    return_value=(dispatcher_root, _SCRIPT_BYTES),
                ) as checkout_source, \
                patch.object(submission_cli.subprocess, 'run', side_effect=fake_checkout_run):
            answer = submission_cli._bind_codex_native_session(registration, _OPENCODE_SESSION)

        self.assertEqual(answer, 'BOUND')
        bind_mock.assert_not_called()
        checkout_source.assert_called_once_with(registration, _CHECKOUT_LIFECYCLE_REL)
        self.assertEqual(len(recorded), 1)
        self.assertEqual(
            recorded[0],
            [
                sys.executable,
                '-B',
                '-I',
                str(dispatcher_root / _CHECKOUT_LIFECYCLE_REL),
                '--bind-native-session-task-id',
                _TASK_ID,
                '--native-session-id',
                _OPENCODE_SESSION,
            ],
        )

    def test_input_and_project_checks_run_before_packaged_session_bind(self):
        with patch.object(submission_cli.packaged_session_bind, 'bind_session') as bind_mock:
            self.assertEqual(
                submission_cli._bind_codex_native_session(_ProjectRegistration(), ''),
                'D6_BIND_NATIVE_SESSION_INPUT_INVALID',
            )
            self.assertEqual(
                submission_cli._bind_codex_native_session(_ProjectRegistration(), None),
                'D6_BIND_NATIVE_SESSION_INPUT_INVALID',
            )
            self.assertEqual(
                submission_cli._bind_codex_native_session(
                    _ProjectRegistration(project_id='-bad'), _OPENCODE_SESSION
                ),
                submission_cli.D6_PROJECT_RECORD_INVALID,
            )
            self.assertEqual(
                submission_cli._bind_codex_native_session(
                    _ProjectRegistration(project_id='bad space'), _OPENCODE_SESSION
                ),
                submission_cli.D6_PROJECT_RECORD_INVALID,
            )
        bind_mock.assert_not_called()


if __name__ == '__main__':
    unittest.main()
