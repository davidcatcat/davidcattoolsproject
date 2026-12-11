"""#3718: a repair that never launched for want of a free place is not effective."""
import copy
import unittest

from llmtool import lineage_counts

HEAD = 'a' * 40
PREDECESSOR = '1' * 32
TASK = '2' * 32
FAMILY = 'pr-17-ec2'


class DictStore:
    """Read-only Task store fake keyed by Task ID."""

    def __init__(self, *records):
        self.records = {record['task_id']: record for record in records}

    def get(self, task_id):
        if task_id not in self.records:
            raise KeyError(task_id)
        return copy.deepcopy(self.records[task_id])

    def task_ids(self):
        return sorted(self.records)


def tid(number):
    return f'{number:032x}'


def claim(repair_task_id, *, family=FAMILY):
    return {'executor_task': 'executor-1', 'pr': 17, 'head_sha': HEAD,
            'version': 1, 'attempt': 1, 'family': family, 'state': 'FAILED',
            'repair_task_id': repair_task_id, 'comment_id': None,
            'packet_sha256': 'f' * 64, 'claimed_at': '2026-11-14T00:00:00Z'}


def repair_record(repair_task_id, *, code='REMOTE_HOST_BUSY', launch=None,
                  change=None, cause='REMOTE_D6_UNCHANGED', usage=None):
    """A stored repair Task as the Claude remote path records a non-accepted run."""
    developer = {
        'state': 'DEVELOPER_UNAVAILABLE', 'error_code': code,
        'artifact': change, 'artifact_sha256': None, 'execution': launch,
    }
    if cause is not None:
        developer['error_cause'] = cause
    if usage is not None:
        developer['usage'] = usage
    return {'task_id': repair_task_id, 'developer': developer,
            'completion': {'state': 'WAITING_EXECUTOR',
                           'evidence': {'source_sha': HEAD, 'result_head': None}}}


def count(records, claims, *, task_id=TASK):
    task = {'task_id': task_id, 'review_repair_claims': list(claims)}
    store = DictStore(task, *records)
    return lineage_counts.lineage_counts(store, task, base_family='pr-17')


class NoFreePlaceRepairTests(unittest.TestCase):
    def test_busy_and_held_no_free_place_runs_are_not_effective_repairs(self):
        for code in ('REMOTE_HOST_BUSY', 'REMOTE_HOST_HELD'):
            with self.subTest(code=code):
                repair_id = tid(900)
                self.assertEqual(
                    count([repair_record(repair_id, code=code)], [claim(repair_id)]),
                    {'chain': [TASK], 'review_repairs': 0, 'review_heads': {},
                     'test_fails': 0})

    def test_any_launch_another_code_a_change_usage_or_unreadable_record_counts(self):
        cases = {
            'launch recorded': ([repair_record(
                tid(901), launch={'status': 'BLOCKED', 'cleanup_status': 'CONFIRMED'})],
                [claim(tid(901))]),
            'another code': ([repair_record(tid(902), code='REMOTE_RUN_TIMEOUT')],
                             [claim(tid(902))]),
            'a change': ([repair_record(tid(903), change='diff --git a/x b/x')],
                         [claim(tid(903))]),
            'unreadable record': ([], [claim(tid(904))]),
            'no unchanged check result': ([repair_record(tid(905), cause=None)],
                                          [claim(tid(905))]),
            'provider usage recorded': ([repair_record(
                tid(906), usage={'prompt_tokens': 10, 'completion_tokens': 5,
                                 'total_tokens': 15})],
                [claim(tid(906))]),
        }
        for name, (records, claims) in cases.items():
            with self.subTest(case=name):
                self.assertEqual(count(records, claims)['test_fails'], 1)

    def test_four_no_free_place_claims_and_one_failed_repair_count_one(self):
        excluded = [tid(910), tid(911), tid(912), tid(913)]
        real = tid(914)
        predecessor = {
            'task_id': PREDECESSOR,
            'review_repair_claims': [claim(repair_id) for repair_id in excluded],
        }
        records = [repair_record(repair_id) for repair_id in excluded]
        records.append({'task_id': real,
                        'developer': {'state': 'DEVELOPER_RESPONDED'}})
        current = {
            'task_id': TASK, 'continues': PREDECESSOR,
            'review_repair_claims': [claim(real)],
        }
        store = DictStore(current, predecessor, *records)
        counts = lineage_counts.lineage_counts(store, current, base_family='pr-17')
        self.assertEqual(counts['test_fails'], 1)

    def test_the_count_writes_no_claim_or_record(self):
        repair_id = tid(920)
        task = {'task_id': TASK, 'review_repair_claims': [claim(repair_id)]}
        store = DictStore(task, repair_record(repair_id))
        before = copy.deepcopy(store.records)
        self.assertEqual(
            lineage_counts.lineage_counts(store, task, base_family='pr-17')['test_fails'],
            0)
        self.assertEqual(store.records, before)


if __name__ == '__main__':
    unittest.main()
