"""#3963: the Developer record says where a Developer run went.

``developer.run_place`` is the Mac, or a named host by its SSH alias (an entry
that uses the user's SSH settings and whose host value is a plain alias) or
else by its position in the route setting; never an address, a user name or a
path. A Codex, AGY or home LLM run has only the Mac, once its program started.

No SSH, host access or real provider: the Codex, AGY and home LLM runs go through
their delegates with the fakes of test_task_codex_delegate,
test_retry_start_agy_3495_b2r and test_gw_agent_route_wiring (a stand-in codex
program, an injected route runner, the gateway with a fake local model). The
Claude runs go through the injected transports and route runner of
test_remote_claude_route_wiring_3718 (as test_claude_several_hosts_3718 does),
and the OpenCode choice is checked on the adapter's own result and error objects
and, through the delegate's writer steps, in the stored Developer record. Host
values are documentation addresses and plain labels; fixed, non-secret values
only (Owner #763 A).
"""

from __future__ import annotations

import contextlib
import copy
import dataclasses
import io
import json
import os
import tempfile
import unittest
from unittest import mock

from llmtool import codex_direct_developer
from llmtool import developer_run_place as place
from llmtool import opencode_direct_developer
from llmtool import remote_developer_run as rdr
from llmtool import remote_route_setting as rrs
from llmtool import settings_migration
from llmtool import task_store
from llmtool import task_submission_cli as submission_cli
from llmtool import worker_dispatch
from llmtool.developer_routes.base import RouteError
from llmtool.errors import LLMToolError
from llmtool.opencode_direct_developer import DirectOpenCodeError, DirectResult

import test_gw_agent_route_wiring as gw_fakes
import test_retry_start_agy_3495_b2r as agy_fakes
import test_task_codex_delegate as codex_fakes
from test_claude_several_hosts_3718 import (
    FIRST, SECOND, _first, _names_no_place, _run_with_full, _second, _setting)
from test_remote_claude_route_wiring_3718 import (
    _DirTransport, _ProcessTransport, _Run, _TmpCase, _host_entry, _local_runner,
    _never, setUpModule, tearDownModule)

__all__ = ('setUpModule', 'tearDownModule')

MAC = {'where': 'MAC'}


def _position(n):
    return {'where': 'HOST', 'position': n}


def _ssh_entry(host, **changes):
    entry = dict(_host_entry(host=host), ssh_config=True)
    entry.update(changes)
    return entry


class ClaudeRunPlaceTests(_TmpCase):
    def test_a_run_on_the_mac_says_the_mac(self):
        requests = []
        run = _Run(self.tmp, setting=json.dumps({'route': 'mac'}).encode('utf-8'),
                   route_runner=_local_runner(requests), dir_transport=_never,
                   process_transport=_never)
        self.assertEqual(run.run(), 0)
        self.assertEqual(len(requests), 1)
        self.assertEqual(run.developer['state'], 'DEVELOPER_RESPONDED')
        self.assertEqual(run.developer['run_place'], MAC)

    def test_a_run_on_a_host_carries_its_position(self):
        # The first host's value is an address-like name: only its position.
        for name, full, expected in (('a', (), _position(1)),
                                     ('b', (FIRST,), _position(2))):
            with self.subTest(full=full):
                run = _Run(self.tmp, name=name, setting=_setting(_first(), _second()),
                           dir_transport=_DirTransport(),
                           process_transport=_ProcessTransport())
                self.assertEqual(_run_with_full(run, *full), 0)
                developer = run.developer
                self.assertEqual(developer['state'], 'DEVELOPER_RESPONDED')
                self.assertEqual(developer['run_place'], expected)

    def test_a_run_sent_to_the_mac_by_full_hosts_says_the_mac(self):
        run = _Run(self.tmp, setting=_setting(_first(), _second(), full_to_mac='on'),
                   route_runner=_local_runner([]), dir_transport=_DirTransport(),
                   process_transport=_ProcessTransport())
        self.assertEqual(_run_with_full(run, FIRST, SECOND), 0)
        self.assertEqual(run.developer['run_place'], MAC)

    def test_an_unavailable_or_unknown_end_names_the_host_it_was_sent_to(self):
        cases = (
            # One full host: unavailable on it.
            ('a', _setting(_first()), (FIRST,), _ProcessTransport(),
             'DEVELOPER_UNAVAILABLE', _position(1)),
            # Every host full: unavailable under the first full host.
            ('b', _setting(_first(), _second()), (FIRST, SECOND), _never,
             'DEVELOPER_UNAVAILABLE', _position(1)),
            # An uncertain launch on the second host, the first being full.
            ('c', _setting(_first(), _second()), (FIRST,),
             _ProcessTransport(mode='uncertain'), 'DEVELOPER_OUTCOME_UNKNOWN',
             _position(2)),
        )
        for name, setting, full, proc_t, state, expected in cases:
            with self.subTest(name=name):
                run = _Run(self.tmp, name=name, setting=setting,
                           dir_transport=_DirTransport(), process_transport=proc_t)
                self.assertEqual(_run_with_full(run, *full), 1)
                developer = run.developer
                self.assertEqual(developer['state'], state)
                self.assertEqual(developer['run_place'], expected)
                # The existing excerpt line is unchanged: a host run is not
                # named there.
                self.assertTrue(_names_no_place(developer))

    def test_the_mac_is_named_only_once_its_process_started(self):
        # Security v91 F3: a refusal before the Mac process started ran nothing
        # there. Security v94 F1: neither did a failed process creation, which
        # run_route reports as CLAUDE_RUNNER_FAILED without calling on_child.
        # A run whose process started (on_child) names the Mac.
        def refused_before_launch(route, request, *, gate, boundary, snapshot, on_child,
                                 on_launch, max_stdout_bytes, max_stderr_bytes):
            raise RouteError('CLAUDE_DISPATCH_DENIED', blocked_reason='OWNER_DISPATCH_DENIED')

        def process_not_created(route, request, *, gate, boundary, snapshot, on_child,
                                 on_launch, max_stdout_bytes, max_stderr_bytes):
            raise RouteError('CLAUDE_RUNNER_FAILED', facts={'exception_type': 'OSError'})

        requests = []
        local = _local_runner(requests)

        def launched(route, request, *, on_child, **kwargs):
            on_child(4321)
            return local(route, request, **kwargs)

        mac_setting = json.dumps({'route': 'mac'}).encode('utf-8')
        for name, runner, code in (
                ('refused', refused_before_launch, 'CLAUDE_DISPATCH_DENIED'),
                ('not-created', process_not_created, 'CLAUDE_RUNNER_FAILED')):
            with self.subTest(name=name):
                refused = _Run(self.tmp, name=name, setting=mac_setting,
                               route_runner=runner, dir_transport=_never,
                               process_transport=_never)
                self.assertEqual(refused.run(), 1)
                self.assertEqual(refused.developer['error_code'], code)
                self.assertNotIn('run_place', refused.developer)
        ran = _Run(self.tmp, name='launched', setting=mac_setting, route_runner=launched,
                   dir_transport=_never, process_transport=_never)
        # #4597 item 2, piece B: on_child also records the launch. 4321 has no
        # live process behind it, so the start-time and process-group reads are
        # replaced here, and the fake store gets the launch step (it keeps the
        # record as it is).
        launches = []

        def record_claude_launch(task_id, *, assignment_id, pid, start_time, pgid):
            launches.append((pid, start_time, pgid))
            return ran.store.get(task_id)

        ran.store.record_claude_launch = record_claude_launch
        with mock.patch.object(submission_cli.codex_direct_developer, 'process_start_time',
                               return_value='1'), \
                mock.patch.object(submission_cli.os, 'getpgid', return_value=4321):
            self.assertEqual(ran.run(), 0)
        self.assertEqual(launches, [(4321, '1', 4321)])
        self.assertEqual(len(requests), 1)
        self.assertEqual(ran.developer['run_place'], MAC)

    def test_a_refused_setting_sends_the_run_nowhere(self):
        from test_settings_migration import put_old_route
        run = _Run(self.tmp, setting={'route': 'mac'}, route_runner=_never,
                   dir_transport=_never, process_transport=_never)
        put_old_route(run.setting_path.parent, 'claude', _setting(full_to_mac='on'))
        with self.assertRaises(settings_migration.SettingsFilesRetired):
            run.run()
        self.assertIsNone(run.developer)


class HostNameRuleTests(unittest.TestCase):
    def test_an_alias_entry_gives_its_alias(self):
        entries = (_first(), _ssh_entry('buildbox'))
        self.assertEqual(place.host(entries, 1), {'where': 'HOST', 'alias': 'buildbox'})

    def test_an_address_or_any_other_value_gives_the_position_only(self):
        # Documentation addresses (RFC 5737, RFC 3849), a DNS name and a host
        # value with a user or a path, each with the user's SSH settings; a
        # plain label without them; a label equal to the entry's user name.
        user = _host_entry(host='buildbox')['user']
        entries = (
            _ssh_entry('192.0.2.7'), _ssh_entry('2001:db8::7'),
            _ssh_entry('build.example'), _ssh_entry('ops@buildbox'),
            _ssh_entry('/srv/buildbox'), _host_entry(host='buildbox'),
            _ssh_entry(user))
        for index, entry in enumerate(entries):
            with self.subTest(host=entry['host']):
                # Exactly the position: no address, user name or path at all.
                self.assertEqual(place.host(entries, index), _position(index + 1))


def _opencode_result(**changes):
    base = DirectResult(0, None, None, None, 'UNKNOWN', '0' * 64, 1, 'CONFIRMED',
                        'UNKNOWN', 0, 0, '0' * 64)
    return dataclasses.replace(base, **changes)


class OpenCodeRunPlaceTests(unittest.TestCase):
    HOSTS = (_host_entry(host='first-host.example'),
             _ssh_entry('buildbox'),
             _host_entry(host='third-host.example'))

    def test_a_run_on_the_mac_says_the_mac(self):
        self.assertEqual(place.opencode(_opencode_result(), (), 1, returned=True), MAC)
        failed = DirectOpenCodeError('OPENCODE_PROVIDER_FAILED', attempted=True)
        self.assertEqual(place.opencode(failed, (), 1), MAC)
        # A run that fell back from every named host to the Mac.
        fallback = _opencode_result(fallback_reason='HOST_UNREACHABLE')
        self.assertEqual(place.opencode(fallback, self.HOSTS[:1], 2, returned=True), MAC)

    def test_a_run_on_one_named_host(self):
        hosts = self.HOSTS[:1]
        result = _opencode_result(executed_on='HOST', executed_host=hosts[0]['host'],
                                  launch_state=rdr.LAUNCH_STATE_LAUNCHED)
        self.assertEqual(place.opencode(result, hosts, 1), _position(1))

    def test_a_run_on_one_of_several_named_hosts(self):
        for index, expected in ((0, _position(1)),
                                (1, {'where': 'HOST', 'alias': 'buildbox'}),
                                (2, _position(3))):
            with self.subTest(index=index):
                result = _opencode_result(
                    executed_on='HOST', executed_host=self.HOSTS[index]['host'].upper(),
                    launch_state=rdr.LAUNCH_STATE_LAUNCHED)
                self.assertEqual(place.opencode(result, self.HOSTS, index + 1), expected)

    def test_an_unknown_or_unavailable_remote_end_names_its_host(self):
        uncertain = DirectOpenCodeError(
            rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED, attempted=True,
            launch_state=rdr.LAUNCH_STATE_UNCERTAIN, executed_host='buildbox')
        self.assertEqual(place.opencode(uncertain, self.HOSTS, 2),
                         {'where': 'HOST', 'alias': 'buildbox'})
        # A host that refused before starting anything, on the attempt made.
        refused = DirectOpenCodeError(rdr.REMOTE_ACCOUNT_MISSING,
                                      launch_state=rdr.LAUNCH_STATE_NOT_LAUNCHED)
        self.assertEqual(place.opencode(refused, self.HOSTS, 3), _position(3))
        full = DirectOpenCodeError(rdr.REMOTE_HOST_BUSY,
                                   launch_state=rdr.LAUNCH_STATE_NOT_LAUNCHED)
        self.assertEqual(place.opencode(full, self.HOSTS[:1], 1), _position(1))

    def test_the_attempt_count_follows_the_wrapped_check(self):
        counter = place.AttemptCounter()
        check = counter.wrap(lambda: True)
        self.assertEqual((check(), check(), counter.count), (True, True, 2))


def _not_launched(code, **changes):
    return DirectOpenCodeError(code, launch_state=rdr.LAUNCH_STATE_NOT_LAUNCHED, **changes)


class OpenCodeAdapterAttributionTests(unittest.TestCase):
    """Security v91 F1: the real adapter loop names the host its error belongs to.

    Only the adapter's one-host step is replaced: it makes the attempt's own
    pre-start check, as the real one does first, and then ends that host's
    attempt with the given error. No connection or process is made.
    """

    HOSTS = OpenCodeRunPlaceTests.HOSTS

    def _place(self, hosts, outcomes):
        counter = place.AttemptCounter()
        pending = list(outcomes)

        def one_host(*, prelaunch_validate, **kwargs):
            prelaunch_validate()
            raise pending.pop(0)

        # The place is taken inside the handler, as task_submission_cli does:
        # assertRaises drops the caught error's traceback, which raised_in reads.
        found = None
        with tempfile.TemporaryDirectory() as root, \
                mock.patch.object(opencode_direct_developer, '_run_remote', one_host):
            try:
                opencode_direct_developer.run(
                    root=root, read_paths=['notes.txt'], write_paths=['notes.txt'],
                    prompt='Edit notes.txt.', prelaunch_validate=counter.wrap(lambda: True),
                    dispatch_store=object(), dispatch_task_id='task-1',
                    host_entry=hosts[0], more_host_entries=tuple(hosts[1:]),
                    head_sha='0' * 40, ref='task-branch')
            except DirectOpenCodeError as error:
                found = (error.direct_opencode_code, place.opencode(
                    error, hosts, counter.count, counter.raised_in(error, len(hosts))))
        self.assertEqual(pending, [])
        self.assertIsNotNone(found, 'the run call raised no DirectOpenCodeError')
        return found

    def test_every_host_full_names_the_first_full_host(self):
        unreachable = dict(fallback_reason='HOST_UNREACHABLE')
        cases = (
            # Unreachable, then two full hosts: the second host's refusal.
            ((_not_launched('REMOTE_CONNECTION_FAILED', **unreachable),
              _not_launched(rdr.REMOTE_HOST_BUSY), _not_launched(rdr.REMOTE_HOST_HELD)),
             rdr.REMOTE_HOST_BUSY, {'where': 'HOST', 'alias': 'buildbox'}),
            # Full, unreachable, full: the first host's refusal.
            ((_not_launched(rdr.REMOTE_HOST_HELD),
              _not_launched('REMOTE_CONNECTION_FAILED', **unreachable),
              _not_launched(rdr.REMOTE_HOST_BUSY)),
             rdr.REMOTE_HOST_HELD, _position(1)),
        )
        for outcomes, code, expected in cases:
            with self.subTest(code=code):
                self.assertEqual(self._place(self.HOSTS, outcomes), (code, expected))

    def test_a_last_host_refusal_before_its_boundary_names_no_place(self):
        # Security v93 F1: the second host's own check ran, but its gate
        # refused before the remote run was called for it.
        outcomes = (_not_launched(rdr.REMOTE_HOST_BUSY),
                    DirectOpenCodeError('OPENCODE_SOURCE_CHANGED'))
        self.assertEqual(self._place(self.HOSTS[:2], outcomes),
                         ('OPENCODE_SOURCE_CHANGED', None))


class _WrittenRecord:
    """Keeps the Developer record a writer hands to the store's write, after
    the store's own check of the field (task_store._check_developer_run_place).
    """

    def __init__(self):
        self.developer = None
        self.refusal = None

    def compare_and_update(self, task_id, *, expected, developer):
        # A refusal is kept, not raised: the interruption writer would turn
        # it into the original interrupt.
        try:
            task_store._check_developer_run_place(developer)
        except LLMToolError as error:
            self.refusal = getattr(error, 'task_store_error_code', 'REFUSED')
        self.developer = copy.deepcopy(developer)
        return {'developer': self.developer}


class OpenCodeEndWriterTests(unittest.TestCase):
    """Security v92 F1, F2, v93 F1: every end takes the place from the one
    source, and only once the launch boundary was reached.

    The real adapter runs up to its own pre-launch gates; the version probe,
    signal lifecycle, process start and dispatch are replaced where a test
    names it. No connection or process is made.
    """

    HOSTS = OpenCodeRunPlaceTests.HOSTS[:2]

    def _developer(self):
        # A field left from an earlier record is never kept for this run.
        return {'provider_profile': 'opencode', 'run_place': dict(MAC)}

    def test_a_refusal_before_any_attempt_on_the_mac_route_names_no_place(self):
        source = submission_cli._OpenCodeRunPlace(())
        written = _WrittenRecord()
        developer = self._developer()
        with tempfile.TemporaryDirectory() as root:
            try:
                opencode_direct_developer.run(
                    root=root, read_paths=['notes.txt'], write_paths=['notes.txt'],
                    prompt='Edit notes.txt.', prelaunch_validate=source.wrap(lambda: True),
                    dispatch_store=None, dispatch_task_id='task-1')
            except DirectOpenCodeError as error:
                # As the delegate's DirectOpenCodeError writer records it.
                developer.update(state='DEVELOPER_UNAVAILABLE',
                                 error_code=error.direct_opencode_code)
                submission_cli._record_run_place(developer, source.place(error))
                written.compare_and_update('task-1', expected={}, developer=developer)
        self.assertIsNotNone(written.developer, 'the run call raised no DirectOpenCodeError')
        self.assertEqual(written.developer['error_code'], 'WORKER_DISPATCH_CONTEXT_UNAVAILABLE')
        self.assertIsNone(written.refusal)
        self.assertNotIn('run_place', written.developer)

    def _gate_refusal(self, source, **route):
        """Run the real adapter with a pre-launch D6 check that is counted and
        then refuses, as the delegate's DirectOpenCodeError writer records it."""
        def refused_check():
            raise LLMToolError('D6 or Git identity changed before OpenCode launch')

        written = _WrittenRecord()
        developer = self._developer()
        with tempfile.TemporaryDirectory() as root:
            try:
                opencode_direct_developer.run(
                    root=root, read_paths=['notes.txt'], write_paths=['notes.txt'],
                    prompt='Edit notes.txt.', prelaunch_validate=source.wrap(refused_check),
                    dispatch_store=object(), dispatch_task_id='task-1', **route)
            except DirectOpenCodeError as error:
                developer.update(state='DEVELOPER_UNAVAILABLE',
                                 error_code=error.direct_opencode_code)
                submission_cli._record_run_place(developer, source.place(error))
                written.compare_and_update('task-1', expected={}, developer=developer)
        self.assertIsNotNone(written.developer, 'the run call raised no DirectOpenCodeError')
        self.assertEqual(written.developer['error_code'], 'OPENCODE_D6_BINDING_CHANGED')
        self.assertIsNone(written.refusal)
        return written

    def test_a_gate_refusal_before_the_mac_launch_names_no_place(self):
        # Security v93 F1: the Mac run's own pre-launch check ran (one counted
        # attempt) and refused before any process started. No executable is
        # run: its version probe and the signal lifecycle are replaced.
        class _NoLifecycle:
            cleanup_confirmed = True

            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc_info):
                return False

        source = submission_cli._OpenCodeRunPlace(())
        with mock.patch.object(opencode_direct_developer, '_version',
                               return_value='0.0.0'), \
                mock.patch.object(opencode_direct_developer, '_safe_environment',
                                  return_value={}), \
                mock.patch.object(opencode_direct_developer, 'CLIProcessLifecycle',
                                  _NoLifecycle), \
                mock.patch.object(opencode_direct_developer.subprocess, 'Popen',
                                  side_effect=AssertionError('no process may start')):
            written = self._gate_refusal(source, executable='/opt/opencode-test/opencode')
        self.assertNotIn('run_place', written.developer)

    def test_a_gate_refusal_before_a_host_boundary_names_no_place(self):
        # Security v93 F1: the real one-host step refuses at its pre-launch
        # check, before the remote run is called; no connection is made.
        source = submission_cli._OpenCodeRunPlace(self.HOSTS[:1])
        with mock.patch.object(opencode_direct_developer.worker_dispatch,
                               'authorize_dispatch',
                               side_effect=AssertionError('no dispatch past the gate')):
            written = self._gate_refusal(
                source, host_entry=self.HOSTS[0], head_sha='0' * 40, ref='task-branch')
        self.assertNotIn('run_place', written.developer)

    def test_an_interruption_after_the_mac_launch_names_the_mac(self):
        # The adapter's launch callback is the Mac launch boundary; it is
        # called here as the adapter calls it right after the process starts.
        source = submission_cli._OpenCodeRunPlace(())
        source.wrap(lambda: True)()
        launches = []
        source.wrap_launch(lambda *args: launches.append(args))(4321, 'started', 4321)
        self.assertEqual(launches, [(4321, 'started', 4321)])
        written = _WrittenRecord()
        error = KeyboardInterrupt()
        # The delegate's own interruption writer.
        submission_cli._persist_opencode_interruption(
            written, 'task-1', self._developer(), error,
            model=opencode_direct_developer.MODEL, expected_developer={},
            run_place=source.place(error))
        self.assertEqual(written.developer['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertIsNone(written.refusal)
        self.assertEqual(written.developer['run_place'], MAC)


class _InterruptWithFacts(KeyboardInterrupt):
    """An interrupt that carries facts recorded at a host's launch boundary."""

    def __init__(self, **facts):
        super().__init__()
        for name, value in facts.items():
            setattr(self, name, value)


class OpenCodeInterruptedHostTests(unittest.TestCase):
    """Security v93 F1: an interrupted remote run call names a host only from a
    fact recorded at its launch boundary, never from the attempt count alone.

    The real adapter loop runs; only its one-host step is replaced. That step
    makes the attempt's own pre-launch check (so the attempt is counted) and
    then ends the attempt with the given outcome. The interruption is saved
    through the delegate's own interruption writer and the store's check of
    the field. No connection or process is made.
    """

    HOSTS = OpenCodeRunPlaceTests.HOSTS[:2]

    def _interrupted(self, hosts, outcomes):
        source = submission_cli._OpenCodeRunPlace(hosts)
        pending = list(outcomes)

        def one_host(*, prelaunch_validate, **kwargs):
            prelaunch_validate()
            raise pending.pop(0)

        written = _WrittenRecord()
        # A field left from an earlier record is never kept for this run.
        developer = {'provider_profile': 'opencode', 'run_place': dict(MAC)}
        with tempfile.TemporaryDirectory() as root, \
                mock.patch.object(opencode_direct_developer, '_run_remote', one_host):
            try:
                opencode_direct_developer.run(
                    root=root, read_paths=['notes.txt'], write_paths=['notes.txt'],
                    prompt='Edit notes.txt.', prelaunch_validate=source.wrap(lambda: True),
                    dispatch_store=object(), dispatch_task_id='task-1',
                    host_entry=hosts[0], more_host_entries=tuple(hosts[1:]),
                    head_sha='0' * 40, ref='task-branch')
            except KeyboardInterrupt as error:
                # As the delegate's interruption writer records it.
                submission_cli._persist_opencode_interruption(
                    written, 'task-1', developer, error,
                    model=opencode_direct_developer.MODEL, expected_developer={},
                    run_place=source.place(error))
        self.assertEqual(pending, [])
        self.assertIsNotNone(written.developer, 'the run call was not interrupted')
        self.assertEqual(written.developer['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertEqual(written.developer['error_code'], 'OPENCODE_INTERRUPTED')
        # The saved record passes the store's check of the field.
        self.assertIsNone(written.refusal)
        return written.developer

    def test_an_interruption_without_a_boundary_fact_saves_no_place(self):
        cases = (
            # One named host, interrupted in its attempt.
            (self.HOSTS[:1], (KeyboardInterrupt(),)),
            # The first host is full; the second's attempt is interrupted.
            (self.HOSTS, (_not_launched(rdr.REMOTE_HOST_BUSY), KeyboardInterrupt())),
        )
        for hosts, outcomes in cases:
            with self.subTest(hosts=len(hosts)):
                developer = self._interrupted(hosts, outcomes)
                self.assertNotIn('run_place', developer)

    def test_an_interruption_with_a_boundary_fact_saves_that_host(self):
        cases = (
            # The interrupt names the host it was launched on.
            (self.HOSTS, (_not_launched(rdr.REMOTE_HOST_BUSY),
                          _InterruptWithFacts(executed_host='buildbox')),
             {'where': 'HOST', 'alias': 'buildbox'}),
            # The interrupt carries the remote run's own launch state.
            (self.HOSTS[:1],
             (_InterruptWithFacts(launch_state=rdr.LAUNCH_STATE_LAUNCHED),),
             _position(1)),
        )
        for hosts, outcomes, expected in cases:
            with self.subTest(expected=expected):
                developer = self._interrupted(hosts, outcomes)
                self.assertEqual(developer['run_place'], expected)


class OpenCodeStoredPlaceTests(unittest.TestCase):
    """Review v1 F1: the Developer record an OpenCode run with named hosts
    stores, through the delegate's own writer steps (_OpenCodeRunPlace and
    _record_run_place, then the store's check of the field).

    The real adapter loop runs; only its one-host step is replaced. That step
    makes the attempt's own pre-launch check first, as the real remote run
    does (so the attempt is counted), and then returns the given result or
    raises the given error. No connection or process is made.
    """

    HOSTS = OpenCodeRunPlaceTests.HOSTS

    def _stored(self, hosts, outcomes):
        source = submission_cli._OpenCodeRunPlace(hosts)
        pending = list(outcomes)

        def one_host(*, prelaunch_validate, **kwargs):
            prelaunch_validate()
            outcome = pending.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome

        written = _WrittenRecord()
        # A field left from an earlier record is never kept for this run.
        developer = {'provider_profile': 'opencode', 'run_place': dict(MAC)}
        with tempfile.TemporaryDirectory() as root, \
                mock.patch.object(opencode_direct_developer, '_run_remote', one_host):
            try:
                result = opencode_direct_developer.run(
                    root=root, read_paths=['notes.txt'], write_paths=['notes.txt'],
                    prompt='Edit notes.txt.', prelaunch_validate=source.wrap(lambda: True),
                    dispatch_store=object(), dispatch_task_id='task-1',
                    host_entry=hosts[0], more_host_entries=tuple(hosts[1:]),
                    head_sha='0' * 40, ref='task-branch')
            except DirectOpenCodeError as error:
                # As the delegate's DirectOpenCodeError writer records it.
                developer.update(
                    state=('DEVELOPER_OUTCOME_UNKNOWN' if error.attempted
                           else 'DEVELOPER_UNAVAILABLE'),
                    error_code=error.direct_opencode_code)
                submission_cli._record_run_place(developer, source.place(error))
            else:
                # As the delegate's success path records it.
                source.returned(result)
                developer.update(state='DEVELOPER_RESPONDED')
                submission_cli._record_run_place(developer, source.place())
        written.compare_and_update('task-1', expected={}, developer=developer)
        self.assertEqual(pending, [])
        self.assertIsNone(written.refusal)
        return written.developer

    def _ran_on(self, host_value):
        return _opencode_result(executed_on='HOST', executed_host=host_value,
                                launch_state=rdr.LAUNCH_STATE_LAUNCHED)

    def test_a_run_on_one_named_host_stores_its_alias_or_position(self):
        for hosts, expected in (
                (self.HOSTS[:1], _position(1)),
                (self.HOSTS[1:2], {'where': 'HOST', 'alias': 'buildbox'})):
            with self.subTest(host=hosts[0]['host']):
                developer = self._stored(hosts, (self._ran_on(hosts[0]['host']),))
                self.assertEqual(developer['state'], 'DEVELOPER_RESPONDED')
                self.assertEqual(developer['run_place'], expected)

    def test_a_run_on_one_of_several_hosts_stores_that_host(self):
        full = _not_launched(rdr.REMOTE_HOST_BUSY)
        cases = (
            # The first host is full; the second (an alias entry) runs it.
            ((full, self._ran_on('buildbox')),
             {'where': 'HOST', 'alias': 'buildbox'}),
            # The first two are full; the third (an address-like name) runs it.
            ((_not_launched(rdr.REMOTE_HOST_BUSY), _not_launched(rdr.REMOTE_HOST_HELD),
              self._ran_on('third-host.example')), _position(3)),
        )
        for outcomes, expected in cases:
            with self.subTest(expected=expected):
                developer = self._stored(self.HOSTS, outcomes)
                self.assertEqual(developer['state'], 'DEVELOPER_RESPONDED')
                self.assertEqual(developer['run_place'], expected)

    def test_an_unavailable_remote_end_stores_the_host_it_was_sent_to(self):
        cases = (
            # One named host, full: nothing started there.
            (self.HOSTS[:1], (_not_launched(rdr.REMOTE_HOST_BUSY),),
             rdr.REMOTE_HOST_BUSY, _position(1)),
            # Several: the first is full, the second refuses before starting.
            (self.HOSTS, (_not_launched(rdr.REMOTE_HOST_BUSY),
                          _not_launched(rdr.REMOTE_ACCOUNT_MISSING)),
             rdr.REMOTE_ACCOUNT_MISSING, {'where': 'HOST', 'alias': 'buildbox'}),
        )
        for hosts, outcomes, code, expected in cases:
            with self.subTest(code=code):
                developer = self._stored(hosts, outcomes)
                self.assertEqual(developer['state'], 'DEVELOPER_UNAVAILABLE')
                self.assertEqual(developer['error_code'], code)
                self.assertEqual(developer['run_place'], expected)

    def test_an_unknown_remote_end_stores_the_host_it_was_sent_to(self):
        def uncertain(host_value):
            return DirectOpenCodeError(
                rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED, attempted=True,
                launch_state=rdr.LAUNCH_STATE_UNCERTAIN, executed_host=host_value)

        cases = (
            # One named host.
            (self.HOSTS[:1], (uncertain('first-host.example'),), _position(1)),
            # Several: the first is full, the second's outcome is unknown.
            (self.HOSTS, (_not_launched(rdr.REMOTE_HOST_BUSY), uncertain('buildbox')),
             {'where': 'HOST', 'alias': 'buildbox'}),
        )
        for hosts, outcomes, expected in cases:
            with self.subTest(hosts=len(hosts)):
                developer = self._stored(hosts, outcomes)
                self.assertEqual(developer['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
                self.assertEqual(developer['error_code'],
                                 rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED)
                self.assertEqual(developer['run_place'], expected)


class LocalRouteRunPlaceTests(unittest.TestCase):
    """A Codex, AGY or home LLM record says the local machine once the route's
    program was started, however the run ended, and has no place before that.
    """

    @contextlib.contextmanager
    def _fixture(self, case):
        # Each run's fixture is undone before the next one starts. The trust
        # fixture those modules use is already this module's own.
        fixture = case()
        try:
            fixture.setUp()
            yield fixture
        finally:
            fixture.doCleanups()

    def _check(self, developer, state, code, expected):
        self.assertEqual((developer['state'], developer['error_code']), (state, code))
        self.assertEqual(developer.get('run_place'), expected)
        self.assertEqual('run_place' in developer, expected is not None)

    def _codex(self, **changes):
        with self._fixture(codex_fakes.CodexDelegateTests) as case:
            task = case._task()
            with contextlib.redirect_stdout(io.StringIO()):
                try:
                    case._dispatch(task, **changes)
                except KeyboardInterrupt:
                    pass
            return case.store.get(task['task_id'])['developer']

    def test_codex(self):
        def after_start(error):
            def run(**kwargs):
                kwargs['launch_callback'](os.getpid(), '1', os.getpgid(0))
                raise error
            return run

        failed = codex_direct_developer.DirectCodexError
        for name, changes, state, code, expected in (
                ('result', {}, 'DEVELOPER_RESPONDED', None, MAC),
                ('rejected output', {'empty_diff': True}, 'DEVELOPER_OUTPUT_REJECTED',
                 'DEVELOPER_OUTPUT_INVALID_ENVELOPE', MAC),
                ('failed', {'codex_error': after_start(
                    failed('CODEX_EXIT_NONZERO', attempted=True))},
                 'DEVELOPER_OUTCOME_UNKNOWN', 'CODEX_EXIT_NONZERO', MAC),
                ('interrupted', {'codex_error': after_start(KeyboardInterrupt())},
                 'DEVELOPER_OUTCOME_UNKNOWN', 'CODEX_INTERRUPTED', MAC),
                ('refused', {'codex_error': failed('CODEX_D6_BINDING_CHANGED')},
                 'DEVELOPER_UNAVAILABLE', 'CODEX_D6_BINDING_CHANGED', None)):
            with self.subTest(name=name):
                self._check(self._codex(**changes), state, code, expected)

    def _agy(self, runner):
        with self._fixture(agy_fakes.AgyRetryStartTests) as case:
            case.store.record_agy_launch = lambda task_id, **facts: case.store.get(task_id)
            task = case.store.add(agy_fakes.task_record())
            submission_cli.run_task_agy_delegate(
                case.agy_args(task['task_id']), store=case.store, route_runner=runner)
            return case.store.get(task['task_id'])['developer']

    def test_agy(self):
        def launched(code, *, child):
            def run(route, request, *, gate, on_launch, on_child, **kwargs):
                gate()
                on_launch()
                if child:
                    on_child(os.getpid())
                raise RouteError(code)
            return run

        for name, runner, state, code, expected in (
                ('result', agy_fakes.AgyRunner(), 'DEVELOPER_RESPONDED', None, MAC),
                ('failed', launched('AGY_TIMEOUT', child=True), 'BLOCKED', 'AGY_TIMEOUT', MAC),
                ('refused', agy_fakes.AgyRunner(error='AGY_CONFIG_INVALID'), 'BLOCKED',
                 'AGY_CONFIG_INVALID', None),
                # The last step before the start ran, but no process was made.
                ('not created', launched('AGY_RUNNER_FAILED', child=False), 'BLOCKED',
                 'AGY_RUNNER_FAILED', None)):
            with self.subTest(name=name):
                self._check(self._agy(runner), state, code, expected)

    def _gw_agent(self, **changes):
        with self._fixture(gw_fakes.GwAgentRealStoreTests) as case:
            return case._delegate('gw-agent-run-place.md', **changes)[1]['developer']

    def test_gw_agent(self):
        denied = mock.Mock(side_effect=worker_dispatch.WorkerDispatchDenied('OWNER_PAUSED'))
        self._check(self._gw_agent(), 'DEVELOPER_RESPONDED', None, MAC)
        # A refusal without process facts, after the gateway's program ran.
        with mock.patch.object(submission_cli.GwAgentRoute, 'collect',
                               side_effect=RouteError('GW_AGENT_COLLECT_FAILED')):
            self._check(self._gw_agent(), 'DEVELOPER_UNAVAILABLE',
                        'DEVELOPER_GW_AGENT_COLLECT_FAILED', MAC)
        self._check(self._gw_agent(authorize=denied), 'DEVELOPER_UNAVAILABLE',
                    'DEVELOPER_OWNER_PAUSED', None)

        # The last step before the start ran, but no process was made.
        def not_created(*args, **kwargs):
            raise OSError('no process')
        with mock.patch.object(submission_cli, '_gw_agent_invocation_runner',
                               return_value=not_created):
            self._check(self._gw_agent(), 'DEVELOPER_UNAVAILABLE',
                        'DEVELOPER_GW_AGENT_RUNNER_FAILED', None)

    def test_a_recovered_dead_run_says_the_mac_for_a_local_route_only(self):
        # The saved child launch facts prove the start; a Claude or OpenCode
        # recovery record stays as it was.
        for profile, expected in (('agy', MAC), ('claude', None), ('opencode', None)):
            with self.subTest(profile=profile):
                task = {'developer': {'provider_profile': profile,
                                      'state': 'DEVELOPER_DISPATCHING', 'error_code': None}}
                store = mock.Mock()
                store.get.return_value = task
                with mock.patch.object(submission_cli, '_direct_recovery_binding'), \
                        mock.patch.object(submission_cli, '_direct_child_liveness',
                                          return_value='DEAD'), \
                        self.assertRaisesRegex(LLMToolError, 'DIRECT_CHILD_OUTCOME_UNKNOWN'):
                    submission_cli._recover_direct_child_dispatch(
                        mock.Mock(), task, task['developer'], store,
                        expected_agent=submission_cli._DIRECT_RECOVERY_AGENTS[profile])
                self._check(store.compare_and_update.call_args.kwargs['developer'],
                            'DEVELOPER_OUTCOME_UNKNOWN', 'DIRECT_CHILD_NOT_RUNNING', expected)

    def test_every_gw_agent_failure_record_keeps_the_place(self):
        # The writer starts from the saved record and falls back to barer ones
        # when the store refuses a write; the last one, without the usage, too.
        saved = {'provider_profile': 'gw-agent', 'state': 'DEVELOPER_DISPATCHING',
                 'model': 'gw', 'usage': None, 'execution': None}
        tried = []

        class Store:
            def get(self, task_id):
                return {'developer': tried[-1] if tried[-1]['usage'] is None else saved}

            def compare_and_update(self, task_id, *, expected, developer):
                tried.append(developer)
                raise LLMToolError('refused')

        with mock.patch.object(submission_cli.worker_availability, 'record_gw_agent_failure'), \
                mock.patch.object(submission_cli, '_task_view', return_value={}), \
                contextlib.redirect_stdout(io.StringIO()):
            submission_cli._persist_gw_agent_failure(
                Store(), {'task_id': 'task-1'}, dict(saved), saved, 'DEVELOPER_FAILED',
                usage={'prompt_tokens': 1, 'completion_tokens': 1, 'total_tokens': 2},
                budget=True, run_place=dict(MAC))
        self.assertGreater(len(tried), 1)
        self.assertEqual([record['run_place'] for record in tried], [MAC] * len(tried))


class StoreFieldTests(unittest.TestCase):
    def _developer(self, **changes):
        developer = {'provider_profile': 'claude'}
        developer.update(changes)
        return developer

    def test_the_store_accepts_each_form_and_a_record_without_it(self):
        task_store._check_developer_run_place(self._developer())
        for value in (MAC, _position(1), {'where': 'HOST', 'alias': 'buildbox'}):
            for profile in ('claude', 'opencode'):
                with self.subTest(value=value, profile=profile):
                    task_store._check_developer_run_place(
                        self._developer(provider_profile=profile, run_place=value))
        for profile in ('codex', 'agy', 'gw-agent'):
            with self.subTest(profile=profile):
                task_store._check_developer_run_place(self._developer(provider_profile=profile))
                task_store._check_developer_run_place(
                    self._developer(provider_profile=profile, run_place=MAC))
        self.assertIn('run_place', task_store._DEVELOPER_OPTIONAL_FIELDS)

    def test_the_store_refuses_any_other_form_with_a_fixed_code(self):
        bad = (None, 'MAC', {}, {'where': 'mac'}, {'where': 'MAC', 'position': 1},
               {'where': 'HOST'}, {'where': 'HOST', 'position': 0},
               {'where': 'HOST', 'position': True}, {'where': 'HOST', 'position': '1'},
               {'where': 'HOST', 'alias': '192.0.2.7'},
               {'where': 'HOST', 'alias': 'build.example'},
               {'where': 'HOST', 'alias': 'user@buildbox'},
               {'where': 'HOST', 'alias': '/srv/build'},
               {'where': 'HOST', 'alias': 'buildbox', 'position': 1})
        cases = [self._developer(run_place=value) for value in bad]
        cases.append(self._developer(provider_profile='company-gw', run_place=MAC))
        # A Codex, AGY or home LLM run never goes to a host.
        cases.extend(self._developer(provider_profile=profile, run_place=value)
                     for profile in ('codex', 'agy', 'gw-agent')
                     for value in (_position(1), {'where': 'HOST', 'alias': 'buildbox'}))
        for developer in cases:
            with self.subTest(developer=developer):
                with self.assertRaises(LLMToolError) as caught:
                    task_store._check_developer_run_place(developer)
                self.assertEqual(caught.exception.task_store_error_code,
                                 'DEVELOPER_RUN_PLACE_INVALID')


if __name__ == '__main__':
    unittest.main()
