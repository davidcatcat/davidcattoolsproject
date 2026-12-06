"""#2680: record_review_result classifies through review_classify.

The formal review result recorder takes every decision about whether a claim is
a ruling claim, and which version it has, from ``llmtool.review_classify``. It
does not read a claim's ``purpose``, ``review_kind`` or ``version`` key itself.

Each "main:" note names the result the reader on main gave for the same input,
read from the code on main (not observed in a run). The fixtures are synthetic
claim shapes. No string here is credential-shaped: the IDs are readable labels
and the hex values are repeated test patterns.
"""

from pathlib import Path
import unittest

from llmtool import review_classify, review_result
from llmtool.errors import LLMToolError
from test_review_classify_guard_2680 import scan_source


TASK = 'a' * 32
RUN = 'b' * 32
CONTRACT = 'c' * 64
HEAD = 'd' * 40
EXECUTOR = 'executor-d6'
PR = 42
STAMP = '2026-12-01T00:00:00Z'
DISPUTE_TEXT_DIGEST = 'e' * 64


class _ClaimMapping(dict):
    """A claim held in a mapping type that is not exactly a dict."""


class _Store:
    """A minimal store: it hands back one Task and records completion events."""

    def __init__(self, task):
        self.task = task
        self.events = []

    def get(self, _task_id):
        return self.task

    def record_completion_event(self, _task_id, **kwargs):
        self.events.append(kwargs)
        return {'created': True}


def _text(verdict='FAIL', version=1):
    marker = 'PASS' if verdict == 'PASS' else 'FAIL' if verdict == 'FAIL' else 'FIX'
    return '\n'.join((
        f'<!-- activity: type=review_verdict actor=Claude target=PM status={marker} -->',
        f'Verdict: {verdict} | Version: v{version} | HEAD: {HEAD}',
        f'LLMTOOL-REVIEW-BINDING v1 task={TASK} run={RUN} contract={CONTRACT} head={HEAD}'))


def _formal(version=1, verdict='FAIL', text=None, **changes):
    """A COMPLETED formal claim whose stored result binds this Task, run and head."""
    claim = {
        'executor_task': EXECUTOR, 'pr': PR, 'head_sha': HEAD, 'version': version,
        'state': 'COMPLETED', 'reviewer_task': 'reviewer-1',
        'native_session_id': 'review-session', 'account_mode': 'ROLES',
        'claimed_at': STAMP, 'updated_at': STAMP,
        'review_result': {
            'task_id': TASK, 'run_id': RUN, 'contract_digest': CONTRACT,
            'head': HEAD, 'verdict': verdict,
            'review_text': _text(verdict, version) if text is None else text,
        },
    }
    claim.update(changes)
    return claim


def _ruling(version=2, **changes):
    """A stored dispute ruling claim that review_classify recognises."""
    claim = {
        'executor_task': EXECUTOR, 'pr': PR, 'head_sha': HEAD, 'version': version,
        'state': 'COMPLETED', 'reviewer_task': 'reviewer-2',
        'native_session_id': 'review-session', 'account_mode': 'ROLES',
        'claimed_at': STAMP, 'updated_at': STAMP,
        'purpose': 'dispute_ruling', 'reviewer': 'claude-reviewer',
        'dispute': {
            'pr': PR, 'finding_id': 'F1', 'head_sha': HEAD,
            'review_version': 1,
            'dispute_text_sha256': DISPUTE_TEXT_DIGEST,
        },
    }
    claim.update(changes)
    return claim


def _task(*claims):
    return {
        'schema_version': 2, 'task_id': TASK, 'run_id': RUN,
        'pm_session_id': 'pm-test-session',
        'task_binding': {'contract_digest': CONTRACT},
        'developer': {'provider_profile': 'agy',
                      'model': 'gemini-3.8-flash-medium'},
        'review_dispatch_claim': list(claims),
    }


def _single_task(claim):
    """A Task whose review_dispatch_claim field is one claim, not a list."""
    task = _task()
    task['review_dispatch_claim'] = claim
    return task


class RecognisedClaimTests(unittest.TestCase):
    """A claim review_classify recognises is handled as on main."""

    def _record(self, claim, version=1):
        return self._record_task(_task(claim), version=version)

    def _record_task(self, task, version=1):
        store = _Store(task)
        result = review_result.record_review_result(
            store=store, task_id=TASK, executor_task=EXECUTOR, pr_number=PR,
            version=version,
            github_get=lambda _path: self.fail('unexpected GitHub read'))
        return result, store

    def test_a_formal_completed_claim_is_recorded(self):
        claim = _formal()
        self.assertEqual(review_classify.classify_item_kind(claim),
                         review_classify.KIND_FORMAL)
        result, store = self._record(claim)
        self.assertEqual(result['state'], 'REVIEW_FAIL')
        self.assertTrue(result['created'])
        self.assertEqual(len(store.events), 1)

    def test_a_formal_dict_subclass_records_as_the_plain_dict(self):
        # main: _claim_for skipped a dict subclass, so the claim looked missing.
        plain_result, plain_store = self._record(_formal())
        subclass = _ClaimMapping(_formal())
        sub_result, sub_store = self._record(subclass)
        self.assertEqual(
            (sub_result['state'], sub_result['event_id'], sub_result['created']),
            (plain_result['state'], plain_result['event_id'],
             plain_result['created']))
        self.assertEqual(len(plain_store.events), 1)
        self.assertEqual(len(sub_store.events), 1)

    def test_a_single_dict_subclass_claim_records_as_the_plain_dict(self):
        # F1: the whole review_dispatch_claim field is a mapping, not a list.
        plain_result, plain_store = self._record_task(_single_task(_formal()))
        sub_result, sub_store = self._record_task(
            _single_task(_ClaimMapping(_formal())))
        self.assertEqual(
            (sub_result['state'], sub_result['event_id'], sub_result['created']),
            (plain_result['state'], plain_result['event_id'],
             plain_result['created']))
        self.assertEqual(len(plain_store.events), 1)
        self.assertEqual(len(sub_store.events), 1)

    def test_the_ruling_claim_the_recorder_is_given_is_refused_as_before(self):
        claim = _ruling(2)
        self.assertEqual(review_classify.classify_item_kind(claim),
                         review_classify.KIND_RULING)
        store = _Store(_task(claim))
        calls = []

        def github_get(path):
            calls.append(path)
            return []

        with self.assertRaises(LLMToolError) as caught:
            review_result.record_review_result(
                store=store, task_id=TASK, executor_task=EXECUTOR, pr_number=PR,
                version=2, reviewer_session_done=True, github_get=github_get)
        self.assertEqual(caught.exception.review_dispatch_code,
                         'REVIEW_RESULT_CLAIM_INVALID')
        self.assertEqual(calls, [])
        self.assertEqual(store.events, [])


class MissingFormalClaimTests(unittest.TestCase):
    """The search over stored claims when no formal claim matches."""

    def _code(self, claims, version):
        return self._code_task(_task(*claims), version)

    def _code_task(self, task, version):
        store = _Store(task)
        calls = []

        def github_get(path):
            calls.append(path)
            return []

        with self.assertRaises(LLMToolError) as caught:
            review_result.record_review_result(
                store=store, task_id=TASK, executor_task=EXECUTOR, pr_number=PR,
                version=version, reviewer_session_done=True, github_get=github_get)
        return caught.exception.review_dispatch_code, calls, store

    def test_a_stored_ruling_at_the_same_executor_pr_and_version_is_invalid(self):
        # A ruling claim in the security version space does not match the
        # formal lookup, so it is found by the missing-claim search.
        code, calls, store = self._code([_ruling(91)], 91)
        self.assertEqual(code, 'REVIEW_RESULT_CLAIM_INVALID')
        self.assertEqual(calls, [])
        self.assertEqual(store.events, [])

    def test_a_ruling_dict_subclass_in_the_missing_claim_search_is_invalid(self):
        # main: the raw type(claim) is dict shape test skipped it (missing).
        code, calls, store = self._code([_ClaimMapping(_ruling(91))], 91)
        self.assertEqual(code, 'REVIEW_RESULT_CLAIM_INVALID')
        self.assertEqual(calls, [])
        self.assertEqual(store.events, [])

    def test_a_single_ruling_dict_subclass_in_the_missing_claim_search_is_invalid(self):
        # F1: the whole review_dispatch_claim field is a mapping, not a list.
        plain_code, plain_calls, plain_store = self._code_task(
            _single_task(_ruling(91)), 91)
        sub_code, sub_calls, sub_store = self._code_task(
            _single_task(_ClaimMapping(_ruling(91))), 91)
        self.assertEqual(plain_code, 'REVIEW_RESULT_CLAIM_INVALID')
        self.assertEqual(sub_code, plain_code)
        self.assertEqual(plain_calls, [])
        self.assertEqual(sub_calls, [])
        self.assertEqual(plain_store.events, [])
        self.assertEqual(sub_store.events, [])

    def test_an_unknown_claim_is_refused_and_not_recorded(self):
        # main: an unrecognised purpose, or a broken ruling shape, at the same
        # executor and PR and the requested raw version, was refused
        # CLAIM_INVALID by the old raw purpose fallback. The missing-version, bool-version and unrecognised-
        # review_kind cases were already refused CLAIM_MISSING: _claim_for
        # already used classify_item_version, and the old fallback read only a
        # purpose key whose raw version equalled the requested version.
        missing_version = _formal(version=2)
        del missing_version['version']
        cases = {
            'unrecognised purpose': _formal(version=2, purpose='other'),
            'broken ruling shape': _ruling(2, dispute={}),
            'missing version': missing_version,
            'bool version with a formal key': _formal(
                version=True, review_kind='formal'),
            'unrecognised review_kind': _formal(version=2, review_kind='invalid'),
        }
        for name, claim in cases.items():
            with self.subTest(name=name):
                self.assertEqual(review_classify.classify_item_version(claim),
                                 review_classify.UNKNOWN)
                code, calls, store = self._code([claim], 2)
                self.assertEqual(code, 'REVIEW_RESULT_CLAIM_MISSING')
                self.assertEqual(calls, [])
                self.assertEqual(store.events, [])


class ReaderSourceTests(unittest.TestCase):
    def test_record_review_result_reads_no_claim_key_directly(self):
        source = Path(review_result.__file__).read_text(encoding='utf-8')
        self.assertNotIn('record_review_result', scan_source(source))


if __name__ == '__main__':
    unittest.main()
