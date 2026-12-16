"""Project selection at Debug creation and Task-end retirement (#2793)."""
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from llmtool import high_debug as debug, task_end_worktrees as end, trust
from llmtool.errors import LLMToolError
from test_high_debug_run_failed_cause_3467 import FAMILY, HEAD, PR, REPORT, TASK, _Store
from test_task_end_worktrees_3364 import _facts, _record, _registration


class ProjectDebugTests(unittest.TestCase):
    def setUp(self):
        self.store = _Store()
        self.registration = SimpleNamespace(
            root='/tasks/executor', common_dir='/repo/.git', result_sha=HEAD,
            project_id='alpha', llmtool_environment='NONE_PROJECT_WORKTREE')
        self.store.record['completion']['evidence']['common_dir'] = '/repo/.git'
        self.runner = Mock(side_effect=self.run_provider)
        self.lifecycle = Mock(side_effect=self.create)
        self.snapshot = Mock(return_value=SimpleNamespace(head=HEAD, clean=True))
        self.git = Mock(side_effect=[b'core.bare\0', b'', b'core.bare\0', b''])
        for item in (
            patch.dict(os.environ, {trust.PROJECT_ENV: 'alpha'}),
            patch.object(trust, 'load_trust', return_value=SimpleNamespace(
                project_id='alpha', canonical_root='/repo', tasks_root='/tasks',
                data_class='INTERNAL', allowed_providers=('codex',))),
            patch.object(debug.worker_dispatch, 'evaluate', return_value=SimpleNamespace(allowed=True)),
            patch.object(debug, '_debug_rules', return_value=('rules', 'c' * 64)),
            patch.object(debug, '_post_record', return_value=True),
            patch.object(debug, '_d6_taken', return_value=False),
            patch.object(debug, '_lifecycle_script', return_value='/script'),
            patch.object(debug.task_completion, 'collect_git_snapshot', self.snapshot),
            patch.object(end, '_run_git', self.git),
            patch.object(debug, 'subprocess', SimpleNamespace(
                run=self.lifecycle, PIPE=subprocess.PIPE, DEVNULL=subprocess.DEVNULL)),
        ):
            item.start()
            self.addCleanup(item.stop)

    @staticmethod
    def create(argv, **kwargs):
        name = argv[argv.index('--task-id') + 1]
        line = f'D6_PROJECT_WORKTREE_READY task_id={name} project=alpha head={HEAD} root=/tasks/{name}\n'
        return subprocess.CompletedProcess(argv, 0, stdout=line.encode())

    @staticmethod
    def run_provider(*, prompt, cwd, output_path):
        Path(output_path).write_text(REPORT, encoding='utf-8')
        return subprocess.CompletedProcess([], 0, stdout=b'', stderr=b'')

    def invoke(self):
        debug.run_high_debug(
            store=self.store, task_id=TASK, executor_task='executor', pr_number=PR,
            family=FAMILY, failed_corrections=2, runner=self.runner,
            read_registration=Mock(return_value=self.registration))

    def test_project_create_and_diagnosis_directory(self):
        self.invoke()
        self.lifecycle.assert_called_once()
        argv = self.lifecycle.call_args.args[0]
        self.assertEqual(self.lifecycle.call_args.kwargs['cwd'], '/repo')
        for flag, value in (('--project', 'alpha'), ('--repo-root', '/repo'), ('--base-sha', HEAD)):
            self.assertEqual(argv[argv.index(flag) + 1], value)
        self.assertNotIn('--execute-approved-lifecycle', argv)
        root = '/tasks/' + self.store.entries[0]['d6']
        self.assertEqual(self.runner.call_args.kwargs['cwd'], root)
        self.assertEqual(self.snapshot.call_args_list, [call('/tasks/executor'), call(root)])
        self.assertEqual(self.store.entries[0]['status'], 'RCA_CONFIRMED')

    def test_mismatch_precedes_reservation_and_create(self):
        for recorded, selected in (('beta', 'alpha'), (None, 'alpha'), ('alpha', None)):
            with self.subTest(recorded=recorded, selected=selected):
                self.registration.project_id = recorded
                self.registration.llmtool_environment = 'NONE_PROJECT_WORKTREE' if recorded else None
                if selected is None:
                    os.environ.pop(trust.PROJECT_ENV)
                with self.assertRaises(LLMToolError) as caught:
                    self.invoke()
                self.assertEqual(caught.exception.high_debug_code, 'HIGH_DEBUG_D6_PROJECT_MISMATCH')
                self.assertEqual(self.store.entries, [])
                self.snapshot.assert_not_called()
                self.lifecycle.assert_not_called()
                self.runner.assert_not_called()

    def test_worktree_filter_blocks_status_after_run(self):
        self.git.side_effect = [b'core.bare\0', b'', b'filter.example.clean\0']
        with self.assertRaises(LLMToolError) as caught:
            self.invoke()
        self.assertEqual(caught.exception.high_debug_code, 'HIGH_DEBUG_WROTE_FILES')
        self.runner.assert_called_once()
        self.snapshot.assert_called_once_with('/tasks/executor')


class ProjectCleanupTests(unittest.TestCase):
    def test_retire_only_the_selected_project(self):
        for selected in ('alpha', 'beta', None):
            with self.subTest(selected=selected), patch.dict(os.environ), \
                    patch.object(end, '_common_dir', return_value=Path('/repo/.git')), \
                    patch.object(end, 'locate_resource', return_value='/script'), \
                    patch.object(end.subprocess, 'run') as run:
                if selected is None:
                    os.environ.pop(trust.PROJECT_ENV, None)
                else:
                    os.environ[trust.PROJECT_ENV] = selected
                env = end.default_environment('/repo', '/tasks', store=Mock())
                env.registry_record = Mock(return_value=_registration(
                    'wt-debug', project_id='alpha', llmtool_environment='NONE_PROJECT_WORKTREE'))
                env.task_records = Mock(return_value=[])
                env.facts = Mock(return_value=_facts())
                run.return_value.stdout = '{"task_id":"wt-debug","result":"REMOVED"}'
                outcome, = end.end_task_worktrees(
                    _record(completion=None, reviewers=None), env).outcomes
                if selected == 'alpha':
                    self.assertEqual(outcome.result, end.DELETED)
                    run.assert_called_once()
                    argv = run.call_args.args[0]
                    self.assertEqual(argv[argv.index('--project') + 1], 'alpha')
                    self.assertEqual(argv[argv.index('--retire-task-id') + 1], 'wt-debug')
                    self.assertIn('--execute-approved-retire', argv)
                else:
                    self.assertEqual((outcome.result, outcome.reason), (end.KEPT, 'PROJECT_MISMATCH'))
                    env.facts.assert_not_called()
                    run.assert_not_called()
