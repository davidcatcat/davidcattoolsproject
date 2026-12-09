"""#3925: `task retry-start --add-read-path` re-runs a split child or REPLAN whose
Claude Developer answered with no change because its read list missed a file.

What runs for real: run_task_retry_start, run_task_claude_delegate, the
start_failure checks (scope_stop_retry_checks and check 6), the dispatch gate
and the #2188 TaskStore field rules, through the #2188 test harness
(test_task_retry_start). The same things are injected there: the route
runner, the live D6 probe, the D6 registry and Git reads, the Owner policy,
the PM caller check, the quota read and the chain lock.

Test data (Owner #763 A): plain English prose and SHA digests of fixed prose
only. No credential-shaped strings.
"""

import io
import unittest
from argparse import Namespace
from unittest.mock import patch

try:
    import test_task_retry_start as base
except ImportError:
    from tests import test_task_retry_start as base

from llmtool import start_failure
from llmtool import task_submission_cli as cli
from llmtool.errors import LLMToolError

EXTRA = 'docs/retry_account_context.md'
REPLAN = {'kind': 'replan', 'replaces': ['c' * 32], 'state': 'OPEN'}
CHILD = {'kind': 'child', 'replaces': [], 'state': 'OPEN'}


class RetryStartReadScopeTests(base.TaskRetryStartTests):
    """Reuses the #2188 fixture; only the tests below are new."""

    def no_change(self, record, **extra):
        """Turn a started Task's developer into a Claude no-change answer."""
        failed = dict(record['developer'], state='BLOCKED', error_code='CLAUDE_NO_CHANGES')
        failed.update(extra)
        self.store.force(record['task_id'], developer=failed)
        return self.store.get(record['task_id'])

    def retry_adding(self, task_id, paths, *, probe=base.clean_probe, route=None):
        route = base.Route() if route is None else route
        status = cli.run_task_retry_start(
            Namespace(task_id=task_id, executor_task=base.D6, pm_session=base.PM_SESSION,
                      add_read_path=list(paths)),
            store=self.store, route_runner=route, d6_unchanged=probe)
        return status, route

    def assert_add_refused(self, task_id, paths, code, *, probe=base.clean_probe):
        before = self.store.get(task_id)
        route = base.Route()
        with self.assertRaises(LLMToolError) as raised:
            self.retry_adding(task_id, paths, probe=probe, route=route)
        self.assertTrue(str(raised.exception).startswith(code), str(raised.exception))
        self.assertEqual(route.requests, [])
        self.assertEqual(self.store.get(task_id), before)
        return raised.exception

    def test_parser_takes_repeated_add_read_path(self):
        from llmtool.cli import parser_for_cli
        args = parser_for_cli().parse_args([
            'task', 'retry-start', 'a' * 32, '--executor-task', base.D6,
            '--add-read-path', EXTRA, '--add-read-path', 'docs/second.md'])
        self.assertEqual(args.add_read_path, [EXTRA, 'docs/second.md'])
        plain = parser_for_cli().parse_args([
            'task', 'retry-start', 'a' * 32, '--executor-task', base.D6])
        self.assertIsNone(plain.add_read_path)

    def test_replan_no_change_is_retried_with_the_added_read_path_only(self):
        record = self.no_change(self.started_task(lineage=dict(REPLAN)))
        failed, completion = record['developer'], record['completion']
        status, route = self.retry_adding(record['task_id'], [EXTRA])
        self.assertEqual(status, 0)
        self.assertEqual(len(route.requests), 1)
        after = self.store.get(record['task_id'])
        developer = after['developer']
        self.assertEqual(developer['read_paths'], sorted(list(failed['read_paths']) + [EXTRA]))
        for field in ('source_sha', 'executor_task_id', 'write_paths', 'acceptance',
                      'egress_basis', 'owner_assignment_ref'):
            self.assertEqual(developer[field], failed[field], field)
        self.assertEqual(after['completion'], completion)
        self.assertEqual(after['start_failures'][-1]['failed_developer'], failed)
        self.assertEqual(after['lineage'], REPLAN)
        self.assertNotIn('continues', after)

    def test_split_child_no_change_is_retried(self):
        record = self.no_change(self.started_task(lineage=dict(CHILD)))
        status, _route = self.retry_adding(record['task_id'], [EXTRA])
        self.assertEqual(status, 0)
        self.assertIn(EXTRA, self.store.get(record['task_id'])['developer']['read_paths'])

    def test_without_add_read_path_a_no_change_answer_is_still_refused(self):
        record = self.no_change(self.started_task(lineage=dict(REPLAN)))
        error = self.assert_refused(record['task_id'], 'START_RETRY_NOT_START_FAILURE')
        self.assertIn('check 2', str(error))

    def test_a_root_task_is_refused_check_2(self):
        record = self.no_change(self.started_task())
        error = self.assert_add_refused(record['task_id'], [EXTRA],
                                        'START_RETRY_NOT_START_FAILURE')
        self.assertIn('check 2', str(error))

    def test_a_start_failure_code_is_not_a_scope_stop(self):
        record = self.started_task(lineage=dict(REPLAN))
        error = self.assert_add_refused(record['task_id'], [EXTRA],
                                        'START_RETRY_NOT_START_FAILURE')
        self.assertIn('check 2', str(error))

    def test_a_path_already_read_or_repeated_is_refused(self):
        record = self.no_change(self.started_task(lineage=dict(REPLAN)))
        for paths in ([base.READ[0]], [EXTRA, EXTRA], [''], []):
            with self.subTest(paths=paths):
                self.assert_add_refused(record['task_id'], paths, 'START_RETRY_READ_ADD_INVALID')

    def test_another_route_is_refused(self):
        record = self.no_change(self.started_task(lineage=dict(REPLAN)),
                                provider_profile='opencode')
        self.assert_add_refused(record['task_id'], [EXTRA], 'START_RETRY_READ_ADD_UNSUPPORTED')

    def test_a_dirty_d6_is_refused_check_6(self):
        record = self.no_change(self.started_task(lineage=dict(REPLAN)))
        error = self.assert_add_refused(record['task_id'], [EXTRA],
                                        'START_RETRY_NOT_START_FAILURE',
                                        probe=lambda source_sha, write_paths=None: False)
        self.assertIn('check 6', str(error))

    def test_a_later_event_is_refused_check_5(self):
        record = self.no_change(self.started_task(lineage=dict(REPLAN)))
        completion = dict(record['completion'], state='COMPLETED')
        self.store.force(record['task_id'], completion=completion)
        error = self.assert_add_refused(record['task_id'], [EXTRA],
                                        'START_RETRY_NOT_START_FAILURE')
        self.assertIn('check 5', str(error))

    def test_scope_stop_checks_are_not_part_of_the_plain_retry_reading(self):
        # task advance and the repair count read retry_checks, which stays unchanged.
        record = self.no_change(self.started_task(lineage=dict(REPLAN)))
        self.assertFalse(start_failure.retry_checks(record).start_failure)
        self.assertTrue(start_failure.scope_stop_retry_checks(record).start_failure)


class GateReadWideningTests(unittest.TestCase):
    """The dispatch gate admits only a sorted strict superset of the failed read list."""

    def test_widening_shapes(self):
        from llmtool import worker_dispatch
        widened = worker_dispatch._start_retry_read_widened
        old = {'read_paths': ['a.md', 'c.md']}
        self.assertTrue(widened(old, {'read_paths': ['a.md', 'b.md', 'c.md']}))
        for paths in (['a.md', 'c.md'], ['c.md', 'a.md', 'b.md'], ['a.md', 'b.md'],
                      ['a.md', 'a.md', 'c.md'], None):
            with self.subTest(paths=paths):
                self.assertFalse(widened(old, {'read_paths': paths}))


# The inherited #2188 tests already run in test_task_retry_start; run only the new ones here.
for _name in list(vars(base.TaskRetryStartTests)):
    if _name.startswith('test_') and _name not in vars(RetryStartReadScopeTests):
        setattr(RetryStartReadScopeTests, _name, None)


if __name__ == '__main__':
    unittest.main()
