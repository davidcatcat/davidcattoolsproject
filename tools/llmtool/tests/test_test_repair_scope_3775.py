"""#3775: a test repair whose failing test module is in neither read nor write stops.

Before an EC2 or hosted remote-test repair, review_repair compares the
receipt's failing modules with the Task's read and write. A module that maps to
exactly one tracked test file in neither list refuses TEST_REPAIR_SCOPE_MISSING
before any claim or count, naming the files; task advance turns it into a
STOPPED step for a PM spec correction (as #3202 does for read files).

The D6 registration, the tracked-file list, the Owner switch, the chain lock and
the counts are injected; the receipt goes through the real digest check and the
real gate. No test contains a credential-shaped string.
"""

import copy
import hashlib
import inspect
import types
import unittest
from unittest import mock

from llmtool import (direct_reassignment, lineage_counts, read_scope_advice,
                     review_repair, task_advance)
from llmtool.errors import LLMToolError
from llmtool.task_store import _json_bytes

TASK_ID = 'task-3775'
RUN_ID = 'run-3775'
EXECUTOR = 'exec-3775'
PR = 3767
HEAD = 'a2c3b2c5' + '0' * 32
CODE = 'TEST_REPAIR_SCOPE_MISSING'
RECORDER_REACHED = 'TEST_3775_RECORDER_REACHED'

WRITE_SOURCE = 'tools/llmtool/llmtool/review_dispatch.py'
WRITE_TEST = 'tools/llmtool/tests/test_review_dispatch_3628.py'
READ_TEST = 'tools/llmtool/tests/test_review_dispatch_read_only.py'
OUTSIDE_TEST = 'tools/llmtool/tests/test_review_dispatch_classify_2680.py'
TRACKED = [
    WRITE_SOURCE, WRITE_TEST, READ_TEST, OUTSIDE_TEST,
    'tools/llmtool/tests/test_other_outside.py',
    'tools/llmtool/tests/test_twice.py', 'scripts/test_twice.py',
    'tools/llmtool/llmtool/test_output_excerpts.py',
    'tools/llmtool/tests/test_output_excerpts_unit.py',
]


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


def _task(read_paths=None, write_paths=None):
    return {
        'task_id': TASK_ID, 'run_id': RUN_ID,
        'developer': {
            'state': 'DEVELOPER_RESPONDED', 'provider_profile': 'agy',
            'owner_assignment_ref': 'owner-ref-3775',
            'read_paths': list(read_paths if read_paths is not None else [READ_TEST]),
            'write_paths': list(write_paths if write_paths is not None
                                else [WRITE_SOURCE, WRITE_TEST]),
        },
        'completion': {'executor_task_id': EXECUTOR},
        'review_repair_claims': [],
    }


def _receipt(failures, module_results=None):
    receipt = {
        'task_id': TASK_ID, 'run_id': RUN_ID, 'executor_task': EXECUTOR,
        'result': 'FAIL', 'source_sha': HEAD,
        'modules': ['tools/llmtool/tests'],
        'failures': list(failures),
        'failure_excerpt': 'FAILED (failures=1)',
    }
    if module_results is not None:
        receipt['module_results'] = module_results
    receipt['receipt_digest'] = hashlib.sha256(_json_bytes(receipt)).hexdigest()
    return receipt


class _Harness:
    """Runs review_repair.repair_review for one EC2 receipt with injected seams."""

    def __init__(self, testcase, task, *, tracked=TRACKED, tracked_error=None):
        self.store = _Store(task)
        self.recorded = []
        self.tracked_calls = []
        self.count_reads = []
        self.lock_released = []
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
                              lambda store, key: lambda: self.lock_released.append(key)),
            mock.patch.object(lineage_counts, 'lineage_counts', self._counts),
            mock.patch.object(review_repair, '_policy',
                              lambda: {'test_fail_max': 3, 'repair_max': 3,
                                       'review_fail_max': 3}),
            mock.patch.object(review_repair, '_registered_d6',
                              lambda task, executor: (
                                  types.SimpleNamespace(root='d6-root-3775'), None)),
            mock.patch.object(read_scope_advice, 'git_tracked_files',
                              self._tracked(tracked, tracked_error)),
        ]
        for patch in patches:
            patch.start()
            testcase.addCleanup(patch.stop)

    def _counts(self, store, task, **kwargs):
        self.count_reads.append(kwargs)
        return {'test_fails': 0, 'review_repairs': 0, 'review_heads': {}}

    def _tracked(self, tracked, error):
        def read(root, commit):
            self.tracked_calls.append((root, commit))
            if error is not None:
                raise error
            return list(tracked)
        return read

    def _recorder(self, **kwargs):
        self.recorded.append(kwargs)
        error = LLMToolError('recorder reached')
        error.review_repair_code = RECORDER_REACHED
        raise error

    def run(self, receipt, details=None):
        with _Raises() as caught:
            review_repair.repair_review(
                store=self.store, task_id=TASK_ID, executor_task=EXECUTOR,
                pr_number=PR, current_head=lambda task, executor: HEAD,
                repair_task_recorder=self._recorder,
                remote_test_receipt=receipt, remote_test_details=details)
        return caught


class _Raises:
    def __enter__(self):
        self.exception = None
        return self

    def __exit__(self, kind, value, traceback):
        if kind is None:
            raise AssertionError('repair_review returned without a refusal')
        if not issubclass(kind, LLMToolError):
            return False
        self.exception = value
        return True


class TestRepairScopeGateTest(unittest.TestCase):
    def assertStopped(self, caught, harness, paths):
        error = caught.exception
        self.assertEqual(error.review_repair_code, CODE)
        self.assertEqual(error.review_repair_paths, tuple(paths))
        # No repair Task, no count read, no claim: the store double has no
        # write method, and the claims are as before.
        self.assertEqual(harness.recorded, [])
        self.assertEqual(harness.count_reads, [])
        self.assertEqual(harness.store.get(TASK_ID)['review_repair_claims'], [])
        self.assertEqual(harness.lock_released, [TASK_ID])

    def assertRepairStarted(self, caught, harness):
        self.assertEqual(caught.exception.review_repair_code, RECORDER_REACHED)
        self.assertEqual(len(harness.recorded), 1)
        self.assertEqual(len(harness.count_reads), 1)

    def test_module_in_neither_read_nor_write_refuses_before_claim_or_count(self):
        harness = _Harness(self, _task())
        caught = harness.run(_receipt([OUTSIDE_TEST]))
        self.assertStopped(caught, harness, [OUTSIDE_TEST])
        self.assertEqual(harness.tracked_calls, [('d6-root-3775', HEAD)])

    def test_bare_and_dotted_names_map_to_their_tracked_file(self):
        harness = _Harness(self, _task())
        caught = harness.run(_receipt(['test_review_dispatch_classify_2680',
                                       'tests.test_other_outside']))
        self.assertStopped(caught, harness, [
            OUTSIDE_TEST, 'tools/llmtool/tests/test_other_outside.py'])

    def test_failed_module_results_and_details_are_read(self):
        harness = _Harness(self, _task())
        results = [{'module': 'tests/test_review_dispatch_classify_2680.py',
                    'final': 'FAILED (failures=1)'},
                   {'module': 'tests/test_other_outside.py', 'final': 'OK'}]
        caught = harness.run(_receipt([], module_results=results))
        self.assertStopped(caught, harness, [OUTSIDE_TEST])
        harness = _Harness(self, _task())
        caught = harness.run(_receipt([]), details={'failing_modules': [OUTSIDE_TEST]})
        self.assertStopped(caught, harness, [OUTSIDE_TEST])

    def test_names_at_most_eight_files(self):
        outside = [f'tools/llmtool/tests/test_outside_{index}.py' for index in range(10)]
        harness = _Harness(self, _task(), tracked=TRACKED + outside)
        caught = harness.run(_receipt(outside))
        self.assertStopped(caught, harness, outside[:8])

    def test_one_outside_module_refuses_beside_an_inside_one(self):
        harness = _Harness(self, _task())
        caught = harness.run(_receipt([WRITE_TEST, OUTSIDE_TEST]))
        self.assertStopped(caught, harness, [OUTSIDE_TEST])

    def test_module_in_write_starts_the_repair(self):
        harness = _Harness(self, _task())
        caught = harness.run(_receipt([WRITE_TEST]))
        self.assertRepairStarted(caught, harness)

    def test_every_failing_module_is_checked_not_only_the_first_twenty(self):
        # Security v91 F1: 21 failed module_results with the outside test last.
        inside = [f'tools/llmtool/tests/test_inside_{index}.py' for index in range(20)]
        results = [{'module': path, 'final': 'FAILED (failures=1)'}
                   for path in inside + [OUTSIDE_TEST]]
        harness = _Harness(self, _task(write_paths=[WRITE_SOURCE] + inside),
                           tracked=TRACKED + inside)
        caught = harness.run(_receipt([], module_results=results))
        self.assertStopped(caught, harness, [OUTSIDE_TEST])

    def test_a_directory_entry_does_not_cover_a_file_under_it(self):
        # Security v91 F2: Task scope entries are exact files, as completion
        # checks them, so a directory entry covers no test file under it.
        for entry in ('tools/llmtool/tests/', 'tools/llmtool/tests', '.', ''):
            with self.subTest(entry=entry):
                harness = _Harness(self, _task(write_paths=[WRITE_SOURCE, entry]))
                caught = harness.run(_receipt([OUTSIDE_TEST]))
                self.assertStopped(caught, harness, [OUTSIDE_TEST])

    def test_a_wildcard_entry_does_not_cover_an_unrelated_file(self):
        # Security v91 F2: an entry for test_a*.py does not cover test_b.py.
        test_a = 'tools/llmtool/tests/test_a_3775.py'
        test_b = 'tools/llmtool/tests/test_b.py'
        for scope in ('write', 'read'):
            for entry in ('tools/llmtool/tests/test_a*.py', '*', 'tools/llmtool/tests/*',
                          'tools/llmtool/tests/test_?.py', 'tools/llmtool/tests/test_[ab].py'):
                with self.subTest(scope=scope, entry=entry):
                    task = (_task(write_paths=[WRITE_SOURCE, entry]) if scope == 'write'
                            else _task(read_paths=[READ_TEST, entry]))
                    harness = _Harness(self, task, tracked=TRACKED + [test_a, test_b])
                    caught = harness.run(_receipt([test_b]))
                    self.assertStopped(caught, harness, [test_b])

    def test_scope_match_is_exact(self):
        self.assertTrue(review_repair._path_in_scope(OUTSIDE_TEST, [OUTSIDE_TEST]))
        self.assertTrue(review_repair._path_in_scope(OUTSIDE_TEST, ['./' + OUTSIDE_TEST]))
        for entry in ('tools/llmtool/tests/test_review_dispatch_classify_*.py',
                      'tools/llmtool/tests/', 'tools/llmtool/tests', 'tools', '*', '',
                      '.', 'tools/llmtool/tests/test_review_dispatch_classify_2680'):
            with self.subTest(entry=entry):
                self.assertFalse(review_repair._path_in_scope(OUTSIDE_TEST, [entry]))

    def test_module_in_read_only_starts_the_repair(self):
        harness = _Harness(self, _task())
        caught = harness.run(_receipt([READ_TEST]))
        self.assertRepairStarted(caught, harness)
        self.assertIn(READ_TEST, harness.recorded[0]['developer']['read_paths'])
        self.assertNotIn(READ_TEST, harness.recorded[0]['developer']['write_paths'])

    def test_receipt_without_usable_module_list_starts_the_repair(self):
        for failures in ([], ['', 7], ['not a module']):
            with self.subTest(failures=failures):
                harness = _Harness(self, _task())
                caught = harness.run(_receipt(failures))
                self.assertRepairStarted(caught, harness)

    def test_module_without_exactly_one_tracked_file_starts_the_repair(self):
        # test_twice has two tracked test files; test_missing_3775 has none; a
        # file in the llmtool source package is not a test module.
        for name in ('test_twice', 'test_missing_3775',
                     'tools/llmtool/tests/test_missing_3775.py',
                     'tools/llmtool/llmtool/test_output_excerpts.py'):
            with self.subTest(name=name):
                harness = _Harness(self, _task())
                caught = harness.run(_receipt([name]))
                self.assertRepairStarted(caught, harness)

    def test_unreadable_tracked_files_or_scope_start_the_repair(self):
        harness = _Harness(self, _task(), tracked_error=OSError('ls-tree failed'))
        self.assertRepairStarted(harness.run(_receipt([OUTSIDE_TEST])), harness)
        task = _task()
        task['developer']['read_paths'] = 'not-a-list'
        harness = _Harness(self, task)
        caught = harness.run(_receipt([OUTSIDE_TEST]))
        # The gate does not decide; whatever the repair does next is unchanged.
        self.assertNotEqual(caught.exception.review_repair_code, CODE)


class TestModuleMappingTest(unittest.TestCase):
    def test_mapping_is_exact_or_none(self):
        tests = review_repair._tracked_test_files(TRACKED)
        self.assertNotIn('tools/llmtool/llmtool/test_output_excerpts.py', tests)
        cases = {
            OUTSIDE_TEST: OUTSIDE_TEST,
            'tests/test_review_dispatch_classify_2680.py': OUTSIDE_TEST,
            './tools/llmtool/tests/test_review_dispatch_classify_2680.py': OUTSIDE_TEST,
            'test_review_dispatch_classify_2680': OUTSIDE_TEST,
            'test_review_dispatch_classify_2680.py': OUTSIDE_TEST,
            'tools.llmtool.tests.test_review_dispatch_classify_2680': OUTSIDE_TEST,
            'test_twice': None,
            'test_missing_3775': None,
            '../tests/test_review_dispatch_classify_2680.py': None,
            'tools/llmtool/tests/helpers.py': None,
            'review_dispatch': None,
        }
        for name, expected in cases.items():
            with self.subTest(name=name):
                self.assertEqual(review_repair._test_module_file(name, tests), expected)


class TestAdvanceStopTest(unittest.TestCase):
    def test_refusal_becomes_a_stopped_step_naming_the_code_and_files(self):
        error = LLMToolError('Review repair refused; details omitted')
        error.review_repair_code = CODE
        error.review_repair_paths = tuple(
            f'tools/llmtool/tests/test_outside_{index}.py' for index in range(10))
        step, codes, result = task_advance._test_repair_scope_stop(error)
        self.assertEqual(step, 'STOPPED')
        self.assertEqual(codes, [CODE])
        self.assertEqual(result['code'], CODE)
        self.assertEqual(result['failing_test_files'], list(error.review_repair_paths[:8]))
        self.assertEqual(result['next_step'], task_advance.TEST_REPAIR_SCOPE_NEXT)
        self.assertIn('tools/llmtool/tests/test_outside_0.py', result['message'])

    def test_advance_routes_the_code_to_the_stop(self):
        # Advance maps the repair refusal next to the #3202 read-scope stop,
        # before the generic refusal branch.
        source = inspect.getsource(task_advance)
        read_stop = source.index(
            "elif code in ('REPAIR_READ_SCOPE_MISSING', 'REPAIR_NO_CODE_FINDING'):")
        test_stop = source.index('elif code == review_repair.TEST_REPAIR_SCOPE_MISSING:')
        self.assertLess(read_stop, test_stop)
        self.assertLess(test_stop - read_stop, 600)
        self.assertIn('step, codes, result = _test_repair_scope_stop(exc)',
                      source[test_stop:test_stop + 300])
        self.assertEqual(review_repair.TEST_REPAIR_SCOPE_MISSING, CODE)


D6 = {'root': 'd6-root-3775', 'result_head': HEAD}


class TestAdvancePrecheckTest(unittest.TestCase):
    """#3775 security v93 F1: advance judges the scope stop before its shortcuts."""

    def precheck(self, harness, task, receipt, d6=D6):
        return task_advance._test_repair_scope_precheck(task, EXECUTOR, d6, receipt)

    def test_outside_module_stops_with_the_code_and_files(self):
        task = _task()
        harness = _Harness(self, task)
        stop = self.precheck(harness, task, _receipt([OUTSIDE_TEST]))
        self.assertIsNotNone(stop)
        step, codes, result = stop
        self.assertEqual(step, 'STOPPED')
        self.assertEqual(codes, [CODE])
        self.assertEqual(result['code'], CODE)
        self.assertEqual(result['failing_test_files'], [OUTSIDE_TEST])
        self.assertEqual(harness.tracked_calls, [('d6-root-3775', HEAD)])
        # Nothing is claimed or counted.
        self.assertEqual(harness.recorded, [])
        self.assertEqual(harness.count_reads, [])
        self.assertEqual(harness.store.get(TASK_ID)['review_repair_claims'], [])

    def test_stop_names_at_most_eight_files(self):
        outside = [f'tools/llmtool/tests/test_outside_{index}.py' for index in range(10)]
        task = _task()
        harness = _Harness(self, task, tracked=TRACKED + outside)
        _, codes, result = self.precheck(harness, task, _receipt(outside))
        self.assertEqual(codes, [CODE])
        self.assertEqual(result['failing_test_files'], outside[:8])

    def test_write_read_only_unusable_and_unmapped_modules_do_not_stop(self):
        for failures in ([WRITE_TEST], [READ_TEST], [], ['', 7], ['not a module'],
                         ['test_twice'], ['test_missing_3775']):
            with self.subTest(failures=failures):
                task = _task()
                harness = _Harness(self, task)
                self.assertIsNone(self.precheck(harness, task, _receipt(failures)))

    def test_unreadable_tracked_files_do_not_stop(self):
        task = _task()
        harness = _Harness(self, task, tracked_error=OSError('ls-tree failed'))
        self.assertIsNone(self.precheck(harness, task, _receipt([OUTSIDE_TEST])))

    def test_live_claim_on_the_head_is_left_to_the_replay(self):
        task = _task()
        task['review_repair_claims'] = [{'head_sha': HEAD, 'state': 'DISPATCHED'}]
        harness = _Harness(self, task)
        self.assertIsNone(self.precheck(harness, task, _receipt([OUTSIDE_TEST])))
        self.assertEqual(harness.tracked_calls, [])

    def test_precheck_runs_before_the_same_failure_and_limit_shortcuts(self):
        # The exhausted-count (TEST_FAIL_LIMIT_REACHED) and same-failure stops
        # must not hide the scope stop: advance computes it first and only falls
        # through to them when it is None.
        source = inspect.getsource(task_advance)
        precheck = source.index('scope_stop = _test_repair_scope_precheck(')
        same = source.index('_same_out_of_write_remote_failure(\n', precheck)
        scope_branch = source.index('if scope_stop is not None:\n', precheck)
        same_branch = source.index('elif same_failure is not None:', precheck)
        limit_branch = source.index(
            "elif _test_family_used_up(record, number, d6['result_head'], store):", precheck)
        self.assertLess(precheck, same)
        self.assertLess(same, scope_branch)
        self.assertLess(scope_branch, same_branch)
        self.assertLess(same_branch, limit_branch)
        self.assertLess(limit_branch - precheck, 2500)
        self.assertIn('step, codes, result = scope_stop',
                      source[scope_branch:scope_branch + 200])
        self.assertIn('None if scope_stop is not None else',
                      source[precheck:same])


# A hosted workflow job failure (#1502 WP-D D11): no receipt, a ci_failure.
CHECK = 'hosted-job-3775'
CHECK_RUN = 37750


def _ci_failure(modules):
    return {'head': HEAD, 'check_name': CHECK, 'check_run_id': CHECK_RUN,
            'conclusion': 'failure', 'excerpt': '', 'failing_tests': [],
            'failing_modules': list(modules), 'details_unavailable': True}


class _CiHarness(_Harness):
    """Runs review_repair.repair_review for one hosted job failure."""

    def __init__(self, testcase, task, **kwargs):
        super().__init__(testcase, task, **kwargs)
        patch = mock.patch.object(review_repair, '_ci_repair_checks',
                                  lambda value=None: (CHECK,))
        patch.start()
        testcase.addCleanup(patch.stop)

    def run_ci(self, ci_failure):
        with _Raises() as caught:
            review_repair.repair_review(
                store=self.store, task_id=TASK_ID, executor_task=EXECUTOR,
                pr_number=PR, current_head=lambda task, executor: HEAD,
                repair_task_recorder=self._recorder, ci_failure=ci_failure)
        return caught


class CiFailureScopeGateTest(unittest.TestCase):
    """#3775 A3: the gate on a repair started from a hosted workflow job failure."""

    assertStopped = TestRepairScopeGateTest.assertStopped
    assertRepairStarted = TestRepairScopeGateTest.assertRepairStarted

    def test_ci_module_in_neither_read_nor_write_refuses_before_claim_or_count(self):
        harness = _CiHarness(self, _task())
        caught = harness.run_ci(_ci_failure(['test_review_dispatch_classify_2680']))
        self.assertStopped(caught, harness, [OUTSIDE_TEST])
        self.assertEqual(harness.tracked_calls, [('d6-root-3775', HEAD)])

    def test_ci_names_at_most_eight_files(self):
        outside = [f'tools/llmtool/tests/test_outside_{index}.py' for index in range(10)]
        harness = _CiHarness(self, _task(), tracked=TRACKED + outside)
        caught = harness.run_ci(_ci_failure(outside))
        self.assertStopped(caught, harness, outside[:8])

    def test_ci_module_in_write_starts_the_repair(self):
        harness = _CiHarness(self, _task())
        self.assertRepairStarted(harness.run_ci(_ci_failure([WRITE_TEST])), harness)

    def test_ci_module_in_read_only_starts_the_repair(self):
        harness = _CiHarness(self, _task())
        caught = harness.run_ci(_ci_failure([READ_TEST]))
        self.assertRepairStarted(caught, harness)
        self.assertNotIn(READ_TEST, harness.recorded[0]['developer']['write_paths'])

    def test_ci_without_usable_or_mappable_modules_starts_the_repair(self):
        for modules in ([], ['not a module'], ['test_twice'], ['test_missing_3775']):
            with self.subTest(modules=modules):
                harness = _CiHarness(self, _task())
                self.assertRepairStarted(harness.run_ci(_ci_failure(modules)), harness)
        failure = _ci_failure([])
        del failure['failing_modules']
        harness = _CiHarness(self, _task())
        self.assertRepairStarted(harness.run_ci(failure), harness)

    def test_ci_unreadable_tracked_files_start_the_repair(self):
        harness = _CiHarness(self, _task(), tracked_error=OSError('ls-tree failed'))
        self.assertRepairStarted(harness.run_ci(_ci_failure([OUTSIDE_TEST])), harness)


class CiAdvanceStopTest(unittest.TestCase):
    """#3775 A3: task advance stops a hosted job failure repair with the same step."""

    def route(self, task, modules, *, invoke=None, same_failure=None, used_up=False):
        run = {'name': CHECK, 'id': CHECK_RUN, 'conclusion': 'failure'}
        calls = []

        def default_invoke(**kwargs):
            calls.append(kwargs)
            return {'claim': 'started'}

        patches = [
            mock.patch.object(task_advance, '_default_ci_profile',
                              lambda: types.SimpleNamespace(
                                  macos_check='mac-check-3775',
                                  linux_code_check='linux-check-3775')),
            mock.patch.object(task_advance, '_ci_failure_overlap_status',
                              lambda *args, **kwargs: (
                                  task_advance.ci_failure_overlap.UNKNOWN, list(modules))),
            mock.patch.object(task_advance, '_same_out_of_write_failure',
                              lambda *args, **kwargs: same_failure),
            mock.patch.object(task_advance, '_test_family_used_up',
                              lambda *args, **kwargs: used_up),
            mock.patch.object(task_advance, '_ci_failure_details',
                              lambda *args, **kwargs: ('', [], list(modules), None, None, True)),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        value = task_advance._route_ci_failure(
            store=_Store(task), record=task, task_id=TASK_ID, executor_task=EXECUTOR,
            number=PR, d6=D6, related={}, run=run, fail_code='REQUIRED_CI_FAILED',
            github_get=None, repair_review_call=invoke or default_invoke)
        return value, calls

    def assertScopeStop(self, value, files):
        step, codes, result = value
        self.assertEqual(step, 'STOPPED')
        self.assertEqual(codes, [CODE])
        self.assertEqual(result['code'], CODE)
        self.assertEqual(result['failing_test_files'], files)
        self.assertEqual(result['next_step'], task_advance.TEST_REPAIR_SCOPE_NEXT)
        self.assertEqual((result['check'], result['check_run_id'], result['head']),
                         (CHECK, CHECK_RUN, HEAD))

    def test_outside_module_stops_before_any_repair_call(self):
        task = _task()
        harness = _Harness(self, task)
        value, calls = self.route(task, ['test_review_dispatch_classify_2680'])
        self.assertScopeStop(value, [OUTSIDE_TEST])
        self.assertEqual(calls, [])
        self.assertEqual(harness.recorded, [])
        self.assertEqual(harness.count_reads, [])

    def test_stop_comes_before_the_same_failure_and_limit_shortcuts(self):
        task = _task()
        _Harness(self, task)
        value, calls = self.route(task, [OUTSIDE_TEST],
                                  same_failure={'code': 'SAME_FAILURE'}, used_up=True)
        self.assertScopeStop(value, [OUTSIDE_TEST])
        self.assertEqual(calls, [])

    def test_write_read_only_and_unmapped_modules_start_the_repair(self):
        for modules in ([WRITE_TEST], [READ_TEST], [], ['test_twice'], ['test_missing_3775']):
            with self.subTest(modules=modules):
                task = _task()
                _Harness(self, task)
                value, calls = self.route(task, modules)
                self.assertEqual(value, ('CI_FAILED', [], {'claim': 'started'}))
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0]['ci_failure']['failing_modules'], modules)

    def test_repair_refusal_becomes_the_same_stopped_step(self):
        # The precheck finds nothing (tracked files unreadable here), and
        # review_repair's own gate refuses: advance stops with the same step.
        task = _task()
        _Harness(self, task, tracked_error=OSError('ls-tree failed'))

        def refuse(**kwargs):
            error = LLMToolError('Review repair refused; details omitted')
            error.review_repair_code = CODE
            error.review_repair_paths = (OUTSIDE_TEST,)
            raise error

        value, _calls = self.route(task, [OUTSIDE_TEST], invoke=refuse)
        self.assertScopeStop(value, [OUTSIDE_TEST])

    def test_live_claim_on_the_head_is_left_to_the_replay(self):
        task = _task()
        task['review_repair_claims'] = [{'head_sha': HEAD, 'state': 'DISPATCHED'}]
        harness = _Harness(self, task)
        self.assertIsNone(task_advance._ci_test_repair_scope_precheck(
            task, EXECUTOR, D6, [OUTSIDE_TEST], {'name': CHECK, 'id': CHECK_RUN}))
        self.assertEqual(harness.tracked_calls, [])


if __name__ == '__main__':
    unittest.main()
