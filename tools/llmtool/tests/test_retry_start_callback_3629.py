"""#3629: a start retry keeps the result callback binding of the failed start.

Design: docs/design/start-failure-retry-2188.md (the #3629 update).

What runs for real: _direct_result_callback (it builds every callback used
here), _start_retry_callback_kept and the checks of _start_retry_claim that
run before the chain lock. Nothing is written: the claim that
_start_retry_claim returns is never called, and no store, D6, Git, route or
network is used.

Test data (Owner #763 A): plain English prose and SHA digests of fixed prose
only. No credential-shaped strings.
"""

import copy
import hashlib
import unittest
from types import SimpleNamespace

from llmtool import task_submission_cli as cli
from llmtool.errors import LLMToolError


def _sha1(text):
    return hashlib.sha1(text.encode('utf-8')).hexdigest()


def _sha256(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


D6 = 'retry-callback-d6'
OTHER_D6 = 'retry-callback-other-d6'
HEAD = _sha1('retry callback fixture head')
TASK_ID = _sha256('retry callback fixture task')[:32]
RUN_ID = _sha256('retry callback fixture run')[:32]
CONTRACT = _sha256('retry callback fixture contract')
READ = ['docs/retry_callback_context.md']
WRITE = ['docs/retry_callback_note.md']
ACCEPTANCE = ['The note states the retry outcome.']
EGRESS = 'Plain fixture prose only.'

# Evidence fields that are not part of the binding: they change while a run
# reports its result, or only restate another field.
NOT_BOUND = {'result_head', 'verification_state', 'executor_native_session'}

REGISTRATION = SimpleNamespace(
    task_id=D6, trusted_agent_id='fixture-developer', session_ref='fixture-session-ref',
    native_session_id=None, root='/fixture/root', common_dir='/fixture/common',
    branch='task/retry-callback')
SNAPSHOT = SimpleNamespace(head=HEAD)


def _task():
    return {'task_id': TASK_ID, 'run_id': RUN_ID,
            'task_binding': {'task_id': TASK_ID, 'contract_digest': CONTRACT}}


def _callback(policy='LOCAL'):
    return cli._direct_result_callback(_task(), REGISTRATION, HEAD, test_policy=policy)


def _completion():
    return {'state': 'WAITING_EXECUTOR', 'executor_task_id': D6,
            'evidence': {'source_sha': HEAD, 'result_head': None}}


def _developer(route, *, policy='LOCAL', state='BLOCKED'):
    record = {
        'assignment_id': _sha256(route + state)[:32], 'selection_source': 'PM',
        'state': state, 'provider_profile': route, 'source_sha': HEAD,
        'owner_assignment_ref': None, 'read_paths': list(READ),
        'write_paths': list(WRITE), 'acceptance': list(ACCEPTANCE),
        'egress_basis': EGRESS, 'direct_result_callback': _callback(policy),
    }
    if route == 'claude':
        record['executor_task_id'] = D6
    return record


def _probe(*_args, **_kwargs):
    return True


def _claim(failed, rebuilt):
    task = dict(_task(), developer=failed, completion=_completion())
    return cli._start_retry_claim(
        None, None, task, failed, rebuilt, _completion(), REGISTRATION, SNAPSHOT,
        None, _probe)


class CallbackKeptTests(unittest.TestCase):

    def test_same_binding_is_kept(self):
        self.assertTrue(cli._start_retry_callback_kept(
            {'direct_result_callback': _callback()},
            {'direct_result_callback': _callback()}))

    def test_every_evidence_field_is_bound_or_named_as_not_bound(self):
        evidence = set(_callback()['evidence'])
        bound = set(cli._START_RETRY_CALLBACK_FIELDS)
        self.assertEqual(bound & NOT_BOUND, set())
        self.assertEqual(evidence, bound | NOT_BOUND)

    def test_each_bound_field_changed_alone_refuses(self):
        for field in cli._START_RETRY_CALLBACK_FIELDS:
            for side in ('failed', 'rebuilt'):
                with self.subTest(field=field, side=side):
                    failed = {'direct_result_callback': _callback()}
                    rebuilt = {'direct_result_callback': _callback()}
                    target = failed if side == 'failed' else rebuilt
                    target['direct_result_callback']['evidence'][field] = 'another value'
                    self.assertFalse(cli._start_retry_callback_kept(failed, rebuilt))

    def test_each_bound_field_absent_from_one_record_refuses(self):
        for field in cli._START_RETRY_CALLBACK_FIELDS:
            for side in ('failed', 'rebuilt'):
                with self.subTest(field=field, side=side):
                    failed = {'direct_result_callback': _callback()}
                    rebuilt = {'direct_result_callback': _callback()}
                    target = failed if side == 'failed' else rebuilt
                    del target['direct_result_callback']['evidence'][field]
                    self.assertFalse(cli._start_retry_callback_kept(failed, rebuilt))

    def test_bound_field_absent_from_both_records_refuses(self):
        failed = {'direct_result_callback': _callback()}
        rebuilt = {'direct_result_callback': _callback()}
        for record in (failed, rebuilt):
            del record['direct_result_callback']['evidence']['test_policy']
        self.assertFalse(cli._start_retry_callback_kept(failed, rebuilt))

    def test_another_verification_policy_refuses_in_both_directions(self):
        local = {'direct_result_callback': _callback('LOCAL')}
        remote = {'direct_result_callback': _callback('REMOTE_RECEIPT')}
        self.assertFalse(cli._start_retry_callback_kept(local, remote))
        self.assertFalse(cli._start_retry_callback_kept(remote, local))

    def test_equal_values_of_another_type_refuse(self):
        failed = {'direct_result_callback': _callback()}
        rebuilt = {'direct_result_callback': _callback()}
        failed['direct_result_callback']['evidence']['run_id'] = 1
        rebuilt['direct_result_callback']['evidence']['run_id'] = True
        self.assertFalse(cli._start_retry_callback_kept(failed, rebuilt))

    def test_callback_executor_task_changed_or_absent_refuses(self):
        for change in ('other', 'absent'):
            for side in ('failed', 'rebuilt'):
                with self.subTest(change=change, side=side):
                    failed = {'direct_result_callback': _callback()}
                    rebuilt = {'direct_result_callback': _callback()}
                    target = (failed if side == 'failed' else rebuilt)['direct_result_callback']
                    if change == 'other':
                        target['executor_task_id'] = OTHER_D6
                    else:
                        del target['executor_task_id']
                    self.assertFalse(cli._start_retry_callback_kept(failed, rebuilt))

    def test_missing_or_malformed_callback_refuses(self):
        good = {'direct_result_callback': _callback()}
        no_evidence = {'direct_result_callback': dict(_callback(), evidence=None)}
        for bad in ({}, {'direct_result_callback': None},
                    {'direct_result_callback': 'fixture text'}, no_evidence, None,
                    'fixture text'):
            with self.subTest(bad=repr(bad)[:40]):
                self.assertFalse(cli._start_retry_callback_kept(bad, good))
                self.assertFalse(cli._start_retry_callback_kept(good, bad))

    def test_fields_outside_the_binding_do_not_refuse(self):
        failed = {'direct_result_callback': _callback()}
        rebuilt = {'direct_result_callback': _callback()}
        rebuilt['direct_result_callback']['evidence']['verification_state'] = 'another value'
        self.assertTrue(cli._start_retry_callback_kept(failed, rebuilt))

    def test_the_records_are_not_changed(self):
        failed = {'direct_result_callback': _callback()}
        rebuilt = {'direct_result_callback': _callback('REMOTE_RECEIPT')}
        before = copy.deepcopy((failed, rebuilt))
        cli._start_retry_callback_kept(failed, rebuilt)
        self.assertEqual((failed, rebuilt), before)


class RetryClaimTests(unittest.TestCase):
    """The shared check of every route refuses before the chain lock."""

    def test_same_callback_reaches_the_claim_on_each_route(self):
        for route in ('claude', 'agy'):
            with self.subTest(route=route):
                claim = _claim(_developer(route),
                               _developer(route, state='DEVELOPER_PENDING'))
                self.assertTrue(callable(claim))

    def test_another_verification_policy_refuses_on_each_route(self):
        for route in ('claude', 'agy'):
            for old, new in (('LOCAL', 'REMOTE_RECEIPT'), ('REMOTE_RECEIPT', 'LOCAL')):
                with self.subTest(route=route, old=old, new=new):
                    with self.assertRaises(LLMToolError) as raised:
                        _claim(_developer(route, policy=old),
                               _developer(route, policy=new, state='DEVELOPER_PENDING'))
                    text = str(raised.exception)
                    self.assertTrue(text.startswith('START_RETRY_CONFLICT'), text)
                    self.assertIn('result callback', text)

    def test_another_contract_in_the_callback_refuses_on_each_route(self):
        for route in ('claude', 'agy'):
            with self.subTest(route=route):
                rebuilt = _developer(route, state='DEVELOPER_PENDING')
                rebuilt['direct_result_callback']['evidence']['contract_digest'] = (
                    _sha256('another fixture contract'))
                with self.assertRaises(LLMToolError) as raised:
                    _claim(_developer(route), rebuilt)
                self.assertTrue(str(raised.exception).startswith('START_RETRY_CONFLICT'))

    def test_failed_record_without_a_callback_refuses_on_each_route(self):
        for route in ('claude', 'agy'):
            with self.subTest(route=route):
                failed = _developer(route)
                del failed['direct_result_callback']
                with self.assertRaises(LLMToolError) as raised:
                    _claim(failed, _developer(route, state='DEVELOPER_PENDING'))
                self.assertTrue(str(raised.exception).startswith('START_RETRY_CONFLICT'))


if __name__ == '__main__':
    unittest.main()
