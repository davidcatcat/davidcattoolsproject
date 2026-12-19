"""#4051: a FAIL with an open dispute or only withdrawn findings is not a repair.

task advance decides the step from the formal FAIL event and the review claim.
An OPEN dispute on the PR head is waited for, and a FAIL whose every blocking
finding an arbiter withdrew takes the existing no-code-finding step. Only a
FAIL with a standing blocking finding keeps REPAIR_REVIEW. The plan and the
real advance use the same decision. Placeholder ids only; no credential-shaped
text (Owner #763 A).
"""

import os
import tempfile
import unittest
from unittest.mock import patch

from llmtool import task_advance

TASK = '1' * 32
RUN = '2' * 32
HEAD = 'a' * 40
EXECUTOR = 'executor-1'
PR_NUMBER = 17
CONTRACT = 'd' * 64
FINDING = 'Finding: F1 [High] a.py:1 the guard is missing\n'
REVIEW_TEXT = '\n'.join((
    '<!-- activity: type=review_verdict actor=Codex target=PM status=FIX -->',
    f'Verdict: FAIL | Version: v1 | HEAD: {HEAD}',
    f'LLMTOOL-REVIEW-BINDING v1 task={TASK} run={RUN} contract={CONTRACT} head={HEAD}',
    FINDING,
))
PR = {'number': PR_NUMBER, 'head': {'sha': HEAD}, 'merged': False}


def _claim():
    return {
        'executor_task': EXECUTOR, 'pr': PR_NUMBER, 'head_sha': HEAD,
        'version': 1, 'state': 'COMPLETED',
        'review_result': {
            'task_id': TASK, 'run_id': RUN, 'contract_digest': CONTRACT,
            'head': HEAD, 'verdict': 'FAIL', 'review_text': REVIEW_TEXT,
        },
    }


def _event():
    return {'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
            'outcome': 'REVIEW_FAIL', 'findings_count': 1}


def _record(disputes=None, repair_state=None):
    record = {
        'task_id': TASK, 'run_id': RUN,
        'developer': {'state': 'DEVELOPER_RESPONDED', 'provider_profile': 'claude'},
        'completion': {'executor_task_id': EXECUTOR, 'state': 'WAITING_REVIEW',
                       'evidence': {'result': {'result_head': HEAD}}},
        'review_dispatch_claim': [_claim()],
        'review_repair_claims': [], 'completion_events': [],
        'remote_test_outcomes': [{
            'result': 'ADMISSION_DENIED', 'code': 'MODULE_NOT_ADMITTED',
            'executor_task': EXECUTOR, 'sha': HEAD, 'modules': []}],
    }
    if repair_state is not None:
        record['review_repair_claims'] = [{
            'repair_task_id': '3' * 32, 'head_sha': HEAD,
            'state': 'DISPATCHED', 'repair_state': repair_state,
        }]
    if disputes is not None:
        record['review_disputes'] = disputes
    return record


def _dispute(*, state='OPEN', ruling=None, head=HEAD):
    entry = {'finding_id': 'F1', 'pr': PR_NUMBER, 'head_sha': head,
             'review_version': 1, 'severity': 'High', 'state': state}
    if ruling is not None:
        entry['ruling'] = ruling
    return entry


def _d6():
    return {'root': '/repo/task', 'task_id': EXECUTOR, 'result_head': HEAD,
            'recorded_result_head': HEAD, 'registered_result_head': HEAD,
            'dirty': False}


def _decide(record):
    return task_advance.decide(
        record, _d6(), PR,
        {'events': [_event()],
         'repair_claims': record.get('review_repair_claims', [])})


class _Store:
    """The one read and the one write a decision may need; nothing is written here."""

    def __init__(self, record):
        self.record = record
        self.writes = 0

    def get(self, _task_id):
        return self.record

    def compare_and_update(self, *_args, **_kwargs):
        self.writes += 1


class _IsolatedHomeTestCase(unittest.TestCase):
    """Give each test its own temporary HOME, XDG_STATE_HOME and XDG_CONFIG_HOME."""

    def setUp(self):
        super().setUp()
        tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(tempdir.cleanup)
        home = tempdir.name
        state_home = os.path.join(home, 'state')
        config_home = os.path.join(home, 'config')
        os.makedirs(state_home, exist_ok=True)
        os.makedirs(config_home, exist_ok=True)
        env_patch = patch.dict(
            os.environ,
            {
                'HOME': home,
                'XDG_STATE_HOME': state_home,
                'XDG_CONFIG_HOME': config_home,
            },
        )
        env_patch.start()
        self.addCleanup(env_patch.stop)


class DisputeStepTests(_IsolatedHomeTestCase):
    def test_an_open_dispute_on_the_head_waits_and_is_not_a_repair(self):
        record = _record([_dispute()])
        self.assertEqual(_decide(record), 'WAITING_DISPUTE')

    def test_an_open_dispute_waits_even_before_the_verdict_text_is_held(self):
        record = _record([_dispute()])
        del record['review_dispatch_claim'][0]['review_result']['review_text']
        self.assertEqual(_decide(record), 'WAITING_DISPUTE')

    def test_a_fail_without_verdict_text_keeps_the_repair_when_no_dispute_is_open(self):
        record = _record()
        del record['review_dispatch_claim'][0]['review_result']['review_text']
        self.assertEqual(_decide(record), 'REPAIR_REVIEW')

    def test_a_dispute_on_another_head_does_not_change_the_repair(self):
        record = _record([_dispute(head='b' * 40)])
        self.assertEqual(_decide(record), 'REPAIR_REVIEW')

    def test_all_blocking_findings_withdrawn_takes_the_no_code_finding_step(self):
        record = _record([_dispute(
            state='RULED', ruling={'outcome': 'WITHDRAWN', 'head_sha': HEAD})])
        self.assertEqual(_decide(record), 'REVIEW_NO_CODE_FINDING')

    def test_an_upheld_finding_keeps_the_repair(self):
        record = _record([_dispute(
            state='RULED', ruling={'outcome': 'UPHELD', 'head_sha': HEAD})])
        self.assertEqual(_decide(record), 'REPAIR_REVIEW')

    def test_a_standing_blocking_finding_still_repairs_as_before(self):
        self.assertEqual(_decide(_record()), 'REPAIR_REVIEW')

    def test_an_open_dispute_waits_instead_of_retrying_a_stopped_repair(self):
        record = _record([_dispute()], repair_state='UNAVAILABLE')
        self.assertEqual(_decide(record), 'WAITING_DISPUTE')

    def test_withdrawal_stops_instead_of_retrying_a_stopped_repair(self):
        record = _record(
            [_dispute(state='RULED',
                      ruling={'outcome': 'WITHDRAWN', 'head_sha': HEAD})],
            repair_state='UNAVAILABLE')
        self.assertEqual(_decide(record), 'REVIEW_NO_CODE_FINDING')


class PlanAndAdvanceAgreeTests(_IsolatedHomeTestCase):
    def _run_both(self, record):
        store = _Store(record)
        repaired = []
        with patch.object(task_advance, '_d6_snapshot', return_value=_d6()), \
                patch.object(task_advance, '_pr_snapshot', return_value=PR), \
                patch.object(task_advance, '_review_outcomes',
                             return_value=[_event()]), \
                patch.object(task_advance, '_repair_chain_refusal',
                             return_value=None):
            planned = task_advance.plan_advance(
                task_id=TASK, store=store, pr_number=PR_NUMBER,
                github_get=lambda _path: [])
            real = task_advance.advance(
                task_id=TASK, store=store, pr_number=PR_NUMBER,
                github_get=lambda _path: [],
                repair_review_call=lambda **kwargs: repaired.append(kwargs))
        return planned, real, repaired, store

    def test_the_plan_and_the_real_advance_wait_on_an_open_dispute(self):
        planned, real, repaired, store = self._run_both(_record([_dispute()]))
        self.assertEqual(planned['step'], 'WAITING_DISPUTE')
        self.assertEqual(real['step'], planned['step'])
        self.assertEqual(repaired, [])
        self.assertEqual(store.writes, 0)

    def test_the_plan_and_the_real_advance_stop_after_withdrawal(self):
        planned, real, repaired, store = self._run_both(_record([
            _dispute(state='RULED',
                     ruling={'outcome': 'WITHDRAWN', 'head_sha': HEAD})]))
        self.assertEqual(planned['step'], 'REVIEW_NO_CODE_FINDING')
        self.assertEqual(real['step'], planned['step'])
        self.assertEqual(repaired, [])
        self.assertEqual(store.writes, 0)


if __name__ == '__main__':
    unittest.main()
