"""#3319: advance stops on a second identical failing set that lies outside write.

A counted CI or EC2 test repair cannot reach a failing test module that is not in
the Task write list. When the next failure lists the same such modules as the
failure the last counted repair answered, advance stops with
SAME_FAILURE_OUTSIDE_WRITE_SCOPE and opens no further counted repair. The first
such failure, a changed set and a set with a module in write behave as before.
"""

import copy
import hashlib
import unittest
from unittest.mock import Mock, patch

from llmtool import task_advance
from llmtool.task_store import _json_bytes


HEAD = 'a' * 40
PREV_HEAD = 'b' * 40
NUMBER = 3319
TASK_ID = '1' * 32
EXECUTOR = 'executor-1'
LINUX_CHECK = 'check (Linux 3.14)'
STOP_CODE = 'SAME_FAILURE_OUTSIDE_WRITE_SCOPE'

# The failing module of the repeated failure, and one that differs from it.
SAME_MODULE = 'test_task_store'
OTHER_MODULE = 'test_llmtool_monitor'
SAME_PATH = f'tools/llmtool/tests/{SAME_MODULE}.py'
OTHER_PATH = f'tools/llmtool/tests/{OTHER_MODULE}.py'

# The Task writes this source file only; the failing test modules are not in it.
WRITE_OUTSIDE = ['tools/llmtool/llmtool/repair_policy.py']
WRITE_INSIDE = ['tools/llmtool/llmtool/repair_policy.py', SAME_PATH]
# Shares only the base name with the failing module, in another directory.
SAME_BASE_NAME_PATH = f'tools/llmtool/llmtool/{SAME_MODULE}.py'
WRITE_SAME_BASE_NAME = ['tools/llmtool/llmtool/repair_policy.py', SAME_BASE_NAME_PATH]

# A changed source file whose stem matches test_task_store, so the failure overlaps.
PR_FILES = [{'filename': 'tools/llmtool/llmtool/task_store.py', 'status': 'modified'}]


def _unittest_failure(module):
    return f'FAIL: test_save ({module}.CaseTests)\nAssertionError'


def _claim(head=PREV_HEAD, *, attempt=1, state='DISPATCHED'):
    return {
        'executor_task': EXECUTOR,
        'pr': NUMBER,
        'head_sha': head,
        'version': attempt,
        'attempt': attempt,
        'family': f'pr-{NUMBER}-ec2',
        'state': state,
        'repair_task_id': f'{attempt:032x}',
        'comment_id': None,
        'packet_sha256': 'f' * 64,
        'claimed_at': f'2026-12-03T0{attempt}:00:00Z',
    }


def _sealed(receipt):
    receipt['receipt_digest'] = hashlib.sha256(_json_bytes(receipt)).hexdigest()
    return receipt


def _receipt(record, head, result, modules, *, failure_module=None, hosted=False):
    receipt = {
        'task_id': record['task_id'],
        'run_id': record['run_id'],
        'executor_task': EXECUTOR,
        'source_sha': head,
        'result': result,
        'modules': list(modules),
        'ran_total': 1 if result == 'PASS' else 3,
        'elapsed_s': 0.01,
        'final': ['OK'] if result == 'PASS' else ['FAILED'],
        'failures': [] if failure_module is None else [f'tools/llmtool/tests/{failure_module}.py'],
    }
    if failure_module is not None:
        receipt['failure_excerpt'] = _unittest_failure(failure_module)
    if hosted:
        receipt['actions'] = {'run_id': 9001}
    return _sealed(receipt)


def _record(*, write_paths=WRITE_OUTSIDE, claims=(), remote_failures=None, hosted=False,
            previous_receipt_module=None):
    """A Task record. remote_failures maps head -> failing module for FAIL receipts.

    Without remote_failures the head has a PASS receipt, so the CI path is reached.
    previous_receipt_module adds a FAIL receipt on the earlier head, so an earlier
    EC2 failure precedes a hosted-CI failure on the current head.
    """
    record = {
        'task_id': TASK_ID,
        'run_id': '2' * 32,
        'developer': {'state': 'DEVELOPER_RESPONDED', 'provider_profile': 'custom'},
        'completion': {
            'executor_task_id': EXECUTOR,
            'state': 'WAITING_REVIEW',
            'evidence': {'result': {'result_head': HEAD}},
        },
        'review_dispatch_claim': [],
        'review_repair_claims': list(claims),
        'completion_events': [],
        'remote_test_outcomes': [],
    }
    if write_paths is not None:
        record['developer']['write_paths'] = list(write_paths)
    if remote_failures is None:
        record['remote_test_receipts'] = [_receipt(record, HEAD, 'PASS', [SAME_MODULE])]
        if previous_receipt_module is not None:
            record['remote_test_receipts'].insert(0, _receipt(
                record, PREV_HEAD, 'FAIL', [SAME_MODULE],
                failure_module=previous_receipt_module, hosted=hosted))
    else:
        record['remote_test_receipts'] = [
            _receipt(record, head, 'FAIL', [SAME_MODULE], failure_module=module, hosted=hosted)
            for head, module in remote_failures.items()]
    return record


def _d6_snapshot():
    return {
        'root': '/repo/task',
        'task_id': EXECUTOR,
        'result_head': HEAD,
        'recorded_result_head': HEAD,
        'registered_result_head': HEAD,
        'dirty': False,
        'state': 'CLEAN',
    }


class _FakeStore:
    def __init__(self, record):
        self.record = record

    def get(self, _task_id):
        return copy.deepcopy(self.record)

    def task_ids(self):
        return [self.record['task_id']]


def _check_run(head, run_id, module):
    return {
        'id': run_id,
        'name': LINUX_CHECK,
        'head_sha': head,
        'status': 'completed',
        'conclusion': 'failure',
        'output': {'title': 'Linux CI failure', 'summary': _unittest_failure(module)},
    }


def _github(runs_by_head=None):
    runs_by_head = runs_by_head or {}

    def get(path):
        if path == f'pulls/{NUMBER}':
            return {
                'number': NUMBER,
                'head': {'sha': HEAD},
                'state': 'open',
                'merged': False,
                'changed_files': len(PR_FILES),
            }
        if path == f'pulls/{NUMBER}/files?per_page=100':
            return PR_FILES
        for head, run in runs_by_head.items():
            if path == f'commits/{head}/check-runs?per_page=100':
                return {'total_count': 1, 'check_runs': [run]}
            if path == f"check-runs/{run['id']}":
                return run
        return []

    return get


class _AdvanceCase(unittest.TestCase):
    def _real(self, record, github_get):
        repair = Mock(return_value={'repair_task_id': '3' * 32, 'state': 'DISPATCHED'})
        dispatch = Mock(return_value={'state': 'DISPATCHED'})
        with patch.object(task_advance, '_d6_snapshot', return_value=_d6_snapshot()):
            result = task_advance.advance(
                task_id=TASK_ID,
                store=_FakeStore(record),
                pr_number=NUMBER,
                github_get=github_get,
                dispatch_review_call=dispatch,
                repair_review_call=repair,
            )
        return result, repair, dispatch

    def _plan(self, record, github_get):
        with patch.object(task_advance, '_d6_snapshot', return_value=_d6_snapshot()):
            return task_advance.plan_advance(
                task_id=TASK_ID,
                store=_FakeStore(record),
                pr_number=NUMBER,
                github_get=github_get,
            )

    def assert_same_failure_stop(self, result, repair, dispatch):
        self.assertEqual(result['step'], 'STOPPED')
        self.assertEqual(result['codes'], [STOP_CODE])
        detail = result['result']
        self.assertEqual(detail['failing_modules'], [SAME_MODULE])
        self.assertEqual(detail['head'], HEAD)
        self.assertEqual(detail['previous_head'], PREV_HEAD)
        self.assertIn(SAME_MODULE, detail['message'])
        self.assertIn('PM_SPEC_CORRECTION', detail['next_step'])
        self.assertIn('split child', detail['next_step'])
        self.assertIn('write', detail['next_step'])
        self.assertEqual(result['next'], detail['next_step'])
        repair.assert_not_called()
        dispatch.assert_not_called()

    def assert_plan_matches(self, planned, real):
        self.assertEqual(planned['step'], real['step'])
        self.assertEqual(planned['codes'], real['codes'])
        self.assertEqual(planned['next'], real['next'])
        self.assertEqual(planned['result'], real['result'])


class SameOutOfWriteCiTests(_AdvanceCase):
    """The hosted-CI path: a failed required check run routed by _route_ci_failure."""

    def _runs(self, *, previous_module=SAME_MODULE, current_module=SAME_MODULE):
        runs = {HEAD: _check_run(HEAD, 77, current_module)}
        if previous_module is not None:
            runs[PREV_HEAD] = _check_run(PREV_HEAD, 76, previous_module)
        return _github(runs)

    def test_identical_out_of_write_set_twice_stops(self):
        record = _record(claims=[_claim()])
        result, repair, dispatch = self._real(record, self._runs())
        self.assert_same_failure_stop(result, repair, dispatch)

    def test_first_failure_opens_counted_repair(self):
        result, repair, dispatch = self._real(_record(), self._runs(previous_module=None))
        self.assertEqual(result['step'], 'CI_FAILED')
        self.assertEqual(result['codes'], [])
        repair.assert_called_once()
        dispatch.assert_not_called()

    def test_changed_set_opens_counted_repair(self):
        record = _record(claims=[_claim()])
        result, repair, _dispatch = self._real(
            record, self._runs(previous_module=OTHER_MODULE))
        self.assertEqual(result['step'], 'CI_FAILED')
        self.assertEqual(result['codes'], [])
        repair.assert_called_once()

    def test_failing_module_in_write_opens_counted_repair(self):
        record = _record(write_paths=WRITE_INSIDE, claims=[_claim()])
        result, repair, _dispatch = self._real(record, self._runs())
        self.assertEqual(result['step'], 'CI_FAILED')
        self.assertEqual(result['codes'], [])
        repair.assert_called_once()

    def test_unreadable_write_list_opens_counted_repair(self):
        record = _record(write_paths=None, claims=[_claim()])
        result, repair, _dispatch = self._real(record, self._runs())
        self.assertEqual(result['step'], 'CI_FAILED')
        repair.assert_called_once()

    def test_unreadable_previous_failure_opens_counted_repair(self):
        record = _record(claims=[_claim()])
        result, repair, _dispatch = self._real(record, self._runs(previous_module=None))
        self.assertEqual(result['step'], 'CI_FAILED')
        self.assertEqual(result['codes'], [])
        repair.assert_called_once()

    def test_replaced_claim_is_not_a_finished_counted_repair(self):
        record = _record(claims=[_claim(state='FAILED')])
        result, repair, _dispatch = self._real(record, self._runs())
        self.assertEqual(result['step'], 'CI_FAILED')
        repair.assert_called_once()

    def test_no_overlap_path_is_unchanged(self):
        # A failing module unrelated to the PR is still the NO_OVERLAP wait.
        record = _record(claims=[_claim()])
        github_get = self._runs(previous_module=OTHER_MODULE, current_module=OTHER_MODULE)
        result, repair, _dispatch = self._real(record, github_get)
        self.assertEqual(result['step'], 'WAITING_ENV')
        self.assertEqual(result['codes'], ['CI_FAILURE_OUTSIDE_PR_SCOPE'])
        self.assertEqual(result['result']['failing_modules'], [OTHER_MODULE])
        repair.assert_not_called()

    def test_same_base_name_in_another_directory_counts_as_outside_write(self):
        record = _record(write_paths=WRITE_SAME_BASE_NAME, claims=[_claim()])
        result, repair, dispatch = self._real(record, self._runs())
        self.assert_same_failure_stop(result, repair, dispatch)

    def test_counted_ec2_repair_then_same_set_on_hosted_ci_stops(self):
        for hosted in (False, True):
            with self.subTest(hosted=hosted):
                record = _record(claims=[_claim()], hosted=hosted,
                                 previous_receipt_module=SAME_MODULE)
                result, repair, dispatch = self._real(
                    record, self._runs(previous_module=None))
                self.assert_same_failure_stop(result, repair, dispatch)

    def test_counted_ec2_repair_then_changed_set_on_hosted_ci_opens_repair(self):
        record = _record(claims=[_claim()], previous_receipt_module=OTHER_MODULE)
        result, repair, _dispatch = self._real(record, self._runs(previous_module=None))
        self.assertEqual(result['step'], 'CI_FAILED')
        self.assertEqual(result['codes'], [])
        repair.assert_called_once()

    def test_counted_ec2_repair_then_module_in_write_on_hosted_ci_opens_repair(self):
        record = _record(write_paths=WRITE_INSIDE, claims=[_claim()],
                         previous_receipt_module=SAME_MODULE)
        result, repair, _dispatch = self._real(record, self._runs(previous_module=None))
        self.assertEqual(result['step'], 'CI_FAILED')
        repair.assert_called_once()

    def test_plan_matches_real_run_on_the_stop(self):
        record = _record(claims=[_claim()])
        github_get = self._runs()
        real, repair, dispatch = self._real(record, github_get)
        self.assert_same_failure_stop(real, repair, dispatch)
        planned = self._plan(record, github_get)
        self.assertTrue(planned['plan'])
        self.assert_plan_matches(planned, real)

    def test_plan_matches_real_run_on_the_stop_after_an_ec2_repair(self):
        record = _record(claims=[_claim()], previous_receipt_module=SAME_MODULE)
        github_get = self._runs(previous_module=None)
        real, repair, dispatch = self._real(record, github_get)
        self.assert_same_failure_stop(real, repair, dispatch)
        planned = self._plan(record, github_get)
        self.assertTrue(planned['plan'])
        self.assert_plan_matches(planned, real)

    def test_plan_matches_real_run_on_a_counted_repair(self):
        record = _record(claims=[_claim()])
        github_get = self._runs(previous_module=OTHER_MODULE)
        real, _repair, _dispatch = self._real(record, github_get)
        planned = self._plan(record, github_get)
        self.assertEqual(planned['step'], real['step'])
        self.assertEqual(planned['codes'], real['codes'])
        self.assertNotIn(STOP_CODE, planned['codes'])


class SameOutOfWriteRemoteTests(_AdvanceCase):
    """The EC2 remote-test path, plain and GitHub-hosted receipts alike."""

    def _record(self, *, hosted, previous_module=SAME_MODULE, current_module=SAME_MODULE,
                write_paths=WRITE_OUTSIDE, claims=None):
        failures = {}
        if previous_module is not None:
            failures[PREV_HEAD] = previous_module
        failures[HEAD] = current_module
        return _record(
            write_paths=write_paths,
            claims=[_claim()] if claims is None else claims,
            remote_failures=failures, hosted=hosted)

    def _each_variant(self):
        for hosted in (False, True):
            with self.subTest(hosted=hosted):
                yield hosted

    def test_identical_out_of_write_set_twice_stops(self):
        for hosted in self._each_variant():
            result, repair, dispatch = self._real(self._record(hosted=hosted), _github())
            self.assert_same_failure_stop(result, repair, dispatch)

    def test_first_failure_opens_counted_repair(self):
        for hosted in self._each_variant():
            record = self._record(hosted=hosted, previous_module=None, claims=[])
            result, repair, _dispatch = self._real(record, _github())
            self.assertEqual(result['step'], 'REPAIR_REVIEW')
            self.assertEqual(result['codes'], [])
            repair.assert_called_once()

    def test_changed_set_opens_counted_repair(self):
        for hosted in self._each_variant():
            record = self._record(hosted=hosted, previous_module=OTHER_MODULE)
            result, repair, _dispatch = self._real(record, _github())
            self.assertEqual(result['step'], 'REPAIR_REVIEW')
            self.assertEqual(result['codes'], [])
            repair.assert_called_once()

    def test_failing_module_in_write_opens_counted_repair(self):
        for hosted in self._each_variant():
            record = self._record(hosted=hosted, write_paths=WRITE_INSIDE)
            result, repair, _dispatch = self._real(record, _github())
            self.assertEqual(result['step'], 'REPAIR_REVIEW')
            self.assertEqual(result['codes'], [])
            repair.assert_called_once()

    def test_unreadable_write_list_opens_counted_repair(self):
        for hosted in self._each_variant():
            record = self._record(hosted=hosted, write_paths=None)
            result, repair, _dispatch = self._real(record, _github())
            self.assertEqual(result['step'], 'REPAIR_REVIEW')
            repair.assert_called_once()

    def test_previous_failure_without_receipt_opens_counted_repair(self):
        for hosted in self._each_variant():
            record = self._record(hosted=hosted, previous_module=None)
            result, repair, _dispatch = self._real(record, _github())
            self.assertEqual(result['step'], 'REPAIR_REVIEW')
            repair.assert_called_once()

    def test_same_base_name_in_another_directory_counts_as_outside_write(self):
        for hosted in self._each_variant():
            record = self._record(hosted=hosted, write_paths=WRITE_SAME_BASE_NAME)
            result, repair, dispatch = self._real(record, _github())
            self.assert_same_failure_stop(result, repair, dispatch)

    def _after_ci_repair(self, hosted, previous_module):
        """A counted hosted-CI repair on PREV_HEAD, then this head fails on EC2."""
        record = self._record(hosted=hosted, previous_module=None)
        github_get = _github({PREV_HEAD: _check_run(PREV_HEAD, 76, previous_module)})
        return record, github_get

    def test_counted_ci_repair_then_same_set_on_ec2_stops(self):
        for hosted in self._each_variant():
            record, github_get = self._after_ci_repair(hosted, SAME_MODULE)
            result, repair, dispatch = self._real(record, github_get)
            self.assert_same_failure_stop(result, repair, dispatch)

    def test_counted_ci_repair_then_changed_set_on_ec2_opens_repair(self):
        for hosted in self._each_variant():
            record, github_get = self._after_ci_repair(hosted, OTHER_MODULE)
            result, repair, _dispatch = self._real(record, github_get)
            self.assertEqual(result['step'], 'REPAIR_REVIEW')
            self.assertEqual(result['codes'], [])
            repair.assert_called_once()

    def test_counted_ci_repair_then_module_in_write_on_ec2_opens_repair(self):
        for hosted in self._each_variant():
            record, _github_get = self._after_ci_repair(hosted, SAME_MODULE)
            record['developer']['write_paths'] = list(WRITE_INSIDE)
            github_get = _github({PREV_HEAD: _check_run(PREV_HEAD, 76, SAME_MODULE)})
            result, repair, _dispatch = self._real(record, github_get)
            self.assertEqual(result['step'], 'REPAIR_REVIEW')
            repair.assert_called_once()

    def test_plan_matches_real_run_on_the_stop(self):
        for hosted in self._each_variant():
            record = self._record(hosted=hosted)
            real, repair, dispatch = self._real(record, _github())
            self.assert_same_failure_stop(real, repair, dispatch)
            planned = self._plan(record, _github())
            self.assertTrue(planned['plan'])
            self.assert_plan_matches(planned, real)

    def test_plan_matches_real_run_on_the_stop_after_a_ci_repair(self):
        for hosted in self._each_variant():
            record, github_get = self._after_ci_repair(hosted, SAME_MODULE)
            real, repair, dispatch = self._real(record, github_get)
            self.assert_same_failure_stop(real, repair, dispatch)
            planned = self._plan(record, github_get)
            self.assertTrue(planned['plan'])
            self.assert_plan_matches(planned, real)

    def test_plan_matches_real_run_on_a_counted_repair(self):
        for hosted in self._each_variant():
            record = self._record(hosted=hosted, previous_module=OTHER_MODULE)
            real, _repair, _dispatch = self._real(record, _github())
            planned = self._plan(record, _github())
            self.assertEqual(planned['step'], real['step'])
            self.assertEqual(planned['codes'], real['codes'])
            self.assertNotIn(STOP_CODE, planned['codes'])


class ModuleInWriteTests(unittest.TestCase):
    def test_file_directory_and_unclear_entries(self):
        in_write = task_advance._module_in_write
        self.assertTrue(in_write(SAME_MODULE, [SAME_PATH]))
        self.assertTrue(in_write(SAME_MODULE, ['./' + SAME_PATH]))
        self.assertTrue(in_write(SAME_MODULE, ['tools/llmtool/tests/']))
        self.assertTrue(in_write(SAME_MODULE, ['tools/llmtool/tests']))
        self.assertTrue(in_write(SAME_MODULE, ['tools/llmtool/tests/test_*.py']))
        self.assertFalse(in_write(SAME_MODULE, [OTHER_PATH]))
        self.assertFalse(in_write(SAME_MODULE, ['tools/llmtool/llmtool/task_store.py']))
        self.assertFalse(in_write(SAME_MODULE, ['tools/llmtool/llmtool/']))

    def test_same_base_name_in_another_directory_is_outside_write(self):
        in_write = task_advance._module_in_write
        self.assertFalse(in_write(SAME_MODULE, [SAME_BASE_NAME_PATH]))
        self.assertFalse(in_write(SAME_PATH, [SAME_BASE_NAME_PATH]))
        self.assertFalse(in_write(SAME_PATH, ['scripts/' + SAME_MODULE + '.py']))
        self.assertTrue(in_write(SAME_PATH, [SAME_PATH]))
        self.assertTrue(in_write(SAME_PATH, ['tools/llmtool/tests/']))
        # A bare module name may live in any test directory, so doubt says in write.
        self.assertTrue(in_write(SAME_MODULE, ['scripts/' + SAME_MODULE + '.py']))


if __name__ == '__main__':
    unittest.main()
