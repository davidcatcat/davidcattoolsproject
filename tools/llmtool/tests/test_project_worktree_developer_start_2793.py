"""#2793: a Developer run starts in a registered project's worktree.

Pins the pre-run check every Developer route uses (task_submission_cli.
_project_worktree) and the session bind arguments for a project record. The
check takes the project record rule the result collectors use, so a project
record needs no llmtool environment and no pass marker; a record that mixes
project and environment values, and a Task and record of different projects
(either way round, or one of none), are refused before any Task write.

The per-route runs are in the routes' own wiring tests:
test_route_workflow_grant (AGY, Claude, gw-agent, OpenCode start),
test_codex_developer_route_4114 (Codex start), test_agy_route_wiring and
test_task_codex_delegate (session bound on the project's record), and
test_d6_project_record_result_2793 (the worktree script's project bind).
"""

from __future__ import annotations

import copy
import dataclasses
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from llmtool import task_completion
from llmtool import task_submission_cli as cli
from llmtool.errors import LLMToolError

HEAD = 'd' * 40
SESSION = 'ses_ProjectRun1'
LIFECYCLE = 'tools/llmtool/scripts/d6_worktree_lifecycle.py'
MISMATCH = 'D6_PROJECT_TASK_MISMATCH'
RECORD_INVALID = 'D6_PROJECT_RECORD_INVALID'
# The two values d6_worktree_lifecycle.py --project writes in a project record.
PROJECT = {'project_id': 'alpha', 'llmtool_environment': 'NONE_PROJECT_WORKTREE'}


def registration(**changes):
    values = dict(
        task_id='executor-d6', trusted_agent_id='opencode-developer',
        session_ref='session-ref', root='/registered/root', common_dir='/project/.git',
        branch='task-branch', source_sha=HEAD, result_sha=HEAD, state='ACTIVE',
        lock_state='LOCKED', device=1, inode=2, uid=3, native_session_id=None,
        github_login=None, env2_pass_marker=None, env2_approved_tooling_sha=None)
    values.update(changes)
    return task_completion.D6Registration(**values)


class ProjectStartCheckTests(unittest.TestCase):
    def refused(self, task, record):
        with self.assertRaises(LLMToolError) as raised:
            cli._project_worktree(task, record)
        self.assertTrue(raised.exception.prelaunch_refusal)
        return raised.exception.code

    def test_matching_records_start_and_the_collector_rule_is_used(self):
        with patch.object(cli.task_completion, '_check_worktree_env',
                          wraps=cli.task_completion._check_worktree_env) as rule, \
                patch.object(cli.task_completion, 'validate_env2_pass_marker',
                             side_effect=AssertionError('no pass marker asked')) as marker:
            # llmtool's own record and a Task of no project: as on main.
            self.assertFalse(cli._project_worktree({'task_id': 'a' * 32}, registration()))
            rule.assert_not_called()
            self.assertTrue(cli._project_worktree({'project_id': 'alpha'},
                                                  registration(**PROJECT)))
        rule.assert_called_once()
        marker.assert_not_called()

    def test_project_mismatch_is_refused_with_one_code(self):
        cases = (
            ('record of another project', {'project_id': 'alpha'},
             registration(**dict(PROJECT, project_id='beta'))),
            ('project record, Task of none', {}, registration(**PROJECT)),
            ('llmtool record, project Task', {'project_id': 'alpha'}, registration()),
        )
        for label, task, record in cases:
            with self.subTest(label):
                self.assertEqual(self.refused(task, record), MISMATCH)

    def test_record_mixing_project_and_environment_values_is_refused(self):
        cases = (
            ('project without the no-environment value', {'project_id': 'alpha'}),
            ('no-environment value without a project',
             {'llmtool_environment': 'NONE_PROJECT_WORKTREE'}),
            ('project with another environment value',
             dict(PROJECT, llmtool_environment='PASS')),
            ('project record with a pass marker',
             dict(PROJECT, env2_pass_marker={'result': 'PASS'})),
            ('project record with an approved tooling value',
             dict(PROJECT, env2_approved_tooling_sha=HEAD)),
        )
        for label, changes in cases:
            with self.subTest(label):
                self.assertEqual(self.refused({'project_id': 'alpha'},
                                              registration(**changes)), RECORD_INVALID)

    def test_session_bind_names_the_project_only_for_a_project_record(self):
        calls, sources = [], []

        def helper_source(_registration, source_rel=None):
            sources.append(source_rel)
            return Path('/llmtool-own'), b''

        def run(argv, **_kwargs):
            calls.append(argv)
            return SimpleNamespace(returncode=0, stdout=b'', stderr=b'')

        with patch.object(cli, '_trusted_d6_helper_source', side_effect=helper_source), \
                patch.object(cli.subprocess, 'run', side_effect=run):
            own = cli._bind_codex_native_session(registration(), SESSION)
            project = cli._bind_codex_native_session(registration(**PROJECT), SESSION)
        self.assertEqual((own, project), ('BOUND', 'BOUND'))
        # The bind entry is always llmtool's own lifecycle script.
        self.assertEqual(sources, [LIFECYCLE, LIFECYCLE])
        start = [sys.executable, '-B', '-I', str(Path('/llmtool-own') / LIFECYCLE)]
        tail = ['--bind-native-session-task-id', 'executor-d6',
                '--native-session-id', SESSION]
        self.assertEqual(calls, [start + tail, start + ['--project', 'alpha'] + tail])


class _RecordingStore:
    """One Task; every write attempt is recorded and the Task never changes."""

    def __init__(self, task):
        self.task = copy.deepcopy(task)
        self.writes = []

    def get(self, _task_id):
        return copy.deepcopy(self.task)

    def compare_and_update(self, task_id, **changes):
        self.writes.append((task_id, changes))
        return copy.deepcopy(self.task)


class DispatchingRecoveryProjectCheckTests(unittest.TestCase):
    """F1: a run found in the dispatching state is checked before recovery writes.

    A Task of project alpha, a worktree record of project beta with the same
    executor id, and a recorded run that is no longer alive (liveness stood
    in as DEAD): the recovery refuses with the project code and the Task is
    unchanged. With no project on either side the recovery writes as on main.
    """

    def task(self, profile, project):
        developer = {'provider_profile': profile, 'state': 'DEVELOPER_DISPATCHING',
                     'executor_task_id': 'executor-d6', 'source_sha': HEAD,
                     'execution': {'status': 'RUNNING'}}
        task = {'task_id': 'a' * 32, 'record_sha256': 'b' * 64, 'developer': developer}
        if project is not None:
            task['project_id'] = project
        return task

    def recover(self, profile, agent, project, record):
        store = _RecordingStore(self.task(profile, project))
        args = SimpleNamespace(task_id='a' * 32, executor_task='executor-d6', cwd=None)
        binding = (dataclasses.replace(record, trusted_agent_id=agent),
                   SimpleNamespace(head=HEAD))
        with patch.object(cli, '_delegate_d6_binding', return_value=binding), \
                patch.object(cli, '_codex_child_liveness', return_value='DEAD'), \
                patch.object(cli, '_direct_child_liveness', return_value='DEAD'), \
                self.assertRaises(LLMToolError) as raised:
            if profile == 'codex':
                cli.run_task_codex_delegate(args, store=store)
            else:
                task = store.get(args.task_id)
                cli._recover_direct_child_dispatch(
                    args, task, task['developer'], store, expected_agent=agent)
        return raised.exception, store

    def test_project_mismatch_refused_before_recovery_changes_the_task(self):
        beta = registration(**dict(PROJECT, project_id='beta'))
        routes = (('codex', 'codex-developer'), ('opencode', 'opencode-developer'),
                  ('agy', 'agy-developer'))
        for profile, agent in routes:
            cases = (('record of another project', 'alpha', beta, MISMATCH),
                     ('mixed record', 'alpha', registration(project_id='alpha'),
                      RECORD_INVALID))
            for label, project, record, code in cases:
                with self.subTest(profile=profile, case=label):
                    error, store = self.recover(profile, agent, project, record)
                    self.assertEqual(error.code, code)
                    self.assertEqual(store.writes, [])
                    self.assertEqual(store.task, self.task(profile, project))
            with self.subTest(profile=profile, case='no project either side, as on main'):
                error, store = self.recover(profile, agent, None, registration())
                self.assertEqual(str(error), 'CODEX_CHILD_OUTCOME_UNKNOWN'
                                 if profile == 'codex' else 'DIRECT_CHILD_OUTCOME_UNKNOWN')
                self.assertEqual(len(store.writes), 1)


if __name__ == '__main__':
    unittest.main()
