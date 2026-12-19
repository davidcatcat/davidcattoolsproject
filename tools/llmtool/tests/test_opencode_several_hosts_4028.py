"""#4028: the OpenCode route setting may name several hosts in order.

No SSH, network, host access or OpenCode process: a full host is a real place
lock in a temporary lock directory, every other host answer is a fixed remote
run result, and reaching the Mac run is seen at its first step. Fixed,
non-secret values only (Owner #763 A).
"""

from __future__ import annotations

import dataclasses
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from llmtool import opencode_direct_developer as odd
from llmtool import remote_developer_run as rdr
from llmtool import remote_route_setting as rrs
from llmtool import task_submission_cli as submission_cli
from llmtool.developer_routes import claude as claude_route

from test_opencode_remote_route_3987 import _Dispatch
from test_opencode_route_wiring import _result

_FIRST = 'first-host.example'
_SECOND = 'second-host.example'
_UNREACHABLE = {'ok': False, 'code': 'CONNECTION_FAILED', 'launch_state': 'NOT_LAUNCHED'}
_DONE = {
    'ok': True, 'code': rdr.REMOTE_RUN_ACCEPTED, 'launch_state': 'LAUNCHED',
    'result': {'exit_code': 0, 'session_id': 'ses_Abc123', 'text': 'Done.'},
}


def _entry(host, **overrides):
    return {
        'host': host, 'user': 'runner', 'repo_path': '/srv/repo',
        'executable': '/usr/local/bin/opencode',
        'config_dirs': {'acct-alpha': '/srv/claude/alpha'},
        'opencode_data_dir': '/srv/opencode', **overrides,
    }


def _several(*entries):
    return {'route': 'remote', 'host_entries': list(entries)}


class _TempCase(unittest.TestCase):
    def setUp(self):
        handle = tempfile.TemporaryDirectory()
        self.addCleanup(handle.cleanup)
        self.tmp = Path(handle.name).resolve()


class SettingTests(_TempCase):
    def _write(self, value):
        from test_settings_migration import write_routes
        write_routes(self.tmp, opencode=value)
        return self.tmp / 'deployment.json'

    def _refusal(self, value):
        route, entry, code = submission_cli.select_opencode_route(self._write(value))
        self.assertEqual((route, entry), (submission_cli.OPENCODE_ROUTE_REFUSED, None))
        return code

    def test_two_hosts_are_accepted_in_order(self):
        entries = [_entry(_FIRST), _entry(_SECOND, places=2)]
        self.assertEqual(
            submission_cli.select_opencode_route(self._write(_several(*entries))),
            (submission_cli.OPENCODE_ROUTE_REMOTE, entries, None))

    def test_one_bad_entry_refuses_the_whole_setting(self):
        good = _entry(_FIRST)
        for bad in (_entry(_SECOND, user='root'), _entry(_SECOND, places=0), None):
            for entries in ((good, bad), (bad, good)):
                with self.subTest(entries=entries):
                    self.assertEqual(self._refusal(_several(*entries)),
                                     rrs.ROUTE_SETTING_HOST_ENTRY_INVALID)

    def test_a_malformed_list_is_refused(self):
        for value in (_several(), {'route': 'remote', 'host_entries': _entry(_FIRST)},
                      {**_several(_entry(_FIRST)), 'host_entry': _entry(_SECOND)}):
            with self.subTest(value=value):
                self.assertEqual(self._refusal(value), rrs.ROUTE_SETTING_SHAPE_INVALID)

    def test_the_same_host_named_twice_is_refused(self):
        self.assertEqual(
            self._refusal(_several(_entry(_FIRST), _entry(_FIRST.upper(), user='other'))),
            rrs.ROUTE_SETTING_HOST_REPEATED)

    def test_the_claude_route_still_refuses_several_hosts(self):
        from test_settings_migration import write_routes
        write_routes(self.tmp, claude=_several(_entry(_FIRST), _entry(_SECOND)))
        path = self.tmp / 'deployment.json'
        self.assertEqual(claude_route.select_claude_route(path),
                         (claude_route.CLAUDE_ROUTE_REFUSED, None,
                          rrs.ROUTE_SETTING_SHAPE_INVALID))


class _RunCase(_TempCase):
    """opencode_direct_developer.run with two named hosts."""

    def setUp(self):
        super().setUp()
        self.root = self.tmp / 'd6'
        self.root.mkdir()
        (self.root / 'src.py').write_text('VALUE = 1\n', encoding='utf-8')
        self.calls = []
        self.answers = {}
        self.spawn = Mock()
        self.transport = Mock(side_effect=AssertionError('no host call is allowed here'))
        self.real_run = rdr.run_remote_developer
        for item in (
                patch.object(rdr, '_lock_dir', return_value=self.tmp / 'locks'),
                patch.object(rdr, 'run_remote_developer', side_effect=self._remote),
                # The first step of a Mac run.
                patch.object(odd, '_version',
                             side_effect=odd.DirectOpenCodeError('MAC_REACHED'))):
            item.start()
            self.addCleanup(item.stop)
        item = patch.object(odd.worker_dispatch, 'authorize_dispatch')
        self.authorize = item.start()
        self.addCleanup(item.stop)

    def _remote(self, **kwargs):
        host = kwargs['host_entry']['host']
        self.calls.append(host)
        if host in self.answers:
            return self.answers[host]
        return self.real_run(**kwargs)

    def _fill(self, host):
        """Take the host's one place, as another run of this controller does."""
        fd = rdr._acquire_host_gate(host, shared=False)
        self.assertIsNotNone(fd)
        self.addCleanup(rdr._release_host_gate, host, fd, shared=False)

    def _run(self, **more):
        return odd.run(**{**dict(
            root=self.root, read_paths=['src.py'], write_paths=['src.py'],
            prompt='Update the sample value.', prelaunch_validate=lambda: True,
            dispatch_store=object(), dispatch_task_id='a' * 32,
            spawn_authorization=self.spawn, executable='/usr/local/bin/opencode',
            host_entry=_entry(_FIRST), more_host_entries=(_entry(_SECOND),),
            head_sha='d' * 40, ref='refs/heads/task-4028',
            dir_transport=self.transport, process_transport=self.transport), **more})

    def _assert_error(self, code, calls, **more):
        with self.assertRaises(odd.DirectOpenCodeError) as caught:
            self._run(**more)
        self.assertEqual(caught.exception.direct_opencode_code, code)
        self.assertEqual(self.calls, calls)
        return caught.exception


class RunTests(_RunCase):
    def _assert_second_ran(self):
        result = self._run()
        self.assertEqual((result.executed_on, result.executed_host), ('HOST', _SECOND))
        self.assertEqual(self.calls, [_FIRST, _SECOND])
        # Both attempts are one authorized run.
        self.authorize.assert_called_once()
        self.spawn.assert_called_once()

    def test_a_full_first_host_sends_the_run_to_the_second(self):
        self._fill(_FIRST)
        self.answers[_SECOND] = _DONE
        self._assert_second_ran()
        self.transport.assert_not_called()

    def test_every_host_full_is_refused_as_one_full_host_is(self):
        self._fill(_FIRST)
        self._fill(_SECOND)
        error = self._assert_error(rdr.REMOTE_HOST_BUSY, [_FIRST, _SECOND])
        self.assertFalse(error.attempted)
        self.assertIsNone(error.executed_host)
        self.transport.assert_not_called()

    def test_an_unreachable_first_host_sends_the_run_to_the_second(self):
        self.answers = {_FIRST: _UNREACHABLE, _SECOND: _DONE}
        self._assert_second_ran()

    def test_every_host_unreachable_goes_back_to_the_mac(self):
        self.answers = {_FIRST: _UNREACHABLE, _SECOND: _UNREACHABLE}
        self._assert_error('MAC_REACHED', [_FIRST, _SECOND])
        self.authorize.assert_called_once()

    def test_one_unreachable_and_one_full_host_never_go_to_the_mac(self):
        for full, unreachable in ((_FIRST, _SECOND), (_SECOND, _FIRST)):
            with self.subTest(full=full):
                self.calls.clear()
                self.answers = {
                    unreachable: _UNREACHABLE,
                    full: {'ok': False, 'code': rdr.REMOTE_HOST_BUSY,
                           'launch_state': 'NOT_LAUNCHED'}}
                self._assert_error(rdr.REMOTE_HOST_BUSY, [_FIRST, _SECOND])

    def test_a_launch_that_may_have_happened_ends_the_run_there(self):
        for code in ('CONNECTION_FAILED', rdr.REMOTE_HOST_BUSY):
            for state in ('UNCERTAIN', 'LAUNCHED'):
                with self.subTest(code=code, state=state):
                    self.calls.clear()
                    self.answers = {
                        _FIRST: {'ok': False, 'code': code, 'launch_state': state},
                        _SECOND: _DONE}
                    error = self._assert_error(code, [_FIRST])
                    self.assertTrue(error.attempted)
                    self.assertEqual(error.executed_host, _FIRST)


class RecordTests(_TempCase):
    """The delegate hands over every host, and the Task names the one that ran."""

    def _dispatch(self, outcome):
        entries = [_entry(_FIRST), _entry(_SECOND)]
        run = _Dispatch(self.tmp, setting=json.dumps(_several(*entries)).encode('utf-8'),
                        outcome=outcome)
        status = run.dispatch()
        self.assertEqual(run.runs[0]['host_entry'], entries[0])
        self.assertEqual(run.runs[0]['more_host_entries'], (entries[1],))
        return status, run.store.task['developer']

    def test_a_responded_run_names_its_host_above_the_cli_stderr(self):
        status, developer = self._dispatch(dataclasses.replace(
            _result(), executed_on='HOST', executed_host=_SECOND,
            stderr_excerpt='warn: provider slow'))
        self.assertEqual((status, developer['state']), (0, 'DEVELOPER_RESPONDED'))
        self.assertEqual(developer['stderr_excerpt'],
                         f'llmtool run host: {_SECOND}\nwarn: provider slow')

    def test_an_uncertain_run_names_its_host(self):
        status, developer = self._dispatch(odd.DirectOpenCodeError(
            'REMOTE_PROCESS_CLEANUP_UNCONFIRMED', attempted=True,
            launch_state='UNCERTAIN', executed_host=_FIRST))
        self.assertEqual((status, developer['state']), (1, 'DEVELOPER_OUTCOME_UNKNOWN'))
        self.assertEqual(developer['stderr_excerpt'], f'llmtool run host: {_FIRST}')


if __name__ == '__main__':
    unittest.main()
