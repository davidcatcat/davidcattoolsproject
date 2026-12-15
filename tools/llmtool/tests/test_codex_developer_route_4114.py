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
import json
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


THREAD = '12345678-1234-4234-8234-123456789abc'


def _codex_task(acceptance):
    return {'task_id': TASK, 'run_id': '3' * 32, 'state': 'PM_RESPONDED',
            'schema_version': 2, 'request': 'Bounded request.',
            'response': 'Bounded response.', 'developer': None, 'completion': None,
            'task_binding': {'contract_digest': 'd' * 64},
            'pm_assignment': {'route': 'codex', 'risk': 'LOW',
                              'goal': 'Record the outcome.', 'acceptance': acceptance}}


def _run_codex_delegate(store, root, *, timeout=600):
    """Run run_task_codex_delegate with its D6 and profile reads injected.

    The real codex_direct_developer.run starts the ``codex`` found on PATH.
    """
    acceptance = ['the outcome is recorded']
    registration = SimpleNamespace(
        task_id=EXECUTOR, trusted_agent_id='codex-developer', session_ref=None,
        native_session_id=None, root=str(root), common_dir='/repo/.git',
        branch='task-branch', source_sha=HEAD, result_sha=HEAD)
    snapshot = SimpleNamespace(head=HEAD)
    args = Namespace(task_id=TASK, executor_task=EXECUTOR, selection_source='PM',
                     context_stdin=False, acceptance=list(acceptance),
                     read_path=['src.py'], write_path=['src.py'],
                     egress_basis='synthetic text', timeout=timeout)
    target = cli.task_completion
    patches = [
        mock.patch.object(target, 'validate_task_binding'),
        mock.patch.object(target, 'bind_executor_task', return_value=(registration, snapshot)),
        mock.patch.object(cli, '_reject_claude_reserved_d6'),
        mock.patch.object(cli, '_assignment_paths', return_value=(['src.py'], ['src.py'])),
        mock.patch.object(cli, '_codex_developer_profile',
                          return_value=({'model': 'codex-test-model'}, 'high')),
        mock.patch.object(cli, '_codex_direct_prompt', return_value='Bounded prompt.'),
        mock.patch.object(cli, '_remote_receipt_test_policy', return_value=None),
        mock.patch.object(cli, '_direct_result_callback', return_value=None),
        mock.patch.object(cli, '_delegate_chain_gate'),
        mock.patch.object(cli, '_bootstrap_registered_d6'),
        mock.patch.object(cli, '_refresh_d6_binding_after_bootstrap',
                          return_value=registration),
        mock.patch.object(cli, '_ignored_file_fingerprints', return_value={}),
        mock.patch.object(cli, '_print'),
        mock.patch.object(cli, '_task_view', return_value={}),
        mock.patch.object(cli.codex_direct_developer.worker_dispatch, 'authorize_dispatch'),
    ]
    started = []
    try:
        for patcher in patches:
            patcher.start()
            started.append(patcher)
        return cli.run_task_codex_delegate(args, store=store,
                                           d6_binding=(registration, snapshot))
    finally:
        for patcher in reversed(started):
            patcher.stop()


class CodexQuotaTest(unittest.TestCase):
    """v91: the quota code comes from the run's own rate-limit report (synthetic events)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        root = base / 'tasks'
        os.mkdir(root, 0o700)
        os.chmod(root, 0o700)
        self.store = task_store.TaskStore(root)
        self.d6 = base / 'd6'
        self.d6.mkdir()
        self.bin = base / 'bin'
        self.bin.mkdir()
        worker_policy_fixture.install(self)
        patcher = mock.patch.object(worker_dispatch, 'repository_config', return_value=REPO)
        patcher.start()
        self.addCleanup(patcher.stop)
        path = mock.patch.dict(os.environ, {
            'PATH': str(self.bin) + os.pathsep + os.environ.get('PATH', '')})
        path.start()
        self.addCleanup(path.stop)

    def fake_codex(self, events, exit_code):
        """A fake codex that prints a synthetic JSONL event stream and exits."""
        body = ''.join(json.dumps(event) + '\n' for event in events)
        script = ('#!/usr/bin/env python3\nimport sys\n'
                  f'sys.stdout.write({body!r})\nsys.stdout.flush()\n'
                  f'sys.exit({exit_code!r})\n')
        fake = self.bin / 'codex'
        fake.write_text(script, encoding='utf-8')
        fake.chmod(0o700)

    def delegate(self):
        """Run the delegate with the real Codex run path; return the stored record."""
        task = _codex_task(['the outcome is recorded'])
        updates = []
        store = SimpleNamespace(
            get=lambda _task_id: task,
            update=lambda _task_id, **changes: updates.append(changes) or dict(task, **changes),
            record_codex_launch=lambda *_a, **_k: None)
        self.assertEqual(_run_codex_delegate(store, self.d6), 1)
        return {'task_id': TASK, 'state': 'PM_RESPONDED',
                'developer': dict(updates[-1]['developer'])}

    def test_usage_limit_report_is_stored_and_blocks_dispatch_and_repair(self):
        self.assertNotIn('codex-developer', wa.NO_WRITE_WORKERS)
        self.fake_codex([
            {'type': 'thread.started', 'thread_id': THREAD},
            {'type': 'token_count', 'rate_limits': {
                'primary': {'used_percent': 100.0, 'window_minutes': 300},
                'secondary': {'used_percent': 40.0, 'window_minutes': 10080}}},
            {'type': 'turn.failed'},
        ], 1)
        record = self.delegate()
        developer = record['developer']
        self.assertEqual((developer['error_code'], developer['execution']['status'],
                          developer['execution']['process_exit_code']),
                         ('CODEX_QUOTA_EXHAUSTED', 'FAILED', 1))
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

    def test_nonzero_exit_without_a_report_is_stored_as_on_main(self):
        self.fake_codex([
            {'type': 'thread.started', 'thread_id': THREAD},
            {'type': 'turn.failed'},
        ], 1)
        record = self.delegate()
        self.assertEqual(record['developer']['error_code'], 'CODEX_EXIT_NONZERO')
        self.assertIsNone(wa.classify(record))
        now = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=1)
        self.assertNotEqual(wa.observe(self.store, record, now=now), wa.QUOTA_EXHAUSTED)
        self.assertFalse(wa.fresh_quota_fail(self.store, 'codex-developer'))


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


class CodexProjectWorktreeStartTest(unittest.TestCase):
    """#2793: Codex starts in a project worktree with no llmtool environment step."""

    PROJECT_RECORD = {'project_id': 'alpha', 'llmtool_environment': 'NONE_PROJECT_WORKTREE',
                      'env2_pass_marker': None, 'env2_approved_tooling_sha': None}

    def _start(self, updates, *, record, task_project):
        """Run the Codex delegate up to its provider run; return the run's arguments."""
        acceptance = ['the outcome is recorded']
        task = _codex_task(acceptance)
        if task_project is not None:
            task['project_id'] = task_project
        store = SimpleNamespace(get=lambda _task_id: task,
                                update=lambda _task_id, **changes: updates.append(changes))
        registration = SimpleNamespace(
            task_id=EXECUTOR, trusted_agent_id='codex-developer', session_ref=None,
            native_session_id=None, root='/registered/d6', common_dir='/project/.git',
            branch='task-branch', source_sha=HEAD, result_sha=HEAD, **(record or {}))
        snapshot = SimpleNamespace(head=HEAD)
        args = Namespace(task_id=TASK, executor_task=EXECUTOR, selection_source='PM',
                         context_stdin=False, acceptance=list(acceptance),
                         read_path=['src.py'], write_path=['src.py'],
                         egress_basis='synthetic text', timeout=600)
        runs = []

        def run(**kwargs):
            runs.append(kwargs)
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
                mock.patch.object(cli, '_codex_direct_prompt', return_value='Bounded prompt.'), \
                mock.patch.object(cli, '_remote_receipt_test_policy', return_value=None), \
                mock.patch.object(cli, '_direct_result_callback', return_value=None), \
                mock.patch.object(cli, '_delegate_chain_gate'), \
                mock.patch.object(cli, '_bootstrap_registered_d6',
                                  side_effect=AssertionError('no environment step')) as bootstrap, \
                mock.patch.object(cli, '_refresh_d6_binding_after_bootstrap',
                                  side_effect=AssertionError('no pass marker')) as refresh, \
                mock.patch.object(cli, '_ignored_file_fingerprints', return_value={}), \
                mock.patch.object(cli.codex_direct_developer, 'run', side_effect=run):
            try:
                cli.run_task_codex_delegate(args, store=store,
                                            d6_binding=(registration, snapshot))
            except _Stop:
                pass
            finally:
                bootstrap.assert_not_called()
                refresh.assert_not_called()
        return runs

    def test_project_task_starts_in_its_project_worktree(self):
        updates = []
        runs = self._start(updates, record=self.PROJECT_RECORD, task_project='alpha')
        self.assertEqual(len(runs), 1)
        self.assertEqual(updates[-1]['developer']['state'], 'DEVELOPER_DISPATCHING')
        self.assertEqual(updates[-1]['developer']['executor_task_id'], EXECUTOR)

    def test_project_mismatch_or_mixed_record_is_refused_before_any_task_write(self):
        cases = (
            ('record of another project', dict(self.PROJECT_RECORD, project_id='beta'),
             'alpha', 'D6_PROJECT_TASK_MISMATCH'),
            ('project record, Task of none', self.PROJECT_RECORD, None,
             'D6_PROJECT_TASK_MISMATCH'),
            ('llmtool record, project Task', None, 'alpha', 'D6_PROJECT_TASK_MISMATCH'),
            ('record mixes project and environment values',
             dict(self.PROJECT_RECORD, llmtool_environment=None), 'alpha',
             'D6_PROJECT_RECORD_INVALID'),
        )
        for label, record, project, code in cases:
            updates = []
            with self.subTest(label):
                with self.assertRaises(LLMToolError) as raised:
                    self._start(updates, record=record, task_project=project)
                self.assertEqual(raised.exception.code, code)
                self.assertTrue(raised.exception.prelaunch_refusal)
                self.assertEqual(updates, [])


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
