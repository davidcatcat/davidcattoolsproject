"""Claude launch authority and start retries with injected provider transports."""

from argparse import Namespace
from datetime import datetime, timedelta
import unittest
from unittest.mock import patch

import test_a13_ci_profile_wiring_repair as fixture
import test_claude_several_hosts_3718 as hosts
import test_remote_claude_route_wiring_3718 as remote
import test_retry_start_agy_boundary_3699 as agy
from llmtool import task_store, task_submission_cli as cli
from llmtool.errors import LLMToolError


setUpModule = remote.setUpModule
tearDownModule = remote.tearDownModule


class LaunchTests(remote._TmpCase):
    def test_local_and_full_host_fallback_authorize_once(self):
        for name, setting in (
                ('a', None),
                ('b', hosts._setting(hosts._first(), hosts._second(), full_to_mac='on'))):
            with self.subTest(setting=setting):
                observed = []
                edit = remote._local_runner([])

                def local(route, request, *, on_launch, **kwargs):
                    observed.append(run.developer['dispatch_boundary'])
                    on_launch()
                    observed.append(run.developer['dispatch_boundary'])
                    return edit(route, request, **kwargs)

                run = remote._Run(self.tmp, name=name, setting=setting, route_runner=local,
                                  dir_transport=remote._never, process_transport=remote._never)
                with patch.object(run.store, 'authorize_direct_spawn',
                                  wraps=run.store.authorize_direct_spawn) as authorize:
                    self.assertEqual(hosts._run_with_full(run, hosts.FIRST, hosts.SECOND), 0)
                authorize.assert_called_once()
                self.assertEqual(observed, ['PREPARED', 'STARTING'])
                self.assertEqual(run.developer['dispatch_boundary'], 'STARTING')

    def test_second_host_observes_starting_at_transport(self):
        observed = []
        process = remote._ProcessTransport(
            on_run=lambda: observed.append(run.developer['dispatch_boundary']))
        run = remote._Run(self.tmp, setting=hosts._setting(hosts._first(), hosts._second()),
                          dir_transport=remote._DirTransport(), process_transport=process)
        with patch.object(run.store, 'authorize_direct_spawn',
                          wraps=run.store.authorize_direct_spawn) as authorize:
            self.assertEqual(hosts._run_with_full(run, hosts.FIRST), 0)
        authorize.assert_called_once()
        self.assertEqual(observed, ['STARTING'])
        self.assertEqual(run.developer['dispatch_boundary'], 'STARTING')

    def test_refused_authorization_preserves_concurrent_change_and_launches_nothing(self):
        for name, setting in (('a', None), ('b', remote._remote_setting())):
            with self.subTest(setting=setting):
                launched = []
                process = remote._ProcessTransport()

                def local(route, request, *, on_launch, **kwargs):
                    on_launch()
                    launched.append(request)

                run = remote._Run(self.tmp, name=name, setting=setting, route_runner=(
                    local if setting is None else None), dir_transport=remote._DirTransport(),
                    process_transport=process)

                def refuse(task_id, *, expected_developer):
                    run.store.task['developer'] = dict(expected_developer, state='BLOCKED',
                                                       error_code='CLAUDE_ENV_INVALID')
                    raise task_store.TaskStoreConflict()

                with patch.object(run.store, 'authorize_direct_spawn', side_effect=refuse), \
                        self.assertRaises(LLMToolError) as caught:
                    run.run()
                self.assertTrue(caught.exception.prelaunch_refusal)
                self.assertFalse(caught.exception.attempted)
                self.assertEqual((launched, process.runs), ([], []))
                self.assertEqual(run.developer['error_code'], 'CLAUDE_ENV_INVALID')
                self.assertEqual(run.developer['dispatch_boundary'], 'PREPARED')


class Interrupted(BaseException):
    """Stop the delegate without letting its failure handler write an outcome."""


class StoreTests(unittest.TestCase):
    # Reuse the real-store Claude fixture without inheriting its CI profile tests.
    setUp = fixture.RealTaskStoreRepairAndRetryTests.setUp
    _new_store = fixture.RealTaskStoreRepairAndRetryTests._new_store

    def interrupt(self, phase, *, child=False):
        store = self._new_store()
        task_id = task_store.new_id()
        task = fixture._task_record(task_id)
        store.create(task)
        if child:
            parent = task_store.new_id()
            task_store.record_lineage(store, task_id, dict(
                kind='child', lineage_id=parent, parent=parent, replaces=[], state='OPEN',
                reason=None, base_sha=fixture.HEAD, recorded_at=task['created_at']))
        args = Namespace(task_id=task_id, provider='claude', mode='direct',
                         selection_source='PM', executor_task=fixture.D6,
                         read_path=list(fixture.READ), write_path=[fixture.WRITE],
                         acceptance=list(fixture.ACCEPTANCE), egress_basis=fixture.EGRESS,
                         owner_ref=None, repair_packet=None, context_stdin=False, timeout=None)
        observed = []

        def stop(route, request, *, on_launch, **kwargs):
            prepared = store.get(task_id)['developer']
            observed.append((prepared['state'], prepared['dispatch_boundary']))
            if phase == 'STARTING':
                on_launch()
            raise Interrupted()

        with self.assertRaises(Interrupted):
            cli.run_task_claude_delegate(args, store=store, route_runner=stop)
        self.assertEqual(observed, [('DEVELOPER_DISPATCHING', 'PREPARED')])
        self.assertEqual(store.get(task_id)['developer']['dispatch_boundary'], phase)
        return store, args

    def test_dispatching_still_refuses_delegate_and_retry(self):
        for phase in ('PREPARED', 'STARTING'):
            with self.subTest(phase=phase):
                store, args = self.interrupt(phase)
                before = store.get(args.task_id)
                with self.assertRaisesRegex(LLMToolError, 'replay refused'):
                    cli.run_task_claude_delegate(args, store=store, route_runner=remote._never)
                with self.assertRaisesRegex(LLMToolError, 'START_RETRY_NOT_START_FAILURE'):
                    cli.run_task_retry_start(args, store=store, route_runner=remote._never)
                self.assertEqual(store.get(args.task_id), before)

    def test_store_refuses_claude_as_reassignment_target(self):
        source = agy.AgyRetryBoundaryTaskStoreTests()
        self.addCleanup(source.doCleanups)
        source.setUp()
        current = source._build_prepared_blocked_agy()
        pending = source._pending_replacement(current['developer'])
        pending.update(provider_profile='claude', executor_task_id=agy.D6)
        with self.assertRaises(LLMToolError) as caught:
            source.store.reassign_direct_developer(
                current['task_id'], current=current, developer=pending,
                completion=current['completion'], verify_binding=lambda: True)
        self.assertEqual(caught.exception.task_store_error_code,
                         'DIRECT_REASSIGN_EVIDENCE_INVALID')
        self.assertEqual(source.store.get(current['task_id']), current)

    def recovered_account(self, store, failed):
        # Supply a recovery observation strictly after the stored refusal,
        # without waiting for the clock or changing the auth-hold check.
        stamp = '%Y-%m-%dT%H:%M:%SZ'
        recorded = datetime.strptime(failed[task_store.AUTH_REFUSED_AT], stamp)
        view = store.get_worker_observations()
        view['claude-developer'][cli.worker_availability.QUOTA_LAYER].update(
            status='PASS', source='AUTHORIZED_OPERATION',
            observed_at=(recorded + timedelta(seconds=1)).strftime(stamp),
            fresh_until=(recorded + timedelta(minutes=5)).strftime(stamp),
            evidence_sha256=fixture._sha256('account recovered'))
        return patch.object(store, 'get_worker_observations', return_value=view)

    def test_retry_replaces_failed_assignment_and_prepares_afresh(self):
        execution = dict(status='BLOCKED', native_session_id=None, process_exit_code=1,
                         stdout_sha256=fixture._sha256('empty run'), elapsed_ms=1,
                         cleanup_status='CONFIRMED', usage_source='UNKNOWN',
                         source_bytes=None, source_file_count=None, source_manifest_sha256=None)
        cases = (
            ('CLAUDE_CONFIG_INVALID', {}),
            ('REMOTE_HOST_BUSY', dict(state='DEVELOPER_UNAVAILABLE')),
            ('REMOTE_HOST_HELD', dict(state='DEVELOPER_UNAVAILABLE')),
            ('PREPARE_FAILED', dict(state='DEVELOPER_UNAVAILABLE',
                                    error_cause='REMOTE_D6_UNCHANGED')),
            ('CLAUDE_STATUS_FAILED', dict(execution=execution, claude_failure_evidence={
                'is_error': True, 'num_turns': 0})),
            ('CLAUDE_AUTH_REFUSED', dict(execution=execution, claude_failure_evidence={
                'is_error': True, 'num_turns': 0})),
            ('CLAUDE_QUOTA_EXHAUSTED', dict(execution=execution, progress={
                'state': 'QUOTA_EXHAUSTED', 'head_sha': fixture.HEAD, 'changed_files': [],
                'unfinished_checks': ['UNKNOWN'], 'session_id': 'quota-stop-session'})),
            ('CLAUDE_NO_CHANGES', {}),
        )
        for code, fields in cases:
            for phase in ('PREPARED', 'STARTING'):
                with self.subTest(code=code, phase=phase):
                    child = code == 'CLAUDE_NO_CHANGES'
                    store, args = self.interrupt(phase, child=child)
                    failed = dict(store.get(args.task_id)['developer'], state='BLOCKED',
                                  error_code=code)
                    failed.update(fields)
                    failed = store.update(args.task_id, developer=failed)['developer']
                    if code == 'CLAUDE_AUTH_REFUSED':
                        recovery = self.recovered_account(store, failed)
                        recovery.start()
                        self.addCleanup(recovery.stop)
                    retry = Namespace(task_id=args.task_id, executor_task=fixture.D6,
                                      pm_session=fixture.PM_SESSION,
                                      add_read_path=['docs/context.md'] if child else None)
                    with patch.object(store, 'prepare_direct_dispatch',
                                      wraps=store.prepare_direct_dispatch) as prepare:
                        status = cli.run_task_retry_start(
                            retry, store=store, route_runner=fixture._Route(),
                            d6_unchanged=lambda head, write_paths=None: head == fixture.HEAD)
                    self.assertEqual(status, 0)
                    pending = prepare.call_args.kwargs['expected_developer']
                    self.assertEqual(pending['state'], 'DEVELOPER_PENDING')
                    self.assertNotIn('dispatch_boundary', pending)
                    after = store.get(args.task_id)
                    self.assertEqual(after['start_failures'][-1]['failed_developer'], failed)
                    self.assertNotEqual(after['developer']['assignment_id'], failed['assignment_id'])
