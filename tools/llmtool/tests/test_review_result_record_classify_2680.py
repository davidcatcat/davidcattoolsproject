"""#2680: record_review_result classifies through review_classify.

The recorder takes its purpose (ruling) decision and its reading of a claim's
version from ``llmtool.review_classify``. For the one claim it is given a formal
claim is recorded as before and a ruling claim is refused with the same code.
In the fallback search over stored claims a ruling claim at the same executor,
PR and version still turns the missing-claim refusal into the invalid-claim
refusal. A claim the classifier answers unknown for is refused, not recorded.

Each "main:" note names the result the reader on main gave for the same input,
read from the code on main (not observed in a run). The fixtures are synthetic
claim shapes: the IDs are readable labels, the head is a repeated test pattern
and no string is credential-shaped.
"""

from pathlib import Path
import unittest

from llmtool import review_classify, review_result
from llmtool.errors import LLMToolError
from test_review_classify_guard_2680 import scan_source


TASK = 'task-2680-record'
RUN = 'a' * 32
CONTRACT = 'b' * 64
EXECUTOR = 'developer-d6'
PR = 2680
HEAD = 'ab' * 20
STAMP = '2026-12-01T00:00:00Z'
DISPUTE_TEXT_HASH = '0123456789abcdef' * 4

_DROP = object()


class _ClaimMapping(dict):
    """A recognised claim in a mapping type that is not exactly a dict."""


def _apply(item, changes):
    for key, value in changes.items():
        if value is _DROP:
            item.pop(key, None)
        else:
            item[key] = value
    return item


def _task(*claims):
    return {'schema_version': 2, 'task_id': TASK, 'run_id': RUN,
            'pm_session_id': 'pm-synthetic',
            'task_binding': {'contract_digest': CONTRACT},
            'developer': {'provider_profile': 'agy', 'model': 'synthetic-model'},
            'review_dispatch_claim': list(claims)}


def _verdict_text(version=1):
    return '\n'.join((
        '<!-- activity: type=review_verdict actor=Claude target=PM status=FIX -->',
        f'Verdict: FAIL | Version: v{version} | HEAD: {HEAD}',
        f'LLMTOOL-REVIEW-BINDING v1 task={TASK} run={RUN} '
        f'contract={CONTRACT} head={HEAD}',
        'Finding: F1 [High] a.py:1 synthetic gap',
    ))


def _formal(version=1, **changes):
    """A COMPLETED formal claim with a stored FAIL verdict."""
    claim = {'state': 'COMPLETED', 'executor_task': EXECUTOR, 'pr': PR,
             'head_sha': HEAD, 'version': version, 'updated_at': STAMP,
             'review_result': {'task_id': TASK, 'run_id': RUN,
                               'contract_digest': CONTRACT, 'head': HEAD,
                               'verdict': 'FAIL',
                               'review_text': _verdict_text(version)}}
    return _apply(claim, changes)


def _ruling(version=2, **changes):
    """A stored dispute ruling claim that review_classify recognises."""
    claim = {'purpose': 'dispute_ruling', 'reviewer': 'claude-reviewer',
             'pr': PR, 'version': version, 'head_sha': HEAD,
             'executor_task': EXECUTOR, 'state': 'DISPATCHED',
             'dispute': {'pr': PR, 'finding_id': 'F1', 'head_sha': HEAD,
                         'review_version': 1,
                         'dispute_text_sha256': DISPUTE_TEXT_HASH}}
    return _apply(claim, changes)


class _Store:
    """A store that serves one Task and records REVIEWER events in memory."""

    def __init__(self, task):
        self.task = task
        self.events = []

    def get(self, task_id):
        return self.task

    def record_completion_event(self, task_id, **kwargs):
        self.events.append((task_id, kwargs))
        return {'created': True}

    def compare_and_update(self, task_id, **kwargs):
        raise AssertionError('unexpected claim update')


def _record(store, *, version=1):
    return review_result.record_review_result(
        store=store, task_id=TASK, executor_task=EXECUTOR, pr_number=PR,
        version=version, github_get=lambda _path: [])


class FormalClaimRecordedTests(unittest.TestCase):
    def test_a_formal_claim_is_recorded_as_before(self):
        store = _Store(_task(_formal()))
        result = _record(store)
        self.assertEqual(result['state'], 'REVIEW_FAIL')
        self.assertTrue(result['created'])
        self.assertEqual(len(store.events), 1)
        self.assertEqual(store.events[0][1]['review_kind'], 'formal')
        self.assertEqual(store.events[0][1]['source'], 'REVIEWER')

    def test_a_ruling_claim_is_refused_with_the_same_code(self):
        store = _Store(_task(_ruling()))
        with self.assertRaises(LLMToolError) as caught:
            _record(store, version=2)
        self.assertEqual(caught.exception.review_dispatch_code,
                         'REVIEW_RESULT_CLAIM_INVALID')
        self.assertEqual(store.events, [])


class MissingFormalClaimFallbackTests(unittest.TestCase):
    def test_a_ruling_claim_at_the_same_executor_pr_and_version_is_invalid(self):
        # _claim_for does not return a ruling in the security space for a formal
        # lookup, so the fallback search sees it and refuses the invalid code.
        claim = _ruling(91)
        self.assertEqual(review_classify.classify_item_kind(claim), 'ruling')
        store = _Store(_task(claim))
        with self.assertRaises(LLMToolError) as caught:
            _record(store, version=91)
        self.assertEqual(caught.exception.review_dispatch_code,
                         'REVIEW_RESULT_CLAIM_INVALID')
        self.assertEqual(store.events, [])

    def test_a_ruling_claim_at_another_executor_pr_or_version_is_missing(self):
        other_pr = PR + 1
        for name, claim, version in (
                ('executor', _ruling(91, executor_task='other-d6'), 91),
                ('pr', _ruling(91, pr=other_pr,
                               dispute={'pr': other_pr, 'finding_id': 'F1',
                                        'head_sha': HEAD, 'review_version': 1,
                                        'dispute_text_sha256': DISPUTE_TEXT_HASH}), 91),
                ('version', _ruling(91, version=90), 91)):
            with self.subTest(name=name):
                store = _Store(_task(claim))
                with self.assertRaises(LLMToolError) as caught:
                    _record(store, version=version)
                self.assertEqual(caught.exception.review_dispatch_code,
                                 'REVIEW_RESULT_CLAIM_MISSING')
                self.assertEqual(store.events, [])


class UnknownClaimNotRecordedTests(unittest.TestCase):
    def test_a_claim_the_classifier_answers_unknown_for_is_missing(self):
        for name, claim in (
                ('purpose', {'purpose': 'future_purpose', 'version': 2,
                             'executor_task': EXECUTOR, 'pr': PR,
                             'head_sha': HEAD, 'state': 'DISPATCHED'}),
                ('kind', {'review_kind': 'FORMAL', 'version': 1,
                          'executor_task': EXECUTOR, 'pr': PR,
                          'head_sha': HEAD, 'state': 'DISPATCHED'}),
                ('version bool', {'version': True, 'executor_task': EXECUTOR,
                                  'pr': PR, 'head_sha': HEAD,
                                  'state': 'DISPATCHED'}),
                ('version missing', {'executor_task': EXECUTOR, 'pr': PR,
                                     'head_sha': HEAD,
                                     'state': 'DISPATCHED'})):
            with self.subTest(name=name):
                self.assertEqual(
                    review_classify.classify_item_kind(claim), 'unknown')
                store = _Store(_task(claim))
                with self.assertRaises(LLMToolError) as caught:
                    _record(store, version=1)
                # The inventory row names this code for a claim the classifier
                # answers unknown for.
                self.assertEqual(caught.exception.review_dispatch_code,
                                 'REVIEW_RESULT_CLAIM_MISSING')
                self.assertEqual(store.events, [])

    def test_a_broken_ruling_shape_no_longer_turns_missing_into_invalid(self):
        # main: any purpose key at the same executor, PR and raw version counted
        # as a purpose claim and refused REVIEW_RESULT_CLAIM_INVALID.
        claim = _ruling(91, dispute={})
        self.assertEqual(review_classify.classify_item_kind(claim), 'unknown')
        store = _Store(_task(claim))
        with self.assertRaises(LLMToolError) as caught:
            _record(store, version=91)
        self.assertEqual(caught.exception.review_dispatch_code,
                         'REVIEW_RESULT_CLAIM_MISSING')
        self.assertEqual(store.events, [])

    def test_a_ruling_version_the_classifier_answers_unknown_for_is_missing(self):
        # main: True == 1, so the raw version compare counted this purpose claim
        # and refused REVIEW_RESULT_CLAIM_INVALID.
        claim = _ruling(version=True)
        self.assertEqual(review_classify.classify_item_version(claim), 'unknown')
        store = _Store(_task(claim))
        with self.assertRaises(LLMToolError) as caught:
            _record(store, version=1)
        self.assertEqual(caught.exception.review_dispatch_code,
                         'REVIEW_RESULT_CLAIM_MISSING')
        self.assertEqual(store.events, [])


class DictSubclassTests(unittest.TestCase):
    def test_a_formal_dict_subclass_records_like_a_plain_dictionary(self):
        results = []
        for claim in (_formal(), _ClaimMapping(_formal())):
            with self.subTest(claim=type(claim).__name__):
                store = _Store(_task(claim))
                result = _record(store)
                results.append((result['state'], len(store.events)))
        self.assertEqual(results[0], results[1])

    def test_a_ruling_dict_subclass_fallback_matches_a_plain_dictionary(self):
        # main: the fallback's type(item) is dict check skipped the subclass, so
        # it refused REVIEW_RESULT_CLAIM_MISSING while the plain dict refused
        # REVIEW_RESULT_CLAIM_INVALID.
        for claim, code in ((_ruling(91), 'REVIEW_RESULT_CLAIM_INVALID'),
                            (_ClaimMapping(_ruling(91)),
                             'REVIEW_RESULT_CLAIM_INVALID')):
            with self.subTest(claim=type(claim).__name__):
                store = _Store(_task(claim))
                with self.assertRaises(LLMToolError) as caught:
                    _record(store, version=91)
                self.assertEqual(caught.exception.review_dispatch_code, code)
                self.assertEqual(store.events, [])


class GuardTests(unittest.TestCase):
    def test_record_review_result_reads_no_purpose_kind_or_version_key(self):
        source = Path(review_result.__file__).read_text(encoding='utf-8')
        self.assertNotIn('record_review_result', scan_source(source))


if __name__ == '__main__':
    unittest.main()
