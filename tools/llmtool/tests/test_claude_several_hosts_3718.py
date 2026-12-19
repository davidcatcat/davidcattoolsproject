"""#3718 with #4028 and #3987: the Claude Developer route setting may name
several hosts in order and may let a run go to the Mac when no named host has
a free place.

No SSH, network, host access or Claude process: every host call goes through
the injected transports of test_remote_claude_route_wiring_3718, a full host is
a real host lock and a held host a real hold record in the temporary lock
directory, and a Mac run is the injected route runner. Fixed, non-secret values only (Owner #763 A).
"""

from __future__ import annotations

import contextlib
import json
from types import SimpleNamespace
import unittest
from unittest import mock

from test_settings_migration import write_routes
from llmtool import doctor
from llmtool import remote_developer_run as rdr
from llmtool import remote_route_setting as rrs
from llmtool.developer_routes import claude as claude_route

from test_remote_claude_route_wiring_3718 import (
    LOCAL_EXECUTABLE, REMOTE_EXECUTABLE, _DirTransport,
    _ProcessTransport, _Run, _TmpCase, _host_entry, _local_runner, _never,
    setUpModule, tearDownModule)

FIRST = 'first-host.example'
SECOND = 'second-host.example'
SECOND_EXECUTABLE = '/opt/second/bin/claude'
PLACE = 'llmtool run host: '
MAC_LINE = PLACE + 'the Mac (no named host had a free place)'

__all__ = ('setUpModule', 'tearDownModule')


def _first():
    return _host_entry(host=FIRST)


def _second():
    return _host_entry(host=SECOND, executable=SECOND_EXECUTABLE)


def _setting(*entries, full_to_mac=None):
    value = {'route': 'remote', 'host_entries': list(entries)}
    if full_to_mac is not None:
        value['full_to_mac'] = full_to_mac
    return json.dumps(value).encode('utf-8')


@contextlib.contextmanager
def _full(*hosts):
    """Take each host's one place, as another run of this controller does."""
    taken = []
    try:
        for host in hosts:
            fd = rdr._acquire_host_gate(host, shared=False)
            if fd is None:
                raise AssertionError('the host place could not be taken')
            taken.append((host, fd))
        yield
    finally:
        for host, fd in taken:
            rdr._release_host_gate(host, fd, shared=False)


@contextlib.contextmanager
def _held(*hosts):
    """Record a hold on each host that this run cannot free (no launch record),
    as an earlier run with an unconfirmed cleanup leaves one."""
    try:
        for host in hosts:
            rdr._persist_host_hold(host.casefold(), {})
        yield
    finally:
        for host in hosts:
            rdr._clear_host_hold(host.casefold())


def _run_with_full(run, *hosts, held=False):
    with run.active(), (_held if held else _full)(*hosts):
        return run.delegate()


def _first_line(developer):
    excerpt = developer.get('stderr_excerpt')
    return excerpt.split('\n', 1)[0] if type(excerpt) is str else None


def _names_no_place(developer):
    return (_first_line(developer) or '')[:len(PLACE)] != PLACE


class SelectionTests(_TmpCase):
    def _select(self, setting):
        path = self.tmp / 'deployment.json'
        write_routes(self.tmp, claude=setting)
        return claude_route.select_claude_hosts(path)

    def test_the_several_host_form_and_the_value_are_read_in_order(self):
        for word, on in (('on', True), ('off', False), (None, False)):
            with self.subTest(full_to_mac=word):
                self.assertEqual(
                    self._select(_setting(_first(), _second(), full_to_mac=word)),
                    (claude_route.CLAUDE_ROUTE_REMOTE, (_first(), _second()), None, on))
        # One host without the value: the same one host as on main.
        self.assertEqual(
            self._select(json.dumps({'route': 'remote', 'host_entry': _first()}).encode()),
            (claude_route.CLAUDE_ROUTE_REMOTE, (_first(),), None, False))


class HostOrderTests(_TmpCase):
    def test_a_run_goes_to_the_first_host_with_a_free_place(self):
        for name, full, executable in (('a', (), REMOTE_EXECUTABLE),
                                       ('b', (FIRST,), SECOND_EXECUTABLE)):
            with self.subTest(full=full):
                dir_t, proc_t = _DirTransport(), _ProcessTransport()
                run = _Run(self.tmp, name=name, setting=_setting(_first(), _second()),
                           dir_transport=dir_t, process_transport=proc_t)
                self.assertEqual(_run_with_full(run, *full), 0)
                self.assertEqual([payload['executable'] for payload in proc_t.runs],
                                 [executable])
                self.assertEqual(dir_t.ops, ['prepare', 'collect', 'remove'])
                developer = run.developer
                self.assertEqual(developer['state'], 'DEVELOPER_RESPONDED')
                # A run on a named host is not named in the result.
                self.assertTrue(_names_no_place(developer))
                self.assertNotIn(mock.call('claude'), run.which.call_args_list)

    def test_one_host_without_the_value_records_as_before(self):
        setting = json.dumps({'route': 'remote', 'host_entry': _first()}).encode('utf-8')
        run = _Run(self.tmp, setting=setting, dir_transport=_DirTransport(),
                   process_transport=_ProcessTransport())
        self.assertEqual(run.run(), 0)
        self.assertEqual(run.developer['state'], 'DEVELOPER_RESPONDED')
        self.assertTrue(_names_no_place(run.developer))


class NoFreePlaceTests(_TmpCase):
    def test_with_the_value_on_the_mac_takes_the_run_when_hosts_are_full_or_held(self):
        for name, held in (('a', False), ('b', True)):
            with self.subTest(held=held):
                requests = []
                proc_t = _ProcessTransport()
                dir_t = _DirTransport()
                run = _Run(self.tmp, name=name,
                           setting=_setting(_first(), _second(), full_to_mac='on'),
                           route_runner=_local_runner(requests), dir_transport=dir_t,
                           process_transport=proc_t)
                self.assertEqual(_run_with_full(run, FIRST, SECOND, held=held), 0)
                # Nothing was started for this run on any host.
                self.assertEqual((dir_t.ops, proc_t.runs), ([], []))
                self.assertEqual(len(requests), 1)
                request, kwargs = requests[0]
                self.assertEqual(request['executable'], LOCAL_EXECUTABLE)
                self.assertEqual(type(kwargs['boundary']).__name__, 'GatedBoundary')
                self.assertNotIn('runner', kwargs)
                run.for_platform.assert_called_once_with(denied_dirs=['.claude'],
                                                         allow_claude_tmp=True)
                developer = run.developer
                self.assertEqual(developer['state'], 'DEVELOPER_RESPONDED')
                self.assertEqual(_first_line(developer), MAC_LINE)

    def test_with_the_value_off_or_absent_the_run_ends_as_on_main(self):
        for name, word in (('a', 'off'), ('b', None)):
            with self.subTest(full_to_mac=word):
                run = _Run(self.tmp, name=name,
                           setting=_setting(_first(), _second(), full_to_mac=word),
                           route_runner=_never, dir_transport=_never,
                           process_transport=_never)
                self.assertEqual(_run_with_full(run, FIRST, SECOND), 1)
                developer = run.developer
                self.assertEqual(developer['state'], 'DEVELOPER_UNAVAILABLE')
                self.assertEqual(developer['error_code'], rdr.REMOTE_HOST_BUSY)
                self.assertNotIn('stderr_excerpt', developer)
                self.assertNotIn(mock.call('claude'), run.which.call_args_list)
                run.for_platform.assert_not_called()


class UncertainOutcomeTests(_TmpCase):
    def test_an_uncertain_first_host_leads_to_no_other_host_and_no_mac(self):
        proc_t = _ProcessTransport(mode='uncertain')
        run = _Run(self.tmp, setting=_setting(_first(), _second(), full_to_mac='on'),
                   dir_transport=_DirTransport(), process_transport=proc_t)
        self.assertEqual(run.run(), 1)
        self.assertEqual([payload['executable'] for payload in proc_t.runs],
                         [REMOTE_EXECUTABLE])
        developer = run.developer
        self.assertEqual(developer['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertEqual(developer['error_code'], rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED)
        self.assertTrue(_names_no_place(developer))
        self.assertNotIn(mock.call('claude'), run.which.call_args_list)
        run.for_platform.assert_not_called()


class RefusedSettingTests(_TmpCase):
    def test_a_refused_setting_starts_the_run_nowhere(self):
        cases = (
            ('a', _setting(_first(), _host_entry(host=SECOND, user='root'), full_to_mac='on'),
             rrs.ROUTE_SETTING_HOST_ENTRY_INVALID),
            ('b', _setting(_first(), _host_entry(host=FIRST.upper()), full_to_mac='on'),
             rrs.ROUTE_SETTING_HOST_REPEATED),
            ('c', _setting(full_to_mac='on'), rrs.ROUTE_SETTING_SHAPE_INVALID),
            ('d', _setting(_first(), _second(), full_to_mac='yes'),
             rrs.ROUTE_SETTING_SHAPE_INVALID),
        )
        for name, setting, code in cases:
            with self.subTest(code=code, name=name):
                run = _Run(self.tmp, name=name, setting=setting, route_runner=_never,
                           dir_transport=_never, process_transport=_never)
                self.assertEqual(run.run(), 1)
                developer = run.developer
                self.assertEqual(developer['state'], 'DEVELOPER_UNAVAILABLE')
                self.assertEqual(developer['error_code'], code)
                self.assertIsNone(developer['execution'])
                self.assertNotIn(mock.call('claude'), run.which.call_args_list)
                run.for_platform.assert_not_called()


class DoctorTests(_TmpCase):
    def test_the_doctor_reports_each_named_host(self):
        path = self.tmp / 'deployment.json'
        write_routes(self.tmp, claude=_setting(_first(), _second(), full_to_mac='on'))
        absent = json.dumps({'v': 1, 'present': False, 'version': None,
                             'status_exit': None, 'logged_in': None}).encode('utf-8')
        replies = [SimpleNamespace(returncode=0, stdout=absent),
                   SimpleNamespace(returncode=255, stdout=b'')]
        calls = []

        def transport(argv, script, timeout):
            calls.append(argv)
            return replies[len(calls) - 1]
        line = doctor.remote_claude_line(path, transport=transport,
                                         account_resolver=lambda: 'acct-alpha')
        self.assertEqual(len(calls), 2)
        self.assertEqual(line.split('\n'), [
            doctor._remote_line(doctor.REMOTE_CLI_ABSENT, present='absent') +
            ' host=' + FIRST,
            doctor._remote_line(doctor.REMOTE_HOST_UNAVAILABLE) + ' host=' + SECOND])


if __name__ == '__main__':
    unittest.main()
