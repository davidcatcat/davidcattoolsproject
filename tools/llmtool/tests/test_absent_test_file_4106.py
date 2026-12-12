"""#4106: a failing test module that ran no test and has no file at the head stops.

Before a test repair is claimed on a FAIL receipt or a failed hosted check, the
modules that ran no test are looked up in the files tracked at the failed head.
One with no file of its name stops the step with TEST_FILE_ABSENT_AT_HEAD,
naming the module and the head, and no test repair is claimed; a module whose
file is tracked keeps the #3775 path.

The D6 registration, the tracked-file list, the Owner switch, the chain lock and
the counts are injected; receipts go through the real digest check and the real
gates. No test contains a credential-shaped string.
"""

import copy
import hashlib
import types
import unittest
from unittest import mock

from llmtool import (direct_reassignment, lineage_counts, read_scope_advice,
                     review_repair, task_advance)
from llmtool.errors import LLMToolError
from llmtool.task_store import _json_bytes

TASK_ID = 'task-4106'
RUN_ID = 'run-4106'
EXECUTOR = 'exec-4106'
PR = 4106
HEAD = 'b4106' + '0' * 35
CODE = 'TEST_FILE_ABSENT_AT_HEAD'
SCOPE_CODE = 'TEST_REPAIR_SCOPE_MISSING'
RECORDER_REACHED = 'TEST_4106_RECORDER_REACHED'

ABSENT = 'test_absent_4106'
WRITE_SOURCE = 'tools/llmtool/llmtool/review_dispatch.py'
WRITE_TEST = 'tools/llmtool/tests/test_tracked_4106.py'
READ_TEST = 'tools/llmtool/tests/test_read_only_4106.py'
OUTSIDE_TEST = 'tools/llmtool/tests/test_outside_4106.py'
TRACKED = [WRITE_SOURCE, WRITE_TEST, READ_TEST, OUTSIDE_TEST]
D6 = {'root': 'd6-root-4106', 'result_head': HEAD}


class _Store:
    """A read-only store double; any write method is absent, so a write fails loudly."""

    def __init__(self, task):
        self.task = task

    def get(self, task_id):
        if task_id != self.task['task_id']:
            raise KeyError(task_id)
        return copy.deepcopy(self.task)

    def task_ids(self):
        return [self.task['task_id']]


def _no_test(module):
    return {'module': module, 'ran': 0, 'skipped': 0, 'final': 'FAILED (errors=1)'}


def _failed(module):
    return {'module': module, 'ran': 3, 'skipped': 0, 'final': 'FAILED (failures=1)'}


def _receipt(module_results):
    receipt = {
        'task_id': TASK_ID, 'run_id': RUN_ID, 'executor_task': EXECUTOR,
        'result': 'FAIL', 'source_sha': HEAD,
        'modules': ['tools/llmtool/tests'],
        'failures': [entry['module'] for entry in module_results],
        'failure_excerpt': 'FAILED (errors=1)',
        'module_results': module_results,
    }
    receipt['receipt_digest'] = hashlib.sha256(_json_bytes(receipt)).hexdigest()
    return receipt


def _task(receipt=None, claims=()):
    task = {
        'task_id': TASK_ID, 'run_id': RUN_ID,
        'developer': {
            'state': 'DEVELOPER_RESPONDED', 'provider_profile': 'agy',
            'owner_assignment_ref': 'owner-ref-4106',
            'read_paths': [READ_TEST], 'write_paths': [WRITE_SOURCE, WRITE_TEST],
        },
        'completion': {'executor_task_id': EXECUTOR},
        'review_repair_claims': list(claims),
    }
    if receipt is not None:
        task['remote_test_receipts'] = [receipt]
    return task


class _Harness:
    """Injects the D6, tracked files, Owner switch, lock and counts of review_repair."""

    def __init__(self, testcase, task, *, tracked=TRACKED):
        self.store = _Store(task)
        self.recorded = []
        self.tracked_calls = []
        self.count_reads = []
        patches = [
            mock.patch.object(direct_reassignment, 'authoring_route',
                              lambda store, root, developer, executor: developer),
            mock.patch.object(review_repair.worker_dispatch, 'evaluate',
                              lambda *args, **kwargs: types.SimpleNamespace(
                                  allowed=True, reason_code=None)),
            mock.patch.object(review_repair.worker_availability, 'route_pause_code',
                              lambda store, worker: None),
            mock.patch.object(review_repair.worker_availability, 'fresh_quota_fail',
                              lambda store, worker: False),
            mock.patch.object(lineage_counts, 'chain_key', lambda store, task: TASK_ID),
            mock.patch.object(lineage_counts, 'acquire_chain_lock',
                              lambda store, key: lambda: None),
            mock.patch.object(lineage_counts, 'lineage_counts', self._counts),
            mock.patch.object(review_repair, '_policy',
                              lambda: {'test_fail_max': 3, 'repair_max': 3,
                                       'review_fail_max': 3}),
            mock.patch.object(review_repair, '_registered_d6',
                              lambda task, executor: (
                                  types.SimpleNamespace(root=D6['root']), None)),
            mock.patch.object(read_scope_advice, 'git_tracked_files', self._tracked(tracked)),
        ]
        for patch in patches:
            patch.start()
            testcase.addCleanup(patch.stop)

    def _counts(self, store, task, **kwargs):
        self.count_reads.append(kwargs)
        return {'test_fails': 0, 'review_repairs': 0, 'review_heads': {}}

    def _tracked(self, tracked):
        def read(root, commit):
            self.tracked_calls.append((root, commit))
            return list(tracked)
        return read

    def _recorder(self, **kwargs):
        self.recorded.append(kwargs)
        error = LLMToolError('recorder reached')
        error.review_repair_code = RECORDER_REACHED
        raise error

    def repair(self, **failure):
        try:
            review_repair.repair_review(
                store=self.store, task_id=TASK_ID, executor_task=EXECUTOR,
                pr_number=PR, current_head=lambda task, executor: HEAD,
                repair_task_recorder=self._recorder, **failure)
        except LLMToolError as exc:
            return exc
        raise AssertionError('repair_review returned without a refusal')


class AdvanceStepTest(unittest.TestCase):
    """A1, A6: the advance step itself, from a stored record to the answer."""

    def test_absent_only_module_stops_the_step_without_a_claim(self):
        task = _task(_receipt([_no_test(ABSENT)]))
        harness = _Harness(self, task)
        repair_calls = []

        def repair_review_call(**kwargs):
            repair_calls.append(kwargs)
            raise AssertionError('no repair may start')

        def refuse(*args, **kwargs):
            raise AssertionError('no external action may run')

        def github_get(path):
            raise OSError('no network in this test')

        seams = {
            'external_action_refusal': lambda record: None,
            '_resolve_ci_profile': lambda profile=None: None,
            '_lineage_ack_start': lambda store, record: None,
            '_recorded_merge_lineage_close': lambda *args, **kwargs: None,
            '_closed_train_member_head': lambda *args, **kwargs: None,
            '_d6_snapshot': lambda record, executor, **kwargs: dict(
                D6, recorded_result_head=HEAD, dirty=False, branch='task-4106'),
            '_pr_snapshot': lambda number, get: {
                'number': number, 'state': 'open', 'head': {'sha': HEAD}},
            '_dirty_bound_pr': lambda *args, **kwargs: False,
            '_review_outcomes': lambda *args, **kwargs: [],
            '_merged_review_target': lambda *args, **kwargs: None,
            '_continuation_result_empty': lambda record: False,
            '_repair_chain_refusal': lambda *args, **kwargs: None,
            '_pr_docs_only': lambda *args, **kwargs: False,
            'decide': lambda *args, **kwargs: 'REPAIR_REVIEW',
        }
        for name, value in seams.items():
            patch = mock.patch.object(task_advance, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch.object(task_advance.remote_test, 'remote_required_modules',
                                  lambda *args, **kwargs: ())
        patch.start()
        self.addCleanup(patch.stop)

        answer = task_advance._advance_step(
            task_id=TASK_ID, store=harness.store, guard=refuse, pr_number=PR,
            dispatch_review_call=refuse, repair_review_call=repair_review_call,
            github_get=github_get, publish_git_runner=refuse, publish_gh_runner=refuse,
            merge_gh_runner=refuse, ack_context={})

        self.assertEqual(answer['step'], 'STOPPED')
        self.assertEqual(answer['codes'], [CODE])
        self.assertEqual(answer['result']['code'], CODE)
        self.assertEqual(answer['result']['absent_test_modules'], [ABSENT])
        self.assertEqual(answer['result']['head'], HEAD)
        self.assertEqual(answer['result']['next_step'], task_advance.TEST_FILE_ABSENT_NEXT)
        self.assertIn(ABSENT, answer['result']['message'])
        self.assertIn(HEAD, answer['result']['message'])
        self.assertEqual(harness.tracked_calls, [(D6['root'], HEAD)])
        self.assertEqual(repair_calls, [])
        self.assertEqual(harness.store.get(TASK_ID)['review_repair_claims'], [])


class ReceiptPrecheckTest(unittest.TestCase):
    def precheck(self, task, receipt):
        return task_advance._test_repair_scope_precheck(task, EXECUTOR, D6, receipt)

    def test_absent_beside_a_tracked_failure_stops_the_same_way(self):
        # A2, at advance and at review_repair's own gate.
        receipt = _receipt([_failed(WRITE_TEST), _no_test(ABSENT)])
        task = _task(receipt)
        harness = _Harness(self, task)
        step, codes, result = self.precheck(task, receipt)
        self.assertEqual((step, codes), ('STOPPED', [CODE]))
        self.assertEqual((result['absent_test_modules'], result['head']), ([ABSENT], HEAD))
        error = harness.repair(remote_test_receipt=receipt)
        self.assertEqual(error.review_repair_code, CODE)
        self.assertEqual(error.review_repair_modules, (ABSENT,))
        self.assertEqual(error.review_repair_head, HEAD)
        self.assertEqual(harness.recorded, [])
        self.assertEqual(harness.count_reads, [])
        self.assertEqual(harness.store.get(TASK_ID)['review_repair_claims'], [])

    def test_tracked_modules_keep_the_scope_stop_and_the_repair(self):
        # A3: a tracked module that ran no test is judged as before.
        receipt = _receipt([_no_test(OUTSIDE_TEST)])
        task = _task(receipt)
        _Harness(self, task)
        step, codes, result = self.precheck(task, receipt)
        self.assertEqual((step, codes), ('STOPPED', [SCOPE_CODE]))
        self.assertEqual(result['failing_test_files'], [OUTSIDE_TEST])

        receipt = _receipt([_no_test(WRITE_TEST)])
        task = _task(receipt)
        harness = _Harness(self, task)
        self.assertIsNone(self.precheck(task, receipt))
        error = harness.repair(remote_test_receipt=receipt)
        self.assertEqual(error.review_repair_code, RECORDER_REACHED)
        self.assertEqual(len(harness.recorded), 1)

    def test_live_claim_on_the_head_is_left_to_the_replay(self):
        # A5: neither precheck reads the tracked files over a live claim.
        receipt = _receipt([_no_test(ABSENT)])
        task = _task(receipt, claims=[{'head_sha': HEAD, 'state': 'DISPATCHED'}])
        harness = _Harness(self, task)
        self.assertIsNone(self.precheck(task, receipt))
        self.assertIsNone(task_advance._ci_test_repair_scope_precheck(
            task, EXECUTOR, D6, [], {'name': 'hosted-job-4106', 'id': 41060},
            no_test_modules=[ABSENT]))
        self.assertEqual(harness.tracked_calls, [])


CHECK = 'hosted-job-4106'
CHECK_RUN = 41060
LOADER_LINE = f'ERROR: {ABSENT} (unittest.loader._FailedTest.{ABSENT})'
OUTSIDE_LINE = 'FAIL: test_case (test_outside_4106.OutsideTests.test_case)'
TRACKED_LINE = 'FAIL: test_case (test_tracked_4106.TrackedTests.test_case)'
SHARD_JOB = 41061


class HostedCheckTest(unittest.TestCase):
    """A4: a failed hosted check naming an absent module stops the same way."""

    def test_route_stops_before_any_repair_call(self):
        task = _task()
        harness = _Harness(self, task)
        calls = []
        patches = [
            mock.patch.object(task_advance, '_default_ci_profile',
                              lambda: types.SimpleNamespace(
                                  macos_check='mac-check-4106',
                                  linux_code_check='linux-check-4106')),
            mock.patch.object(task_advance, '_ci_failure_overlap_status',
                              lambda *args, **kwargs: (
                                  task_advance.ci_failure_overlap.UNKNOWN, [WRITE_TEST])),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        run = {'name': CHECK, 'id': CHECK_RUN, 'conclusion': 'failure',
               'output': {'summary': f'{LOADER_LINE}\nFAILED (errors=1)'}}
        step, codes, result = task_advance._route_ci_failure(
            store=harness.store, record=task, task_id=TASK_ID, executor_task=EXECUTOR,
            number=PR, d6=D6, related={}, run=run, fail_code='REQUIRED_CI_FAILED',
            github_get=None, repair_review_call=lambda **kwargs: calls.append(kwargs))
        self.assertEqual((step, codes), ('STOPPED', [CODE]))
        self.assertEqual((result['absent_test_modules'], result['head']), ([ABSENT], HEAD))
        self.assertEqual((result['check'], result['check_run_id']), (CHECK, CHECK_RUN))
        self.assertEqual(calls, [])
        self.assertEqual(harness.recorded, [])

    def _route(self, task, run, overlap, fetch, shards=(SHARD_JOB,)):
        # An explicit profile names CHECK as the Linux code check: with no profile,
        # _route_ci_failure prefers the loaded module-level check names over
        # _default_ci_profile, so CHECK would not be the Linux check there.
        profile = types.SimpleNamespace(macos_check='mac-check-4106', linux_code_check=CHECK)
        patches = [
            mock.patch.object(task_advance, '_resolve_ci_profile',
                              lambda value=None: value),
            mock.patch.object(task_advance, '_ci_failure_overlap_status',
                              lambda *args, **kwargs: overlap),
            mock.patch.object(task_advance, '_failed_linux_shard_job_ids',
                              lambda run, head, get: list(shards)),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        calls = []
        answer = task_advance._route_ci_failure(
            store=_Store(task), record=task, task_id=TASK_ID, executor_task=EXECUTOR,
            number=PR, d6=D6, related={}, run=run, fail_code='REQUIRED_CI_FAILED',
            github_get=None, repair_review_call=lambda **kwargs: calls.append(kwargs),
            job_log_fetch=fetch, profile=profile)
        return answer, calls

    def test_absent_module_beside_an_outside_scope_module_wins(self):
        # Security v91 F1: the absent-file stop wins over CI_FAILURE_OUTSIDE_PR_SCOPE.
        task = _task()
        harness = _Harness(self, task)
        fetched = []
        run = {'name': CHECK, 'id': CHECK_RUN, 'conclusion': 'failure',
               'output': {'summary': f'{OUTSIDE_LINE}\n{LOADER_LINE}\nFAILED (errors=2)'}}
        (step, codes, result), calls = self._route(
            task, run, (task_advance.ci_failure_overlap.NO_OVERLAP, ['test_outside_4106']),
            fetched.append)
        self.assertEqual((step, codes), ('STOPPED', [CODE]))
        self.assertEqual((result['absent_test_modules'], result['head']), ([ABSENT], HEAD))
        self.assertEqual(fetched, [])
        self.assertEqual(calls, [])
        self.assertEqual(harness.recorded, [])

    def test_absent_module_in_a_shard_beside_a_named_failure_stops(self):
        # Security v91 F2: the output names a real failure; the shard log holds the
        # absent module, read once, before any repair claim.
        task = _task()
        harness = _Harness(self, task)
        fetched = []

        def fetch(job_id):
            fetched.append(job_id)
            return f'{LOADER_LINE}\nFAILED (errors=1)\n' if job_id == SHARD_JOB else ''

        run = {'name': CHECK, 'id': CHECK_RUN, 'conclusion': 'failure',
               'output': {'summary': f'{TRACKED_LINE}\nFAILED (failures=1)'}}
        (step, codes, result), calls = self._route(
            task, run, (task_advance.ci_failure_overlap.UNKNOWN, [WRITE_TEST]), fetch)
        self.assertEqual((step, codes), ('STOPPED', [CODE]))
        self.assertEqual((result['absent_test_modules'], result['head']), ([ABSENT], HEAD))
        self.assertEqual(fetched, [SHARD_JOB])
        self.assertEqual(calls, [])
        self.assertEqual(harness.recorded, [])
        self.assertEqual(harness.store.get(TASK_ID)['review_repair_claims'], [])

    def test_absent_module_in_a_later_shard_after_a_named_failure_stops(self):
        # Security v91 F1 (head 2e8dcc85): the output names nothing; shard one has a
        # named real failure, shard two the absent module. Both are read, once each.
        task = _task()
        harness = _Harness(self, task)
        fetched = []
        later_shard = SHARD_JOB + 1
        logs = {SHARD_JOB: f'{TRACKED_LINE}\nFAILED (failures=1)\n',
                later_shard: f'{LOADER_LINE}\nFAILED (errors=1)\n'}

        def fetch(job_id):
            fetched.append(job_id)
            return logs.get(job_id, '')

        run = {'name': CHECK, 'id': CHECK_RUN, 'conclusion': 'failure',
               'output': {'summary': 'FAILED'}}
        (step, codes, result), calls = self._route(
            task, run, (task_advance.ci_failure_overlap.UNKNOWN, [WRITE_TEST]), fetch,
            shards=(SHARD_JOB, later_shard))
        self.assertEqual((step, codes), ('STOPPED', [CODE]))
        self.assertEqual((result['absent_test_modules'], result['head']), ([ABSENT], HEAD))
        self.assertEqual(fetched, [SHARD_JOB, later_shard])
        self.assertEqual(calls, [])
        self.assertEqual(harness.recorded, [])
        self.assertEqual(harness.store.get(TASK_ID)['review_repair_claims'], [])

    def test_repair_gate_refuses_a_hosted_failure_naming_an_absent_module(self):
        task = _task()
        harness = _Harness(self, task)
        patch = mock.patch.object(review_repair, '_ci_repair_checks',
                                  lambda value=None: (CHECK,))
        patch.start()
        self.addCleanup(patch.stop)
        error = harness.repair(ci_failure={
            'head': HEAD, 'check_name': CHECK, 'check_run_id': CHECK_RUN,
            'conclusion': 'failure', 'excerpt': LOADER_LINE,
            'failing_tests': [f'{ABSENT} (unittest.loader._FailedTest.{ABSENT})'],
            'failing_modules': [], 'details_unavailable': False})
        self.assertEqual(error.review_repair_code, CODE)
        self.assertEqual(error.review_repair_modules, (ABSENT,))
        self.assertEqual(harness.recorded, [])
        self.assertEqual(harness.count_reads, [])


if __name__ == '__main__':
    unittest.main()
