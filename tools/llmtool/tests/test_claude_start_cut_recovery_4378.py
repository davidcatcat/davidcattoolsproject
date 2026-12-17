"""#4378: task retry-start recovers a cut Claude start at PREPARED, not STARTING.

Tests run against the real TaskStore in a TemporaryDirectory via the Claude
fixture. External runtime/CLI dependencies are injected or patched in-memory.

Test data (Owner #763 A): plain English prose and SHA digests only. No
credential-shaped strings.
"""

from argparse import Namespace
import unittest

import test_a13_ci_profile_wiring_repair as fixture
import test_remote_claude_route_wiring_3718 as remote
from llmtool import start_failure, task_store, task_submission_cli as cli, worker_dispatch
from llmtool.errors import LLMToolError


setUpModule = remote.setUpModule
tearDownModule = remote.tearDownModule


class _Interrupted(BaseException):
    """Stop the delegate without letting its failure handler write an outcome."""


def _clean_probe(head, write_paths=None):
    return head == fixture.HEAD


class ClaudeStartCutRecoveryTests(unittest.TestCase):
    # Reuse the real-store Claude fixture without inheriting its CI profile tests.
    setUp = fixture.RealTaskStoreRepairAndRetryTests.setUp
    _new_store = fixture.RealTaskStoreRepairAndRetryTests._new_store

    def _delegate_args(self, task_id):
        return Namespace(
            task_id=task_id, provider='claude', mode='direct',
            selection_source='PM', executor_task=fixture.D6,
            read_path=list(fixture.READ), write_path=[fixture.WRITE],
            acceptance=list(fixture.ACCEPTANCE), egress_basis=fixture.EGRESS,
            owner_ref=None, repair_packet=None, context_stdin=False, timeout=None)

    def _retry_args(self, task_id):
        return Namespace(
            task_id=task_id, executor_task=fixture.D6,
            pm_session=fixture.PM_SESSION)

    def _interrupt(self, phase):
        store = self._new_store()
        task_id = task_store.new_id()
        store.create(fixture._task_record(task_id))
        args = self._delegate_args(task_id)

        def stop(route, request, *, on_launch, **kwargs):
            if phase == 'STARTING':
                on_launch()
            raise _Interrupted()

        with self.assertRaises(_Interrupted):
            cli.run_task_claude_delegate(args, store=store, route_runner=stop)
        self.assertEqual(store.get(task_id)['developer']['dispatch_boundary'], phase)
        return store, args

    def _legacy_no_boundary(self):
        src_store, src_args = self._interrupt('PREPARED')
        src = src_store.get(src_args.task_id)
        dev = dict(src['developer'])
        dev.pop('dispatch_boundary')
        dev.pop('card_delivery', None)
        store = self._new_store()
        task_id = task_store.new_id()
        target = fixture._task_record(task_id)
        store.create(target)
        callback = dict(dev['direct_result_callback'])
        callback['evidence'] = dict(
            callback['evidence'],
            task_id=target['task_id'],
            run_id=target['run_id'],
            contract_digest=target['task_binding']['contract_digest'],
        )
        dev['direct_result_callback'] = callback
        store.d6_bind_compare_and_update(
            task_id, executor_task_id=fixture.D6, expected={'developer': None},
            developer=dev, completion=src['completion'])
        return store, self._delegate_args(task_id)

    def test_retry_start_recovers_prepared_dispatching_and_counts_as_one_retry(self):
        store, args = self._interrupt('PREPARED')
        before = store.get(args.task_id)
        cut = before['developer']
        self.assertEqual(cut['state'], 'DEVELOPER_DISPATCHING')
        self.assertEqual(cut['dispatch_boundary'], 'PREPARED')
        self.assertIsNone(cut['execution'])
        # task advance's record_checks stays unchanged: never admits DISPATCHING.
        self.assertFalse(start_failure.record_checks(before).start_failure)

        runner = fixture._Route()
        status = cli.run_task_retry_start(
            self._retry_args(args.task_id), store=store, route_runner=runner,
            d6_unchanged=_clean_probe)

        self.assertEqual(status, 0)
        after = store.get(args.task_id)
        self.assertEqual(after['developer']['state'], 'DEVELOPER_RESPONDED')
        self.assertNotEqual(after['developer']['assignment_id'], cut['assignment_id'])
        self.assertEqual(len(after['start_failures']), 1)
        self.assertEqual(after['start_failures'][0]['failed_developer'], cut)
        self.assertEqual(after['start_failures'][0]['retry_assignment_id'],
                         after['developer']['assignment_id'])
        self.assertEqual(
            start_failure.count_true_start_retries(
                after, limit=worker_dispatch.MAX_START_RETRIES_PER_TASK),
            1)
        start_entries = [item for item in after['dispatch_audit']
                         if item['action'] == 'START_RETRY']
        self.assertEqual(len(start_entries), 1)
        self.assertEqual(start_entries[0]['worker_key'], 'claude-developer')
        self.assertEqual(start_entries[0]['decision'], 'ALLOWED')
        self.assertNotEqual(start_entries[0]['reason_code'],
                            start_failure.ACCOUNT_SIDE_RETRY_REASON_CODE)

    def test_retry_start_limit_applies_to_prepared_recovery(self):
        store = self._new_store()
        task_id = task_store.new_id()
        store.create(fixture._task_record(task_id))
        args = self._delegate_args(task_id)

        def stop_prepared(route, request, *, on_launch, **kwargs):
            raise _Interrupted()

        with self.assertRaises(_Interrupted):
            cli.run_task_claude_delegate(args, store=store, route_runner=stop_prepared)

        # Recovery 1 -> stops at PREPARED again.
        with self.assertRaises(_Interrupted):
            cli.run_task_retry_start(
                self._retry_args(task_id), store=store, route_runner=stop_prepared,
                d6_unchanged=_clean_probe)
        # Recovery 2 -> stops at PREPARED again.
        with self.assertRaises(_Interrupted):
            cli.run_task_retry_start(
                self._retry_args(task_id), store=store, route_runner=stop_prepared,
                d6_unchanged=_clean_probe)

        self.assertEqual(
            start_failure.count_true_start_retries(
                store.get(task_id), limit=worker_dispatch.MAX_START_RETRIES_PER_TASK),
            worker_dispatch.MAX_START_RETRIES_PER_TASK)

        # 3rd retry-start must be refused by the start-retry limit.
        with self.assertRaisesRegex(LLMToolError, 'START_RETRY_LIMIT_REACHED'):
            cli.run_task_retry_start(
                self._retry_args(task_id), store=store, route_runner=remote._never,
                d6_unchanged=_clean_probe)

    def test_retry_start_refuses_starting_and_changed_worktree(self):
        store, args = self._interrupt('STARTING')
        before = store.get(args.task_id)
        with self.assertRaisesRegex(LLMToolError, 'START_RETRY_NOT_START_FAILURE'):
            cli.run_task_retry_start(
                self._retry_args(args.task_id), store=store, route_runner=remote._never,
                d6_unchanged=_clean_probe)
        self.assertEqual(store.get(args.task_id), before)

        store, args = self._interrupt('PREPARED')
        before = store.get(args.task_id)
        with self.assertRaisesRegex(LLMToolError, 'START_RETRY_NOT_START_FAILURE'):
            cli.run_task_retry_start(
                self._retry_args(args.task_id), store=store, route_runner=remote._never,
                d6_unchanged=lambda head, write_paths=None: False)
        self.assertEqual(store.get(args.task_id), before)

    def test_retry_start_refuses_no_boundary_and_execution_facts(self):
        store, args = self._interrupt('PREPARED')
        base = store.get(args.task_id)

        # Legacy record with no dispatch_boundary: refused by retry-start.
        legacy_store, legacy_args = self._legacy_no_boundary()
        saved_no_boundary = legacy_store.get(legacy_args.task_id)
        with self.assertRaisesRegex(LLMToolError, 'START_RETRY_NOT_START_FAILURE'):
            cli.run_task_retry_start(
                self._retry_args(legacy_args.task_id), store=legacy_store,
                route_runner=remote._never, d6_unchanged=_clean_probe)
        self.assertEqual(legacy_store.get(legacy_args.task_id), saved_no_boundary)

        # Execution facts or result fields: refused by retry_checks.
        execution = dict(
            status='BLOCKED', native_session_id=None, process_exit_code=1,
            stdout_sha256=fixture._sha256('execution output'), elapsed_ms=1,
            cleanup_status='CONFIRMED', usage_source='UNKNOWN',
            source_bytes=None, source_file_count=None, source_manifest_sha256=None)
        for field, value in (
                ('execution', execution),
                ('artifact', 'diff --git a/x b/x\n'),
                ('usage', {'prompt_tokens': 1, 'completion_tokens': 1, 'total_tokens': 2}),
                ('error_code', 'CLAUDE_CONFIG_INVALID')):
            with self.subTest(field=field):
                mutated = dict(base, developer=dict(base['developer'], **{field: value}))
                verdict = start_failure.retry_checks(mutated)
                self.assertFalse(verdict.start_failure)

    def test_direct_delegate_without_retry_still_refuses_prepared_dispatching(self):
        store, args = self._interrupt('PREPARED')
        before = store.get(args.task_id)
        with self.assertRaisesRegex(LLMToolError, 'replay refused'):
            cli.run_task_claude_delegate(args, store=store, route_runner=remote._never)
        self.assertEqual(store.get(args.task_id), before)

    def test_cut_command_move_to_starting_is_refused_after_recovery_and_launches_nothing(self):
        store = self._new_store()
        task_id = task_store.new_id()
        store.create(fixture._task_record(task_id))
        args = self._delegate_args(task_id)

        launched_by_cut = []
        recovered_record = []

        def cut_runner(route, request, *, on_launch, **kwargs):
            # Simulate the cut command pausing at PREPARED while recovery runs.
            status = cli.run_task_retry_start(
                self._retry_args(task_id), store=store, route_runner=fixture._Route(),
                d6_unchanged=_clean_probe)
            self.assertEqual(status, 0)
            recovered_record.append(store.get(task_id))
            # Now the old command wakes up and tries to move to STARTING;
            # on_launch() raises RouteError so nothing after it runs.
            on_launch()
            launched_by_cut.append(request)

        with self.assertRaises(LLMToolError) as caught:
            cli.run_task_claude_delegate(args, store=store, route_runner=cut_runner)
        self.assertTrue(caught.exception.prelaunch_refusal)
        self.assertFalse(caught.exception.attempted)
        self.assertEqual(launched_by_cut, [])
        self.assertEqual(len(recovered_record), 1)
        self.assertEqual(store.get(task_id), recovered_record[0])

    def test_store_refuses_starting_and_no_boundary_on_real_store(self):
        for kind in ('starting', 'no_boundary'):
            with self.subTest(kind=kind):
                store, args = (self._interrupt('STARTING') if kind == 'starting'
                               else self._legacy_no_boundary())
                current = store.get(args.task_id)
                old = current['developer']
                pending = dict(
                    old, assignment_id=task_store.new_id(), state='DEVELOPER_PENDING',
                    provider_type=None, model=None, session_id='dev-' + task_store.new_id(),
                    artifact=None, artifact_sha256=None, usage=None, error_code=None,
                    execution=None)
                pending.pop('dispatch_boundary', None)
                pending.pop('model_provenance', None)
                entry = {
                    'failed_developer': old,
                    'record_sha256': current['record_sha256'],
                    'retry_assignment_id': pending['assignment_id'],
                    'd6_head': fixture.HEAD,
                    'retried_at': '2026-12-18T00:00:00Z',
                    'pm_session_id': fixture.PM_SESSION,
                }
                with self.assertRaises(LLMToolError) as caught:
                    store.d6_bind_compare_and_update(
                        args.task_id, executor_task_id=fixture.D6,
                        expected={'developer': old, 'completion': current['completion']},
                        d6_unchanged=_clean_probe, developer=pending, start_failures=[entry])
                expected_code = ('DIRECT_DISPATCH_BOUNDARY_FORBIDDEN' if kind == 'starting'
                                 else 'WORKER_REASSIGN_PRECONDITION')
                actual_code = (getattr(caught.exception, 'task_store_error_code', None) or
                               getattr(caught.exception, 'dispatch_code', None))
                self.assertEqual(actual_code, expected_code)
                self.assertEqual(store.get(args.task_id)['developer'], old)


if __name__ == '__main__':
    unittest.main()
