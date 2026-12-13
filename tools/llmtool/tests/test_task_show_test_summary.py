"""Focused tests for the `task show` remote-test receipt summary.

The receipts here are synthetic records with test-module names, SHAs and a
plain assertion excerpt; no credential-shaped values are used. The show
command runs through its real view builder with an injected store.
"""

import hashlib
import io
import json
import unittest
from argparse import Namespace

from llmtool import task_submission_cli as cli
from llmtool import task_show_test_summary
from llmtool.task_store import new_id

HEAD = 'a' * 40
OLD_HEAD = 'b' * 40
STAMP = '2026-12-12T03:04:05Z'
EXCERPT = 'AssertionError: expected 1, got 2'


class Store:
    def __init__(self, record):
        self.record = record

    def get(self, task_id):
        return self.record


def task(receipts=None):
    request = 'Bounded task-show receipt summary test.'
    record = cli._record(
        new_id(), new_id(), 'pm-show-receipt-test', 'pm-profile', request,
        state='PM_RESPONDED', provider_type='openai-compatible', model='pm-model',
        backend='NO_NATIVE_SESSION_ID_EXPOSED',
        request_sha=hashlib.sha256(request.encode()).hexdigest())
    record['response'] = 'PM reply.'
    if receipts is not None:
        record['remote_test_receipts'] = receipts
    return record


def receipt(*, result='FAIL', source_sha=HEAD, modules=('test_alpha', 'test_beta'),
            final=None, failures=None, host='ec2-2', excerpt=None):
    value = {
        'result': result,
        'source_sha': source_sha,
        'modules': list(modules),
        'ran_total': 7,
        'ended_at': STAMP,
        'final': list(final if final is not None else (
            ['NO_FINAL', 'FAILED (failures=1)'] if result != 'PASS' else ['OK', 'OK'])),
        'failures': list(failures if failures is not None else (
            ['test_beta'] if result != 'PASS' else [])),
    }
    if host is not None:
        value['host'] = host
    if excerpt is not None:
        value['failure_excerpt'] = excerpt
    return value


def show(record):
    out = io.StringIO()
    code = cli.run_task_show(Namespace(task_id=record['task_id']),
                             store=Store(record), stdout=out)
    return code, json.loads(out.getvalue())


class SummaryTests(unittest.TestCase):
    def test_a_failed_receipt_names_its_result_commit_and_failing_modules(self):
        code, shown = show(task([receipt(excerpt=EXCERPT)]))
        summary = shown['test_summary']
        self.assertEqual(code, 0)
        self.assertEqual(summary['result'], 'FAIL')
        self.assertEqual(summary['source_sha'], HEAD)
        self.assertEqual(summary['failing_modules'], ['test_beta'])
        self.assertEqual(summary['no_final_modules'], ['test_alpha'])
        self.assertEqual((summary['module_count'], summary['ran_total']), (2, 7))
        self.assertEqual((summary['place'], summary['ended_at']), ('ec2-2', STAMP))
        self.assertEqual(summary['failure_excerpt'], EXCERPT)

    def test_the_newest_receipt_is_the_one_shown(self):
        older = receipt(result='FAIL', source_sha=OLD_HEAD, excerpt=EXCERPT)
        newer = receipt(result='PASS', source_sha=HEAD, final=['OK', 'OK'],
                        failures=[])
        code, shown = show(task([older, newer]))
        summary = shown['test_summary']
        self.assertEqual(code, 0)
        self.assertEqual((summary['result'], summary['source_sha']), ('PASS', HEAD))
        self.assertEqual(summary['failing_modules'], [])
        self.assertNotIn('failure_excerpt', summary)

    def test_no_receipt_leaves_the_output_exactly_as_before(self):
        record = task()
        code, shown = show(record)
        self.assertEqual(code, 0)
        self.assertEqual(shown, cli._task_view(record))
        self.assertNotIn('test_summary', shown)

    def test_a_malformed_receipt_is_unreadable_and_answers_normally(self):
        marker = 'private-content-do-not-show'
        for malformed in (
                {'result': 'FAIL', 'unexpected': marker},
                marker):
            with self.subTest(malformed=type(malformed).__name__):
                code, shown = show(task([malformed]))
                self.assertEqual(code, 0)
                self.assertEqual(shown['test_summary'], {'unreadable': True})
                self.assertNotIn(marker, json.dumps(shown))

    def test_the_module_is_read_only_and_reports_no_receipt_as_none(self):
        self.assertIsNone(task_show_test_summary.summarize({}))
        self.assertIsNone(task_show_test_summary.summarize(
            {'remote_test_receipts': []}))
        self.assertTrue(task_show_test_summary.summarize(
            {'remote_test_receipts': ['not-a-receipt']})['unreadable'])


if __name__ == '__main__':
    unittest.main()
