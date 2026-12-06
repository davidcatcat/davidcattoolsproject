"""#3419: ``idle_route_reminder.task_step`` and ``task_advance.decide`` agree on
the current review claim when one published head carries several versions.

Every record here is synthetic: a few plain dicts, no real Task, no GitHub or
Git read, and no credential-shaped value.
"""

import unittest

from llmtool import idle_route_reminder, task_advance

HEAD = '0123456789abcdef0123456789abcdef01234567'
PR = 17


def _claim(version, state, **extra):
    claim = {'pr': PR, 'head_sha': HEAD, 'state': state, 'review_kind': 'formal'}
    if version is not None:
        claim['version'] = version
    claim.update(extra)
    return claim


def _event(version, outcome):
    return {'source': 'REVIEWER', 'source_sha': HEAD, 'version': version,
            'outcome': outcome}


def _record(claims, events=()):
    return {
        'task_id': '0' * 32,
        'developer': {'state': 'DEVELOPER_RESPONDED'},
        'published_pr': {'pr': PR, 'head_sha': HEAD},
        'review_dispatch_claim': list(claims),
        'completion_events': list(events),
        'completion': {'state': 'PM_EVIDENCE_READY',
                       'evidence': {'review_pr_ci': {},
                                    'result': {'result_head': HEAD}}},
    }


def _no_child(task_id):
    raise AssertionError('no repair Task is read here')


def _step(record):
    return idle_route_reminder.task_step(record, _no_child)


def _decide(record):
    d6, pr = idle_route_reminder._snapshots(record)
    related = idle_route_reminder._related(record, _no_child)
    return task_advance.decide(record, d6, pr, related)


class SeveralVersionsTests(unittest.TestCase):
    def test_unknown_v1_then_completed_pass_v2_matches_decide(self):
        record = _record(
            [_claim(1, 'UNKNOWN'), _claim(2, 'COMPLETED')],
            [_event(2, 'REVIEW_PASS')])
        self.assertEqual(_decide(record), 'READY_FOR_INTEGRATION')
        self.assertEqual(_step(record), _decide(record))

    def test_claim_order_does_not_matter(self):
        record = _record(
            [_claim(2, 'COMPLETED'), _claim(1, 'UNKNOWN')],
            [_event(2, 'REVIEW_PASS')])
        self.assertEqual(_step(record), _decide(record))
        self.assertEqual(_step(record), 'READY_FOR_INTEGRATION')

    def test_failed_v1_then_claimed_v2_keeps_the_waiting_step(self):
        record = _record(
            [_claim(1, 'COMPLETED'), _claim(2, 'CLAIMED')],
            [_event(1, 'REVIEW_FAIL')])
        alone = _record([_claim(2, 'CLAIMED')])
        self.assertEqual(_step(record), idle_route_reminder.STEP_REVIEW_CLAIM_REFUSED)
        self.assertEqual(_step(record), _step(alone))
        self.assertEqual(_decide(record), 'REVIEW_OUTCOME_UNKNOWN')

    def test_refused_v2_over_completed_v1_is_refused(self):
        record = _record(
            [_claim(1, 'COMPLETED'),
             _claim(2, 'UNKNOWN', failure_reason='REVIEW_UNUSABLE')],
            [_event(1, 'REVIEW_PASS')])
        self.assertEqual(_step(record), idle_route_reminder.STEP_REVIEW_CLAIM_REFUSED)

    def test_older_refusal_does_not_hide_a_newer_completed_claim(self):
        record = _record(
            [_claim(1, 'UNKNOWN', failure_reason='REVIEW_UNUSABLE'),
             _claim(2, 'COMPLETED')],
            [_event(2, 'REVIEW_PASS')])
        self.assertEqual(_step(record), _decide(record))

    def test_selection_is_the_one_decide_uses(self):
        claims = [_claim(1, 'UNKNOWN'), _claim(3, 'COMPLETED'), _claim(2, 'COMPLETED')]
        record = _record(claims)
        chosen = task_advance._head_review_claim(record, PR, HEAD)
        reviews = task_advance._non_ruling_claims(record)
        self.assertIs(
            idle_route_reminder._current_review_claim(record, reviews, PR, HEAD), chosen)
        self.assertEqual(chosen['version'], 3)


class AmbiguityStaysClosedTests(unittest.TestCase):
    def test_two_claims_with_the_deciding_version_are_ambiguous(self):
        record = _record([_claim(1, 'UNKNOWN'), _claim(2, 'COMPLETED'),
                          _claim(2, 'COMPLETED')])
        self.assertEqual(_step(record), idle_route_reminder.STEP_REVIEW_CLAIMS_AMBIGUOUS)

    def test_two_claims_with_the_same_version_are_ambiguous(self):
        record = _record([_claim(1, 'COMPLETED'), _claim(1, 'CLAIMED')])
        self.assertEqual(_step(record), idle_route_reminder.STEP_REVIEW_CLAIMS_AMBIGUOUS)

    def test_a_shared_older_version_does_not_hide_a_unique_newest(self):
        record = _record(
            [_claim(1, 'UNKNOWN'), _claim(1, 'UNKNOWN'), _claim(2, 'COMPLETED')],
            [_event(2, 'REVIEW_PASS')])
        self.assertEqual(_step(record), _decide(record))

    def test_a_missing_version_is_ambiguous(self):
        record = _record([_claim(None, 'UNKNOWN'), _claim(2, 'COMPLETED')])
        self.assertEqual(_step(record), idle_route_reminder.STEP_REVIEW_CLAIMS_AMBIGUOUS)

    def test_a_non_integer_version_is_ambiguous(self):
        for bad in ('2', 2.0, True, None, [2]):
            with self.subTest(version=bad):
                record = _record([_claim(1, 'UNKNOWN'), _claim(bad, 'COMPLETED')])
                record['review_dispatch_claim'][1]['version'] = bad
                self.assertEqual(
                    _step(record), idle_route_reminder.STEP_REVIEW_CLAIMS_AMBIGUOUS)

    def test_an_unknown_state_still_names_the_state_step(self):
        record = _record([_claim(1, 'COMPLETED'), _claim(2, 'SOMETHING_ELSE')])
        self.assertEqual(
            _step(record), idle_route_reminder.STEP_REVIEW_CLAIM_STATE_UNKNOWN)


class SingleClaimTests(unittest.TestCase):
    def test_single_completed_pass_claim_is_decided(self):
        record = _record([_claim(1, 'COMPLETED')], [_event(1, 'REVIEW_PASS')])
        self.assertEqual(_step(record), _decide(record))
        self.assertEqual(_step(record), 'READY_FOR_INTEGRATION')

    def test_single_waiting_claim_is_refused(self):
        for state in ('CLAIMED', 'UNKNOWN'):
            with self.subTest(state=state):
                record = _record([_claim(1, state)])
                self.assertEqual(
                    _step(record), idle_route_reminder.STEP_REVIEW_CLAIM_REFUSED)

    def test_single_claim_with_a_stored_refusal_is_refused(self):
        record = _record([_claim(1, 'UNKNOWN', failure_reason='REVIEW_UNUSABLE')])
        self.assertEqual(_step(record), idle_route_reminder.STEP_REVIEW_CLAIM_REFUSED)

    def test_single_claim_without_a_version_is_not_ambiguous(self):
        record = _record([_claim(None, 'CLAIMED')])
        self.assertEqual(_step(record), idle_route_reminder.STEP_REVIEW_CLAIM_REFUSED)


if __name__ == '__main__':
    unittest.main()
