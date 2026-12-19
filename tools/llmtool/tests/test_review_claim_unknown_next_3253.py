"""#3253: an UNKNOWN review claim gets a named next step and content-free exit facts.

All claims here are synthetic and every runner is a fake: no Reviewer process,
network or GitHub call happens.
"""

import json
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import review_dispatch, task_advance
from llmtool.errors import LLMToolError

import test_review_claim_reason_1019 as reason_tests
import test_task_advance as advance_tests
from test_task_advance import HEAD, PR, TASK, ClaimStore, base_record, d6, unusable_claim


_code_tree_patch = None
_fast_forward_patch = None


def setUpModule():
    # Same stubs as test_task_advance: advance must not read a live checkout.
    global _code_tree_patch, _fast_forward_patch
    _code_tree_patch = patch('llmtool.source_freshness.code_tree', return_value='d' * 64)
    _code_tree_patch.start()
    _fast_forward_patch = patch('llmtool.task_advance._fast_forward_installed_checkout',
                                return_value=None)
    _fast_forward_patch.start()


def tearDownModule():
    _code_tree_patch.stop()
    _fast_forward_patch.stop()


def unknown_claim(version=1, **extra):
    """A synthetic UNKNOWN claim with no failure_reason and no session."""
    claim = unusable_claim(version, None)
    claim.update(extra)
    return claim


def run_advance(record, *, reruns=None):
    """Run one advance with fakes; return (result, dispatch calls, comment reads)."""
    store = ClaimStore(record)
    contract = 'd' * 64
    store.record.setdefault('task_binding', {'contract_digest': contract})
    dispatched, reads = [], []
    reruns = {} if reruns is None else reruns

    def github_get(path):
        reads.append(path)
        if path.startswith('issues/'):
            return []
        return advance_tests.green_linux_ci(path, PR)

    def read_receipt(*, store, task_id, claim):
        receipt = {'task_id': task_id, 'pr': claim.get('pr'),
                   'head': claim.get('head_sha'), 'version': claim.get('version'),
                   'reviewer_task': claim.get('reviewer_task'),
                   'failure_reason': claim.get('failure_reason'),
                   'not_a_verdict': True, 'contract_digest': contract}
        if claim.get('version') in reruns:
            receipt['rerun'] = {'version': reruns[claim['version']], 'at': 'then'}
        return receipt

    def mark_rerun(*, store, task_id, claim, contract_digest, rerun_version):
        reruns[claim['version']] = rerun_version
        return True

    def record_dispatch(**kwargs):
        dispatched.append(kwargs)
        return {'state': 'COMPLETED', 'verdict': 'FAIL'}

    with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
            patch.object(task_advance, '_review_outcomes', return_value=[]), \
            patch.object(review_dispatch, 'read_refusal_receipt', side_effect=read_receipt), \
            patch.object(review_dispatch, 'mark_refusal_rerun', side_effect=mark_rerun):
        result = task_advance.advance(task_id=TASK, store=store, pr_number=17,
                                      github_get=github_get,
                                      dispatch_review_call=record_dispatch)
    return result, dispatched, reads


class UnknownClaimNextVersionTests(unittest.TestCase):
    """Acceptance 1: name the next free version; never run it."""

    def test_unknown_claim_with_reason_and_no_session_names_next_version(self):
        for extra in ({'unknown_reason': 'CAUSE_NOT_ESTABLISHED'},
                      {'unknown_reason': 'REVIEWER_NOT_STARTED'},
                      {}):
            with self.subTest(extra=extra):
                record = base_record(review_dispatch_claim=[unknown_claim(**extra)])
                result, dispatched, reads = run_advance(record)
                self.assertEqual(result['step'], 'REVIEW_OUTCOME_UNKNOWN')
                self.assertEqual(result['codes'], ['REVIEW_OUTCOME_UNKNOWN'])
                self.assertEqual(result['next'], 'DISPATCH_REVIEW version=2')
                self.assertEqual(result['result'], {
                    'pr': 17, 'head_sha': HEAD, 'after_version': 1, 'version': 2})
                self.assertEqual(dispatched, [])
                self.assertFalse(any(path.startswith('issues/') for path in reads))

    def test_next_version_is_above_every_claim_on_the_pr(self):
        older = dict(unusable_claim(1, None, head='b' * 40), state='COMPLETED')
        record = base_record(review_dispatch_claim=[older, unknown_claim(2)])
        result, dispatched, _ = run_advance(record)
        self.assertEqual(result['next'], 'DISPATCH_REVIEW version=3')
        self.assertEqual(result['result']['version'], 3)
        self.assertEqual(dispatched, [])

    def test_ruling_claim_version_is_counted(self):
        ruling = {'executor_task': 'executor-1', 'pr': 17, 'head_sha': HEAD, 'version': 5,
                  'state': 'COMPLETED', 'purpose': 'dispute_ruling'}
        record = base_record(review_dispatch_claim=[unknown_claim(1), ruling])
        result, _, _ = run_advance(record)
        self.assertEqual(result['next'], 'DISPATCH_REVIEW version=6')

    def test_unknown_claim_with_failure_reason_keeps_the_automatic_rerun(self):
        record = base_record(review_dispatch_claim=[unusable_claim()])
        result, dispatched, _ = run_advance(record)
        self.assertEqual(result['step'], 'DISPATCH_REVIEW')
        self.assertEqual(result['codes'], ['REVIEW_REDISPATCHED', 'NO_FINAL_MESSAGE'])
        self.assertEqual(len(dispatched), 1)
        self.assertEqual(dispatched[0]['version'], 2)

    def test_claimed_claim_keeps_the_existing_stop(self):
        claimed = unknown_claim(1, state='CLAIMED')
        record = base_record(review_dispatch_claim=[claimed])
        result, dispatched, _ = run_advance(record)
        self.assertEqual(result['step'], 'REVIEW_OUTCOME_UNKNOWN')
        self.assertEqual(result['next'], 'REVIEW_OUTCOME_UNKNOWN')
        self.assertIsNone(result['result'])
        self.assertEqual(dispatched, [])

    def test_unrecognised_failure_reason_text_names_nothing(self):
        record = base_record(review_dispatch_claim=[
            unusable_claim(1, 'NOT-A-KNOWN-REASON')])
        result, dispatched, _ = run_advance(record)
        self.assertEqual(result['step'], 'REVIEW_OUTCOME_UNKNOWN')
        self.assertEqual(result['next'], 'REVIEW_OUTCOME_UNKNOWN')
        self.assertEqual(dispatched, [])


class UnknownClaimLiveSessionTests(unittest.TestCase):
    """F1: no next version while the original Reviewer session may still run."""

    def test_bind_failure_with_session_names_no_dispatch(self):
        for reason in ('REVIEWER_SESSION_BIND_FAILED', 'REVIEWER_SESSION_BIND_TIMEOUT'):
            with self.subTest(reason=reason):
                claim = unknown_claim(1, bind_failure_reason=reason,
                                      native_session_id='session-synthetic-1')
                result, dispatched, _ = run_advance(
                    base_record(review_dispatch_claim=[claim]))
                self.assertEqual(result['step'], 'REVIEW_OUTCOME_UNKNOWN')
                self.assertEqual(result['next'], 'REVIEW_OUTCOME_UNKNOWN')
                self.assertIsNone(result['result'])
                self.assertEqual(dispatched, [])

    def test_bind_failure_without_session_id_is_still_excluded(self):
        claim = unknown_claim(1, bind_failure_reason='REVIEWER_SESSION_BIND_TIMEOUT')
        result, _, _ = run_advance(base_record(review_dispatch_claim=[claim]))
        self.assertEqual(result['next'], 'REVIEW_OUTCOME_UNKNOWN')

    def test_unknown_claim_with_native_session_names_no_dispatch(self):
        claim = unknown_claim(1, unknown_reason='CAUSE_NOT_ESTABLISHED',
                              native_session_id='session-synthetic-1')
        result, _, _ = run_advance(base_record(review_dispatch_claim=[claim]))
        self.assertEqual(result['next'], 'REVIEW_OUTCOME_UNKNOWN')
        self.assertIsNone(result['result'])

    def test_another_open_claim_on_the_head_names_no_dispatch(self):
        for state in ('CLAIMED', 'DISPATCHED'):
            with self.subTest(state=state):
                open_claim = dict(unknown_claim(1), state=state,
                                  native_session_id=('session-synthetic-1'
                                                     if state == 'DISPATCHED' else None))
                record = base_record(review_dispatch_claim=[
                    open_claim, unknown_claim(2, unknown_reason='CAUSE_NOT_ESTABLISHED')])
                claim = record['review_dispatch_claim'][1]
                self.assertIsNone(task_advance._unknown_claim_next_dispatch(record, claim))

    def test_older_bind_failure_session_blocks_a_later_sessionless_unknown(self):
        # F1 sequence: v1 UNKNOWN with a bind failure and a native session id,
        # then v2 UNKNOWN with no reason and no session on the same head.
        older = unknown_claim(1, bind_failure_reason='REVIEWER_SESSION_BIND_TIMEOUT',
                              native_session_id='session-synthetic-1')
        later = unknown_claim(2)
        record = base_record(review_dispatch_claim=[older, later])
        self.assertIsNone(task_advance._unknown_claim_next_dispatch(record, later))
        result, dispatched, _ = run_advance(record)
        self.assertEqual(result['step'], 'REVIEW_OUTCOME_UNKNOWN')
        self.assertEqual(result['next'], 'REVIEW_OUTCOME_UNKNOWN')
        self.assertIsNone(result['result'])
        self.assertEqual(dispatched, [])

    def test_older_unknown_with_session_or_bind_failure_alone_blocks(self):
        for extra in ({'native_session_id': 'session-synthetic-1'},
                      {'bind_failure_reason': 'REVIEWER_SESSION_BIND_FAILED'}):
            with self.subTest(extra=extra):
                older = unknown_claim(1, **extra)
                later = unknown_claim(2)
                record = base_record(review_dispatch_claim=[older, later])
                self.assertIsNone(task_advance._unknown_claim_next_dispatch(record, later))

    def test_older_ended_claims_do_not_block(self):
        completed = dict(unknown_claim(1), state='COMPLETED')
        sessionless = unknown_claim(2)
        later = unknown_claim(3)
        record = base_record(review_dispatch_claim=[completed, sessionless, later])
        self.assertEqual(task_advance._unknown_claim_next_dispatch(record, later),
                         {'version': 4})

    def test_open_ruling_claim_on_the_head_blocks(self):
        ruling = {'executor_task': 'executor-1', 'pr': 17, 'head_sha': HEAD, 'version': 91,
                  'state': 'DISPATCHED', 'purpose': 'dispute_ruling'}
        later = unknown_claim(1)
        record = base_record(review_dispatch_claim=[later, ruling])
        self.assertIsNone(task_advance._unknown_claim_next_dispatch(record, later))


class UnknownClaimVersionRangeTests(unittest.TestCase):
    """F2: a next version above the formal maximum is an explicit range stop."""

    def test_unknown_claim_at_version_90_stops_with_range_code(self):
        record = base_record(review_dispatch_claim=[
            unknown_claim(90, unknown_reason='CAUSE_NOT_ESTABLISHED')])
        result, dispatched, _ = run_advance(record)
        self.assertEqual(result['step'], 'REVIEW_OUTCOME_UNKNOWN')
        self.assertEqual(result['codes'],
                         ['REVIEW_OUTCOME_UNKNOWN', 'REVIEW_VERSION_RANGE_EXHAUSTED'])
        self.assertEqual(result['next'], 'REVIEW_VERSION_RANGE_EXHAUSTED')
        self.assertNotIn('DISPATCH_REVIEW', result['next'])
        self.assertEqual(dispatched, [])

    def test_version_89_still_names_version_90(self):
        record = base_record(review_dispatch_claim=[unknown_claim(89)])
        result, _, _ = run_advance(record)
        self.assertEqual(result['next'], 'DISPATCH_REVIEW version=90')
        self.assertEqual(result['codes'], ['REVIEW_OUTCOME_UNKNOWN'])

    def test_ruling_claim_at_91_stops_with_range_code(self):
        ruling = {'executor_task': 'executor-1', 'pr': 17, 'head_sha': HEAD, 'version': 91,
                  'state': 'COMPLETED', 'purpose': 'dispute_ruling'}
        record = base_record(review_dispatch_claim=[unknown_claim(1), ruling])
        result, dispatched, _ = run_advance(record)
        self.assertEqual(result['next'], 'REVIEW_VERSION_RANGE_EXHAUSTED')
        self.assertIn('REVIEW_VERSION_RANGE_EXHAUSTED', result['codes'])
        self.assertEqual(dispatched, [])

    def test_security_claim_at_91_names_the_next_formal_version(self):
        # #3795: a security claim at the head no longer lifts the next version into
        # the security range (92 was dispatched as a second security review).
        security = dict(unusable_claim(91, None), state='COMPLETED', review_kind='security',
                        review_result={'verdict': 'PASS', 'head': HEAD})
        claim = unknown_claim(1)
        record = base_record(review_dispatch_claim=[claim, security])
        named = task_advance._unknown_claim_next_dispatch(record, claim)
        self.assertEqual(named, {'version': 2})

    def test_range_constant_matches_the_dispatcher(self):
        self.assertEqual(task_advance.FORMAL_REVIEW_MAX_VERSION, 90)


class _ExitFactsBase(unittest.TestCase):
    """Borrow the fake-runner dispatch harness of the claim-reason tests."""

    setUp = reason_tests.DispatchUnknownClaimReasonTests.setUp
    _codex_role = reason_tests.DispatchUnknownClaimReasonTests._codex_role
    _agy_role = reason_tests.DispatchUnknownClaimReasonTests._agy_role
    _dispatch_codex_expecting_unknown = (
        reason_tests.DispatchUnknownClaimReasonTests._dispatch_codex_expecting_unknown)
    _dispatch_agy_expecting_unknown = (
        reason_tests.DispatchUnknownClaimReasonTests._dispatch_agy_expecting_unknown)

    def _store(self, name, **kwargs):
        return reason_tests._make_store(Path(self.temp.name) / name, **kwargs)


class ExitFactsRecordingTests(_ExitFactsBase):
    """Acceptance 2: only exit code, session-seen flag and elapsed seconds."""

    def _fake_time(self, start, end):
        ticks = iter((start, end))
        return SimpleNamespace(monotonic=lambda: next(ticks, end), time=time.time,
                               sleep=time.sleep)

    def test_codex_fast_exit_without_session_records_exit_facts(self):
        store = self._store('codex_fast', provider_profile='agy')
        proc = SimpleNamespace(returncode=2, stdout=b'', stderr=b'synthetic stderr text')
        exc, claim = self._dispatch_codex_expecting_unknown(store, proc=proc)
        self.assertEqual(claim['state'], 'UNKNOWN')
        self.assertEqual(claim['unknown_reason'], 'CAUSE_NOT_ESTABLISHED')
        self.assertEqual(set(claim['exit_facts']),
                         {'exit_code', 'session_seen', 'elapsed_seconds'})
        self.assertEqual(claim['exit_facts']['exit_code'], 2)
        self.assertIs(claim['exit_facts']['session_seen'], False)
        self.assertIsInstance(claim['exit_facts']['elapsed_seconds'], int)
        self.assertGreaterEqual(claim['exit_facts']['elapsed_seconds'], 0)
        self.assertEqual(claim['native_session_id'], None)
        self.assertNotIn('synthetic stderr text', json.dumps(claim))

    def test_codex_elapsed_seconds_use_the_process_clock(self):
        store = self._store('codex_elapsed', provider_profile='agy')
        proc = SimpleNamespace(returncode=1, stdout=b'', stderr=b'')
        with patch.object(review_dispatch, 'time', self._fake_time(100.0, 135.9)):
            _, claim = self._dispatch_codex_expecting_unknown(store, proc=proc)
        self.assertEqual(claim['exit_facts'],
                         {'exit_code': 1, 'session_seen': False, 'elapsed_seconds': 35})

    def test_codex_session_seen_after_thread_started_event(self):
        store = self._store('codex_seen', provider_profile='agy')
        stdout = (json.dumps({'type': 'thread.started',
                              'thread_id': reason_tests.SESSION}) + '\n').encode('utf-8')
        proc = SimpleNamespace(returncode=3, stdout=stdout, stderr=b'')
        _, claim = self._dispatch_codex_expecting_unknown(store, proc=proc)
        self.assertEqual(claim['exit_facts']['exit_code'], 3)
        self.assertIs(claim['exit_facts']['session_seen'], True)
        self.assertNotIn(reason_tests.SESSION, json.dumps(claim))

    def test_quota_exit_keeps_its_reason_and_also_records_facts(self):
        store = self._store('codex_quota', provider_profile='agy')
        proc = SimpleNamespace(returncode=1, stdout=b'{"error":"usage limit reached"}\n',
                               stderr=b'')
        _, claim = self._dispatch_codex_expecting_unknown(store, proc=proc)
        self.assertEqual(claim['unknown_reason'], 'QUOTA_OR_USAGE_LIMIT')
        self.assertEqual(claim['exit_facts']['exit_code'], 1)
        self.assertNotIn('usage limit', json.dumps(claim['exit_facts']))

    def test_agy_nonzero_exit_records_exit_facts(self):
        for conversation, seen in ((None, False), ('conversation-synthetic-1', True)):
            with self.subTest(seen=seen):
                body = {} if conversation is None else {'conversation_id': conversation}
                proc = SimpleNamespace(returncode=4, stdout=json.dumps(body).encode('utf-8'),
                                       stderr=b'')
                sub = self._store('agy_exit_%s' % seen, provider_profile='codex')
                _, claim = self._dispatch_agy_expecting_unknown(sub, proc=proc)
                self.assertEqual(claim['unknown_reason'], 'CAUSE_NOT_ESTABLISHED')
                self.assertEqual(claim['exit_facts']['exit_code'], 4)
                self.assertIs(claim['exit_facts']['session_seen'], seen)
                self.assertNotIn('conversation-synthetic-1', json.dumps(claim))

    def test_spawn_failure_and_timeout_record_no_exit_facts(self):
        cases = (('missing_binary', None, None, None),
                 ('spawn_oserror', None, '/bin/codex', OSError('exec failed')),
                 ('timeout', None, '/bin/codex',
                  review_dispatch.subprocess.TimeoutExpired('codex', 10)))
        for name, proc, which_path, run_exc in cases:
            with self.subTest(case=name):
                store = self._store('nofacts_' + name, provider_profile='agy')
                _, claim = self._dispatch_codex_expecting_unknown(
                    store, which_path=which_path, proc=proc, run_side_effect=run_exc)
                self.assertNotIn('exit_facts', claim)

    def test_helper_refuses_out_of_range_exit_codes(self):
        self.assertIsNone(review_dispatch._exit_facts(1000, time.monotonic(), False))
        self.assertIsNone(review_dispatch._exit_facts(True, time.monotonic(), False))
        self.assertIsNone(review_dispatch._exit_facts(None, time.monotonic(), False))
        facts = review_dispatch._exit_facts(-9, time.monotonic() + 5, True)
        self.assertEqual(facts['exit_code'], -9)
        self.assertEqual(facts['elapsed_seconds'], 0)


class ExitFactsStoreShapeTests(_ExitFactsBase):
    """Acceptance 3: strict shape; older claims without the fields stay valid."""

    def _claim(self, **extra):
        stamp = '2026-12-03T00:00:00Z'
        claim = {
            'executor_task': reason_tests.EXECUTOR, 'pr': reason_tests.PR,
            'head_sha': reason_tests.HEAD, 'version': 1, 'state': 'UNKNOWN',
            'reviewer_task': reason_tests.REVIEWER, 'native_session_id': None,
            'account_mode': 'ROLES', 'claimed_at': stamp, 'updated_at': stamp,
        }
        claim.update(extra)
        return claim

    def _accepts(self, name, claim):
        store = self._store(name, provider_profile='agy', claims=[claim])
        return store.get(reason_tests.TASK)['review_dispatch_claim'][0]

    def _rejects(self, name, claim):
        with self.assertRaises(LLMToolError):
            self._store(name, provider_profile='agy', claims=[claim])

    def test_older_claims_without_the_new_fields_stay_valid(self):
        self.assertNotIn('exit_facts', self._accepts('old_plain', self._claim()))
        self.assertNotIn('exit_facts', self._accepts(
            'old_reason', self._claim(unknown_reason='CAUSE_NOT_ESTABLISHED')))
        self.assertNotIn('exit_facts', self._accepts(
            'old_failure', self._claim(failure_reason='NO_FINAL_MESSAGE')))

    def test_exact_exit_facts_are_accepted(self):
        facts = {'exit_code': 2, 'session_seen': False, 'elapsed_seconds': 35}
        stored = self._accepts('facts_ok', self._claim(
            unknown_reason='CAUSE_NOT_ESTABLISHED', exit_facts=facts))
        self.assertEqual(stored['exit_facts'], facts)

    def test_malformed_exit_facts_are_rejected(self):
        good = {'exit_code': 2, 'session_seen': False, 'elapsed_seconds': 35}
        bad = {
            'not_a_dict': 'exit 2',
            'missing_key': {'exit_code': 2, 'session_seen': False},
            'extra_key': dict(good, output='text'),
            'bool_exit_code': dict(good, exit_code=True),
            'string_exit_code': dict(good, exit_code='2'),
            'big_exit_code': dict(good, exit_code=1000),
            'int_session_seen': dict(good, session_seen=1),
            'negative_elapsed': dict(good, elapsed_seconds=-1),
            'float_elapsed': dict(good, elapsed_seconds=1.5),
            'huge_elapsed': dict(good, elapsed_seconds=10 ** 9),
        }
        for name, facts in bad.items():
            with self.subTest(case=name):
                self._rejects('bad_' + name, self._claim(
                    unknown_reason='CAUSE_NOT_ESTABLISHED', exit_facts=facts))

    def test_exit_facts_need_an_unknown_claim_with_an_unknown_reason(self):
        facts = {'exit_code': 2, 'session_seen': False, 'elapsed_seconds': 3}
        self._rejects('no_reason', self._claim(exit_facts=facts))
        self._rejects('with_failure', self._claim(
            failure_reason='NO_FINAL_MESSAGE', exit_facts=facts))
        self._rejects('claimed', self._claim(
            state='CLAIMED', unknown_reason='CAUSE_NOT_ESTABLISHED', exit_facts=facts))

    def test_unknown_reason_set_is_unchanged(self):
        self.assertEqual(review_dispatch.UNKNOWN_CLAIM_REASONS, frozenset((
            'LOGIN_REFUSED', 'QUOTA_OR_USAGE_LIMIT', 'REVIEWER_NOT_STARTED',
            'MODEL_NOT_SUPPORTED', 'CAUSE_NOT_ESTABLISHED')))


if __name__ == '__main__':
    unittest.main()
