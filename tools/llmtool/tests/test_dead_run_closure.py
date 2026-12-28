"""#4026: dead Developer runs are named for group closure, read-only.

These tests use synthetic Task records only: hex Task IDs, state names and
small evidence dictionaries. They contain no secret-shaped text. The report is
pure: the module reads the records it is given and writes nothing.
"""

import copy
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from llmtool import dead_run_closure as closure
from llmtool import task_store

PM = 'pm-dead-run-4026'
OTHER_PM = 'pm-dead-run-other'


def _task_id(char):
    return char * 32


def _developer(**changes):
    value = {'state': 'DEVELOPER_UNAVAILABLE', 'artifact': None,
             'artifact_sha256': None}
    value.update(changes)
    return value


def _record(task_id, **changes):
    value = {'task_id': task_id, 'pm_session_id': PM,
             'developer': _developer()}
    value.update(changes)
    return value


def _reason(result, task_id):
    for item in result['left_out']:
        if item['task_id'] == task_id:
            return item['reason']
    return None


class DeadRunClosureTests(unittest.TestCase):
    def test_a_finished_run_without_a_result_is_named(self):
        task_id = _task_id('a')
        result = closure.dead_run_closure([_record(task_id)], PM)
        self.assertEqual(result['safe_to_end'], [task_id])
        self.assertEqual(result['end'], [task_id])
        self.assertEqual(result['left_out'], [])
        self.assertEqual(result['doubt'], 0)

    def test_a_running_run_is_never_named(self):
        for state in ('DEVELOPER_PENDING', 'DEVELOPER_DISPATCHING'):
            with self.subTest(state=state):
                task_id = _task_id('b')
                record = _record(task_id, developer=_developer(state=state))
                result = closure.dead_run_closure([record], PM)
                self.assertEqual(result['safe_to_end'], [])
                self.assertEqual(_reason(result, task_id), closure.RUN_NOT_FINISHED)

    def test_an_outcome_unknown_run_without_confirmed_cleanup_is_never_named(self):
        for execution in (None, {'cleanup_status': 'UNKNOWN'}):
            with self.subTest(execution=execution):
                task_id = _task_id('c')
                record = _record(task_id, developer=_developer(
                    state='DEVELOPER_OUTCOME_UNKNOWN', execution=execution))
                result = closure.dead_run_closure([record], PM)
                self.assertEqual(result['safe_to_end'], [])
                self.assertEqual(_reason(result, task_id), closure.RUN_OUTCOME_UNKNOWN)

    def test_an_outcome_unknown_run_with_confirmed_cleanup_is_finished(self):
        task_id = _task_id('d')
        record = _record(task_id, developer=_developer(
            state='DEVELOPER_OUTCOME_UNKNOWN',
            execution={'cleanup_status': 'CONFIRMED'}))
        result = closure.dead_run_closure([record], PM)
        self.assertEqual(result['safe_to_end'], [task_id])

    def test_an_old_local_run_is_over_only_without_any_sign_of_a_remote_place(self):
        task_id = _task_id('d')

        def decide(changes, **record_changes):
            developer = _developer(
                state='DEVELOPER_OUTCOME_UNKNOWN', timeout_seconds=600,
                created_at='2026-01-01T00:00:00Z', **changes)
            return closure.dead_run_closure(
                [_record(task_id, developer=developer, **record_changes)], PM,
                removed_worktrees={task_id},
                now=datetime(2026, 1, 2, tzinfo=timezone.utc))

        for changes in ({}, {'run_place': {'where': 'MAC'}}):
            with self.subTest(changes=changes):
                self.assertEqual(decide(changes)['safe_to_end'], [task_id])
        for changes in ({'run_place': None}, {'stopped_run': {}},
                        {'error_code': 'REMOTE_PROCESS_CLEANUP_UNCONFIRMED'},
                        {'error_code': 'OPENCODE_INTERRUPTED'},
                        {'stderr_excerpt': 'llmtool run host: host-one'}):
            with self.subTest(changes=changes):
                self.assertEqual(_reason(decide(changes), task_id),
                                 closure.RUN_OUTCOME_UNKNOWN)
        # The other conditions still apply to such a run.
        self.assertEqual(_reason(decide({}, published_pr={'pr': 12}), task_id),
                         closure.PUBLISHED_PR)

    def test_an_old_local_run_without_a_stored_timeout_needs_the_longest_wait(self):
        task_id = _task_id('d')
        created = datetime(2026, 1, 1, tzinfo=timezone.utc)
        longest = timedelta(seconds=2 * task_store._developer_timeout_max_seconds())
        second = timedelta(seconds=1)

        def decide(age, **changes):
            developer = _developer(
                provider_profile='codex', state='DEVELOPER_OUTCOME_UNKNOWN',
                execution={'cleanup_status': 'UNKNOWN'},
                created_at='2026-01-01T00:00:00Z', **changes)
            return closure.dead_run_closure(
                [_record(task_id, developer=developer)], PM,
                removed_worktrees={task_id}, now=created + age)

        self.assertEqual(decide(longest + second)['safe_to_end'], [task_id])
        self.assertEqual(_reason(decide(longest), task_id), closure.RUN_OUTCOME_UNKNOWN)
        # A stored timeout that is not valid is not replaced by the largest one.
        for timeout in (None, 0, '600', True,
                        task_store._developer_timeout_max_seconds() + 1):
            with self.subTest(timeout=timeout):
                self.assertEqual(
                    _reason(decide(10 * longest, timeout_seconds=timeout), task_id),
                    closure.RUN_OUTCOME_UNKNOWN)

    def test_a_finished_run_that_stored_a_result_is_left_out(self):
        task_id = _task_id('e')
        record = _record(task_id, developer=_developer(
            state='DEVELOPER_RESPONDED', artifact='diff --git a/x b/x\n',
            artifact_sha256='0' * 64))
        result = closure.dead_run_closure([record], PM)
        self.assertEqual(result['safe_to_end'], [])
        self.assertEqual(_reason(result, task_id), closure.RUN_STORED_RESULT)

    def test_a_published_pr_is_left_out(self):
        task_id = _task_id('f')
        record = _record(task_id, published_pr={'pr': 12})
        result = closure.dead_run_closure([record], PM)
        self.assertEqual(result['safe_to_end'], [])
        self.assertEqual(_reason(result, task_id), closure.PUBLISHED_PR)

    def test_a_merge_attempt_is_left_out(self):
        task_id = _task_id('1')
        record = _record(task_id, merge_attempt={'state': 'CLAIMED'})
        result = closure.dead_run_closure([record], PM)
        self.assertEqual(result['safe_to_end'], [])
        self.assertEqual(_reason(result, task_id), closure.MERGE_ATTEMPT)

    def test_a_review_claim_is_left_out(self):
        task_id = _task_id('2')
        record = _record(task_id, review_dispatch_claim=[{'state': 'DISPATCHED'}])
        result = closure.dead_run_closure([record], PM)
        self.assertEqual(result['safe_to_end'], [])
        self.assertEqual(_reason(result, task_id), closure.REVIEW_CLAIM)

    def test_a_repair_claim_is_left_out(self):
        task_id = _task_id('3')
        record = _record(task_id, review_repair_claims=[{'state': 'DISPATCHED'}])
        result = closure.dead_run_closure([record], PM)
        self.assertEqual(result['safe_to_end'], [])
        self.assertEqual(_reason(result, task_id), closure.REPAIR_CLAIM)

    def test_another_task_continuing_it_is_left_out(self):
        target = _task_id('a')
        successor = _task_id('b')
        result = closure.dead_run_closure(
            [_record(target), _record(successor, continues=target)], PM)
        self.assertEqual(result['safe_to_end'], [successor])
        self.assertEqual(_reason(result, target), closure.CONTINUED)

    def test_another_task_repairing_it_is_left_out(self):
        target = _task_id('a')
        repairer = _task_id('b')

        def original(record):
            return target if record.get('task_id') == repairer else None

        with mock.patch.object(closure, '_repair_original', side_effect=original):
            before = closure.dead_run_closure(
                [_record(target), _record(repairer, repair_packet='packet')], PM)
            after = closure.dead_run_closure(
                [_record(target, lineage={'state': 'CLOSED'}),
                 _record(repairer, repair_packet='packet')], PM)
        self.assertEqual(before['safe_to_end'], [])
        self.assertEqual(_reason(before, target), closure.REPAIRED)
        self.assertEqual(_reason(before, repairer),
                         closure.REPAIRED_TASK_NOT_ENDED)
        self.assertEqual(after['safe_to_end'], [repairer])
        self.assertEqual(_reason(after, target), closure.REPAIRED)

    def test_a_record_with_cleanup_evidence_is_left_out(self):
        # Labelled synthetic refusal code: no credential-shaped string.
        task_id = _task_id('e')
        record = _record(task_id, refusal_code='SYNTHETIC_SENSITIVE')
        result = closure.dead_run_closure([record], PM)
        self.assertEqual(result['safe_to_end'], [])
        self.assertEqual(_reason(result, task_id), closure.REFUSAL_EVIDENCE)

    def test_another_task_listing_it_in_its_lineage_is_left_out(self):
        target = _task_id('a')
        successor = _task_id('b')
        result = closure.dead_run_closure(
            [_record(target),
             _record(successor, lineage={'state': 'CLOSED', 'replaces': [target]})], PM)
        self.assertEqual(result['safe_to_end'], [successor])
        self.assertEqual(_reason(result, target), closure.LINEAGE_TAKEN_OVER)

    def test_an_unended_lineage_is_left_out_and_an_ended_one_is_not(self):
        open_task = _task_id('a')
        ended_task = _task_id('b')
        result = closure.dead_run_closure(
            [_record(open_task, lineage={'state': 'OPEN'}),
             _record(ended_task, lineage={'state': 'CLOSED'})], PM)
        self.assertEqual(result['safe_to_end'], [ended_task])
        self.assertEqual(_reason(result, open_task), closure.LINEAGE_NOT_ENDED)

    def test_an_already_ended_task_is_left_out(self):
        abandoned = _task_id('a')
        merged = _task_id('b')
        records = [
            _record(abandoned, abandonment={'reason': 'synthetic reason'}),
            _record(merged, merged_into={'task_id': _task_id('c'), 'pr': 5}),
        ]
        result = closure.dead_run_closure(records, PM)
        self.assertEqual(result['safe_to_end'], [])
        self.assertEqual(_reason(result, abandoned), closure.ALREADY_ENDED)
        self.assertEqual(_reason(result, merged), closure.ALREADY_ENDED)

    def test_another_pm_session_is_left_out(self):
        task_id = _task_id('a')
        result = closure.dead_run_closure(
            [_record(task_id, pm_session_id=OTHER_PM)], PM)
        self.assertEqual(result['safe_to_end'], [])
        self.assertEqual(_reason(result, task_id), closure.OTHER_PM_SESSION)
        self.assertEqual(result['doubt'], 0)

    def test_an_unjudgeable_record_is_doubt_and_does_not_stop_the_others(self):
        safe = _task_id('a')
        bad = _task_id('b')
        result = closure.dead_run_closure(
            [_record(safe), _record(bad, developer={'state': 'NOT_A_RUN_STATE'})], PM)
        self.assertEqual(result['safe_to_end'], [safe])
        self.assertEqual(_reason(result, bad), closure.DOUBT)
        self.assertEqual(result['doubt'], 1)
        self.assertEqual(result['scanned'], 2)

    def test_the_answer_is_order_independent_and_no_record_changes(self):
        records = [
            _record(_task_id('a')),
            _record(_task_id('b'), developer=_developer(state='DEVELOPER_DISPATCHING')),
            _record(_task_id('c'), published_pr={'pr': 12}),
            _record(_task_id('d'), lineage={'state': 'OPEN'}),
        ]
        before = copy.deepcopy(records)
        first = closure.dead_run_closure(records, PM)
        again = closure.dead_run_closure(list(reversed(records)), PM)
        self.assertEqual(first, again)
        self.assertEqual(records, before)


if __name__ == '__main__':
    unittest.main()
