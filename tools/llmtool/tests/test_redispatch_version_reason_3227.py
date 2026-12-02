"""#3227 part 1: a re-dispatch names the version whose refusal caused it.

The flat codes keep their order (REVIEW_REDISPATCHED, the previous claim's
reason, then the new version's own codes). The `redispatch` record ties the
reason to the refused version and keeps the new version's own outcome apart, so
an earlier version's reason is never read as the new version's outcome.

All claims here are synthetic. Part 2 of #3227 (why the earlier Codex replies
were one-line JSON) is out of scope.
"""
import subprocess
import unittest
from unittest.mock import patch

from llmtool import review_dispatch, task_advance
from test_task_advance import (
    ClaimStore, base_record, d6, green_linux_ci, unusable_claim)

REASON = 'REVIEW_BINDING_LINE_MISSING'
OLDER_HEAD = 'b' * 40


class PlanReadyStore(ClaimStore):
    """ClaimStore plus the read-only calls a plan may make."""

    def task_ids(self):
        return [self.record['task_id']]

    def check_external_action(self, _task_id):
        return None


def _claims_through_v4():
    older = dict(unusable_claim(3, None, head=OLDER_HEAD), state='COMPLETED')
    return [older, unusable_claim(4, REASON)]


class RedispatchVersionReasonTests(unittest.TestCase):
    def setUp(self):
        # The real receipt store survives between advances.
        self.reruns = {}

    def _run(self, entry, store, *, dispatch=None):
        dispatched = []
        contract = 'd' * 64
        store.record.setdefault('task_binding', {'contract_digest': contract})
        reruns = self.reruns

        def read_receipt(*, store, task_id, claim):
            receipt = {'task_id': task_id, 'pr': claim.get('pr'),
                       'head': claim.get('head_sha'), 'version': claim.get('version'),
                       'reviewer_task': claim.get('reviewer_task'),
                       'failure_reason': claim.get('failure_reason'),
                       'not_a_verdict': True, 'contract_digest': contract}
            if claim.get('version') in reruns:
                receipt['rerun'] = {'version': reruns[claim['version']], 'at': 'then'}
            elif reruns:
                receipt['automatic_rerun'] = True
            return receipt

        def mark_rerun(*, store, task_id, claim, contract_digest, rerun_version):
            reruns[claim['version']] = rerun_version
            return True

        def default_dispatch(**kwargs):
            return {'state': 'COMPLETED', 'verdict': 'PASS'}

        def record_dispatch(**kwargs):
            dispatched.append(kwargs)
            return (dispatch or default_dispatch)(**kwargs)

        def git(_root, args):
            return subprocess.CompletedProcess(['git', *args], 1, b'', b'')

        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_review_outcomes', return_value=[]), \
             patch.object(review_dispatch, 'read_refusal_receipt',
                          side_effect=read_receipt), \
             patch.object(review_dispatch, 'mark_refusal_rerun',
                          side_effect=mark_rerun):
            result = entry(task_id=store.record['task_id'], store=store, pr_number=17,
                           github_get=green_linux_ci,
                           dispatch_review_call=record_dispatch,
                           publish_git_runner=git, publish_gh_runner=git)
        return result, dispatched

    def _advance(self, store, **kwargs):
        return self._run(task_advance.advance, store, **kwargs)

    def _plan(self, store):
        return self._run(task_advance.plan_advance, store)

    def test_v4_refused_then_v5_passes_attributes_reason_to_v4(self):
        store = ClaimStore(base_record(review_dispatch_claim=_claims_through_v4()))
        result, dispatched = self._advance(store)
        self.assertEqual(len(dispatched), 1)
        self.assertEqual(dispatched[0]['version'], 5)
        self.assertEqual(result['step'], 'DISPATCH_REVIEW')
        # Existing codes are unchanged and still present.
        self.assertEqual(result['codes'], ['REVIEW_REDISPATCHED', REASON])
        self.assertEqual(result['result'], {'state': 'COMPLETED', 'verdict': 'PASS'})
        redispatch = result['redispatch']
        self.assertEqual(redispatch['from_version'], 4)
        self.assertEqual(redispatch['reason'], REASON)
        self.assertEqual(redispatch['to_version'], 5)
        # The new version has no codes of its own: the reason is not v5's.
        self.assertEqual(redispatch['to_version_codes'], [])
        self.assertIn('v4 was refused: ' + REASON, redispatch['note'])
        self.assertIn('not to v5', redispatch['note'])

    def test_v5_refused_shows_both_versions_with_their_own_codes(self):
        store = ClaimStore(base_record(review_dispatch_claim=_claims_through_v4()))

        def refused(**kwargs):
            store.record = dict(store.record, review_dispatch_claim=(
                store.record['review_dispatch_claim'] +
                [unusable_claim(kwargs['version'], 'VERDICT_NOT_JSON')]))
            review_dispatch._refuse('REVIEW_NOT_POSTED', reason='VERDICT_NOT_JSON')

        result, dispatched = self._advance(store, dispatch=refused)
        self.assertEqual(dispatched[0]['version'], 5)
        self.assertEqual(result['step'], 'DISPATCH_REVIEW')
        self.assertEqual(result['codes'], ['REVIEW_REDISPATCHED', REASON,
                                           'REVIEW_NOT_POSTED', 'VERDICT_NOT_JSON'])
        redispatch = result['redispatch']
        self.assertEqual((redispatch['from_version'], redispatch['reason']), (4, REASON))
        self.assertEqual(redispatch['to_version'], 5)
        self.assertEqual(redispatch['to_version_codes'],
                         ['REVIEW_NOT_POSTED', 'VERDICT_NOT_JSON'])
        self.assertNotIn(REASON, redispatch['to_version_codes'])

    def test_plan_names_the_refused_version_and_the_version_it_would_dispatch(self):
        store = PlanReadyStore(base_record(review_dispatch_claim=_claims_through_v4()))
        planned, dispatched = self._plan(store)
        self.assertEqual(dispatched, [])
        self.assertTrue(planned['plan'])
        self.assertEqual(planned['step'], 'DISPATCH_REVIEW')
        self.assertEqual(planned['codes'], ['REVIEW_REDISPATCHED', REASON])
        redispatch = planned['redispatch']
        self.assertEqual((redispatch['from_version'], redispatch['reason'],
                          redispatch['to_version']), (4, REASON, 5))
        # A plan has no new-version outcome yet.
        self.assertNotIn('to_version_codes', redispatch)

    def test_first_dispatch_has_no_redispatch_record(self):
        store = ClaimStore(base_record())
        result, dispatched = self._advance(store)
        self.assertEqual(len(dispatched), 1)
        self.assertNotIn('redispatch', result)
        self.assertNotIn('REVIEW_REDISPATCHED', result['codes'])

    def test_stopped_rerun_has_no_redispatch_record(self):
        # The one-time re-run rule is unchanged: a second refusal stops.
        claims = [unusable_claim(4, REASON), unusable_claim(5, 'VERDICT_NOT_JSON')]
        store = ClaimStore(base_record(review_dispatch_claim=claims))
        self.reruns[4] = 5
        result, dispatched = self._advance(store)
        self.assertEqual(dispatched, [])
        self.assertEqual(result['step'], 'REVIEW_UNUSABLE_STOPPED')
        self.assertNotIn('redispatch', result)


if __name__ == '__main__':
    unittest.main()
