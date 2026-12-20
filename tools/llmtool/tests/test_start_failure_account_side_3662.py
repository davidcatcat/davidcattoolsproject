"""#3662 item 1: account-side start failures do not spend the Task's start allowance.

Covers:
- start_failure.is_account_side_failure on no-change quota stops (Claude and AGY)
  and empty status failures (Claude), with the exact evidence retry_checks requires;
- shared allowance counting in both cli._start_retry_count and the dispatch gate
  (worker_dispatch.authorize_task_store_change), including unreadable entries;
- #3495 child C shape (two quota stops and one empty status failure) admitted;
- F1: two legacy account-side archive entries + current true start failure
  persists through the real TaskStore without exceeding MAX_START_FAILURES;
- F3 / A6 / A7: fresh quota FAIL, dispatch-policy refusal, repair-packet refusal
  and dirty-D6 refusal still refuse and state that the account did not answer.

Test data (Owner #763 A): plain English prose and SHA digests only.
"""

import copy
import hashlib
import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

_MODULE_HOME = tempfile.TemporaryDirectory()
_IMPORT_HOME_PATCH = patch.dict(os.environ, {'HOME': _MODULE_HOME.name})
_IMPORT_HOME_PATCH.start()
os.environ.pop('XDG_CONFIG_HOME', None)
os.environ.pop('XDG_STATE_HOME', None)
from llmtool import start_failure, task_store, worker_dispatch
from llmtool import task_submission_cli as cli
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore, new_id
from llmtool.task_submission_cli import _record
from review_trust_fixture import start_module as _start_trust_fixture
from review_trust_fixture import stop_module as _stop_trust_fixture
import test_start_failure as pure
import test_status_failed_retry_start_3232 as status_pure
import test_task_retry_start as wired
import test_worker_dispatch_start_retry as gate_mod
import worker_policy_fixture
_IMPORT_HOME_PATCH.stop()


def setUpModule():
    _start_trust_fixture()
    global _MODULE_HOME_PATCH
    _MODULE_HOME_PATCH = patch.dict(os.environ, {'HOME': _MODULE_HOME.name})
    _MODULE_HOME_PATCH.start()
    os.environ.pop('XDG_CONFIG_HOME', None)
    os.environ.pop('XDG_STATE_HOME', None)
    user_config = Path(_MODULE_HOME.name) / '.config' / 'llmtool' / 'config.yaml'
    user_config.parent.mkdir(parents=True, exist_ok=True)
    user_config.write_text('generation: {}\n', encoding='utf-8')


def tearDownModule():
    _MODULE_HOME_PATCH.stop()
    _stop_trust_fixture()
    _MODULE_HOME.cleanup()


def _quota_developer(profile='claude', **overrides):
    code = start_failure.QUOTA_STOP_CODES[profile]
    dev = pure.quota_stop_record(
        provider_profile=profile,
        provider_type=f'{profile}-cli',
        model=f'{profile}-test-1',
        error_code=code,
    )['developer']
    dev.update(overrides)
    return dev


def _status_developer(**overrides):
    return status_pure.status_failed_record(**overrides)['developer']


def _archive(failed, retry_id, *, record_sha256='d' * 64):
    return {
        'failed_developer': failed,
        'record_sha256': record_sha256,
        'retry_assignment_id': retry_id,
        'd6_head': gate_mod.SOURCE,
        'retried_at': gate_mod.NOW,
        'pm_session_id': 'pm-start-retry',
    }


def _allowed_audit(assignment_id, *, reason_code='OWNER_POLICY_ALLOWED'):
    return {
        'attempt_id': new_id(),
        'worker_key': 'claude-developer',
        'action': 'START_RETRY',
        'decision': 'ALLOWED',
        'reason_code': reason_code,
        'policy_sha256': 'a' * 64,
        'at': gate_mod.NOW,
        'assignment_id': assignment_id,
        'source_sha': gate_mod.SOURCE,
        'contract_digest': gate_mod.CONTRACT,
    }


class AccountSidePredicateTests(unittest.TestCase):
    """Acceptance 1: one predicate decides from a stored failed Developer record alone."""

    def test_accepts_no_change_quota_stops_and_empty_status_failures(self):
        self.assertTrue(start_failure.is_account_side_failure(_quota_developer('claude')))
        self.assertTrue(start_failure.is_account_side_failure(_quota_developer('agy')))
        self.assertTrue(start_failure.is_account_side_failure(_status_developer()))
        self.assertTrue(start_failure.is_account_side_failure(
            _status_developer(claude_failure_evidence=dict(status_pure.EVIDENCE, num_turns=0))))

    def test_rejects_true_start_failures_and_incomplete_evidence(self):
        self.assertFalse(start_failure.is_account_side_failure(pure.failed_developer()))
        self.assertFalse(start_failure.is_account_side_failure(
            pure.failed_developer(provider_profile='agy', error_code='AGY_CONFIG_INVALID')))
        self.assertFalse(start_failure.is_account_side_failure(
            _quota_developer('claude', progress=dict(
                _quota_developer('claude')['progress'], changed_files=['src.py']))))
        self.assertFalse(start_failure.is_account_side_failure(
            _quota_developer('agy', execution=dict(
                _quota_developer('agy')['execution'], cleanup_status='UNKNOWN'))))
        self.assertFalse(start_failure.is_account_side_failure(
            _status_developer(claude_failure_evidence=dict(status_pure.EVIDENCE, num_turns=2))))
        self.assertFalse(start_failure.is_account_side_failure(
            _status_developer(execution=dict(status_pure.EXECUTION, native_session_id='s' * 16))))
        self.assertFalse(start_failure.is_account_side_failure(None))
        self.assertFalse(start_failure.is_account_side_failure('not-a-dict'))


class AccountSideAllowanceTableTests(unittest.TestCase):
    """Acceptances 2, 3, 5 & F2: CLI allowance and dispatch gate agree on every record."""

    def setUp(self):
        self.policy_path = worker_policy_fixture.install(self)
        repository = patch.object(
            worker_dispatch, 'repository_config',
            return_value={'slug': 'davidcatcat/davidcattoolsproject',
                          'dispatch_issue': 289, 'dispatch_evidence_pr': 283})
        repository.start()
        self.addCleanup(repository.stop)

    def _gate_admits(self, stored, audit, current_failed):
        retry = gate_mod.retry_of(current_failed)
        current = {
            'task_id': new_id(),
            'record_sha256': 'e' * 64,
            'task_binding': {'contract_digest': gate_mod.CONTRACT},
            'developer': current_failed,
            'completion': gate_mod.waiting_completion(),
            'dispatch_audit': list(audit),
        }
        if stored is not None:
            current['start_failures'] = stored
        changes = {'developer': retry}
        if not isinstance(stored, list) or len(stored) < worker_dispatch.MAX_START_RETRIES_PER_TASK:
            changes['start_failures'] = (list(stored) if isinstance(stored, list) else []) + [
                _archive(current_failed, retry['assignment_id'], record_sha256=current['record_sha256'])
            ]
        expected = {
            'developer': copy.deepcopy(current_failed),
            'completion': copy.deepcopy(current['completion']),
            'd6_unchanged': lambda source_sha, write_paths=None: True,
        }
        denial = worker_dispatch.authorize_task_store_change(current, changes, expected)
        return denial is None, (None if denial is None else denial.dispatch_code)

    def test_cli_and_dispatch_gate_agree_across_table(self):
        q1_id, q2_id, q3_id, t1_id, t2_id = (new_id() for _ in range(5))
        q1 = _quota_developer('claude', assignment_id=new_id(), session_id='dev-q1')
        q2 = _quota_developer('claude', assignment_id=new_id(), session_id='dev-q2')
        q3 = _status_developer(assignment_id=new_id(), session_id='dev-q3')
        t1 = gate_mod.blocked(gate_mod.claude_developer(), assignment_id=new_id(), session_id='dev-t1')
        t2 = gate_mod.blocked(gate_mod.claude_developer(), assignment_id=new_id(), session_id='dev-t2')
        current_true = gate_mod.blocked(gate_mod.claude_developer())

        cases = [
            ('empty', [], [], 0, True),
            ('two_account_side', [_archive(q1, q1_id), _archive(q2, q2_id)],
             [_allowed_audit(q1_id), _allowed_audit(q2_id)], 0, True),
            ('three_account_side', [_archive(q1, q1_id), _archive(q2, q2_id), _archive(q3, q3_id)],
             [_allowed_audit(q1_id), _allowed_audit(q2_id), _allowed_audit(q3_id)], 0, True),
            ('two_account_side_one_true',
             [_archive(q1, q1_id), _archive(q2, q2_id), _archive(t1, t1_id)],
             [_allowed_audit(q1_id), _allowed_audit(q2_id), _allowed_audit(t1_id)], 1, True),
            ('two_true_with_account_side',
             [_archive(q1, q1_id), _archive(t1, t1_id), _archive(t2, t2_id)],
             [_allowed_audit(q1_id), _allowed_audit(t1_id), _allowed_audit(t2_id)], 2, False),
            ('unarchived_account_side_after_full_archive',
             [_archive(q1, q1_id), _archive(q2, q2_id)],
             [_allowed_audit(q1_id), _allowed_audit(q2_id),
              _allowed_audit(new_id(), reason_code=start_failure.ACCOUNT_SIDE_RETRY_REASON_CODE),
              _allowed_audit(new_id(), reason_code=start_failure.ACCOUNT_SIDE_RETRY_REASON_CODE)],
             0, True),
            ('unarchived_true_after_full_archive',
             [_archive(q1, q1_id), _archive(q2, q2_id)],
             [_allowed_audit(q1_id), _allowed_audit(q2_id),
              _allowed_audit(new_id(), reason_code=start_failure.ACCOUNT_SIDE_RETRY_REASON_CODE),
              _allowed_audit(new_id()), _allowed_audit(new_id())],
             2, False),
            # F2: one unreadable archive entry counts as reaching the allowance (2).
            ('one_unreadable_archive_entry', ['corrupt-entry'], [], 2, False),
            ('one_missing_failed_developer', [{'retry_assignment_id': new_id()}], [], 2, False),
            ('one_archive_missing_metadata',
             [{k: v for k, v in _archive(q1, q1_id).items() if k != 'pm_session_id'}],
             [], 2, False),
            ('one_archive_missing_failed_assignment_id',
             [_archive({k: v for k, v in q1.items() if k != 'assignment_id'}, q1_id)],
             [], 2, False),
            ('one_unreadable_audit_entry', [], ['corrupt-audit'], 2, False),
            ('account_side_audit_missing_assignment_id', [],
             [{k: v for k, v in _allowed_audit(
                 new_id(), reason_code=start_failure.ACCOUNT_SIDE_RETRY_REASON_CODE).items()
               if k not in ('assignment_id', 'source_sha', 'contract_digest')}],
             2, False),
            ('malformed_audit_dict', [],
             [{'action': 'START_RETRY', 'decision': 'ALLOWED'}], 2, False),
        ]
        for name, stored, audit, expected_count, expected_admit in cases:
            with self.subTest(case=name):
                record = {'start_failures': stored, 'dispatch_audit': audit}
                count = cli._start_retry_count(record)
                self.assertEqual(count, expected_count)
                self.assertEqual(count < worker_dispatch.MAX_START_RETRIES_PER_TASK, expected_admit)
                admitted, code = self._gate_admits(stored, audit, current_true)
                self.assertEqual(admitted, expected_admit, code)
                if not expected_admit and name in ('two_true_with_account_side',):
                    self.assertEqual(code, 'WORKER_START_RETRY_LIMIT')


class AccountSideRetryStartTests(wired.TaskRetryStartTests):
    """Acceptances 4, 6, 7 & F3: real run_task_retry_start behaviour on account-side failures."""

    def _quota_failed(self, record, **extra):
        return self.quota_stopped(record, **extra)

    def _status_failed(self, record, **extra):
        failed = dict(
            record['developer'],
            error_code='CLAUDE_STATUS_FAILED',
            claude_failure_evidence=dict(status_pure.EVIDENCE),
            execution={
                'status': 'BLOCKED', 'native_session_id': None,
                'process_exit_code': 1,
                'stdout_sha256': wired._sha256('status failure output'),
                'elapsed_ms': 21805, 'cleanup_status': 'CONFIRMED',
                'usage_source': 'UNKNOWN', 'source_bytes': None,
                'source_file_count': None, 'source_manifest_sha256': None,
            },
        )
        failed.update(extra)
        self.store.force(record['task_id'], developer=failed)
        return self.store.get(record['task_id'])

    def test_child_c_shape_two_quota_stops_and_one_status_failure_admits_next_retry(self):
        """Acceptance 4: #3495 child C shape (2 quota stops + 1 empty status failure) is admitted."""
        record = self.started_task()
        for _ in range(2):
            record = self._quota_failed(self.store.get(record['task_id']))
            status, _route = self.retry(
                record['task_id'],
                route=wired.Route(error='CLAUDE_CONFIG_INVALID'),
            )
            self.assertEqual(status, 1)
        before_status = self._status_failed(self.store.get(record['task_id']))
        self.assertEqual(len(before_status['start_failures']), 2)
        self.assertEqual(cli._start_retry_count(before_status), 0)

        status, route = self.retry(before_status['task_id'])
        self.assertEqual(status, 0)
        self.assertEqual(len(route.requests), 1)
        after = self.store.get(before_status['task_id'])
        self.assertEqual(after['developer']['state'], 'DEVELOPER_RESPONDED')
        self.assertEqual(len(after['start_failures']), task_store.MAX_START_FAILURES)

    def test_account_side_retries_after_full_archive_do_not_spend_allowance(self):
        """A3: account-side retries after start_failures is full leave allowance untouched."""
        record = self.started_task()
        for _ in range(2):
            record = self._quota_failed(self.store.get(record['task_id']))
            status, _route = self.retry(
                record['task_id'],
                route=wired.Route(error='CLAUDE_CONFIG_INVALID'),
            )
            self.assertEqual(status, 1)
        # Archive is now at MAX_START_FAILURES (2). Two more account-side failures
        # (not archived) must still leave true start retry count at 0.
        for _ in range(2):
            record = self._status_failed(self.store.get(record['task_id']))
            status, _route = self.retry(
                record['task_id'],
                route=wired.Route(error='CLAUDE_CONFIG_INVALID'),
            )
            self.assertEqual(status, 1)
        current = self.store.get(record['task_id'])
        self.assertEqual(len(current['start_failures']), task_store.MAX_START_FAILURES)
        self.assertEqual(cli._start_retry_count(current), 0)

        # Two true start failures after that are both admitted, and a third is refused.
        for _ in range(2):
            status, _route = self.retry(
                record['task_id'],
                route=wired.Route(error='CLAUDE_CONFIG_INVALID'),
            )
            self.assertEqual(status, 1)
        self.assertEqual(cli._start_retry_count(self.store.get(record['task_id'])), 2)
        self.assert_refused(record['task_id'], 'START_RETRY_LIMIT_REACHED')

    def test_failed_account_side_retry_without_raise_says_the_account_did_not_answer(self):
        """A7: a delegate that returns failure (status 1) without raising still states the message."""
        record = self._quota_failed(self.started_task())
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            status, _route = self.retry(
                record['task_id'],
                route=wired.Route(error='CLAUDE_CONFIG_INVALID'),
            )
        self.assertEqual(status, 1)
        self.assertIn('the account did not answer', stderr.getvalue())

    def test_fresh_quota_fail_still_refuses_account_side_retry(self):
        """Acceptance 6 & 7: quota gate still refuses first and says account did not answer."""
        record = self._quota_failed(self.started_task())
        with patch.object(cli.worker_availability, 'quota_refusal',
                          return_value='WORKER_QUOTA_FAIL'):
            err = self.assert_refused(record['task_id'], 'WORKER_QUOTA_FAIL')
        self.assertIn('the account did not answer', str(err))

    def test_account_side_policy_refusal_says_the_account_did_not_answer(self):
        """F3 & A7: dispatch-policy refusal still refuses and says account did not answer."""
        record = self._quota_failed(self.started_task())
        with patch.object(worker_dispatch, 'evaluate', return_value=wired.PAUSED):
            err = self.assert_refused(
                record['task_id'], 'worker dispatch denied',
                error=worker_dispatch.WorkerDispatchDenied,
            )
        self.assertEqual(err.dispatch_code, 'OWNER_PAUSED')
        self.assertIn('the account did not answer', str(err))

    def test_account_side_repair_packet_refusal_says_the_account_did_not_answer(self):
        """F3 & A7: repair-packet refusal of a stored account-side retry says account did not answer."""
        root_id = new_id()
        packet, _base = wired.review_packet(root_id, version=1, comment_id=7001)
        record, _route = self.repair_task(packet)
        record = self._status_failed(record)
        err = self.assert_refused(record['task_id'], 'START_RETRY_REPAIR_CLAIM_INVALID')
        self.assertIn('the account did not answer', str(err))

    def test_account_side_dirty_d6_refusal_says_the_account_did_not_answer(self):
        """A7: check 6 refusal of a stored account-side retry says account did not answer."""
        record = self._quota_failed(self.started_task())
        err = self.assert_refused(
            record['task_id'], 'START_RETRY_NOT_START_FAILURE',
            probe=lambda source_sha, write_paths=None: False,
        )
        self.assertIn('the account did not answer', str(err))

    def test_gw_agent_hold_refusal_wrapped_when_account_side(self):
        """F3: _account_side_retry_error preserves hold refusal code and adds message."""
        exc = LLMToolError('GW_AGENT_HELD: gw-agent dispatch is held; no Task or D6 write was made')
        wrapped = cli._account_side_retry_error(exc)
        self.assertTrue(str(wrapped).startswith('GW_AGENT_HELD'))
        self.assertIn('the account did not answer', str(wrapped))


class RealStoreArchiveMaxTests(unittest.TestCase):
    """F1: two legacy account-side archive entries + current true start failure persists in real TaskStore."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        worker_policy_fixture.install(self)
        repository = patch.object(
            worker_dispatch, 'repository_config',
            return_value={'slug': 'davidcatcat/davidcattoolsproject',
                          'dispatch_issue': 289, 'dispatch_evidence_pr': 283})
        repository.start()
        self.addCleanup(repository.stop)
        self.store = TaskStore(Path(temp.name).resolve() / 'tasks')

    def test_two_legacy_account_side_archive_entries_and_true_failure_persists(self):
        request = 'Bounded plain Developer task.'
        task_id, run_id = new_id(), new_id()
        task = _record(
            task_id, run_id, 'pm-' + new_id(), 'pm-profile', request,
            state='PM_RESPONDED', provider_type='openai-compatible',
            model='pm-model', backend='NO_NATIVE_SESSION_ID_EXPOSED',
            request_sha=hashlib.sha256(request.encode()).hexdigest(),
        )
        task.update(
            pm_route_binding={'type': 'openai-compatible', 'model': 'pm-model', 'base_url': None},
            response='PM accepted a bounded request.', error_code=None,
            pm_assignment={'schema_version': 1, 'route': 'claude', 'risk': 'LOW',
                           'goal': 'Add a focused test.',
                           'acceptance': ['the focused test passes']},
        )
        self.store.create(task)
        registration = SimpleNamespace(
            task_id=gate_mod.D6, root='/registered/root', common_dir='/repo/.git',
            branch='task-branch', trusted_agent_id='claude-developer',
            session_ref='session-ref', native_session_id=None,
        )
        snapshot = SimpleNamespace(
            head=gate_mod.SOURCE, root='/registered/root', common_dir='/repo/.git',
            branch='task-branch',
        )
        callback = cli._direct_result_callback(task, registration, gate_mod.SOURCE, test_policy='LOCAL')
        completion = gate_mod.waiting_completion()
        completion['evidence'] = {
            k: v for k, v in callback['evidence'].items()
            if k not in ('executor_task_id', 'verification_state', 'test_policy')
        }
        pending = gate_mod.claude_developer(direct_result_callback=callback)
        self.store.d6_bind_compare_and_update(
            task_id, executor_task_id=gate_mod.D6,
            expected={'schema_version': 2, 'state': 'PM_RESPONDED',
                      'developer': None, 'completion': None},
            developer=pending, completion=completion,
        )

        # Run 1 & 2: two account-side failures (quota stops) archived in start_failures.
        for idx in range(2):
            cur = self.store.get(task_id)
            dispatching = dict(cur['developer'], state='DEVELOPER_DISPATCHING',
                               provider_type='claude-cli', model='claude-test-1')
            self.store.update(task_id, developer=dispatching)
            quota_dev = dict(
                dispatching,
                state='BLOCKED',
                error_code='CLAUDE_QUOTA_EXHAUSTED',
                progress={'state': 'QUOTA_EXHAUSTED', 'head_sha': gate_mod.SOURCE,
                          'changed_files': [], 'unfinished_checks': ['UNKNOWN'],
                          'session_id': f'quota-sess-{idx}'},
                execution={'status': 'BLOCKED', 'native_session_id': None,
                           'process_exit_code': 1, 'stdout_sha256': 'b' * 64,
                           'elapsed_ms': 10, 'cleanup_status': 'CONFIRMED',
                           'usage_source': 'UNKNOWN', 'source_bytes': None,
                           'source_file_count': None, 'source_manifest_sha256': None},
            )
            self.store.update(task_id, developer=quota_dev)
            cur = self.store.get(task_id)
            retry = gate_mod.retry_of(quota_dev)
            retry.pop('progress', None)
            self.store.d6_bind_compare_and_update(
                task_id, executor_task_id=gate_mod.D6,
                expected={'schema_version': 2, 'state': 'PM_RESPONDED',
                          'developer': quota_dev, 'completion': cur['completion'],
                          'd6_unchanged': lambda s, write_paths=None: True},
                developer=retry,
                start_failures=list(cur.get('start_failures', [])) + [
                    _archive(quota_dev, retry['assignment_id'], record_sha256=cur['record_sha256'])
                ],
            )

        # Run 3: true start failure (CLAUDE_CONFIG_INVALID) while start_failures is at max (2).
        cur = self.store.get(task_id)
        self.assertEqual(len(cur['start_failures']), task_store.MAX_START_FAILURES)
        dispatching = dict(cur['developer'], state='DEVELOPER_DISPATCHING',
                           provider_type='claude-cli', model='claude-test-1')
        self.store.update(task_id, developer=dispatching)
        true_fail = gate_mod.blocked(dispatching, code='CLAUDE_CONFIG_INVALID')
        self.store.update(task_id, developer=true_fail)

        # Retry 3 via run_task_retry_start must be admitted AND persist without exceeding MAX_START_FAILURES.
        class _RealStoreRoute(wired.Route):
            def __call__(self, route_obj, request, **kwargs):
                result = super().__call__(route_obj, request, **kwargs)
                result.session_id = '00000000-0000-4000-8000-000000000001'
                return result

        route = _RealStoreRoute()
        with patch.object(cli, '_delegate_d6_binding', return_value=(registration, snapshot)), \
                patch.object(cli.task_completion, 'validate_task_binding', return_value=None), \
                patch.object(cli.task_completion, 'bind_executor_task',
                             return_value=(registration, snapshot)), \
                patch.object(cli.task_completion, 'read_d6_registration', return_value=registration), \
                patch.object(cli.task_completion, 'collect_git_snapshot', return_value=snapshot), \
                patch.object(cli.task_completion, '_worktree_diff',
                             return_value=(['src.py'], b'diff --git a/src.py b/src.py\n')), \
                patch.object(cli, '_delegate_timeout', return_value=600), \
                patch.object(cli, 'load_route_config',
                             return_value={'routes': {'claude': {'denied_dirs': []}}}), \
                patch.object(cli, '_claude_developer_profile',
                             return_value=('fixture-model', 'medium', '/nonexistent/config')), \
                patch.object(cli.shutil, 'which', return_value='/nonexistent/bin/claude'), \
                patch.object(cli, '_DiagnosedClaudeRoute', side_effect=lambda cfg: SimpleNamespace()), \
                patch.object(cli, 'for_platform', return_value=wired.Boundary()), \
                patch.object(cli, '_developer_card_prefix',
                             return_value=(wired.CARD, wired._sha256(wired.CARD))), \
                patch.object(cli, '_record_skill_delivery', return_value=None), \
                patch.object(cli, 'resolve_route_max_diff_bytes', return_value=1 << 20), \
                patch.object(cli, 'run_task_direct_result_event', return_value=0), \
                patch.object(cli, '_delegate_chain_gate',
                             side_effect=lambda a, s, b, claim: claim()), \
                patch.object(cli, '_check_delegate_repair_cap', return_value=None), \
                patch.object(cli.worker_availability, 'quota_refusal', return_value=None), \
                patch('llmtool.pm_caller.check_caller', return_value=None), \
                redirect_stdout(io.StringIO()):
            status = cli.run_task_retry_start(
                SimpleNamespace(task_id=task_id, executor_task=gate_mod.D6,
                                pm_session='pm-start-retry'),
                store=self.store,
                route_runner=route,
                d6_unchanged=lambda s, write_paths=None: True,
            )
        self.assertEqual(status, 0)
        saved = self.store.get(task_id)
        self.assertEqual(saved['developer']['state'], 'DEVELOPER_RESPONDED')
        self.assertEqual(len(saved['start_failures']), task_store.MAX_START_FAILURES)
        self.assertEqual(cli._start_retry_count(saved), 1)


if __name__ == '__main__':
    unittest.main()
