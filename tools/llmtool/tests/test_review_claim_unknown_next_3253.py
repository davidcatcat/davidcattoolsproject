"""#3253: an UNKNOWN review claim names the next review version; exit facts are content-free.

All claims, streams and runners here are synthetic. No test holds a
credential-shaped string; the free text that must never be stored is plain
filler words and a made-up path.
"""

import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import time
import unittest
from unittest.mock import patch

from llmtool import review_dispatch, task_advance, task_store
from llmtool.errors import LLMToolError

import test_review_claim_reason_1019 as base
import test_task_advance as ta


FILLER = 'filler words from a fake provider /made/up/path'
FACT_KEYS = {'exit_code', 'session_seen', 'elapsed_seconds'}


def _unknown(version=1, **changes):
    """A synthetic UNKNOWN claim with no failure reason, as task advance reads it."""
    claim = ta.unusable_claim(version, None)
    claim.update(changes)
    return claim


def _advance(testcase, claims):
    """advance() on a fake store holding the claims; nothing is dispatched."""
    store = ta.ClaimStore(ta.base_record(review_dispatch_claim=claims))
    store.record.setdefault('task_binding', {'contract_digest': 'd' * 64})
    dispatched, reads = [], []

    def github_get(path):
        reads.append(path)
        if path.startswith('issues/'):
            return []
        return ta.green_linux_ci(path, ta.PR)

    def record_dispatch(**kwargs):
        dispatched.append(kwargs)
        return {'state': 'COMPLETED', 'verdict': 'FAIL'}

    with patch.object(task_advance, '_d6_snapshot', return_value=ta.d6()), \
            patch.object(task_advance, '_review_outcomes', return_value=[]):
        result = task_advance.advance(
            task_id=ta.TASK, store=store, pr_number=17, github_get=github_get,
            dispatch_review_call=record_dispatch)
    return result, dispatched, reads


class UnknownClaimNamesNextVersionTests(unittest.TestCase):
    """A1: an UNKNOWN claim with no reason names the next free version and runs nothing."""

    def test_unknown_without_reason_names_next_version_and_dispatches_nothing(self):
        result, dispatched, reads = _advance(self, [_unknown(1)])
        self.assertEqual(result['step'], 'REVIEW_OUTCOME_UNKNOWN')
        self.assertIn('REVIEW_OUTCOME_UNKNOWN', result['codes'])
        self.assertIn('version 2', result['next'])
        self.assertEqual(result['result']['next_review_version'], 2)
        self.assertEqual(result['result']['pr'], 17)
        self.assertEqual(result['result']['head_sha'], ta.HEAD)
        self.assertEqual(dispatched, [])
        self.assertFalse(any(path.startswith('issues/') for path in reads))

    def test_next_version_is_free_across_every_stored_claim(self):
        older = dict(ta.unusable_claim(1, None, head='b' * 40), state='COMPLETED')
        result, dispatched, _ = _advance(self, [older, _unknown(2), _unknown(3)])
        self.assertEqual(result['step'], 'REVIEW_OUTCOME_UNKNOWN')
        self.assertEqual(result['result']['next_review_version'], 4)
        self.assertIn('version 4', result['next'])
        self.assertEqual(dispatched, [])

    def test_unknown_reason_value_does_not_change_the_named_step(self):
        for reason in sorted(review_dispatch.UNKNOWN_CLAIM_REASONS):
            with self.subTest(reason=reason):
                result, dispatched, _ = _advance(
                    self, [_unknown(1, unknown_reason=reason)])
                self.assertEqual(result['step'], 'REVIEW_OUTCOME_UNKNOWN')
                self.assertEqual(result['result']['next_review_version'], 2)
                self.assertEqual(dispatched, [])

    def _assert_plain_stop(self, claims):
        result, dispatched, _ = _advance(self, claims)
        self.assertEqual(result['step'], 'REVIEW_OUTCOME_UNKNOWN')
        self.assertEqual(result['codes'], ['REVIEW_OUTCOME_UNKNOWN'])
        self.assertEqual(result['next'], 'REVIEW_OUTCOME_UNKNOWN')
        self.assertIsNone(result['result'])
        self.assertEqual(dispatched, [])

    def test_bind_failure_with_a_bound_session_names_no_next_version(self):
        # The reviewer session may still be running, so no second dispatch is named.
        claim = _unknown(1, bind_failure_reason='REVIEWER_SESSION_BIND_TIMEOUT',
                         native_session_id='0123456789abcdef')
        self._assert_plain_stop([claim])
        self.assertIsNone(task_advance._unknown_claim_next_version(
            ta.base_record(review_dispatch_claim=[claim]), claim))

    def test_bind_failure_without_a_session_names_no_next_version(self):
        self._assert_plain_stop(
            [_unknown(1, bind_failure_reason='REVIEWER_SESSION_BIND_TIMEOUT')])

    def test_bound_session_without_a_reason_names_no_next_version(self):
        self._assert_plain_stop([_unknown(1, native_session_id='0123456789abcdef')])

    def test_last_formal_version_names_no_next_version(self):
        # Version 90 is the last formal version; 91 would be refused by dispatch.
        self._assert_plain_stop([_unknown(90)])
        result, _, _ = _advance(self, [_unknown(89)])
        self.assertEqual(result['result']['next_review_version'], 90)

    def test_ruling_claim_holding_the_last_version_names_no_next_version(self):
        ruling = dict(ta.unusable_claim(90, None, head='b' * 40), purpose='ruling',
                      state='COMPLETED')
        formal = _unknown(1)
        record = ta.base_record(review_dispatch_claim=[formal, ruling])
        self.assertIsNone(task_advance._unknown_claim_next_version(record, formal))

    def test_ruling_claim_raises_the_named_version(self):
        ruling = dict(ta.unusable_claim(5, None, head='b' * 40), purpose='ruling',
                      state='COMPLETED')
        formal = _unknown(1)
        record = ta.base_record(review_dispatch_claim=[formal, ruling])
        self.assertEqual(task_advance._unknown_claim_next_version(record, formal), 6)

    def test_security_claim_does_not_move_the_formal_version(self):
        security = dict(ta.unusable_claim(91, None, head='b' * 40),
                        review_kind='security', state='COMPLETED')
        formal = _unknown(1)
        record = ta.base_record(review_dispatch_claim=[formal, security])
        self.assertEqual(task_advance._unknown_claim_next_version(record, formal), 2)

    def test_security_unknown_claim_names_no_next_version(self):
        # A stored security claim at version 91 is not a formal claim: no formal
        # next version is named from it (dispatch would refuse 92 as a formal one).
        security = dict(_unknown(91), review_kind='security')
        self.assertIsNone(task_advance._unknown_claim_next_version(
            ta.base_record(review_dispatch_claim=[security]), security))

    def test_claimed_claim_keeps_the_existing_stop(self):
        claimed = dict(_unknown(1), state='CLAIMED')
        result, dispatched, _ = _advance(self, [claimed])
        self.assertEqual(result['step'], 'REVIEW_OUTCOME_UNKNOWN')
        self.assertEqual(result['codes'], ['REVIEW_OUTCOME_UNKNOWN'])
        self.assertEqual(result['next'], 'REVIEW_OUTCOME_UNKNOWN')
        self.assertIsNone(result['result'])
        self.assertEqual(dispatched, [])

    def test_unknown_with_failure_reason_keeps_the_automatic_rerun(self):
        record = ta.base_record(review_dispatch_claim=[ta.unusable_claim()])
        self.assertEqual(task_advance.decide(record, ta.d6(), ta.PR, {}),
                         'REVIEW_REDISPATCH')
        self.assertIsNone(task_advance._unknown_claim_next_version(
            record, ta.unusable_claim()))
        # With an older claim on the head, decide() keeps the existing named stop.
        claims = [ta.unusable_claim(1, 'VERDICT_NOT_JSON'), ta.unusable_claim(2)]
        self.assertEqual(task_advance.decide(
            ta.base_record(review_dispatch_claim=claims), ta.d6(), ta.PR, {}),
            'REVIEW_UNUSABLE_STOPPED')

    def test_unknown_with_failure_reason_still_reruns_once_in_advance(self):
        store = ta.ClaimStore(ta.base_record(review_dispatch_claim=[ta.unusable_claim()]))
        store.record.setdefault('task_binding', {'contract_digest': 'd' * 64})
        contract = 'd' * 64
        dispatched = []

        def read_receipt(*, store, task_id, claim):
            return {'task_id': task_id, 'pr': claim.get('pr'),
                    'head': claim.get('head_sha'), 'version': claim.get('version'),
                    'reviewer_task': claim.get('reviewer_task'),
                    'failure_reason': claim.get('failure_reason'),
                    'not_a_verdict': True, 'contract_digest': contract}

        def github_get(path):
            if path.startswith('issues/'):
                return []
            return ta.green_linux_ci(path, ta.PR)

        def record_dispatch(**kwargs):
            dispatched.append(kwargs)
            return {'state': 'COMPLETED', 'verdict': 'FAIL'}

        with patch.object(task_advance, '_d6_snapshot', return_value=ta.d6()), \
                patch.object(task_advance, '_review_outcomes', return_value=[]), \
                patch.object(review_dispatch, 'read_refusal_receipt',
                             side_effect=read_receipt), \
                patch.object(review_dispatch, 'mark_refusal_rerun', return_value=True):
            result = task_advance.advance(
                task_id=ta.TASK, store=store, pr_number=17, github_get=github_get,
                dispatch_review_call=record_dispatch)
        self.assertEqual(result['step'], 'DISPATCH_REVIEW')
        self.assertEqual([call['version'] for call in dispatched], [2])


class ExitFactsStoreShapeTests(unittest.TestCase):
    """A3: the store checks the exit facts strictly; older claims stay valid."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base._install_worker_policy(self)

    def _legacy(self):
        stamp = '2026-11-28T00:00:00Z'
        return {
            'executor_task': base.EXECUTOR, 'pr': base.PR, 'head_sha': base.HEAD,
            'version': 1, 'state': 'UNKNOWN', 'reviewer_task': base.REVIEWER,
            'native_session_id': None, 'account_mode': 'CODEX_CLI',
            'claimed_at': stamp, 'updated_at': stamp,
        }

    def _store(self, claim):
        return base._make_store(Path(self.temp.name) / 'store', provider_profile='agy',
                                claims=[claim])

    def test_older_claim_without_the_fields_stays_valid(self):
        for extra in ({}, {'unknown_reason': 'CAUSE_NOT_ESTABLISHED'}):
            with self.subTest(extra=extra), tempfile.TemporaryDirectory() as sub:
                claim = dict(self._legacy(), **extra)
                store = base._make_store(Path(sub) / 'store', provider_profile='agy',
                                         claims=[claim])
                self.assertEqual(store.get(base.TASK)['review_dispatch_claim'][0], claim)
                self.assertNotIn('exit_facts', claim)

    def test_valid_facts_are_accepted(self):
        for facts in (
                {'exit_code': 1, 'session_seen': False, 'elapsed_seconds': 35},
                {'exit_code': -9, 'session_seen': True, 'elapsed_seconds': 0}):
            with self.subTest(facts=facts), tempfile.TemporaryDirectory() as sub:
                claim = dict(self._legacy(), unknown_reason='CAUSE_NOT_ESTABLISHED',
                             exit_facts=facts)
                store = base._make_store(Path(sub) / 'store', provider_profile='agy',
                                         claims=[claim])
                self.assertEqual(
                    store.get(base.TASK)['review_dispatch_claim'][0]['exit_facts'], facts)

    def test_malformed_facts_are_rejected(self):
        good = {'exit_code': 1, 'session_seen': False, 'elapsed_seconds': 35}
        bad_values = (
            'text', None, [], {},
            dict(good, extra=1),
            {'exit_code': 1, 'session_seen': False},
            dict(good, exit_code='1'),
            dict(good, exit_code=True),
            dict(good, exit_code=1000),
            dict(good, session_seen=0),
            dict(good, session_seen='no'),
            dict(good, elapsed_seconds=-1),
            dict(good, elapsed_seconds=1.5),
            dict(good, elapsed_seconds=False),
            dict(good, elapsed_seconds=10 ** 9),
        )
        # CLAIMED -> UNKNOWN is an allowed transition, so only the shape can refuse.
        claimed = dict(self._legacy(), state='CLAIMED')
        unknown = dict(claimed, state='UNKNOWN', unknown_reason='CAUSE_NOT_ESTABLISHED')
        store = self._store(claimed)
        for value in bad_values:
            with self.subTest(value=value):
                with self.assertRaises(LLMToolError):
                    store.compare_and_update(
                        base.TASK, expected={'review_dispatch_claim': [claimed]},
                        review_dispatch_claim=[dict(unknown, exit_facts=value)])
        self.assertEqual(store.get(base.TASK)['review_dispatch_claim'], [claimed])
        # The same update with valid facts is accepted.
        store.compare_and_update(
            base.TASK, expected={'review_dispatch_claim': [claimed]},
            review_dispatch_claim=[dict(unknown, exit_facts=good)])
        self.assertEqual(
            store.get(base.TASK)['review_dispatch_claim'][0]['exit_facts'], good)


class ExitFactsRecordedTests(unittest.TestCase):
    """A2, A5: an abnormal Reviewer exit records only content-free facts."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base._install_worker_policy(self)
        self.executor = SimpleNamespace(root='/repo/executor', common_dir='/repo/.git')
        self.reviewer = SimpleNamespace(root='/repo/reviewer')

    def _codex(self, proc, *, clock=None):
        store = base._make_store(Path(self.temp.name) / 'store', provider_profile='agy')
        preflight = (store.get(base.TASK), self.executor, base.HEAD, 'd' * 40,
                     'codex-reviewer')
        role = {'provider': 'codex', 'config_dir': None,
                'model': base.CODEX_REVIEW_MODEL, 'effort': 'high', 'source': 'roles'}
        patches = [
            patch.object(review_dispatch, '_preflight', side_effect=[preflight, preflight]),
            patch.object(review_dispatch.worker_dispatch, 'evaluate',
                         return_value=SimpleNamespace(allowed=True, reason_code='')),
            patch.object(review_dispatch, '_resolve_github_login', return_value='reviewer-user'),
            patch.object(review_dispatch, '_review_rules',
                         return_value=(base._STUB_RULES_PREFIX, base._STUB_RULES_SHA256)),
            patch.object(review_dispatch.role_config, 'resolve_role', return_value=role),
            patch.object(review_dispatch.task_completion, 'read_d6_registration',
                         return_value=self.reviewer),
            patch.object(review_dispatch.shutil, 'which', return_value='/bin/codex'),
            patch.object(review_dispatch.subprocess, 'run', return_value=proc),
        ]
        if clock is not None:
            # review_dispatch reads only time.monotonic and time.time; the shared
            # time module itself is left alone.
            patches.append(patch.object(review_dispatch, 'time', SimpleNamespace(
                monotonic=clock, time=time.time)))
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        with self.assertRaises(LLMToolError):
            review_dispatch.dispatch_review(
                store=store, task_id=base.TASK, executor_task=base.EXECUTOR,
                pr_number=base.PR, version=1, create_d6=lambda **_: None,
                bind_session=lambda **_: None, prompt_renderer=lambda *_: 'prompt')
        return store.get(base.TASK)['review_dispatch_claim'][0]

    def test_fast_exit_without_a_session_records_the_exit_facts(self):
        proc = SimpleNamespace(returncode=1, stdout=b'', stderr=FILLER.encode('utf-8'))
        claim = self._codex(proc, clock=iter((1000.0, 1035.6)).__next__)
        self.assertEqual(claim['state'], 'UNKNOWN')
        self.assertEqual(claim['unknown_reason'], 'CAUSE_NOT_ESTABLISHED')
        self.assertNotIn('failure_reason', claim)
        self.assertEqual(claim['exit_facts'], {
            'exit_code': 1, 'session_seen': False, 'elapsed_seconds': 35})
        self.assertEqual(set(claim['exit_facts']), FACT_KEYS)

    def test_session_seen_is_true_when_the_stream_held_a_thread(self):
        stream = (json.dumps({'type': 'thread.started', 'thread_id': '0123456789abcdef'})
                  + '\n' + json.dumps({'type': 'turn.failed', 'error': FILLER}) + '\n')
        proc = SimpleNamespace(returncode=2, stdout=stream.encode('utf-8'), stderr=b'')
        claim = self._codex(proc)
        facts = claim['exit_facts']
        self.assertEqual((facts['exit_code'], facts['session_seen']), (2, True))
        self.assertGreaterEqual(facts['elapsed_seconds'], 0)

    def test_no_output_text_is_stored_anywhere_in_the_claim(self):
        stream = json.dumps({'type': 'error', 'message': FILLER}) + '\n'
        proc = SimpleNamespace(returncode=3, stdout=stream.encode('utf-8'),
                               stderr=FILLER.encode('utf-8'))
        claim = self._codex(proc)
        dumped = json.dumps(claim)
        self.assertNotIn('filler', dumped)
        self.assertNotIn('/made/up/path', dumped)
        self.assertEqual(set(claim['exit_facts']), FACT_KEYS)
        self.assertEqual(claim['exit_facts']['session_seen'], False)

    def test_quota_exit_keeps_its_reason_and_also_records_facts(self):
        proc = SimpleNamespace(returncode=1, stdout=b'{"error":"usage limit reached"}\n',
                               stderr=b'')
        claim = self._codex(proc)
        self.assertEqual(claim['unknown_reason'], 'QUOTA_OR_USAGE_LIMIT')
        self.assertEqual(claim['exit_facts']['exit_code'], 1)

    def test_closed_reason_set_is_unchanged(self):
        self.assertEqual(review_dispatch.UNKNOWN_CLAIM_REASONS, frozenset((
            'QUOTA_OR_USAGE_LIMIT', 'REVIEWER_NOT_STARTED', 'CAUSE_NOT_ESTABLISHED')))


class ExitFactsHelperTests(unittest.TestCase):
    """The validator and the session probes keep to facts."""

    def test_validator_is_strict(self):
        good = {'exit_code': 0, 'session_seen': True, 'elapsed_seconds': 1}
        self.assertTrue(review_dispatch.valid_exit_facts(good))
        self.assertFalse(review_dispatch.valid_exit_facts(dict(good, exit_code=True)))
        self.assertFalse(review_dispatch.valid_exit_facts(dict(good, more=1)))
        self.assertFalse(review_dispatch.valid_exit_facts(None))

    def test_session_probes_ignore_malformed_input(self):
        for raw in (None, 'text', b'', b'\xff\xfe', b'not json\n', b'[1]\n',
                    b'{"type":"thread.started"}\n',
                    b'{"type":"thread.started","thread_id":""}\n'):
            with self.subTest(raw=raw):
                self.assertFalse(review_dispatch._codex_session_seen(raw))
        self.assertTrue(review_dispatch._codex_session_seen(
            b'junk\n{"type":"thread.started","thread_id":"0123456789abcdef"}\n'))
        self.assertFalse(review_dispatch._agy_session_seen(b'{"status":"ERROR"}'))
        self.assertTrue(review_dispatch._agy_session_seen(
            json.dumps({'conversation_id': base.SESSION}).encode('utf-8')))

    def test_exit_facts_builder_returns_none_out_of_range(self):
        self.assertIsNone(review_dispatch._exit_facts(True, False, 0.0))
        self.assertIsNone(review_dispatch._exit_facts(1000, False, 0.0))
        self.assertIsNone(review_dispatch._exit_facts(1, False, None))


if __name__ == '__main__':
    unittest.main()
