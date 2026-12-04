"""#2680: board_check_part3._classify_task classifies claims through review_classify.

The RECORD_REVIEW_RESULT branch of ``_classify_task`` picks the review claim at
the PR and head to show. Since this slice it takes each item's kind and version
from ``review_classify`` only:

* a claim review_classify recognises (``formal`` or ``security`` with a version
  it returns) behaves as before: the highest version is shown, and a ruling is
  dropped as before;
* an item review_classify answers ``unknown`` for (kind or version) gives no
  result: it is skipped, so it is never shown and never starts the Reviewer
  process check.

Everything around the branch (Task state, step, D6 snapshot, PR, process
lookup) is injected, so the test reads only the reader's own decision. The
data holds no credential-shaped string.
"""

import unittest
from unittest import mock

from llmtool import board_check, board_check_part3, review_classify
from llmtool import task_advance, task_status


HEAD = 'a' * 40
PR = 7
STEP = 'RECORD_REVIEW_RESULT'
GENERIC_IDLE = f'Task has next step {STEP} and nothing is running'


def formal(version, state='COMPLETED', **extra):
    claim = {'pr': PR, 'head_sha': HEAD, 'version': version, 'state': state,
             'review_kind': 'formal', 'executor_task': 'executor-1',
             'reviewer_task': 'reviewer-1', 'claimed_at': 'claimed'}
    claim.update(extra)
    return claim


def security(version, state='COMPLETED'):
    return formal(version, state, review_kind='security')


def unkinded(version, state='COMPLETED'):
    claim = formal(version, state)
    del claim['review_kind']
    return claim


def ruling(version, state='COMPLETED'):
    return {'pr': PR, 'head_sha': HEAD, 'version': version, 'state': state,
            'purpose': 'dispute_ruling', 'reviewer': 'claude-reviewer',
            'dispute': {'pr': PR, 'finding_id': 'F1', 'head_sha': HEAD,
                        'review_version': 1, 'dispute_text_sha256': 'b' * 64}}


class _Ctx:
    def __init__(self, record, pid=None):
        self._record = record
        self._pid = pid
        self.live_calls = []

    def record(self, task_id):
        return self._record

    def pull(self, number):
        return None

    def d6_snapshot(self, record, executor):
        return {'result_head': HEAD}

    def d6_root(self, record, reviewer_task):
        return f'root:{reviewer_task}'

    def live_process(self, root, interval, identity):
        self.live_calls.append((root, interval, identity))
        return self._pid


def _finish(ctx, row, record, gates, rows_by_id, idle, *, needs_developer):
    return 'FINISH', list(idle)


def classify(claims, pid=None):
    """Run the reader on ``claims``; return ``(state, evidence, ctx)``."""
    record = {'developer': {'state': 'DEVELOPER_RESPONDED'},
              'review_dispatch_claim': list(claims)}
    ctx = _Ctx(record, pid)
    patches = (
        mock.patch.object(board_check, '_cover_record', lambda *a: None),
        mock.patch.object(board_check, '_merged', lambda record: False),
        mock.patch.object(board_check, '_pr_number', lambda row, record: PR),
        mock.patch.object(board_check, '_executor_task', lambda record: 'executor-1'),
        mock.patch.object(board_check, '_related', lambda ctx, record: {}),
        mock.patch.object(board_check, '_claims',
                          lambda record: list(record['review_dispatch_claim'])),
        mock.patch.object(board_check, '_finish', _finish),
        mock.patch.object(board_check, '_interval', lambda value: value),
        mock.patch.object(task_status, 'derive_state', lambda record: 'RUNNING'),
        mock.patch.object(task_advance, 'decide', lambda *a: STEP),
    )
    for patch in patches:
        patch.start()
    try:
        state, evidence = board_check_part3._classify_task(
            ctx, {'id': 'row-1'}, 'task-1', [], {})
    finally:
        for patch in reversed(patches):
            patch.stop()
    return state, evidence, ctx


def completed_text(version):
    return (f'review claim v{version} COMPLETED: result awaiting ingestion, '
            f'next step {STEP}')


class RecognisedClaimsBehaveAsBeforeTests(unittest.TestCase):
    def test_completed_formal_claim_is_shown(self):
        self.assertEqual(classify([formal(2)])[:2], ('FINISH', [completed_text(2)]))

    def test_highest_version_is_chosen(self):
        claims = [formal(1), formal(3), formal(2)]
        self.assertEqual(classify(claims)[:2], ('FINISH', [completed_text(3)]))

    def test_unkinded_formal_claim_is_shown(self):
        self.assertEqual(classify([unkinded(4)])[:2], ('FINISH', [completed_text(4)]))

    def test_security_claim_is_shown_as_before(self):
        self.assertEqual(review_classify.classify_item_kind(security(91)),
                         review_classify.KIND_SECURITY)
        claims = [formal(2), security(91)]
        self.assertEqual(classify(claims)[:2], ('FINISH', [completed_text(91)]))

    def test_ruling_claim_is_dropped_2087(self):
        self.assertEqual(review_classify.classify_item_kind(ruling(5)),
                         review_classify.KIND_RULING)
        claims = [formal(2), ruling(5)]
        self.assertEqual(classify(claims)[:2], ('FINISH', [completed_text(2)]))

    def test_only_a_ruling_shows_no_claim(self):
        self.assertEqual(classify([ruling(5)])[:2], ('FINISH', [GENERIC_IDLE]))

    def test_claim_at_another_head_or_pr_is_not_read(self):
        claims = [formal(2), formal(9, head_sha='c' * 40), formal(8, pr=PR + 1)]
        self.assertEqual(classify(claims)[:2], ('FINISH', [completed_text(2)]))

    def test_dispatched_claim_with_live_reviewer_waits_for_review(self):
        state, evidence, ctx = classify([formal(2, state='DISPATCHED')], pid=4242)
        self.assertEqual(state, board_check.WAITING_REVIEW)
        self.assertEqual(evidence, [
            f'review claim v2 on PR #{PR} head {HEAD[:12]}; '
            'Reviewer process 4242 proven in its D6'])
        self.assertEqual(len(ctx.live_calls), 1)

    def test_dispatched_claim_without_live_reviewer_is_idle(self):
        state, evidence, _ = classify([formal(2, state='DISPATCHED')], pid=None)
        self.assertEqual((state, evidence), ('FINISH', [GENERIC_IDLE]))


# Items review_classify answers unknown for, by kind or by version. Each one
# was a candidate before this slice (no purpose key) unless noted.
def _unknown_items():
    bool_version = unkinded(1)
    bool_version['version'] = True
    missing_version = unkinded(1)
    del missing_version['version']
    text_kind = formal(3, review_kind='other')
    purpose_and_kind = dict(ruling(3), review_kind='formal')  # dropped before too
    broken_ruling = ruling(3)
    broken_ruling['reviewer'] = 'someone-else'                # dropped before too
    return {
        'unkinded_security_range': unkinded(95),
        'bool_version': bool_version,
        'missing_version': missing_version,
        'other_review_kind': text_kind,
        'formal_version_zero': formal(0),
        'formal_version_too_high': formal(10000),
        'purpose_and_review_kind': purpose_and_kind,
        'broken_ruling_shape': broken_ruling,
    }


class UnknownClaimsBuildNoResultTests(unittest.TestCase):
    def test_fixtures_are_unknown_to_review_classify(self):
        for name, item in _unknown_items().items():
            with self.subTest(item=name):
                self.assertFalse(
                    review_classify.classify_item_kind(item) in
                    (review_classify.KIND_FORMAL, review_classify.KIND_SECURITY)
                    and review_classify.classify_item_version(item)
                    != review_classify.UNKNOWN)

    def test_unknown_item_alone_shows_no_claim(self):
        # Before: an unknown item without a purpose key was shown, e.g.
        # 'review claim v95 COMPLETED ...'. Now: the generic idle text.
        for name, item in _unknown_items().items():
            with self.subTest(item=name):
                self.assertEqual(classify([item])[:2], ('FINISH', [GENERIC_IDLE]))

    def test_unknown_item_beside_a_formal_claim_is_skipped(self):
        # Before: an unkinded v95 outranked formal v2 and was shown as v95.
        # Now: the recognised formal v2 is shown.
        for name, item in _unknown_items().items():
            with self.subTest(item=name):
                self.assertEqual(classify([formal(2), item])[:2],
                                 ('FINISH', [completed_text(2)]))

    def test_dispatched_unknown_item_starts_no_reviewer_check(self):
        # Before: a DISPATCHED unknown item with a live process gave
        # WAITING_REVIEW. Now: no process lookup and the generic idle text.
        for name, item in _unknown_items().items():
            with self.subTest(item=name):
                dispatched = dict(item, state='DISPATCHED')
                state, evidence, ctx = classify([dispatched], pid=4242)
                self.assertEqual((state, evidence), ('FINISH', [GENERIC_IDLE]))
                self.assertEqual(ctx.live_calls, [])

    def test_classifier_unknown_version_alone_decides_eligibility(self):
        # The reader adds no shape check of its own: when review_classify
        # answers unknown for the version of an otherwise valid formal claim,
        # that answer alone skips the claim.
        with mock.patch.object(review_classify, 'classify_item_version',
                               lambda item: review_classify.UNKNOWN):
            self.assertEqual(classify([formal(2)])[:2], ('FINISH', [GENERIC_IDLE]))


if __name__ == '__main__':
    unittest.main()
