"""#2793: formal, security and arbiter Reviewer worktrees of a selected project."""

import hashlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import review_trust_fixture
import test_review_dispatch_cards as cards

from llmtool import review_dispatch, review_result, task_advance, task_submission_cli, trust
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
        self.store.data.update(project_id='alpha', published_pr=dict(pr=PR, head_sha=HEAD))
        self.executor = SimpleNamespace(
            root='/tasks/executor', common_dir='/repo/.git', project_id='alpha',
            llmtool_environment='NONE_PROJECT_WORKTREE')
        self.lifecycle = Mock(side_effect=lambda argv, **_: subprocess.CompletedProcess(
            argv, 0, stdout=b'', stderr=b''))
        self.runner = Mock(side_effect=self.run_reviewer)
        self.reads = []
        self.load_trust = Mock(return_value=SimpleNamespace(
            project_id='alpha', canonical_root='/repo', sha256='a' * 64,
            data_class='INTERNAL', allowed_providers=('codex',)))
        role = {'config_dir': None, 'source': 'builtin', 'model': cards.CODEX_REVIEW_MODEL}
        for item in (
            patch.dict(os.environ, {trust.PROJECT_ENV: 'alpha'}),
            patch.object(trust, 'load_trust', self.load_trust),
            patch.object(task_advance, '_load_project', return_value=task_advance.ProjectMode(
                'alpha', 'example/alpha', ['https://github.com/example/alpha.git'],
                '/repo', 'main', {'pull_request_write': True}, trust_digest='a' * 64)),
            # This fixture exercises create and bind. The project dispatch
            # tests exercise the post lock and the GitHub runner.
            patch.object(review_dispatch, '_ensure_verdict_posted',
                         return_value={'state': 'POSTED'}),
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
        del self.store.data['project_id']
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

    def test_disagreement_refuses_before_an_existing_claim_is_touched(self):
        # Security v91 F2: an existing CLAIMED entry is not turned UNKNOWN and
        # an existing COMPLETED entry is not replayed or posted.
        for state in ('CLAIMED', 'COMPLETED'):
            with self.subTest(state=state):
                self.setUp()
                self.kind = 'formal'
                self.executor.project_id = 'beta'
                prior = {'executor_task': EXECUTOR, 'pr': PR, 'head_sha': HEAD, 'version': 1,
                         'state': state, 'reviewer_task': 'reviewer-old',
                         'native_session_id': None, 'account_mode': 'ROLES',
                         'review_kind': 'formal', 'claimed_at': '2026-12-01T00:00:00Z',
                         'updated_at': '2026-12-01T00:00:00Z'}
                if state == 'COMPLETED':
                    prior['review_result'] = {
                        'task_id': TASK, 'run_id': 'e' * 32, 'contract_digest': 'd' * 64,
                        'head': HEAD, 'verdict': 'PASS',
                        'review_text': 'Plain review text for the test.'}
                self.store.data['review_dispatch_claim'] = [prior]
                before = dict(self.store.data)
                lister, poster = Mock(return_value=[]), Mock()
                with self.assertRaises(LLMToolError) as caught:
                    review_dispatch.dispatch_review(
                        store=self.store, task_id=TASK, executor_task=EXECUTOR,
                        pr_number=PR, version=1, kind='formal',
                        prompt_renderer=lambda *_: 'Rendered prompt.\n',
                        codex_runner=self.runner, comment_lister=lister,
                        comment_poster=poster)
                self.assertEqual(caught.exception.review_dispatch_code,
                                 'REVIEWER_D6_PROJECT_MISMATCH')
                self.assertEqual(self.store.data, before)
                self.assertEqual(self.store.data['review_dispatch_claim'][0]['state'], state)
                lister.assert_not_called()
                poster.assert_not_called()
                self.lifecycle.assert_not_called()
                self.runner.assert_not_called()


def _plain_git(root, *args):
    """Git as a plain reader would run it: replacement objects honoured."""
    env = {key: value for key, value in os.environ.items()
           if not key.startswith('GIT_')}
    env.update({'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull})
    return subprocess.run(
        ['git', '-C', str(root), '-c', 'user.name=t', '-c', 'user.email=t@e',
         '-c', 'commit.gpgsign=false', *args],
        check=True, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE).stdout.decode('utf-8').strip()


class SecurityDiffReplacementTests(unittest.TestCase):
    """Security v91 F1: a replacement for the reviewed commit never shapes the diff."""

    def test_diff_is_that_of_the_real_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'repo'
            root.mkdir()
            _plain_git(root, 'init', '-q')
            (root / 'a.txt').write_text('base\n')
            _plain_git(root, 'add', '-A')
            _plain_git(root, 'commit', '-q', '-m', 'base')
            base = _plain_git(root, 'rev-parse', 'HEAD')
            (root / 'a.txt').write_text('base\nreviewed-real-line\n')
            (root / 'b.txt').write_text('harmless-line\n')
            _plain_git(root, 'add', '-A')
            _plain_git(root, 'commit', '-q', '-m', 'reviewed')
            head = _plain_git(root, 'rev-parse', 'HEAD')
            # The replacement keeps the harmless change and drops the other.
            _plain_git(root, 'checkout', '-q', '-b', 'stand-in', base)
            (root / 'b.txt').write_text('harmless-line\n')
            _plain_git(root, 'add', '-A')
            _plain_git(root, 'commit', '-q', '-m', 'stand-in')
            stand_in = _plain_git(root, 'rev-parse', 'HEAD')
            _plain_git(root, 'replace', head, stand_in)
            # The fixture is effective: a plain diff shows the replacement.
            plain = _plain_git(root, 'diff', '--no-color', f'{base}...{head}', '--')
            self.assertIn('harmless-line', plain)
            self.assertNotIn('reviewed-real-line', plain)

            section = review_dispatch._security_diff_section(str(root), base, head)

        self.assertIn('+reviewed-real-line', section)
        self.assertIn('+harmless-line', section)


if __name__ == '__main__':
    unittest.main()
