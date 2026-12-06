"""#2680 P1-4: the Claude claim usage reader classifies through review_classify.

``review_result._record_claude_claim_usage`` takes its ruling, kind and version
decision for the one claim it is given from ``llmtool.review_classify``. It
reads no claim ``purpose``, kind or version itself. Formal and security claims
are handled as on main; a ruling claim is skipped as before; a claim
``review_classify`` answers unknown for is skipped and gets no usage written.

The fixtures are synthetic claim shapes. No string here is credential-shaped:
the IDs are readable labels and the hex value is a repeated test pattern.
"""

from pathlib import Path
import unittest
from unittest.mock import patch

from llmtool import review_classify, review_result, review_transcript
from test_review_classify_guard_2680 import scan_source


TASK = 'task-2680'
RUN = 'run-2680'
CONTRACT = 'contract-2680'
EXECUTOR = 'developer-d6'
REVIEWER = 'reviewer-d6'
PR = 2680
HEAD = 'ab' * 20
OLD = '2026-12-01T00:00:00Z'
DISPUTE_TEXT_HASH = '0123456789abcdef' * 4

USAGE = {'usage': {'prompt_tokens': 10, 'completion_tokens': 5,
                   'total_tokens': 15, 'cached_prompt_tokens': 0}}

_DROP = object()


class _FormalStr(str):
    """A str subclass equal to a listed word."""


class _ClaimMapping(dict):
    """A recognised claim held in a mapping type that is not exactly a dict."""


class _MemoryStore:
    """A store that keeps one Task and records every claim write."""

    def __init__(self, *claims):
        self.task = {'task_id': TASK, 'run_id': RUN,
                     'task_binding': {'contract_digest': CONTRACT},
                     'review_dispatch_claim': list(claims)}
        self.calls = []

    def get(self, task_id):
        return self.task

    def compare_and_update(self, task_id, **kwargs):
        self.calls.append((task_id, kwargs))
        return {'record_sha256': 'synthetic-sha'}


def _claim(version=1, **changes):
    """A DISPATCHED Claude claim with no usage yet."""
    claim = {'state': 'DISPATCHED', 'executor_task': EXECUTOR, 'pr': PR,
             'head_sha': HEAD, 'version': version, 'updated_at': OLD,
             'native_session_id': 'review-session', 'reviewer_task': REVIEWER}
    for key, value in changes.items():
        if value is _DROP:
            claim.pop(key, None)
        else:
            claim[key] = value
    return claim


def _ruling(version=2, **changes):
    """A stored dispute ruling claim that review_classify recognises."""
    claim = _claim(version, purpose='dispute_ruling', reviewer='claude-reviewer',
                   dispute={'pr': PR, 'finding_id': 'F1', 'head_sha': HEAD,
                            'review_version': 1,
                            'dispute_text_sha256': DISPUTE_TEXT_HASH})
    for key, value in changes.items():
        if value is _DROP:
            claim.pop(key, None)
        else:
            claim[key] = value
    return claim


def _record(claim, *, claim_usage_return=USAGE, reviewer_session_done=False):
    """Run the reader for ``claim`` with the transcript read replaced."""
    store = _MemoryStore(claim)
    with patch.object(review_result, '_claim_for',
                      return_value=(claim, HEAD)), \
            patch.object(review_transcript, 'claim_usage',
                         return_value=claim_usage_return) as usage:
        review_result._record_claude_claim_usage(
            store, TASK, executor_task=EXECUTOR, pr_number=PR,
            version=claim.get('version') or 1, kind='formal',
            reviewer_session_done=reviewer_session_done)
    return store, usage


class RecognisedClaimTests(unittest.TestCase):
    """Formal and security claims keep the result they had on main."""

    def test_a_formal_claim_gets_its_usage_once(self):
        claim = _claim()
        self.assertEqual(review_classify.classify_item_kind(claim),
                         review_classify.KIND_FORMAL)
        store, usage = _record(claim)
        usage.assert_called_once()
        self.assertEqual(len(store.calls), 1)
        updated = store.calls[0][1]['review_dispatch_claim'][0]
        self.assertEqual(updated['usage'], USAGE['usage'])
        self.assertNotIn('usage_unknown', updated)

    def test_a_security_claim_is_handled_as_before(self):
        claim = _claim(version=91, review_kind='security')
        self.assertEqual(review_classify.classify_item_kind(claim),
                         review_classify.KIND_SECURITY)
        store, usage = _record(claim)
        usage.assert_called_once()
        self.assertEqual(len(store.calls), 1)
        self.assertEqual(
            store.calls[0][1]['review_dispatch_claim'][0]['usage'],
            USAGE['usage'])


class SkipTests(unittest.TestCase):
    """A ruling or unknown claim gets no usage written."""

    def test_a_ruling_claim_is_skipped_as_before(self):
        claim = _ruling()
        self.assertEqual(review_classify.classify_item_kind(claim),
                         review_classify.KIND_RULING)
        store, usage = _record(claim)
        usage.assert_not_called()
        self.assertEqual(store.calls, [])

    def test_a_claim_review_classify_answers_unknown_for_is_skipped(self):
        unknown_shapes = (
            ('purpose with another value', {'purpose': 'future_purpose'}),
            ('invalid review_kind', {'review_kind': 'other'}),
            ('review_kind str subclass', {'review_kind': _FormalStr('formal')}),
            ('version missing', {'version': _DROP}),
            ('version is a bool', {'version': True}),
            ('version is a str', {'version': '1'}),
            ('version 0', {'review_kind': 'formal', 'version': 0}),
            ('version 10000', {'review_kind': 'formal', 'version': 10000}),
            ('unkinded version 91', {'version': 91}),
        )
        for name, changes in unknown_shapes:
            with self.subTest(name=name):
                claim = _claim(**changes)
                # review_classify answers unknown for the kind or for the
                # version. A review_kind of formal keeps the kind formal, but
                # an out-of-range version is still unknown and the reader skips.
                self.assertIn(
                    review_classify.UNKNOWN,
                    (review_classify.classify_item_kind(claim),
                     review_classify.classify_item_version(claim)))
                store, usage = _record(claim)
                usage.assert_not_called()
                self.assertEqual(store.calls, [])

    def test_a_claim_without_a_recognised_version_is_skipped(self):
        # A reviewer key that keeps the kind formal but sits outside the
        # version range review_classify returns is still skipped.
        claim = _claim(version=10000, review_kind='security')
        self.assertEqual(review_classify.classify_item_kind(claim),
                         review_classify.KIND_SECURITY)
        self.assertEqual(review_classify.classify_item_version(claim),
                         review_classify.UNKNOWN)
        store, usage = _record(claim)
        usage.assert_not_called()
        self.assertEqual(store.calls, [])


class DictSubclassTests(unittest.TestCase):
    """A mapping subclass gives the plain dictionary result."""

    def test_a_recognised_dict_subclass_matches_a_plain_dictionary(self):
        plain = _claim()
        wrapped = _ClaimMapping(_claim())
        plain_store, plain_usage = _record(plain)
        wrapped_store, wrapped_usage = _record(wrapped)
        self.assertEqual(len(wrapped_store.calls), len(plain_store.calls))
        self.assertEqual(wrapped_usage.call_count, plain_usage.call_count)
        self.assertEqual(wrapped_store.calls[0][1]['review_dispatch_claim'],
                         plain_store.calls[0][1]['review_dispatch_claim'])

    def test_an_unknown_dict_subclass_matches_a_plain_dictionary(self):
        plain = _claim(purpose='future_purpose')
        wrapped = _ClaimMapping(_claim(purpose='future_purpose'))
        for claim in (plain, wrapped):
            with self.subTest(claim=type(claim).__name__):
                store, usage = _record(claim)
                usage.assert_not_called()
                self.assertEqual(store.calls, [])


class GuardTests(unittest.TestCase):
    def test_the_usage_reader_reads_no_kind_or_version_directly(self):
        source = Path(review_result.__file__).read_text(encoding='utf-8')
        self.assertNotIn('_record_claude_claim_usage', scan_source(source))


if __name__ == '__main__':
    unittest.main()
