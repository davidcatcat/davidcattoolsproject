"""#3319: the second identical out-of-write test failure stops advance."""

import copy
import hashlib
import json
import unittest
from unittest.mock import Mock, patch

from llmtool import task_advance
from llmtool.task_store import _json_bytes


HEAD = 'a' * 40
OLD_HEAD = 'b' * 40
NUMBER = 3319
TASK_ID = '1' * 32
REPAIR_ID = '3' * 32
LINUX_CHECK = 'check (Linux 3.14)'
FAILING_PATH = 'tools/llmtool/tests/test_beta.py'


def _pass_receipt(record, modules=('test_task_store',)):
    receipt = {
        'task_id': record['task_id'],
        'run_id': record['run_id'],
        'executor_task': 'executor-1',
        'source_sha': HEAD,
        'result': 'PASS',
        'modules': list(modules),
        'ran_total': 1,
        'elapsed_s': 0.01,
        'final': ['OK'],
        'failures': [],
    }
    receipt['receipt_digest'] = hashlib.sha256(_json_bytes(receipt)).hexdigest()
    return receipt


def _fail_receipt(record, *, failures, excerpt):
    receipt = {
        'task_id': record['task_id'],
        'run_id': record['run_id'],
        'executor_task': 'executor-1',
        'source_sha': HEAD,
        'result': 'FAIL',
        'modules': ['test_alpha'],
        'ran_total': 1,
        'elapsed_s': 0.01,
        'final': ['FAILED'],
        'failures': list(failures),
        'failure_excerpt': excerpt,
    }
    receipt['receipt_digest'] = hashlib.sha256(_json_bytes(receipt)).hexdigest()
    return receipt


def _base_record(*, claims=None, write_paths=None, receipt=None,
                 pass_modules=('test_task_store',)):
    record = {
        'task_id': TASK_ID,
        'run_id': '2' * 32,
        'developer': {
            'state': 'DEVELOPER_RESPONDED',
            'provider_profile': 'custom',
            'write_paths': list(write_paths or ['tools/llmtool/llmtool/task_advance.py']),
        },
        'completion': {
            'executor_task_id': 'executor-1',
            'state': 'WAITING_REVIEW',
            'evidence': {'result': {'result_head': HEAD}},
        },
        'review_dispatch_claim': [],
        'review_repair_claims': list(claims or []),
        'completion_events': [],
        'remote_test_outcomes': [],
    }
    record['remote_test_receipts'] = [
        receipt or _pass_receipt(record, modules=pass_modules)]
    return record


def _prior_claim():
    return {
        'executor_task': 'executor-1',
        'pr': NUMBER,
        'head_sha': OLD_HEAD,
        'version': 1,
        'attempt': 1,
        'family': f'pr-{NUMBER}-ec2',
        'state': 'DISPATCHED',
        'repair_task_id': REPAIR_ID,
        'comment_id': None,
        'packet_sha256': 'f' * 64,
        'claimed_at': '2026-12-03T00:00:00Z',
    }


def _repair_task(modules):
    packet = {
        'task': TASK_ID,
        'pr': NUMBER,
        'executor_task': 'executor-1',
        'failed_head': OLD_HEAD,
        'version': 0,
        'verdict_comment_id': 0,
        'findings_count': 0,
        'reviewer_text_excerpt_untrusted_data': (
            'CI_CHECK_FAILURE check=linux run=77 conclusion=failure '
            f'head={OLD_HEAD}\nfailing_tests=test_beta\n'
            f"failing_modules={', '.join(modules)}\nAssertionError"),
    }
    return {
        'task_id': REPAIR_ID,
        'developer': {'state': 'DEVELOPER_RESPONDED'},
        'repair_packet': json.dumps(packet, sort_keys=True, separators=(',', ':')),
    }


class _FakeStore:
    def __init__(self, record, *, repair_modules):
        self.record = record
        self.extra = {REPAIR_ID: _repair_task(repair_modules)}

    def get(self, task_id):
        if task_id == self.record['task_id']:
            return copy.deepcopy(self.record)
        return copy.deepcopy(self.extra[task_id])

    def task_ids(self):
        return [self.record['task_id']]


def _d6_snapshot():
    return {
        'root': '/repo/task',
        'task_id': 'executor-1',
        'result_head': HEAD,
        'recorded_result_head': HEAD,
        'registered_result_head': HEAD,
        'dirty': False,
        'state': 'CLEAN',
    }


def _ci_run(summary, *, run_id=77):
    return {
        'id': run_id,
        'name': LINUX_CHECK,
        'head_sha': HEAD,
        'status': 'completed',
        'conclusion': 'failure',
        'output': {'title': 'Linux CI failure', 'summary': summary},
    }


def _github(files, run):
    def get(path):
        if path == f'pulls/{NUMBER}':
            return {
                'number': NUMBER,
                'head': {'sha': HEAD},
                'state': 'open',
                'merged': False,
                'changed_files': len(files),
            }
        if path == f'pulls/{NUMBER}/files?per_page=100':
            return files
        if path == f'commits/{HEAD}/check-runs?per_page=100':
            return {'total_count': 1, 'check_runs': [run]}
        if path == f"check-runs/{run['id']}":
            return run
        return []

    return get


def _ci_failure(module):
    return _ci_run(f'FAIL: test_case ({module}.Case)\nAssertionError')


def _test_path(module):
    return f'tools/llmtool/tests/{module}.py'


def _files(module):
    return [{'filename': _test_path(module), 'status': 'modified'}]


def _ec2_fail_record(*, claims=None, write_paths=None, module='test_alpha'):
    excerpt = f'FAIL: test_case ({module}.Case)\nAssertionError'
    record = _base_record(claims=claims, write_paths=write_paths)
    record['remote_test_receipts'] = [
        _fail_receipt(record, failures=[_test_path(module)], excerpt=excerpt)]
    return record


class SameOutOfWriteFailureStopTests(unittest.TestCase):
    def _advance(self, record, github_get, *, repair_modules=('test_beta',)):
        repair = Mock(return_value={'repair_task_id': '4' * 32, 'state': 'DISPATCHED'})
        dispatch = Mock(return_value={'state': 'DISPATCHED'})
        store = _FakeStore(record, repair_modules=repair_modules)
        with patch.object(task_advance, '_d6_snapshot', return_value=_d6_snapshot()), \
                patch.object(task_advance, '_test_family_used_up', return_value=False):
            result = task_advance.advance(
                task_id=TASK_ID,
                store=store,
                pr_number=NUMBER,
                github_get=github_get,
                dispatch_review_call=dispatch,
                repair_review_call=repair,
            )
        return result, repair, store

    def _plan(self, record, github_get, *, repair_modules=('test_beta',)):
        store = _FakeStore(record, repair_modules=repair_modules)
        with patch.object(task_advance, '_d6_snapshot', return_value=_d6_snapshot()), \
                patch.object(task_advance, '_test_family_used_up', return_value=False):
            return task_advance.plan_advance(
                task_id=TASK_ID,
                store=store,
                pr_number=NUMBER,
                github_get=github_get,
            )

    def test_hosted_ci_identical_out_of_write_set_stops_second_failure(self):
        result, repair, _store = self._advance(
            _base_record(claims=[_prior_claim()]),
            _github(_files('test_beta'), _ci_failure('test_beta')))

        self.assertEqual(result['step'], 'STOPPED')
        self.assertEqual(result['codes'], [task_advance.SAME_OUT_OF_WRITE_FAILURE_STOP])
        self.assertEqual(result['result']['failing_modules'], ['test_beta'])
        self.assertIn('test_beta', result['result']['message'])
        self.assertIn('PM_SPEC_CORRECTION', result['result']['next_step'])
        self.assertIn('PM_SPEC_CORRECTION', result['next'])
        repair.assert_not_called()

    def test_hosted_ci_first_failure_still_opens_counted_repair(self):
        result, repair, _store = self._advance(
            _base_record(),
            _github(_files('test_beta'), _ci_failure('test_beta')))

        self.assertEqual(result['step'], 'CI_FAILED')
        self.assertEqual(result['codes'], [])
        repair.assert_called_once()

    def test_hosted_ci_changed_set_opens_counted_repair(self):
        result, repair, _store = self._advance(
            _base_record(claims=[_prior_claim()]),
            _github(_files('test_beta'), _ci_failure('test_beta')),
            repair_modules=('test_alpha',))

        self.assertEqual(result['step'], 'CI_FAILED')
        self.assertEqual(result['codes'], [])
        repair.assert_called_once()

    def test_hosted_ci_failing_module_in_write_opens_counted_repair(self):
        record = _base_record(
            claims=[_prior_claim()],
            write_paths=[FAILING_PATH])
        # The PASS receipt must cover exactly the modules the remote-test gate
        # requires; resolve them the same way instead of guessing the set.
        required = task_advance._declared_test_modules(record)
        self.assertIsNotNone(required)
        record['remote_test_receipts'] = [
            _pass_receipt(record, modules=required or ('test_task_store',))]
        result, repair, _store = self._advance(
            record, _github(_files('test_beta'), _ci_failure('test_beta')))

        self.assertEqual(result['step'], 'CI_FAILED')
        self.assertEqual(result['codes'], [])
        repair.assert_called_once()

    def test_plan_shows_the_same_stop_and_details_as_the_real_run(self):
        record = _base_record(claims=[_prior_claim()])
        github_get = _github(_files('test_beta'), _ci_failure('test_beta'))
        real, _repair, _store = self._advance(record, github_get)
        planned = self._plan(record, github_get)

        self.assertEqual(planned['step'], real['step'])
        self.assertEqual(planned['codes'], real['codes'])
        self.assertEqual(planned['result'], real['result'])
        self.assertEqual(planned['next'], real['next'])

    def test_ec2_identical_out_of_write_set_stops_second_failure(self):
        excerpt = 'FAIL: test_case (test_alpha.Case)\nAssertionError'
        record = _base_record(claims=[_prior_claim()])
        record['remote_test_receipts'] = [
            _fail_receipt(record, failures=[_test_path('test_alpha')],
                          excerpt=excerpt)]
        result, repair, _store = self._advance(
            record, _github(_files('test_alpha'), _ci_failure('test_alpha')),
            repair_modules=('test_alpha',))

        self.assertEqual(result['step'], 'STOPPED')
        self.assertEqual(result['codes'], [task_advance.SAME_OUT_OF_WRITE_FAILURE_STOP])
        self.assertEqual(result['result']['failing_modules'], ['test_alpha'])
        self.assertEqual(result['result']['check'], 'EC2 remote-test')
        repair.assert_not_called()

    def test_ec2_first_failure_still_opens_counted_repair(self):
        record = _ec2_fail_record()
        result, repair, _store = self._advance(
            record, _github(_files('test_alpha'), _ci_failure('test_alpha')),
            repair_modules=('test_alpha',))

        self.assertEqual(result['step'], 'REPAIR_REVIEW')
        self.assertEqual(result['codes'], [])
        repair.assert_called_once()

    def test_ec2_failing_module_in_write_opens_counted_repair(self):
        record = _ec2_fail_record(
            claims=[_prior_claim()], write_paths=[_test_path('test_alpha')])
        result, repair, _store = self._advance(
            record, _github(_files('test_alpha'), _ci_failure('test_alpha')),
            repair_modules=('test_alpha',))

        self.assertEqual(result['step'], 'REPAIR_REVIEW')
        self.assertEqual(result['codes'], [])
        repair.assert_called_once()

    def test_ec2_plan_shows_the_same_stop_and_details_as_the_real_run(self):
        record = _ec2_fail_record(claims=[_prior_claim()])
        github_get = _github(_files('test_alpha'), _ci_failure('test_alpha'))
        real, _repair, _store = self._advance(
            record, github_get, repair_modules=('test_alpha',))
        planned = self._plan(record, github_get, repair_modules=('test_alpha',))

        self.assertEqual(planned['step'], real['step'])
        self.assertEqual(planned['codes'], real['codes'])
        self.assertEqual(planned['result'], real['result'])
        self.assertEqual(planned['next'], real['next'])

    def test_ec2_changed_set_opens_counted_repair(self):
        excerpt = 'FAIL: test_case (test_alpha.Case)\nAssertionError'
        record = _base_record(claims=[_prior_claim()])
        record['remote_test_receipts'] = [
            _fail_receipt(record, failures=[_test_path('test_alpha')],
                          excerpt=excerpt)]
        result, repair, _store = self._advance(
            record, _github(_files('test_alpha'), _ci_failure('test_alpha')),
            repair_modules=('test_beta',))

        self.assertEqual(result['step'], 'REPAIR_REVIEW')
        repair.assert_called_once()


if __name__ == '__main__':
    unittest.main()
