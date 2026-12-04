"""#3319: advance stops on a second identical failing set that lies outside write.

A counted CI or EC2 test repair cannot reach a failing test module that is not in
the Task write list. When the next failure lists the same such modules as the
failure the last counted repair answered, advance stops with
SAME_FAILURE_OUTSIDE_WRITE_SCOPE and opens no further counted repair. The first
such failure, a changed set and a set with a module in write behave as before.

The failure the last counted repair answered is the one whose identity the claim
stores (packet_sha256). Only that failure is compared, whichever path (EC2,
hosted remote-test receipt, hosted CI check) it came from; a different failure
recorded on the same head never counts. Known repository paths are compared whole:
the same base name in another directory is a different file.
"""

import copy
import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from llmtool import repair_policy, review_repair, task_advance
from llmtool.task_store import _json_bytes


HEAD = 'a' * 40
PREV_HEAD = 'b' * 40
NUMBER = 3319
TASK_ID = '1' * 32
EXECUTOR = 'executor-1'
D6_ROOT = '/repo/task'
LINUX_CHECK = 'check (Linux 3.14)'
STOP_CODE = 'SAME_FAILURE_OUTSIDE_WRITE_SCOPE'
PREV_CI_RUN = 76
CURRENT_CI_RUN = 77

# The failing module of the repeated failure, and one that differs from it.
SAME_MODULE = 'test_task_store'
OTHER_MODULE = 'test_llmtool_monitor'
SAME_PATH = f'tools/llmtool/tests/{SAME_MODULE}.py'
OTHER_PATH = f'tools/llmtool/tests/{OTHER_MODULE}.py'
# The same base name as SAME_PATH in another test directory: a different file.
SCRIPTS_SAME_NAME_PATH = f'scripts/{SAME_MODULE}.py'

# The Task writes this source file only; the failing test modules are not in it.
WRITE_OUTSIDE = ['tools/llmtool/llmtool/repair_policy.py']
WRITE_INSIDE = ['tools/llmtool/llmtool/repair_policy.py', SAME_PATH]
# Shares only the base name with the failing module, in another directory.
SAME_BASE_NAME_PATH = f'tools/llmtool/llmtool/{SAME_MODULE}.py'
WRITE_SAME_BASE_NAME = ['tools/llmtool/llmtool/repair_policy.py', SAME_BASE_NAME_PATH]
# Shares the base name in another test directory, where a bare name may also live.
WRITE_SCRIPTS_SAME_NAME = ['tools/llmtool/llmtool/repair_policy.py', SCRIPTS_SAME_NAME_PATH]

# A changed source file whose stem matches test_task_store, so the failure overlaps.
PR_FILES = [{'filename': 'tools/llmtool/llmtool/task_store.py', 'status': 'modified'}]


def _write_files(root, *paths):
    """Create empty files under a throwaway D6 root."""
    for path in paths:
        target = os.path.join(root, path)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, 'w', encoding='utf-8'):
            pass


def _unittest_failure(module, path=None):
    text = f'FAIL: test_save ({module}.CaseTests)\nAssertionError'
    return text if path is None else f'{text}\n{path}'


def _json_sha(value):
    return hashlib.sha256(json.dumps(
        value, ensure_ascii=True, sort_keys=True,
        separators=(',', ':')).encode('utf-8')).hexdigest()


def _claim(*, answered, head=PREV_HEAD, attempt=1, state='DISPATCHED'):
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
        'packet_sha256': answered,
        'claimed_at': f'2026-12-03T0{attempt}:00:00Z',
    }


def _sealed(receipt):
    receipt['receipt_digest'] = hashlib.sha256(_json_bytes(receipt)).hexdigest()
    return receipt


def _receipt(record, head, result, modules, *, failure_module=None, failure_path=None,
             hosted=False):
    if failure_module is not None and failure_path is None:
        failure_path = f'tools/llmtool/tests/{failure_module}.py'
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
        'failures': [] if failure_module is None else [failure_path],
    }
    if failure_module is not None:
        receipt['failure_excerpt'] = _unittest_failure(failure_module)
    if hosted:
        receipt['actions'] = {'run_id': 9001}
    return _sealed(receipt)


def _record(*, write_paths=WRITE_OUTSIDE, remote_failures=None, hosted=False,
            previous_receipt_module=None, previous_receipt_path=None):
    """A Task record without repair claims.

    remote_failures maps head -> failing module (or a (module, path) pair) for FAIL
    receipts. Without remote_failures the head has a PASS receipt, so the CI path is
    reached. previous_receipt_module adds a FAIL receipt on the earlier head, so an
    earlier EC2 failure precedes a hosted-CI failure on the current head.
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
        'review_repair_claims': [],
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
                failure_module=previous_receipt_module,
                failure_path=previous_receipt_path, hosted=hosted))
    else:
        receipts = []
        for head, spec in remote_failures.items():
            module, path = spec if type(spec) is tuple else (spec, None)
            receipts.append(_receipt(record, head, 'FAIL', [SAME_MODULE],
                                     failure_module=module, failure_path=path,
                                     hosted=hosted))
        record['remote_test_receipts'] = receipts
    return record


def _receipt_answered(record, head=PREV_HEAD):
    """The packet identity a counted EC2 repair of the receipt on head would store."""
    receipt = next(item for item in record['remote_test_receipts']
                   if item['source_sha'] == head)
    details, _ = task_advance._remote_test_failure_details(receipt, EXECUTOR, D6_ROOT)
    packet = review_repair._remote_test_failure(
        record, executor_task=EXECUTOR, pr_number=NUMBER, receipt=receipt, details=details)
    return _json_sha(packet)


def _ci_answered(record, head=PREV_HEAD, run_id=PREV_CI_RUN):
    """The packet identity a counted CI repair of the check run on head would store."""
    _packet, identity_sha = review_repair._ci_failure(
        record, executor_task=EXECUTOR, pr_number=NUMBER,
        ci_failure={'head': head, 'check_name': LINUX_CHECK, 'check_run_id': run_id,
                    'conclusion': 'failure', 'excerpt': 'failure excerpt'})
    return identity_sha


def _answered_sha(record, source):
    if source == 'receipt':
        return _receipt_answered(record)
    if source == 'ci':
        return _ci_answered(record)
    # A failure that matches no recorded one.
    return 'e' * 64


def _claimed(record, source, *, state='DISPATCHED'):
    """Give the record one counted test repair that answered source ('receipt', 'ci' or other)."""
    if source is not None:
        record['review_repair_claims'] = [
            _claim(answered=_answered_sha(record, source), state=state)]
    return record


def _d6_snapshot():
    return {
        'root': D6_ROOT,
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


def _check_run(head, run_id, module, path=None):
    return {
        'id': run_id,
        'name': LINUX_CHECK,
        'head_sha': head,
        'status': 'completed',
        'conclusion': 'failure',
        'output': {'title': 'Linux CI failure', 'summary': _unittest_failure(module, path)},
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

    def assert_plan_is_not_a_stop(self, planned, real):
        self.assertEqual(planned['step'], real['step'])
        self.assertEqual(planned['codes'], real['codes'])
        self.assertNotIn(STOP_CODE, planned['codes'])


class SameOutOfWriteCiTests(_AdvanceCase):
    """The hosted-CI path: a failed required check run routed by _route_ci_failure."""

    def _runs(self, *, previous_module=SAME_MODULE, current_module=SAME_MODULE,
              previous_path=None, current_path=None):
        runs = {HEAD: _check_run(HEAD, CURRENT_CI_RUN, current_module, current_path)}
        if previous_module is not None:
            runs[PREV_HEAD] = _check_run(PREV_HEAD, PREV_CI_RUN, previous_module,
                                         previous_path)
        return _github(runs)

    def _after_ci_repair(self, **record_kwargs):
        """A counted hosted-CI repair answered the check run on PREV_HEAD."""
        return _claimed(_record(**record_kwargs), 'ci')

    def test_identical_out_of_write_set_twice_stops(self):
        result, repair, dispatch = self._real(self._after_ci_repair(), self._runs())
        self.assert_same_failure_stop(result, repair, dispatch)

    def test_first_failure_opens_counted_repair(self):
        result, repair, dispatch = self._real(_record(), self._runs(previous_module=None))
        self.assertEqual(result['step'], 'CI_FAILED')
        self.assertEqual(result['codes'], [])
        repair.assert_called_once()
        dispatch.assert_not_called()

    def test_changed_set_opens_counted_repair(self):
        result, repair, _dispatch = self._real(
            self._after_ci_repair(), self._runs(previous_module=OTHER_MODULE))
        self.assertEqual(result['step'], 'CI_FAILED')
        self.assertEqual(result['codes'], [])
        repair.assert_called_once()

    def test_failing_module_in_write_opens_counted_repair(self):
        record = self._after_ci_repair(write_paths=WRITE_INSIDE)
        result, repair, _dispatch = self._real(record, self._runs())
        self.assertEqual(result['step'], 'CI_FAILED')
        self.assertEqual(result['codes'], [])
        repair.assert_called_once()

    def test_unreadable_write_list_opens_counted_repair(self):
        result, repair, _dispatch = self._real(
            self._after_ci_repair(write_paths=None), self._runs())
        self.assertEqual(result['step'], 'CI_FAILED')
        repair.assert_called_once()

    def test_unreadable_previous_failure_opens_counted_repair(self):
        result, repair, _dispatch = self._real(
            self._after_ci_repair(), self._runs(previous_module=None))
        self.assertEqual(result['step'], 'CI_FAILED')
        self.assertEqual(result['codes'], [])
        repair.assert_called_once()

    def test_claim_that_names_no_recorded_failure_opens_counted_repair(self):
        record = _claimed(_record(), 'unknown')
        result, repair, _dispatch = self._real(record, self._runs())
        self.assertEqual(result['step'], 'CI_FAILED')
        self.assertEqual(result['codes'], [])
        repair.assert_called_once()

    def test_replaced_claim_is_not_a_finished_counted_repair(self):
        record = _claimed(_record(), 'ci', state='FAILED')
        result, repair, _dispatch = self._real(record, self._runs())
        self.assertEqual(result['step'], 'CI_FAILED')
        repair.assert_called_once()

    def test_no_overlap_path_is_unchanged(self):
        # A failing module unrelated to the PR is still the NO_OVERLAP wait.
        github_get = self._runs(previous_module=OTHER_MODULE, current_module=OTHER_MODULE)
        result, repair, _dispatch = self._real(self._after_ci_repair(), github_get)
        self.assertEqual(result['step'], 'WAITING_ENV')
        self.assertEqual(result['codes'], ['CI_FAILURE_OUTSIDE_PR_SCOPE'])
        self.assertEqual(result['result']['failing_modules'], [OTHER_MODULE])
        repair.assert_not_called()

    def test_same_base_name_in_another_directory_counts_as_outside_write(self):
        record = self._after_ci_repair(write_paths=WRITE_SAME_BASE_NAME)
        result, repair, dispatch = self._real(record, self._runs())
        self.assert_same_failure_stop(result, repair, dispatch)

    def test_same_known_path_twice_stops(self):
        github_get = self._runs(previous_path=SAME_PATH, current_path=SAME_PATH)
        result, repair, dispatch = self._real(self._after_ci_repair(), github_get)
        self.assert_same_failure_stop(result, repair, dispatch)

    def test_bare_name_and_full_path_in_one_failure_are_judged_by_the_full_path(self):
        # Each failure names the module twice: bare, and as a full repository path.
        # The path is outside write; the write list holds only a file in another test
        # directory with the same base name, which is a different file.
        record = self._after_ci_repair(write_paths=WRITE_SCRIPTS_SAME_NAME)
        github_get = self._runs(previous_path=SAME_PATH, current_path=SAME_PATH)
        result, repair, dispatch = self._real(record, github_get)
        self.assert_same_failure_stop(result, repair, dispatch)

    def test_mixed_names_with_the_full_path_in_write_open_counted_repair(self):
        record = self._after_ci_repair(write_paths=WRITE_INSIDE)
        github_get = self._runs(previous_path=SAME_PATH, current_path=SAME_PATH)
        result, repair, _dispatch = self._real(record, github_get)
        self.assertEqual(result['step'], 'CI_FAILED')
        self.assertEqual(result['codes'], [])
        repair.assert_called_once()

    def test_mixed_names_first_failure_opens_counted_repair(self):
        record = _record(write_paths=WRITE_SCRIPTS_SAME_NAME)
        github_get = self._runs(previous_module=None, current_path=SAME_PATH)
        result, repair, _dispatch = self._real(record, github_get)
        self.assertEqual(result['step'], 'CI_FAILED')
        self.assertEqual(result['codes'], [])
        repair.assert_called_once()

    def test_plan_matches_real_run_on_the_stop_with_mixed_names(self):
        record = self._after_ci_repair(write_paths=WRITE_SCRIPTS_SAME_NAME)
        github_get = self._runs(previous_path=SAME_PATH, current_path=SAME_PATH)
        real, repair, dispatch = self._real(record, github_get)
        self.assert_same_failure_stop(real, repair, dispatch)
        planned = self._plan(record, github_get)
        self.assertTrue(planned['plan'])
        self.assert_plan_matches(planned, real)

    def test_same_base_name_in_another_test_directory_is_a_changed_set(self):
        # tools/llmtool/tests/test_x.py failed before, scripts/test_x.py fails now.
        github_get = self._runs(previous_path=SAME_PATH, current_path=SCRIPTS_SAME_NAME_PATH)
        result, repair, _dispatch = self._real(self._after_ci_repair(), github_get)
        self.assertEqual(result['step'], 'CI_FAILED')
        self.assertEqual(result['codes'], [])
        repair.assert_called_once()

    def test_counted_ec2_repair_then_same_set_on_hosted_ci_stops(self):
        # The EC2 receipt names the module by its path; the hosted log names it by
        # name and path, which is judged by the path.
        for hosted in (False, True):
            with self.subTest(hosted=hosted):
                record = _claimed(_record(hosted=hosted, previous_receipt_module=SAME_MODULE),
                                  'receipt')
                result, repair, dispatch = self._real(
                    record, self._runs(previous_module=None, current_path=SAME_PATH))
                self.assert_same_failure_stop(result, repair, dispatch)

    def test_counted_ec2_repair_then_bare_name_on_hosted_ci_opens_repair(self):
        # A bare name alone does not say which directory failed, so with no D6 file
        # to show it, it does not prove the same set as the EC2 path.
        record = _claimed(_record(previous_receipt_module=SAME_MODULE), 'receipt')
        result, repair, _dispatch = self._real(record, self._runs(previous_module=None))
        self.assertEqual(result['step'], 'CI_FAILED')
        self.assertEqual(result['codes'], [])
        repair.assert_called_once()

    def test_counted_ec2_repair_then_changed_set_on_hosted_ci_opens_repair(self):
        record = _claimed(_record(previous_receipt_module=OTHER_MODULE), 'receipt')
        result, repair, _dispatch = self._real(record, self._runs(previous_module=None))
        self.assertEqual(result['step'], 'CI_FAILED')
        self.assertEqual(result['codes'], [])
        repair.assert_called_once()

    def test_counted_ec2_repair_then_same_base_name_elsewhere_on_hosted_ci_opens_repair(self):
        record = _claimed(_record(previous_receipt_module=SAME_MODULE,
                                  previous_receipt_path=SAME_PATH), 'receipt')
        github_get = self._runs(previous_module=None, current_path=SCRIPTS_SAME_NAME_PATH)
        result, repair, _dispatch = self._real(record, github_get)
        self.assertEqual(result['step'], 'CI_FAILED')
        self.assertEqual(result['codes'], [])
        repair.assert_called_once()

    def test_counted_ec2_repair_then_module_in_write_on_hosted_ci_opens_repair(self):
        record = _claimed(_record(write_paths=WRITE_INSIDE,
                                  previous_receipt_module=SAME_MODULE), 'receipt')
        result, repair, _dispatch = self._real(record, self._runs(previous_module=None))
        self.assertEqual(result['step'], 'CI_FAILED')
        repair.assert_called_once()

    def test_repair_answered_ec2_failure_b_then_hosted_ci_set_a_opens_repair(self):
        # PREV_HEAD failed on EC2 with set B and on hosted CI with set A. The counted
        # repair answered the EC2 failure B, so the hosted-CI set A now is a new set.
        record = _claimed(_record(previous_receipt_module=OTHER_MODULE), 'receipt')
        result, repair, _dispatch = self._real(record, self._runs())
        self.assertEqual(result['step'], 'CI_FAILED')
        self.assertEqual(result['codes'], [])
        repair.assert_called_once()

    def test_repair_answered_hosted_ci_failure_a_with_a_concurrent_ec2_failure_stops(self):
        # Same two failures on PREV_HEAD, but the repair answered the hosted-CI set A.
        record = _claimed(_record(previous_receipt_module=OTHER_MODULE), 'ci')
        result, repair, dispatch = self._real(record, self._runs())
        self.assert_same_failure_stop(result, repair, dispatch)

    def test_plan_matches_real_run_on_the_stop(self):
        record = self._after_ci_repair()
        github_get = self._runs()
        real, repair, dispatch = self._real(record, github_get)
        self.assert_same_failure_stop(real, repair, dispatch)
        planned = self._plan(record, github_get)
        self.assertTrue(planned['plan'])
        self.assert_plan_matches(planned, real)

    def test_plan_matches_real_run_on_the_stop_after_an_ec2_repair(self):
        record = _claimed(_record(previous_receipt_module=SAME_MODULE), 'receipt')
        github_get = self._runs(previous_module=None, current_path=SAME_PATH)
        real, repair, dispatch = self._real(record, github_get)
        self.assert_same_failure_stop(real, repair, dispatch)
        planned = self._plan(record, github_get)
        self.assertTrue(planned['plan'])
        self.assert_plan_matches(planned, real)

    def test_plan_matches_real_run_on_a_counted_repair(self):
        record = self._after_ci_repair()
        github_get = self._runs(previous_module=OTHER_MODULE)
        real, _repair, _dispatch = self._real(record, github_get)
        planned = self._plan(record, github_get)
        self.assert_plan_is_not_a_stop(planned, real)

    def test_plan_matches_real_run_on_a_changed_directory(self):
        record = self._after_ci_repair()
        github_get = self._runs(previous_path=SAME_PATH, current_path=SCRIPTS_SAME_NAME_PATH)
        real, _repair, _dispatch = self._real(record, github_get)
        planned = self._plan(record, github_get)
        self.assert_plan_is_not_a_stop(planned, real)

    def test_plan_matches_real_run_on_concurrent_differing_failures(self):
        record = _claimed(_record(previous_receipt_module=OTHER_MODULE), 'receipt')
        github_get = self._runs()
        real, _repair, _dispatch = self._real(record, github_get)
        planned = self._plan(record, github_get)
        self.assertEqual(real['step'], 'CI_FAILED')
        self.assert_plan_is_not_a_stop(planned, real)


class SameOutOfWriteRemoteTests(_AdvanceCase):
    """The EC2 remote-test path, plain and GitHub-hosted receipts alike."""

    def _record(self, *, hosted, previous_module=SAME_MODULE, current_module=SAME_MODULE,
                previous_path=None, current_path=None, write_paths=WRITE_OUTSIDE,
                answered='receipt'):
        failures = {}
        if previous_module is not None:
            failures[PREV_HEAD] = (previous_module, previous_path)
        failures[HEAD] = (current_module, current_path)
        record = _record(write_paths=write_paths, remote_failures=failures, hosted=hosted)
        if previous_module is None and answered == 'receipt':
            # There is no earlier receipt for a claim to answer.
            answered = 'unknown'
        return _claimed(record, answered)

    def _each_variant(self):
        for hosted in (False, True):
            with self.subTest(hosted=hosted):
                yield hosted

    def _after_ci_repair(self, hosted, previous_module, previous_path=SAME_PATH, **kwargs):
        """A counted hosted-CI repair on PREV_HEAD, then this head fails on EC2.

        The hosted log names the failing module by name and by path, which is
        judged by the path, as the EC2 receipt names it.
        """
        record = self._record(hosted=hosted, previous_module=None, answered='ci', **kwargs)
        github_get = _github({PREV_HEAD: _check_run(
            PREV_HEAD, PREV_CI_RUN, previous_module,
            previous_path if previous_module == SAME_MODULE else None)})
        return record, github_get

    def test_identical_out_of_write_set_twice_stops(self):
        for hosted in self._each_variant():
            result, repair, dispatch = self._real(self._record(hosted=hosted), _github())
            self.assert_same_failure_stop(result, repair, dispatch)

    def test_first_failure_opens_counted_repair(self):
        for hosted in self._each_variant():
            record = self._record(hosted=hosted, previous_module=None, answered=None)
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
            record = self._record(hosted=hosted, previous_module=None, answered='unknown')
            result, repair, _dispatch = self._real(record, _github())
            self.assertEqual(result['step'], 'REPAIR_REVIEW')
            repair.assert_called_once()

    def test_claim_that_names_no_recorded_failure_opens_counted_repair(self):
        for hosted in self._each_variant():
            record = self._record(hosted=hosted, answered='unknown')
            result, repair, _dispatch = self._real(record, _github())
            self.assertEqual(result['step'], 'REPAIR_REVIEW')
            repair.assert_called_once()

    def test_same_base_name_in_another_directory_counts_as_outside_write(self):
        for hosted in self._each_variant():
            record = self._record(hosted=hosted, write_paths=WRITE_SAME_BASE_NAME)
            result, repair, dispatch = self._real(record, _github())
            self.assert_same_failure_stop(result, repair, dispatch)

    def test_same_known_path_twice_stops(self):
        for hosted in self._each_variant():
            record = self._record(hosted=hosted, previous_path=SCRIPTS_SAME_NAME_PATH,
                                  current_path=SCRIPTS_SAME_NAME_PATH)
            result, repair, dispatch = self._real(record, _github())
            self.assert_same_failure_stop(result, repair, dispatch)

    def test_same_base_name_in_another_test_directory_is_a_changed_set(self):
        # tools/llmtool/tests/test_x.py failed before, scripts/test_x.py fails now.
        for hosted in self._each_variant():
            record = self._record(hosted=hosted, previous_path=SAME_PATH,
                                  current_path=SCRIPTS_SAME_NAME_PATH)
            result, repair, _dispatch = self._real(record, _github())
            self.assertEqual(result['step'], 'REPAIR_REVIEW')
            self.assertEqual(result['codes'], [])
            repair.assert_called_once()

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

    def test_counted_ci_repair_then_same_base_name_elsewhere_on_ec2_opens_repair(self):
        for hosted in self._each_variant():
            record, _github_get = self._after_ci_repair(
                hosted, SAME_MODULE, current_path=SCRIPTS_SAME_NAME_PATH)
            github_get = _github({PREV_HEAD: _check_run(
                PREV_HEAD, PREV_CI_RUN, SAME_MODULE, SAME_PATH)})
            result, repair, _dispatch = self._real(record, github_get)
            self.assertEqual(result['step'], 'REPAIR_REVIEW')
            self.assertEqual(result['codes'], [])
            repair.assert_called_once()

    def test_counted_ci_repair_then_module_in_write_on_ec2_opens_repair(self):
        for hosted in self._each_variant():
            record, github_get = self._after_ci_repair(
                hosted, SAME_MODULE, write_paths=WRITE_INSIDE)
            result, repair, _dispatch = self._real(record, github_get)
            self.assertEqual(result['step'], 'REPAIR_REVIEW')
            repair.assert_called_once()

    def test_repair_answered_hosted_ci_failure_b_then_ec2_set_a_opens_repair(self):
        # PREV_HEAD failed on hosted CI with set B and on EC2 with set A. The counted
        # repair answered the hosted-CI failure B, so the EC2 set A now is a new set.
        for hosted in self._each_variant():
            record = self._record(hosted=hosted, previous_module=SAME_MODULE, answered='ci')
            github_get = _github({PREV_HEAD: _check_run(
                PREV_HEAD, PREV_CI_RUN, OTHER_MODULE)})
            result, repair, _dispatch = self._real(record, github_get)
            self.assertEqual(result['step'], 'REPAIR_REVIEW')
            self.assertEqual(result['codes'], [])
            repair.assert_called_once()

    def test_repair_answered_ec2_failure_a_with_a_concurrent_ci_failure_stops(self):
        # Same two failures on PREV_HEAD, but the repair answered the EC2 set A.
        for hosted in self._each_variant():
            record = self._record(hosted=hosted, previous_module=SAME_MODULE,
                                  answered='receipt')
            github_get = _github({PREV_HEAD: _check_run(
                PREV_HEAD, PREV_CI_RUN, OTHER_MODULE)})
            result, repair, dispatch = self._real(record, github_get)
            self.assert_same_failure_stop(result, repair, dispatch)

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
            self.assert_plan_is_not_a_stop(planned, real)

    def test_plan_matches_real_run_on_a_changed_directory(self):
        for hosted in self._each_variant():
            record = self._record(hosted=hosted, previous_path=SAME_PATH,
                                  current_path=SCRIPTS_SAME_NAME_PATH)
            real, _repair, _dispatch = self._real(record, _github())
            planned = self._plan(record, _github())
            self.assertEqual(real['step'], 'REPAIR_REVIEW')
            self.assert_plan_is_not_a_stop(planned, real)

    def test_plan_matches_real_run_on_concurrent_differing_failures(self):
        for hosted in self._each_variant():
            record = self._record(hosted=hosted, previous_module=SAME_MODULE, answered='ci')
            github_get = _github({PREV_HEAD: _check_run(
                PREV_HEAD, PREV_CI_RUN, OTHER_MODULE)})
            real, _repair, _dispatch = self._real(record, github_get)
            planned = self._plan(record, github_get)
            self.assertEqual(real['step'], 'REPAIR_REVIEW')
            self.assert_plan_is_not_a_stop(planned, real)


class BareNameResolutionTests(_AdvanceCase):
    """A bare module name is a known path only when the D6 shows exactly one file.

    The EC2 receipt names failing modules by path; a hosted-CI log may name only
    the module. Two files with that name (tests and scripts) leave the bare name
    unable to say which one failed, in either order of the two failures.
    """

    def _use_root(self, *paths):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        _write_files(root, *paths)
        patcher = patch.object(sys.modules[__name__], 'D6_ROOT', root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _ec2_then_bare_ci(self):
        """A counted EC2 repair on PREV_HEAD, then a bare-name hosted-CI failure."""
        record = _claimed(_record(previous_receipt_module=SAME_MODULE), 'receipt')
        github_get = _github({HEAD: _check_run(HEAD, CURRENT_CI_RUN, SAME_MODULE)})
        return record, github_get

    def _bare_ci_then_ec2(self):
        """A counted hosted-CI repair on PREV_HEAD, then an EC2 failure by path."""
        record = _record(remote_failures={HEAD: (SAME_MODULE, None)})
        record = _claimed(record, 'ci')
        github_get = _github({PREV_HEAD: _check_run(PREV_HEAD, PREV_CI_RUN, SAME_MODULE)})
        return record, github_get

    def test_ec2_then_bare_ci_stops_when_the_d6_shows_one_file(self):
        self._use_root(SAME_PATH)
        record, github_get = self._ec2_then_bare_ci()
        real, repair, dispatch = self._real(record, github_get)
        self.assert_same_failure_stop(real, repair, dispatch)
        planned = self._plan(record, github_get)
        self.assert_plan_matches(planned, real)

    def test_ec2_then_bare_ci_opens_repair_when_two_files_share_the_name(self):
        self._use_root(SAME_PATH, SCRIPTS_SAME_NAME_PATH)
        record, github_get = self._ec2_then_bare_ci()
        real, repair, _dispatch = self._real(record, github_get)
        self.assertEqual(real['step'], 'CI_FAILED')
        self.assertEqual(real['codes'], [])
        repair.assert_called_once()
        planned = self._plan(record, github_get)
        self.assert_plan_is_not_a_stop(planned, real)

    def test_bare_ci_then_ec2_stops_when_the_d6_shows_one_file(self):
        self._use_root(SAME_PATH)
        record, github_get = self._bare_ci_then_ec2()
        real, repair, dispatch = self._real(record, github_get)
        self.assert_same_failure_stop(real, repair, dispatch)
        planned = self._plan(record, github_get)
        self.assert_plan_matches(planned, real)

    def test_bare_ci_then_ec2_opens_repair_when_two_files_share_the_name(self):
        # The earlier bare name may have been scripts/ as well as tests/.
        self._use_root(SAME_PATH, SCRIPTS_SAME_NAME_PATH)
        record, github_get = self._bare_ci_then_ec2()
        real, repair, _dispatch = self._real(record, github_get)
        self.assertEqual(real['step'], 'REPAIR_REVIEW')
        self.assertEqual(real['codes'], [])
        repair.assert_called_once()
        planned = self._plan(record, github_get)
        self.assert_plan_is_not_a_stop(planned, real)

    def test_bare_ci_then_ec2_opens_repair_without_a_d6_file(self):
        record, github_get = self._bare_ci_then_ec2()
        real, repair, _dispatch = self._real(record, github_get)
        self.assertEqual(real['step'], 'REPAIR_REVIEW')
        self.assertEqual(real['codes'], [])
        repair.assert_called_once()


class RepeatBeforeLimitTests(_AdvanceCase):
    """The repeat of an out-of-write failure is judged before the repair-count limit.

    When the last counted repair has been spent and the same out-of-write set
    fails again, the stop names the code, the modules and the PM next step rather
    than the plain limit. A changed set still gives the plain limit.
    """

    def _used_up(self, record, source):
        """Spend every counted test repair; the newest answered the failure on source."""
        limit = repair_policy.load_policy()['test_fail_max']
        spent = [_claim(answered='d' * 64, head=f'{index:x}' * 40, attempt=index)
                 for index in range(1, limit)]
        record['review_repair_claims'] = spent + [
            _claim(answered=_answered_sha(record, source), attempt=limit)]
        return record

    def _ci(self, previous_module):
        record = self._used_up(_record(), 'ci')
        github_get = _github({
            HEAD: _check_run(HEAD, CURRENT_CI_RUN, SAME_MODULE),
            PREV_HEAD: _check_run(PREV_HEAD, PREV_CI_RUN, previous_module)})
        return record, github_get

    def _ec2(self, previous_module, hosted):
        record = _record(remote_failures={PREV_HEAD: (previous_module, None),
                                          HEAD: (SAME_MODULE, None)}, hosted=hosted)
        return self._used_up(record, 'receipt'), _github()

    def test_limit_is_reached_for_a_changed_set_on_hosted_ci(self):
        record, github_get = self._ci(OTHER_MODULE)
        real, repair, _dispatch = self._real(record, github_get)
        self.assertEqual(real['step'], 'STOPPED')
        self.assertEqual(real['codes'], ['TEST_FAIL_LIMIT_REACHED'])
        repair.assert_not_called()
        planned = self._plan(record, github_get)
        self.assertEqual(planned['step'], real['step'])
        self.assertEqual(planned['codes'], real['codes'])

    def test_repeat_on_the_last_counted_repair_stops_with_the_named_code_on_hosted_ci(self):
        record, github_get = self._ci(SAME_MODULE)
        real, repair, dispatch = self._real(record, github_get)
        self.assert_same_failure_stop(real, repair, dispatch)
        planned = self._plan(record, github_get)
        self.assert_plan_matches(planned, real)

    def test_limit_is_reached_for_a_changed_set_on_ec2(self):
        for hosted in (False, True):
            with self.subTest(hosted=hosted):
                record, github_get = self._ec2(OTHER_MODULE, hosted)
                real, repair, _dispatch = self._real(record, github_get)
                self.assertEqual(real['step'], 'STOPPED')
                self.assertEqual(real['codes'], ['TEST_FAIL_LIMIT_REACHED'])
                repair.assert_not_called()
                planned = self._plan(record, github_get)
                self.assertEqual(planned['step'], real['step'])
                self.assertEqual(planned['codes'], real['codes'])

    def test_repeat_on_the_last_counted_repair_stops_with_the_named_code_on_ec2(self):
        for hosted in (False, True):
            with self.subTest(hosted=hosted):
                record, github_get = self._ec2(SAME_MODULE, hosted)
                real, repair, dispatch = self._real(record, github_get)
                self.assert_same_failure_stop(real, repair, dispatch)
                planned = self._plan(record, github_get)
                self.assert_plan_matches(planned, real)

    def test_module_in_write_still_reaches_the_plain_limit(self):
        record = self._used_up(_record(write_paths=WRITE_INSIDE), 'ci')
        github_get = _github({
            HEAD: _check_run(HEAD, CURRENT_CI_RUN, SAME_MODULE),
            PREV_HEAD: _check_run(PREV_HEAD, PREV_CI_RUN, SAME_MODULE)})
        real, repair, _dispatch = self._real(record, github_get)
        self.assertEqual(real['step'], 'STOPPED')
        self.assertEqual(real['codes'], ['TEST_FAIL_LIMIT_REACHED'])
        repair.assert_not_called()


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
        self.assertFalse(in_write(SAME_PATH, [SCRIPTS_SAME_NAME_PATH]))
        self.assertTrue(in_write(SAME_PATH, [SAME_PATH]))
        self.assertTrue(in_write(SAME_PATH, ['tools/llmtool/tests/']))
        # A bare module name may live in any test directory, so doubt says in write.
        self.assertTrue(in_write(SAME_MODULE, [SCRIPTS_SAME_NAME_PATH]))


class OutsideWriteStemsTests(unittest.TestCase):
    def test_bare_name_beside_its_full_path_is_judged_by_the_path(self):
        outside = task_advance._outside_write_stems
        record = _record(write_paths=WRITE_SCRIPTS_SAME_NAME)
        self.assertEqual(outside(record, [SAME_MODULE, SAME_PATH]), [SAME_MODULE])
        self.assertEqual(outside(record, [SAME_PATH, SAME_MODULE]), [SAME_MODULE])
        # A lone bare name may live in scripts/, so doubt still says in write.
        self.assertIsNone(outside(record, [SAME_MODULE]))
        # A full path in write is in write, bare name beside it or not.
        inside = _record(write_paths=WRITE_INSIDE)
        self.assertIsNone(outside(inside, [SAME_MODULE, SAME_PATH]))
        scripts = _record(write_paths=WRITE_SCRIPTS_SAME_NAME)
        self.assertIsNone(outside(scripts, [SAME_MODULE, SCRIPTS_SAME_NAME_PATH]))


class ModuleSetMatchTests(unittest.TestCase):
    def test_known_paths_are_compared_whole(self):
        match = task_advance._module_sets_match
        self.assertTrue(match([SAME_PATH], [SAME_PATH]))
        self.assertTrue(match([SAME_PATH], ['./' + SAME_PATH]))
        self.assertFalse(match([SAME_PATH], [SCRIPTS_SAME_NAME_PATH]))
        self.assertFalse(match([SAME_PATH], [OTHER_PATH]))

    def test_bare_name_never_proves_it_is_a_known_path(self):
        match = task_advance._module_sets_match
        self.assertTrue(match([SAME_MODULE], [SAME_MODULE]))
        # A bare name does not say which directory failed.
        self.assertFalse(match([SAME_MODULE], [SAME_PATH]))
        self.assertFalse(match([SAME_PATH], [SAME_MODULE]))
        self.assertFalse(match([SAME_MODULE], [SCRIPTS_SAME_NAME_PATH]))
        self.assertFalse(match([SCRIPTS_SAME_NAME_PATH], [SAME_MODULE]))
        self.assertFalse(match([SAME_MODULE], [OTHER_PATH]))
        self.assertFalse(match([SAME_MODULE], [OTHER_MODULE]))
        # Without a D6 root that shows one file, the doubt stays.
        self.assertFalse(match([SAME_MODULE], [SAME_PATH], D6_ROOT))

    def test_bare_name_is_a_path_only_when_the_d6_shows_one_file(self):
        match = task_advance._module_sets_match
        with tempfile.TemporaryDirectory() as root:
            _write_files(root, SAME_PATH)
            self.assertTrue(match([SAME_MODULE], [SAME_PATH], root))
            self.assertTrue(match([SAME_PATH], [SAME_MODULE], root))
            self.assertFalse(match([SAME_MODULE], [SCRIPTS_SAME_NAME_PATH], root))
            self.assertFalse(match([SAME_MODULE], [OTHER_PATH], root))
            # Both directories hold the file: the bare name cannot choose.
            _write_files(root, SCRIPTS_SAME_NAME_PATH)
            self.assertFalse(match([SAME_MODULE], [SAME_PATH], root))
            self.assertFalse(match([SAME_PATH], [SAME_MODULE], root))
            self.assertFalse(match([SAME_MODULE], [SCRIPTS_SAME_NAME_PATH], root))
            self.assertTrue(match([SAME_MODULE], [SAME_MODULE], root))
            self.assertTrue(match([SAME_PATH], [SAME_PATH], root))

    def test_a_bare_name_beside_its_own_path_is_one_file(self):
        match = task_advance._module_sets_match
        self.assertTrue(match([SAME_MODULE, SAME_PATH], [SAME_PATH]))
        self.assertFalse(match([SAME_MODULE, SAME_PATH], [SCRIPTS_SAME_NAME_PATH]))

    def test_sets_pair_one_file_for_one_file(self):
        match = task_advance._module_sets_match
        self.assertTrue(match([SAME_PATH, OTHER_PATH], [OTHER_PATH, SAME_PATH]))
        # Bare names stand for paths only when the D6 shows one file for each.
        self.assertFalse(match([SAME_PATH, OTHER_PATH], [OTHER_MODULE, SAME_MODULE]))
        with tempfile.TemporaryDirectory() as root:
            _write_files(root, SAME_PATH, OTHER_PATH)
            self.assertTrue(match([SAME_PATH, OTHER_PATH], [OTHER_MODULE, SAME_MODULE], root))
        self.assertFalse(match([SAME_PATH, OTHER_PATH], [SAME_PATH]))
        self.assertFalse(match([SAME_MODULE], [SAME_PATH, SCRIPTS_SAME_NAME_PATH]))
        self.assertFalse(match([SAME_PATH, OTHER_MODULE], [SAME_MODULE, OTHER_MODULE]))
        self.assertFalse(match([SAME_PATH, SCRIPTS_SAME_NAME_PATH], [SAME_PATH, OTHER_PATH]))

    def test_doubt_says_no_match(self):
        match = task_advance._module_sets_match
        self.assertFalse(match([], []))
        self.assertFalse(match(None, [SAME_PATH]))
        self.assertFalse(match(['not_a_test'], ['not_a_test']))
        self.assertFalse(match([SAME_MODULE, 7], [SAME_MODULE, 7]))


if __name__ == '__main__':
    unittest.main()
