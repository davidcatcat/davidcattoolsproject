"""#1019: task advance ACKs a remote-test event only once its action is recorded.

Events are written by the real active_pm_inbox producers and ACKed through the
real active_pm_inbox.ack over an in-memory store. The git reads of the
supersession check are patched; its decisions run unchanged. Synthetic values
only.
"""

import copy
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import active_pm_inbox, task_advance, task_completion, task_submission_cli
from llmtool.errors import LLMToolError
from test_task_advance import HEAD, PR, base_record, d6, remote_receipt


SESSION = 'pm-session'
FAILED = 'b' * 40
NEWER = 'c' * 40
MAIN = 'e' * 40
# #4478 (Advisor spec change 3): a readable worktree registration that names
# no project, so the result head admission stays in own mode.
OWN_REGISTRATION = SimpleNamespace(project_id=None, llmtool_environment=None)


def record(**changes):
    value = base_record(
        pm_session_id=SESSION,
        pm_provenance={'source': 'ACTIVE_PM_RUNTIME', 'provider_invoked': False},
        backend_session_semantics='ACTIVE_PM_RUNTIME_NO_PROVIDER_CALL',
        completion={'executor_task_id': 'executor-1', 'state': 'WAITING_REVIEW',
                    'evidence': {'common_dir': '/repo/.git', 'root': '/repo/task',
                                 'branch': 'task-branch',
                                 'result': {'result_head': FAILED}}},
        remote_test_receipts=[], remote_test_outcomes=[])
    value.update(changes)
    return value


def outcome(result='TIMEOUT', code='SSH_TIMEOUT', sha=HEAD, at=0):
    return {'result': result, 'code': code, 'executor_task': 'executor-1', 'sha': sha,
            'modules': [], 'at': f'2026-01-01T00:00:0{at}Z'}


def claim(head=HEAD, state='DISPATCHED', **changes):
    value = {'pr': 17, 'head_sha': head, 'version': 1, 'state': state}
    value.update(changes)
    return value


def published(head):
    return {'pr': 17, 'head_sha': head, 'recorded_at': '2026-01-01T00:00:00Z'}


class Store:
    """Copies on read, so a read never sees a later write."""

    def __init__(self, value):
        self.value = value

    def get(self, _task_id):
        return copy.deepcopy(self.value)

    def record_completion_event(self, task_id, **binding):
        event = dict(binding, task_id=task_id,
                     pm_session_id=self.value['pm_session_id'], state='PENDING')
        self.value['completion_events'].append(event)
        return {'event': dict(event)}

    def record_published_pr(self, _task_id, pr, head_sha):
        self.value['published_pr'] = dict(published(head_sha), pr=pr)

    def _event(self, event_id):
        return next(event for event in self.value['completion_events']
                    if event['event_id'] == event_id)

    def consume_completion_event(self, _task_id, event_id, **_kwargs):
        self._event(event_id)['state'] = 'PM_CONSUMED'

    def ack_completion_event(self, _task_id, event_id, **_kwargs):
        event = self._event(event_id)
        created = event['state'] != 'ACKED'
        event['state'] = 'ACKED'
        return {'event': dict(event), 'created': created}


class Case(unittest.TestCase):
    def setUp(self):
        self.store = Store(record())

    def store_outcome(self, **changes):
        value = outcome(**changes)
        self.store.value['remote_test_outcomes'].append(value)
        return value, len(self.store.value['remote_test_outcomes']) - 1

    def write_outcome_event(self, stored):
        value, counter = stored
        return active_pm_inbox.record_remote_test_outcome_event(
            self.store, self.store.value['task_id'], value, counter)['event_id']

    def write_receipt_event(self, head=HEAD, result='PASS'):
        value = remote_receipt(self.store.value, source_sha=head, result=result,
                               pm_session=SESSION)
        self.store.value['remote_test_receipts'].append(value)
        return active_pm_inbox.record_remote_test_event(
            self.store, self.store.value['task_id'], value)['event_id']

    def state(self, event_id):
        return self.store._event(event_id)['state']

    def advance(self, step='WAITING_REPAIR', during=None, snapshot=None, **adapters):
        def decide(*_args, **_kwargs):
            if during is not None:
                during()
            return step

        with patch.object(task_advance, '_d6_snapshot',
                          return_value=d6() if snapshot is None else snapshot), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR), \
             patch.object(task_advance, '_review_outcomes', return_value=[]), \
             patch.object(task_advance, 'decide', side_effect=decide):
            return task_advance.advance(
                task_id=self.store.value['task_id'], store=self.store, pr_number=17,
                github_get=lambda _path: [], **adapters)


class OutcomeEventTests(Case):
    def test_normal_call_that_read_the_outcome_acks_it_once(self):
        event_id = self.write_outcome_event(self.store_outcome())
        first = self.advance()
        second = self.advance()
        self.assertEqual(first['acked'], [event_id])
        self.assertEqual(second['acked'], [])
        self.assertEqual(self.state(event_id), 'ACKED')

    def test_every_no_commit_result_is_handled(self):
        cases = (('ADMISSION_DENIED', 'MODULE_NOT_ADMITTED', HEAD),
                 ('TIMEOUT', 'SSH_TIMEOUT', HEAD),
                 ('UNAVAILABLE', 'SSH_FAILED', HEAD),
                 ('UNKNOWN', 'RECEIPT_INVALID', None))
        for index, (result, code, sha) in enumerate(cases):
            with self.subTest(result=result):
                event_id = self.write_outcome_event(self.store_outcome(
                    result=result, code=code, sha=sha, at=index))
                self.assertEqual(self.advance()['acked'], [event_id])

    def test_unknown_outcome_that_names_a_commit_stays_pending(self):
        event_id = self.write_outcome_event(self.store_outcome(
            result='UNKNOWN', code='RECEIPT_INVALID'))
        self.assertEqual(self.advance()['acked'], [])
        self.assertEqual(self.state(event_id), 'PENDING')

    def test_event_written_after_the_call_is_acked_by_the_next_call(self):
        stored = self.store_outcome()
        self.assertEqual(self.advance()['acked'], [])
        event_id = self.write_outcome_event(stored)
        self.assertEqual(self.advance()['acked'], [event_id])

    def test_event_written_during_a_call_that_read_the_outcome_is_acked_by_it(self):
        stored = self.store_outcome()
        written = []
        result = self.advance(
            during=lambda: written.append(self.write_outcome_event(stored)))
        self.assertEqual(result['acked'], written)

    def test_outcome_stored_during_a_call_waits_for_the_next_call(self):
        written = []
        first = self.advance(during=lambda: written.append(
            self.write_outcome_event(self.store_outcome())))
        self.assertEqual(first['acked'], [])
        self.assertEqual(self.state(written[0]), 'PENDING')
        self.assertEqual(self.advance()['acked'], written)

    def test_refused_repair_dispatch_leaves_the_outcome_pending(self):
        event_id = self.write_outcome_event(self.store_outcome())

        def refuse(**_kwargs):
            raise LLMToolError('refused')

        refused = self.advance(step='REPAIR_REVIEW', repair_review_call=refuse)
        self.assertEqual(refused['acked'], [])
        self.assertEqual(self.state(event_id), 'PENDING')
        self.assertEqual(self.advance()['acked'], [event_id])

    def test_refused_step_leaves_the_outcome_pending(self):
        event_id = self.write_outcome_event(self.store_outcome())
        refused = self.advance(snapshot={'state': 'D6_BINDING_UNAVAILABLE',
                                         'code': 'D6_BINDING_UNAVAILABLE'})
        self.assertEqual(refused['step'], 'D6_BINDING_UNAVAILABLE')
        self.assertEqual(refused['acked'], [])
        self.assertEqual(self.state(event_id), 'PENDING')

    def test_successful_publish_acks_the_outcome_it_read(self):
        event_id = self.write_outcome_event(self.store_outcome())
        with patch.object(task_advance, '_publish_task',
                          return_value={'pr': 17, 'head': HEAD}):
            result = self.advance(step='PUBLISH')
        self.assertEqual(result['acked'], [event_id])

    def test_receipt_stored_before_does_not_ack_a_later_outcome_by_position(self):
        self.store.value['review_dispatch_claim'] = [claim()]
        receipt_id = self.write_receipt_event()
        written = []
        result = self.advance(during=lambda: written.append(
            self.write_outcome_event(self.store_outcome())))
        self.assertEqual(result['acked'], [receipt_id])
        self.assertEqual(self.state(written[0]), 'PENDING')


class PassingReceiptTests(Case):
    def test_claim_recorded_after_the_event_handles_it(self):
        event_id = self.write_receipt_event()
        self.assertEqual(self.advance()['acked'], [])
        self.store.value['review_dispatch_claim'] = [claim()]
        self.assertEqual(self.advance()['acked'], [event_id])
        self.assertEqual(self.advance()['acked'], [])

    def test_completed_claim_recorded_before_the_event_handles_it(self):
        self.store.value['review_dispatch_claim'] = [claim(state='COMPLETED')]
        event_id = self.write_receipt_event()
        self.assertEqual(self.advance()['acked'], [event_id])

    def test_only_a_formal_claim_on_exactly_that_head_counts(self):
        event_id = self.write_receipt_event()
        for other in (claim(head=NEWER), claim(state='FAILED'),
                      claim(review_kind='security'), claim(version=91),
                      claim(purpose='ruling')):
            with self.subTest(claim=other):
                self.store.value['review_dispatch_claim'] = [other]
                self.assertEqual(self.advance()['acked'], [])
        self.assertEqual(self.state(event_id), 'PENDING')

    def test_event_of_another_session_task_or_run_is_untouched(self):
        self.store.value['review_dispatch_claim'] = [claim()]
        event_id = self.write_receipt_event()
        original = dict(self.store._event(event_id))
        for key, value in (('pm_session_id', 'pm-other'), ('task_id', '9' * 32),
                           ('run_id', '9' * 32), ('session_id', 'remote-test-other'),
                           ('payload_sha256', '9' * 64)):
            with self.subTest(key=key):
                event = self.store._event(event_id)
                event.update(original)
                event[key] = value
                expected = dict(event)
                self.assertEqual(self.advance()['acked'], [])
                self.assertEqual(self.store._event(event_id), expected)

    def test_failed_ack_reports_a_code_and_leaves_the_event_pending(self):
        self.store.value['review_dispatch_claim'] = [claim()]
        event_id = self.write_receipt_event()
        with patch.object(active_pm_inbox, 'ack', side_effect=RuntimeError('store')):
            result = self.advance()
        self.assertEqual(result['acked'], [])
        self.assertIn('ACK_SKIPPED', result['codes'])
        self.assertEqual(self.state(event_id), 'PENDING')


class FailingReceiptTests(Case):
    """FAILED is the tested head, NEWER the head published after it."""

    def setUp(self):
        super().setUp()
        self.event_id = self.write_receipt_event(head=FAILED, result='FAIL')
        self.store.value['published_pr'] = published(NEWER)
        self.set_result_head(NEWER)

    def set_result_head(self, head):
        self.store.value['completion']['evidence']['result']['result_head'] = head

    def run_git(self, *, tip=NEWER, ancestor=True, chain=False, **kwargs):
        """tip is FAILED when only clean merges of main lie above the failed head."""
        developer_tip = ({'side_effect': tip} if isinstance(tip, Exception)
                         else {'return_value': tip})
        with patch.object(task_completion, 'read_authenticated_main_sha',
                          return_value=MAIN), \
             patch.object(task_completion, 'ensure_main_commit', return_value=True), \
             patch.object(task_completion, '_reject_legacy_grafts'), \
             patch.object(task_completion, '_is_ancestor', return_value=ancestor), \
             patch.object(task_completion, '_developer_tip', **developer_tip), \
             patch.object(task_completion, 'head_adds_only_main', return_value=False), \
             patch.object(task_completion, 'read_d6_registration',
                          return_value=OWN_REGISTRATION), \
             patch.object(task_submission_cli, '_repair_head_admitted',
                          return_value=chain) as admitted:
            result = self.advance(**kwargs)
        return result, admitted

    def assertPending(self, result):
        self.assertEqual(result['acked'], [])
        self.assertEqual(self.state(self.event_id), 'PENDING')

    def test_published_own_result_supersedes_the_failure(self):
        self.assertEqual(self.run_git()[0]['acked'], [self.event_id])

    def test_head_ending_the_repair_chain_supersedes_the_failure(self):
        # Review, EC2 and PM continuation repairs share this one chain check.
        self.set_result_head(FAILED)
        result, admitted = self.run_git(chain=True)
        self.assertEqual(result['acked'], [self.event_id])
        self.assertEqual(admitted.call_args.kwargs,
                         {'executor_task': 'executor-1', 'head': NEWER})

    def test_head_that_is_not_this_tasks_result_stays_pending(self):
        self.set_result_head(FAILED)
        self.assertPending(self.run_git(chain=False)[0])

    def test_merge_only_update_from_main_stays_pending(self):
        self.assertPending(self.run_git(tip=FAILED)[0])

    def test_unreadable_commits_stay_pending(self):
        self.assertPending(self.run_git(tip=LLMToolError('unreadable'))[0])

    def test_failed_head_outside_the_published_history_stays_pending(self):
        self.assertPending(self.run_git(ancestor=False)[0])

    def test_no_published_head_or_the_failed_head_itself_stays_pending(self):
        # The second case is a repair that answered without a change.
        self.set_result_head(FAILED)
        for value in (None, published(FAILED)):
            with self.subTest(published=value):
                self.store.value['published_pr'] = value
                self.assertPending(self.run_git(chain=True)[0])

    def test_formal_claim_does_not_handle_a_failure(self):
        self.store.value['published_pr'] = None
        self.store.value['review_dispatch_claim'] = [claim(head=FAILED)]
        self.assertPending(self.run_git()[0])

    def test_another_executor_stays_pending(self):
        self.store.value['completion']['executor_task_id'] = 'executor-2'
        self.assertPending(self.run_git()[0])

    def test_closed_step_does_not_ack_an_unsuperseded_failure(self):
        self.store.value['published_pr'] = None
        result = task_advance._ack_consumed_events(
            {'step': 'CLOSED', 'codes': []}, self.store.get(None), self.store, HEAD)
        self.assertPending(result)


if __name__ == '__main__':
    unittest.main()
