"""#4353: callers of the D6 binding step pass the unclean-tree code through.

A D6 right in every respect except uncommitted changes is refused with
D6_TREE_NOT_CLEAN on the path with a working directory, the background path
of a route other than Codex and the AI Debug path. Every other binding fault
and any failure that is not a binding refusal keep D6_SOURCE_BINDING_MISMATCH.
All values are synthetic.
"""

import json
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import task_completion
from llmtool import task_submission_cli
from llmtool.errors import LLMToolError

from test_task_delegate_repair_cap import (
    _FIRST_RCA_REPAIR, _Store, _args, _diagnosis, _entry,
    _patch_trust_and_binding)


_MISMATCH = 'D6_SOURCE_BINDING_MISMATCH'
_NOT_CLEAN = 'D6_TREE_NOT_CLEAN'


def _binding_stop(code):
    """The real coded refusal the binding step raises."""
    try:
        task_completion._stop(code)
    except LLMToolError as exc:
        return exc
    raise AssertionError('binding stop did not raise')


def _failures():
    """(name, injected failure, expected code) for each caller."""
    return (
        ('tree_not_clean', _binding_stop(_NOT_CLEAN), _NOT_CLEAN),
        ('other_binding_fault', _binding_stop(_MISMATCH), _MISMATCH),
        ('not_a_binding_refusal', OSError('unavailable'), _MISMATCH),
    )


class WorkingDirectoryPathTests(unittest.TestCase):
    """A dispatch given --cwd (review repair, start retry) binds a real D6."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve() / 'executor'
        self.root.mkdir(mode=0o700)
        self._git('init', '-b', 'feat/executor')
        self._git('config', 'user.name', 'Executor')
        self._git('config', 'user.email', 'executor@example.invalid')
        (self.root / 'tracked.txt').write_text('source\n')
        self._git('add', 'tracked.txt')
        self._git('commit', '-m', 'source')
        self.source_sha = self._git('rev-parse', 'HEAD')
        self.common = str(self.root / '.git')
        (Path(self.common) / 'llmtool-worktrees').mkdir(mode=0o700)
        self.task_id = 'executor-task'
        self._write_registration(head_sha=self.source_sha)
        (self.root / 'tracked.txt').write_text('source\nuncommitted change\n')

    def _git(self, *args):
        return subprocess.check_output(
            ['/usr/bin/git', *args], cwd=self.root,
            stderr=subprocess.DEVNULL, text=True).strip()

    def _write_registration(self, *, head_sha):
        self.root.chmod(0o700)
        info = self.root.stat()
        value = {
            'schema_version': 1,
            'task_id': self.task_id,
            'trusted_agent_id': 'executor-agent',
            'session_ref': 'Executor D6 session',
            'root_realpath': str(self.root),
            'physical_identity': {
                'device': info.st_dev,
                'inode': info.st_ino,
                'uid': info.st_uid,
                'mode': oct(stat.S_IMODE(info.st_mode)),
            },
            'git_common_dir': self.common,
            'branch': 'feat/executor',
            'base_sha': self.source_sha,
            'head_sha': head_sha,
            'state': 'ACTIVE',
            'lock_state': 'LOCKED',
        }
        path = (Path(self.common) / 'llmtool-worktrees' /
                (self.task_id + '.json'))
        path.write_text(json.dumps(value))
        path.chmod(0o600)

    def _refusal(self):
        args = SimpleNamespace(cwd=str(self.root), executor_task=self.task_id)
        with self.assertRaises(LLMToolError) as refused:
            task_submission_cli._delegate_d6_binding(args)
        self.assertIs(refused.exception.prelaunch_refusal, True)
        return refused.exception

    def test_unclean_tree_only_uses_tree_not_clean(self):
        error = self._refusal()
        self.assertEqual(str(error), _NOT_CLEAN)
        self.assertEqual(error.code, _NOT_CLEAN)
        self.assertEqual(error.completion_code, _NOT_CLEAN)

    def test_unclean_tree_with_wrong_commit_uses_mismatch_as_on_main(self):
        self._write_registration(head_sha='f' * 40)
        error = self._refusal()
        self.assertEqual((str(error), error.code), (_MISMATCH, _MISMATCH))
        self.assertIsNone(getattr(error, 'completion_code', None))

    def test_failure_that_is_not_a_binding_refusal_uses_mismatch(self):
        with patch.object(task_submission_cli.task_completion, 'collect_git_snapshot',
                          side_effect=OSError('unavailable')):
            error = self._refusal()
        self.assertEqual((str(error), error.code), (_MISMATCH, _MISMATCH))
        self.assertIsNone(getattr(error, 'completion_code', None))


class _BackgroundStore:
    def __init__(self):
        self.writes = []

    def get(self, task_id):
        return {'task_id': task_id}


class BackgroundPathTests(unittest.TestCase):
    """The background OpenCode path refuses before it forks a child."""

    def _delegate(self, failure):
        args = SimpleNamespace(
            task_id='c' * 32, provider='opencode', mode='direct', background=True,
            executor_task='executor-task', acceptance=['Synthetic acceptance.'],
            timeout=None, reassign_from=None, selection_source=None)
        with patch.object(task_submission_cli, '_delegate_timeout'), \
                patch.object(task_submission_cli, '_validate_acceptance_scope'), \
                patch.object(task_submission_cli.worker_dispatch, 'evaluate',
                             return_value=SimpleNamespace(allowed=True)), \
                patch.object(task_submission_cli, '_delegate_d6_binding',
                             side_effect=failure), \
                patch.object(task_submission_cli,
                             '_run_background_delegate') as launch:
            with self.assertRaises(LLMToolError) as refused:
                task_submission_cli.run_task_delegate(args, store=_BackgroundStore())
        launch.assert_not_called()
        return refused.exception

    def test_binding_failures_keep_their_code(self):
        for name, failure, expected in _failures():
            with self.subTest(case=name):
                error = self._delegate(failure)
                self.assertEqual(str(error), expected)
                self.assertEqual(getattr(error, 'completion_code', None),
                                 _NOT_CLEAN if expected == _NOT_CLEAN else None)


class AiDebugPathTests(unittest.TestCase):
    """The AI Debug repair check binds the D6 itself when not given one."""

    def setUp(self):
        _patch_trust_and_binding(self)

    def test_binding_failures_keep_their_code(self):
        for name, failure, expected in _failures():
            store = _Store(count=_FIRST_RCA_REPAIR, diagnosis=_diagnosis([_entry()]))
            with self.subTest(case=name), \
                    patch.object(task_submission_cli, '_delegate_d6_binding',
                                 side_effect=failure):
                with self.assertRaises(LLMToolError) as refused:
                    task_submission_cli._check_delegate_repair_cap(_args(), store)
                error = refused.exception
                self.assertEqual((str(error), error.code), (expected, expected))
                self.assertIs(error.prelaunch_refusal, True)
                self.assertEqual(getattr(error, 'completion_code', None),
                                 _NOT_CLEAN if expected == _NOT_CLEAN else None)
                self.assertEqual(store.writes, [])


if __name__ == '__main__':
    unittest.main()
