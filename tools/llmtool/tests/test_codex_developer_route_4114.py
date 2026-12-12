"""Owner 2026-12-12 (#289): the Codex Developer route (worker codex-developer).

Pins the quota record and gate, the delegate --timeout reaching the run, the
repair delegate arguments, and the formal Reviewer mapping (codex ->
claude-reviewer). Repair admission and the PAUSED repair refusal are pinned
in test_review_repair.py. Fixtures hold no credential-shaped value (Owner
#763 A); every Owner policy decision is injected, never the live
worker-dispatch.json.
"""

from __future__ import annotations

from argparse import Namespace
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from llmtool.errors import LLMToolError  # noqa: E402
from llmtool import repair_policy  # noqa: E402
from llmtool import review_dispatch  # noqa: E402
from llmtool import review_repair  # noqa: E402
from llmtool import task_store  # noqa: E402
from llmtool import task_submission_cli as cli  # noqa: E402
from llmtool import worker_availability as wa  # noqa: E402
from llmtool import worker_dispatch  # noqa: E402
import worker_policy_fixture  # noqa: E402

TASK = '1' * 32
HEAD = 'a' * 40
EXECUTOR = 'executor-one'
REPO = {'slug': 'davidcatcat/davidcattoolsproject', 'dispatch_issue': 289,
        'dispatch_evidence_pr': 1}
ALLOWED = SimpleNamespace(allowed=True, reason_code='OWNER_POLICY_ALLOWED')


class _Stop(BaseException):
    """Ends the delegate at the provider call; no handler in the delegate catches it."""


class CodexQuotaTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve() / 'tasks'
        os.mkdir(root, 0o700)
        os.chmod(root, 0o700)
        self.store = task_store.TaskStore(root)
        worker_policy_fixture.install(self)
        patcher = mock.patch.object(worker_dispatch, 'repository_config', return_value=REPO)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_quota_failure_is_recorded_and_blocks_dispatch_and_repair(self):
        self.assertNotIn('codex-developer', wa.NO_WRITE_WORKERS)
        record = {'task_id': TASK, 'state': 'PM_RESPONDED', 'developer': {
            'assignment_id': '2' * 32, 'provider_profile': 'codex',
            'state': 'DEVELOPER_OUTCOME_UNKNOWN', 'error_code': 'CODEX_QUOTA_EXHAUSTED',
            'usage': None, 'artifact': None, 'execution': None}}
        now = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=1)
        self.assertEqual(wa.observe(self.store, record, now=now), wa.QUOTA_EXHAUSTED)
        entry = self.store.get_worker_observations()['codex-developer'][wa.QUOTA_LAYER]
        self.assertEqual((entry['status'], entry['source']), ('FAIL', 'LOCAL_OBSERVATION'))
        self.assertTrue(wa.fresh_quota_fail(self.store, 'codex-developer'))
        # The delegate gate and the repair gate both refuse it.
        with mock.patch.object(wa.worker_dispatch, 'evaluate', return_value=ALLOWED):
            refusal, basis = cli._quota_gate(self.store, 'codex', owner_assignment_ref=None,
                                             policy_task_id=TASK)
        self.assertEqual(refusal, wa.REFUSAL_CODE)
        self.assertEqual((basis['worker_key'], basis['status']), ('codex-developer', 'FAIL'))
        failed, _basis = review_repair._repair_quota_gate(self.store, 'codex-developer', 'codex')
        self.assertTrue(failed)


class CodexDelegateTimeoutTest(unittest.TestCase):
    def test_delegate_accepts_timeout_and_observes_quota(self):
        args = Namespace(task_id=TASK, provider='codex', mode='direct', background=False,
                         timeout=600, selection_source='PM', acceptance=['bounded'])
        observed = []

        def observe(store, task_id, call):
            observed.append(task_id)
            return call()

        with mock.patch.object(cli, '_auto_direct_replacement', side_effect=lambda a, s: a), \
                mock.patch.object(cli, '_check_delegate_repair_cap'), \
                mock.patch.object(cli, '_with_quota_observation', side_effect=observe), \
                mock.patch.object(cli, 'run_task_codex_delegate', return_value=0) as run:
            self.assertEqual(cli.run_task_delegate(args, store=object()), 0)
        self.assertEqual(observed, [TASK])
        self.assertEqual(run.call_args.args[0].timeout, 600)

    def test_timeout_reaches_the_codex_run(self):
        acceptance = ['the outcome is recorded']
        task = {'task_id': TASK, 'run_id': '3' * 32, 'state': 'PM_RESPONDED',
                'schema_version': 2, 'request': 'Bounded request.',
                'response': 'Bounded response.', 'developer': None, 'completion': None,
                'task_binding': {'contract_digest': 'd' * 64},
                'pm_assignment': {'route': 'codex', 'risk': 'LOW',
                                  'goal': 'Record the outcome.', 'acceptance': acceptance}}
        updates = []
        store = SimpleNamespace(get=lambda _task_id: task,
                                update=lambda _task_id, **changes: updates.append(changes))
        registration = SimpleNamespace(
            task_id=EXECUTOR, trusted_agent_id='codex-developer', session_ref=None,
            native_session_id=None, root='/registered/d6', common_dir='/repo/.git',
            branch='task-branch', source_sha=HEAD, result_sha=HEAD)
        snapshot = SimpleNamespace(head=HEAD)
        args = Namespace(task_id=TASK, executor_task=EXECUTOR, selection_source='PM',
                         context_stdin=False, acceptance=list(acceptance),
                         read_path=['src.py'], write_path=['src.py'],
                         egress_basis='synthetic text', timeout=600)
        prompts, runs = [], []

        def prompt(*_args, **kwargs):
            prompts.append(kwargs['timeout'])
            return 'Bounded prompt.'

        def run(**kwargs):
            runs.append(kwargs['timeout'])
            raise _Stop()

        target = cli.task_completion
        with mock.patch.object(target, 'validate_task_binding'), \
                mock.patch.object(target, 'bind_executor_task',
                                  return_value=(registration, snapshot)), \
                mock.patch.object(cli, '_reject_claude_reserved_d6'), \
                mock.patch.object(cli, '_assignment_paths',
                                  return_value=(['src.py'], ['src.py'])), \
                mock.patch.object(cli, '_codex_developer_profile',
                                  return_value=({'model': 'codex-test-model'}, 'high')), \
                mock.patch.object(cli, 'codex_direct_timeout', return_value=10800) as default, \
                mock.patch.object(cli, '_codex_direct_prompt', side_effect=prompt), \
                mock.patch.object(cli, '_remote_receipt_test_policy', return_value=None), \
                mock.patch.object(cli, '_direct_result_callback', return_value=None), \
                mock.patch.object(cli, '_delegate_chain_gate'), \
                mock.patch.object(cli, '_bootstrap_registered_d6'), \
                mock.patch.object(cli, '_refresh_d6_binding_after_bootstrap',
                                  return_value=registration), \
                mock.patch.object(cli, '_ignored_file_fingerprints', return_value={}), \
                mock.patch.object(cli.codex_direct_developer, 'run', side_effect=run):
            with self.assertRaises(_Stop):
                cli.run_task_codex_delegate(args, store=store,
                                            d6_binding=(registration, snapshot))
        self.assertEqual((prompts, runs), ([600], [600]))
        default.assert_not_called()
        self.assertEqual(updates[-1]['developer']['timeout_seconds'], 600)

    def test_bad_codex_timeout_is_refused_before_any_task_read(self):
        for timeout, code in ((0, 'TIMEOUT_INVALID'), (True, 'TIMEOUT_INVALID'),
                              (18001, 'TIMEOUT_OVER_HARD_CAP')):
            with self.subTest(timeout=timeout):
                args = Namespace(task_id=TASK, provider='codex', mode='direct',
                                 background=False, timeout=timeout, selection_source='PM',
                                 acceptance=['bounded'])
                with self.assertRaises(LLMToolError) as raised:
                    cli.run_task_delegate(args, store=object())
                self.assertTrue(str(raised.exception).startswith(code + ':'))


class CodexRepairDelegateTest(unittest.TestCase):
    def test_repair_delegates_codex_direct_with_the_recorded_timeout(self):
        captured = []
        task = {'task_id': TASK, 'pm_assignment': {'acceptance': ['Fix it.']}}
        developer = {'provider_profile': 'codex', 'read_paths': ['src'],
                     'write_paths': ['src/file.py'], 'timeout_seconds': 600}
        packet = {'verdict_comment_id': 9, 'task': TASK, 'failed_head': HEAD,
                  'version': 1, 'findings_count': 1,
                  'reviewer_text_excerpt_untrusted_data': 'Fix the reported issue.'}
        store = SimpleNamespace(get=lambda _task_id: {'task_id': TASK})
        with mock.patch.object(review_repair, '_registered_d6', return_value=(
                SimpleNamespace(root='/registered/d6'), object())):
            result = review_repair._delegate_repair(
                task=task, developer=developer, packet=packet, executor_task=EXECUTOR,
                delegate=lambda args, store: captured.append(args) or 0, store=store)
        self.assertEqual(result, 0)
        self.assertEqual((captured[0].provider, captured[0].mode, captured[0].timeout),
                         ('codex', 'direct', 600))


class CodexFormalReviewerTest(unittest.TestCase):
    def select(self, allowed_reviewers):
        task = {'task_id': TASK, 'developer': {'provider_profile': 'codex',
                                               'owner_assignment_ref': None}}
        policy = lambda _task, key: SimpleNamespace(allowed=key in allowed_reviewers)
        # The codex author's writer family set (no handoff, no earlier lineage).
        with mock.patch.object(review_dispatch.task_completion, '_head_writer_families',
                               return_value=frozenset(('codex',))), \
                mock.patch.object(review_dispatch.reviewer_setting, 'reviewers',
                                  return_value=None), \
                mock.patch.object(review_dispatch, '_policy', side_effect=policy):
            return review_dispatch._select_reviewer(task)

    def test_policy_maps_codex_to_claude_reviewer_and_never_codex_reviewer(self):
        self.assertEqual(repair_policy.formal_reviewer_by_author_route().get('codex'),
                         'claude-reviewer')
        self.assertEqual(self.select({'claude-reviewer', 'codex-reviewer'}),
                         'claude-reviewer')
        # With claude-reviewer not allowed, codex-reviewer is still never chosen.
        with self.assertRaises(LLMToolError) as raised:
            self.select({'codex-reviewer'})
        self.assertEqual(getattr(raised.exception, 'review_dispatch_code', None),
                         'REVIEWER_NOT_ALLOWED')


if __name__ == '__main__':
    unittest.main()
