"""Repeated EC2 module timeouts use the ordinary test repair path."""

import hashlib
import unittest
from unittest.mock import Mock, patch

from llmtool import review_repair, task_advance
from llmtool.task_store import _json_bytes


HEAD = 'a' * 40
EXECUTOR = 'executor-1'
PR = {'number': 17, 'head': {'sha': HEAD}, 'merged': False}
D6 = {'root': '/repo/task', 'task_id': EXECUTOR, 'result_head': HEAD,
      'recorded_result_head': HEAD, 'registered_result_head': HEAD, 'dirty': False}


def record_with_timeouts(*runs):
    record = {
        'task_id': '1' * 32, 'run_id': '2' * 32,
        'developer': {'state': 'DEVELOPER_RESPONDED'},
        'completion': {'executor_task_id': EXECUTOR, 'state': 'WAITING_REVIEW',
                       'evidence': {'result': {'result_head': HEAD}}},
        'review_dispatch_claim': [], 'review_repair_claims': [],
        'completion_events': [], 'remote_test_receipts': [],
    }
    for index, finals in enumerate(runs):
        modules = ['test_task_advance', 'test_task_advance_timeout_count']
        entries = [{'module': name, 'final': line, 'ran': int(line == 'OK'), 'skipped': 0}
                   for name, line in zip(modules, finals)]
        receipt = {
            'task_id': record['task_id'], 'run_id': record['run_id'],
            'executor_task': EXECUTOR, 'source_sha': HEAD, 'elapsed_s': index + 1,
            'result': 'TIMEOUT', 'modules': modules, 'module_results': entries,
            'final': list(finals), 'ran_total': finals.count('OK'),
            'failures': [item['module'] for item in entries if item['final'] == 'NO_FINAL'],
        }
        receipt['receipt_digest'] = hashlib.sha256(_json_bytes(receipt)).hexdigest()
        record['remote_test_receipts'].append(receipt)
    return record


class TimeoutRepairTests(unittest.TestCase):
    def test_first_timeout_reruns_on_same_head(self):
        record = record_with_timeouts(('OK', 'NO_FINAL'))
        self.assertEqual(task_advance.decide(record, D6, PR, {}), 'RUN_REMOTE_TEST')

    def test_no_finished_peer_waits(self):
        record = record_with_timeouts(('NO_FINAL',), ('NO_FINAL',))
        self.assertEqual(task_advance.decide(record, D6, PR, {}), 'WAITING_OWNER')

    def test_different_unfinished_modules_wait(self):
        record = record_with_timeouts(('OK', 'NO_FINAL'), ('NO_FINAL', 'OK'))
        self.assertEqual(task_advance.decide(record, D6, PR, {}), 'WAITING_OWNER')

    def test_same_unfinished_module_reaches_developer_as_test_failure(self):
        record = record_with_timeouts(('OK', 'NO_FINAL'), ('OK', 'NO_FINAL'))
        self.assertEqual(task_advance.decide(record, D6, PR, {}), 'REPAIR_REVIEW')
        store = type('Store', (), {'get': lambda self, key: record,
                                   'task_ids': lambda self: [record['task_id']]})()
        repair = Mock(return_value={'state': 'DISPATCHED'})
        with patch.object(task_advance, '_d6_snapshot', return_value=D6), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR):
            result = task_advance.advance(
                task_id=record['task_id'], store=store, pr_number=17, cwd=D6['root'],
                github_get=lambda path: {}, repair_review_call=repair)
        self.assertEqual(result['step'], 'REPAIR_REVIEW')
        args = repair.call_args.kwargs
        receipt = args['remote_test_receipt']
        self.assertEqual(receipt['failures'], ['test_task_advance_timeout_count'])
        packet = review_repair._remote_test_failure(
            record, executor_task=EXECUTOR, pr_number=17, receipt=receipt,
            details=args['remote_test_details'])
        text = packet['reviewer_text_excerpt_untrusted_data']
        self.assertIn('did not end', text)
        self.assertIn('test_task_advance_timeout_count', text)
        self.assertEqual([r['result'] for r in record['remote_test_receipts']],
                         ['TIMEOUT', 'TIMEOUT'])
