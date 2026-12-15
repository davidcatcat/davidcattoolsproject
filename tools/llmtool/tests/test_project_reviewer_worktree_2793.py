"""#2793: formal, security and arbiter Reviewer worktrees of a selected project."""

import hashlib
import os
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import review_trust_fixture
import test_review_dispatch_cards as cards

from llmtool import review_dispatch, review_result, task_submission_cli, trust
from llmtool.errors import LLMToolError

TASK = cards.TASK
HEAD = cards.HEAD
PR = 42
EXECUTOR = 'executor-d6'
THREAD = '0123456789abcdef'
SCRIPT = '/llmtool/scripts/d6_worktree_lifecycle.py'
DISPUTE = 'PM dispute explanation for the test.'
KINDS = ('formal', 'security', 'arbiter')


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


class _Store:
    """In-memory TaskStore seam with compare-and-update semantics."""

    def __init__(self):
        self.data = {
            'record_sha256': 'c' * 64, 'task_id': TASK, 'run_id': 'e' * 32,
            'task_binding': {'contract_digest': 'd' * 64}, 'pm_session_id': 'pm-test',
            'review_disputes': [{'pr': PR, 'finding_id': 'F1', 'head_sha': HEAD,
                                 'state': 'OPEN'}]}

    def get(self, task_id):
        assert task_id == TASK
        return dict(self.data)

    def compare_and_update(self, task_id, *, expected, **changes):
        assert task_id == TASK
        if any(self.data.get(key) != value for key, value in expected.items()):
            raise RuntimeError('conflict')
        self.data.update(changes)
        return dict(self.data)


class ProjectReviewerWorktreeTests(unittest.TestCase):
    def setUp(self):
        self.store = _Store()
        self.executor = SimpleNamespace(
            root='/tasks/executor', common_dir='/repo/.git', project_id='alpha',
            llmtool_environment='NONE_PROJECT_WORKTREE')
        self.lifecycle = Mock(side_effect=lambda argv, **_: subprocess.CompletedProcess(
            argv, 0, stdout=b'', stderr=b''))
        self.runner = Mock(side_effect=self.run_reviewer)
        self.reads = []
        self.load_trust = Mock(return_value=SimpleNamespace(
            project_id='alpha', canonical_root='/repo'))
        role = {'config_dir': None, 'source': 'builtin', 'model': cards.CODEX_REVIEW_MODEL}
        for item in (
            patch.dict(os.environ, {trust.PROJECT_ENV: 'alpha'}),
            patch.object(trust, 'load_trust', self.load_trust),
            patch.object(review_dispatch, '_preflight', side_effect=lambda *_a, **_k: (
                TASK, self.executor, HEAD, 'f' * 40, 'codex-reviewer')),
            patch.object(review_dispatch, '_review_rules', return_value=('RULES\n', '9' * 64)),
            patch.object(review_dispatch, '_resolve_github_login', return_value='reviewer-user'),
            patch.object(review_dispatch, '_helper_script', return_value=SCRIPT),
            patch.object(review_dispatch.worker_dispatch, 'evaluate',
                         return_value=SimpleNamespace(allowed=True, reason_code='')),
            patch.object(review_dispatch.role_config, 'resolve_role', return_value=role),
            patch.object(review_dispatch.task_completion, 'read_d6_registration',
                         side_effect=self.read_registration),
            patch.object(review_result, 'security_required',
                         side_effect=lambda *_a, **_k: self.kind == 'security'),
            patch.object(task_submission_cli, '_dispute_arbiter_d6_binding',
                         side_effect=lambda _record, **kw: SimpleNamespace(
                             root='/tasks/' + kw['reviewer_task'])),
            patch.object(task_submission_cli, '_dispute_arbiter_registration'),
            patch.object(review_dispatch, 'subprocess', SimpleNamespace(
                run=self.lifecycle, PIPE=subprocess.PIPE, DEVNULL=subprocess.DEVNULL,
                TimeoutExpired=subprocess.TimeoutExpired)),
        ):
            item.start()
            self.addCleanup(item.stop)

    def read_registration(self, task_id, common_dir, allowed_states=None):
        self.reads.append((task_id, common_dir))
        return SimpleNamespace(root='/tasks/' + task_id)

    def run_reviewer(self, **kwargs):
        if self.kind == 'arbiter':
            return {'thread_id': THREAD, 'review_text': 'Ruling text for the test.',
                    'outcome': 'UPHELD', 'output_sha256': 'a' * 64}
        return {'thread_id': THREAD, 'verdict': 'PASS',
                'review_text': 'Plain review text for the test.'}

    def invoke(self, kind):
        self.kind = kind
        if kind == 'arbiter':
            return review_dispatch.dispatch_arbiter(
                store=self.store, task_id=TASK, executor_task=EXECUTOR, pr_number=PR,
                finding_id='F1', review_version=1, disputed_head=HEAD,
                reviewer_key='codex-reviewer', finding_section='Finding: F1 example',
                dispute_text=DISPUTE,
                dispute_text_sha256=hashlib.sha256(DISPUTE.encode('utf-8')).hexdigest(),
                codex_runner=self.runner)
        return review_dispatch.dispatch_review(
            store=self.store, task_id=TASK, executor_task=EXECUTOR, pr_number=PR,
            version=91 if kind == 'security' else 1, kind=kind,
            prompt_renderer=lambda *_: 'Rendered prompt.\n', codex_runner=self.runner)

    def test_each_kind_creates_runs_and_binds_in_the_project(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                self.setUp()
                self.invoke(kind)
                claim = self.store.data['review_dispatch_claim'][-1]
                reviewer_task = claim['reviewer_task']
                self.assertEqual((claim['state'], claim['native_session_id']),
                                 ('COMPLETED', THREAD))
                create, bind = self.lifecycle.call_args_list
                argv = create.args[0]
                self.assertEqual(create.kwargs['cwd'], '/repo')
                for flag, value in (('--task-id', reviewer_task), ('--repo-root', '/repo'),
                                    ('--base-sha', HEAD), ('--project', 'alpha')):
                    self.assertEqual(argv[argv.index(flag) + 1], value)
                self.assertNotIn('--execute-approved-lifecycle', argv)
                self.assertEqual(bind.args[0], [
                    sys.executable, '-B', SCRIPT,
                    '--bind-native-session-task-id', reviewer_task,
                    '--native-session-id', THREAD, '--repo-root', '/repo',
                    '--project', 'alpha'])
                self.assertEqual(self.runner.call_args.kwargs['reviewer_root'],
                                 '/tasks/' + reviewer_task)
                if kind != 'arbiter':
                    self.assertEqual(self.reads, [(reviewer_task, '/repo/.git')])

    def test_no_project_keeps_the_main_arguments(self):
        os.environ.pop(trust.PROJECT_ENV)
        del self.executor.project_id, self.executor.llmtool_environment
        self.invoke('formal')
        create, bind = self.lifecycle.call_args_list
        self.assertNotIn('--project', create.args[0])
        self.assertNotIn('--project', bind.args[0])
        self.load_trust.assert_not_called()

    def test_disagreement_refuses_before_claim_and_worktree(self):
        for kind in KINDS:
            for recorded, selected in (('beta', 'alpha'), (None, 'alpha'), ('alpha', None)):
                with self.subTest(kind=kind, recorded=recorded, selected=selected):
                    self.setUp()
                    self.executor.project_id = recorded
                    if recorded is None:
                        self.executor.llmtool_environment = None
                    if selected is None:
                        os.environ.pop(trust.PROJECT_ENV)
                    before = dict(self.store.data)
                    with self.assertRaises(LLMToolError) as caught:
                        self.invoke(kind)
                    self.assertEqual(caught.exception.review_dispatch_code,
                                     'REVIEWER_D6_PROJECT_MISMATCH')
                    self.assertEqual(self.store.data, before)
                    self.lifecycle.assert_not_called()
                    self.runner.assert_not_called()


if __name__ == '__main__':
    unittest.main()
