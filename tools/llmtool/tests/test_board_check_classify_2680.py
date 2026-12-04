"""#2680: board_check_part3._classify_task reads claims through review_classify.

The RECORD_REVIEW_RESULT branch of ``_classify_task`` picks the review claim at
the PR and head. Its kind and version now come only from
``review_classify.classify_item_kind`` and ``classify_item_version``:

* a ``formal`` or ``security`` claim with a version review_classify returns is
  read as before (the highest version wins);
* a ``ruling`` claim is dropped, as before;
* a claim review_classify answers ``unknown`` for (kind or version) builds no
  result.

Each case below states the result under the former code (``old``) and under
this code (``new``). ``old`` is checked against a copy of the former selection
(``_former_evidence``), ``new`` against the real reader. Every collaborator of
the reader outside the branch is patched, so the test reads no store, no D6, no
process table and no network. No credential-shaped string is used.
"""

import unittest
from unittest import mock

from llmtool import board_check, board_check_part3, review_classify
from llmtool import task_advance, task_status


PR = 4100
HEAD = '1' * 40
PR_HEAD = '2' * 40
EXECUTOR = 'executor-task-1'
PID = 4242
STEP = 'RECORD_REVIEW_RESULT'
FINISH = 'FINISH'

IDLE = f'Task has next step {STEP} and nothing is running'


def _completed(version):
    return (f'review claim v{version} COMPLETED: result awaiting ingestion, '
            f'next step {STEP}')


def _waiting(version):
    return (f'review claim v{version} on PR #{PR} head {HEAD[:12]}; '
            f'Reviewer process {PID} proven in its D6')


def _claim(state, **fields):
    claim = {'pr': PR, 'head_sha': HEAD, 'state': state,
             'executor_task': EXECUTOR, 'reviewer_task': 'reviewer-task-1',
             'claimed_at': '2026-12-05T00:00:00Z'}
    claim.update(fields)
    return claim


def _ruling(state, version):
    return _claim(state, purpose='dispute_ruling', reviewer='claude-reviewer',
                  version=version,
                  dispute={'pr': PR, 'finding_id': 'F1', 'head_sha': HEAD,
                           'review_version': 2,
                           'dispute_text_sha256': 'ab' * 32})


class _Ctx:
    def __init__(self, record, pid):
        self._record = record
        self._pid = pid

    def record(self, task_id):
        return self._record

    def pull(self, number):
        # Another head than the D6 result head, so the CI wait branch is skipped.
        return {'merged': False, 'state': 'open', 'head': {'sha': PR_HEAD}}

    def d6_snapshot(self, record, executor):
        return {'result_head': HEAD}

    def d6_root(self, record, reviewer_task):
        return f'/d6/{reviewer_task}'

    def live_process(self, root, interval, extra):
        return self._pid


def _run(claims, pid=PID):
    """Run the real reader on claims; return (state, evidence)."""
    record = {'developer': {'state': 'DEVELOPER_RESPONDED'},
              'review_dispatch_claim': list(claims)}
    patches = [
        mock.patch.object(board_check, '_cover_record', lambda ctx, row, rec: None),
        mock.patch.object(board_check, '_merged', lambda rec: False),
        mock.patch.object(board_check, '_pr_number', lambda row, rec: PR),
        mock.patch.object(board_check, '_executor_task', lambda rec: EXECUTOR),
        mock.patch.object(board_check, '_related', lambda ctx, rec: {}),
        mock.patch.object(board_check, '_claims',
                          lambda rec: list(rec['review_dispatch_claim'])),
        mock.patch.object(board_check, '_interval', lambda value: ('interval',)),
        mock.patch.object(board_check, '_pending_checks', lambda ctx, head: []),
        mock.patch.object(
            board_check, '_finish',
            lambda ctx, row, rec, gates, rows, idle, needs_developer: (FINISH, idle)),
        mock.patch.object(task_advance, 'decide', lambda *args: STEP),
        mock.patch.object(task_status, 'derive_state', lambda rec: 'RUNNING'),
    ]
    for patch in patches:
        patch.start()
    try:
        return board_check_part3._classify_task(
            _Ctx(record, pid), {'id': 'row-1'}, 'task-1', [], {})
    finally:
        for patch in reversed(patches):
            patch.stop()


def _former_evidence(claims, pid=PID):
    """The former RECORD_REVIEW_RESULT selection, kept here to show ``old``."""
    matching = [item for item in claims
                if item.get('pr') == PR and item.get('head_sha') == HEAD]
    formal = [item for item in matching if 'purpose' not in item]
    claim = (max(formal, key=lambda item: item.get('version', 0))
             if formal or not matching else {})
    if claim.get('state') == 'COMPLETED':
        return FINISH, [_completed(claim.get('version'))]
    if (claim.get('state') == 'DISPATCHED' and
            claim.get('executor_task') == EXECUTOR and pid is not None):
        return board_check.WAITING_REVIEW, [_waiting(claim.get('version'))]
    return FINISH, [IDLE]


def _waiting_result(version):
    return board_check.WAITING_REVIEW, [_waiting(version)]


def _finish_result(text):
    return FINISH, [text]


# Claims review_classify recognises: the result is unchanged.
UNCHANGED = (
    ('formal by version, COMPLETED',
     [_claim('COMPLETED', version=2)], PID,
     _finish_result(_completed(2))),
    ('formal by review_kind, DISPATCHED, live Reviewer',
     [_claim('DISPATCHED', version=3, review_kind='formal')], PID,
     _waiting_result(3)),
    ('formal, DISPATCHED, no live Reviewer',
     [_claim('DISPATCHED', version=3)], None,
     _finish_result(IDLE)),
    ('security, DISPATCHED, live Reviewer',
     [_claim('DISPATCHED', version=91, review_kind='security')], PID,
     _waiting_result(91)),
    ('highest recognised version wins',
     [_claim('COMPLETED', version=1), _claim('DISPATCHED', version=2)], PID,
     _waiting_result(2)),
    ('ruling only is dropped',
     [_ruling('DISPATCHED', 4)], PID,
     _finish_result(IDLE)),
    ('ruling beside a lower formal claim is dropped',
     [_claim('COMPLETED', version=2), _ruling('DISPATCHED', 4)], PID,
     _finish_result(_completed(2))),
    ('a claim at another head is not read',
     [_claim('COMPLETED', version=2),
      _claim('DISPATCHED', version=5, head_sha='3' * 40)], PID,
     _finish_result(_completed(2))),
    ('broken purpose is dropped (before by purpose, now as unknown)',
     [_claim('COMPLETED', version=2, purpose='other')], PID,
     _finish_result(IDLE)),
)

# Claims review_classify answers unknown for: (name, claims, pid, old, new).
CHANGED = (
    ('unkinded version 95, DISPATCHED, live Reviewer',
     [_claim('DISPATCHED', version=95)], PID,
     _waiting_result(95), _finish_result(IDLE)),
    ('review_kind not formal or security, COMPLETED',
     [_claim('COMPLETED', version=5, review_kind='other')], PID,
     _finish_result(_completed(5)), _finish_result(IDLE)),
    ('formal kind, version missing, COMPLETED',
     [_claim('COMPLETED', review_kind='formal')], PID,
     _finish_result(_completed(None)), _finish_result(IDLE)),
    ('formal kind, version 0, COMPLETED',
     [_claim('COMPLETED', version=0, review_kind='formal')], PID,
     _finish_result(_completed(0)), _finish_result(IDLE)),
    ('unkinded bool version, COMPLETED',
     [_claim('COMPLETED', version=True)], PID,
     _finish_result(_completed(True)), _finish_result(IDLE)),
    ('unknown higher claim beside a recognised lower one',
     [_claim('COMPLETED', version=2),
      _claim('DISPATCHED', version=7, review_kind='other')], PID,
     _waiting_result(7), _finish_result(_completed(2))),
)


class RecognisedClaimTests(unittest.TestCase):
    def test_recognised_claims_behave_as_before(self):
        for name, claims, pid, expected in UNCHANGED:
            with self.subTest(case=name):
                self.assertEqual(_former_evidence(claims, pid), expected)
                self.assertEqual(_run(claims, pid), expected)


class UnknownClaimTests(unittest.TestCase):
    def test_unknown_claims_build_no_result(self):
        for name, claims, pid, old, new in CHANGED:
            with self.subTest(case=name):
                self.assertNotEqual(old, new)
                self.assertEqual(_former_evidence(claims, pid), old)
                self.assertEqual(_run(claims, pid), new)


class ReviewClassifyIsTheSourceTests(unittest.TestCase):
    def test_kind_comes_from_review_classify(self):
        claims = [_claim('COMPLETED', version=2)]
        self.assertEqual(_run(claims), _finish_result(_completed(2)))
        with mock.patch.object(review_classify, 'classify_item_kind',
                               lambda item: review_classify.UNKNOWN):
            self.assertEqual(_run(claims), _finish_result(IDLE))

    def test_version_comes_from_review_classify(self):
        claims = [_claim('COMPLETED', version=2)]
        with mock.patch.object(review_classify, 'classify_item_version',
                               lambda item: 8):
            self.assertEqual(_run(claims), _finish_result(_completed(8)))
        with mock.patch.object(review_classify, 'classify_item_version',
                               lambda item: review_classify.UNKNOWN):
            self.assertEqual(_run(claims), _finish_result(IDLE))


if __name__ == '__main__':
    unittest.main()
