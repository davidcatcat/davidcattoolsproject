"""#4128: an interrupted OpenCode remote run names its host from the launch boundary.

The real OpenCode adapter, remote step and prepared executor run; only the
remote run call is replaced by a stand-in that raises the caller-side
interruption after the launch boundary. No SSH, network or process is made.
Fixed, non-secret values only (Owner #763 A).
"""

from __future__ import annotations

import copy
import tempfile
import unittest
from unittest import mock

from llmtool import opencode_direct_developer
from llmtool import place_run
from llmtool import remote_developer_run as rdr
from llmtool import task_store
from llmtool import task_submission_cli as submission_cli
from llmtool.errors import LLMToolError
from llmtool.providers.cli_lifecycle import CLIHostTermination

MAC = {'where': 'MAC'}


def _host_entry(host, *, ssh_config=False):
    entry = {
        'host': host,
        'user': 'runner',
        'repo_path': '/srv/repo',
        'executable': '/usr/local/bin/opencode',
        'config_dirs': {'acct-alpha': '/srv/claude/alpha'},
        'opencode_data_dir': '/srv/opencode',
    }
    if ssh_config:
        entry['ssh_config'] = True
    return entry


HOSTS = (
    _host_entry('first-host.example'),
    _host_entry('buildbox', ssh_config=True),
)


class _Store:
    def get(self, task_id):
        return {'task_id': task_id, 'run_id': 'b' * 32}


class _WrittenRecord:
    """Keeps the Developer record after the store's own check of the field."""

    def __init__(self):
        self.developer = None
        self.refusal = None

    def compare_and_update(self, task_id, *, expected, developer):
        try:
            task_store._check_developer_run_place(developer)
        except LLMToolError as error:
            self.refusal = getattr(error, 'task_store_error_code', 'REFUSED')
        self.developer = copy.deepcopy(developer)
        return {'developer': self.developer}


class OpenCodeInterruptedRemoteTests(unittest.TestCase):
    def _run(self, hosts, outcomes, *, prelaunch=None, expect_clean=1):
        source = submission_cli._OpenCodeRunPlace(hosts)
        pending = list(outcomes)
        calls = {'remote': 0, 'clean': 0}
        original_clean = place_run.PreparedExecutor.clean

        def remote_call(**kwargs):
            del kwargs
            calls['remote'] += 1
            outcome = pending.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome

        def counting_clean(executor, run):
            calls['clean'] += 1
            return original_clean(executor, run)

        check = prelaunch if prelaunch is not None else (lambda: True)
        written = _WrittenRecord()
        developer = {'provider_profile': 'opencode', 'run_place': dict(MAC)}
        with tempfile.TemporaryDirectory() as root, \
                mock.patch.object(rdr, 'run_remote_developer', remote_call), \
                mock.patch.object(place_run.PreparedExecutor, 'clean', counting_clean), \
                mock.patch.object(opencode_direct_developer.worker_dispatch,
                                   'authorize_dispatch', return_value=mock.Mock()):
            raised = None
            try:
                opencode_direct_developer.run(
                    root=root, read_paths=['notes.txt'], write_paths=['notes.txt'],
                    prompt='Edit notes.txt.', prelaunch_validate=source.wrap(check),
                    dispatch_store=_Store(), dispatch_task_id='task-1',
                    host_entry=hosts[0], more_host_entries=tuple(hosts[1:]),
                    head_sha='0' * 40, ref='task-branch')
            except BaseException as error:
                raised = error
        self.assertIsNotNone(raised, 'the run call was not interrupted')
        self.assertEqual(pending, [])
        self.assertEqual(calls['clean'], expect_clean)
        submission_cli._persist_opencode_interruption(
            written, 'task-1', developer, raised,
            model=opencode_direct_developer.MODEL, expected_developer={},
            run_place=source.place(raised))
        self.assertIsNone(written.refusal)
        return raised, written.developer, calls

    def test_an_interrupted_remote_attempt_names_its_host_for_both_endings(self):
        cases = (
            (HOSTS[:1], KeyboardInterrupt(), 'OPENCODE_INTERRUPTED',
             {'where': 'HOST', 'position': 1}),
            (HOSTS[1:2], CLIHostTermination(143), 'OPENCODE_HOST_TERMINATED',
             {'where': 'HOST', 'alias': 'buildbox'}),
        )
        for hosts, interruption, code, expected in cases:
            with self.subTest(host=hosts[0]['host'], ending=code):
                raised, developer, calls = self._run(hosts, (interruption,))
                self.assertIs(raised, interruption)
                self.assertEqual(calls['remote'], 1)
                self.assertEqual(developer['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
                self.assertEqual(developer['error_code'], code)
                self.assertEqual(developer['run_place'], expected)

    def test_the_host_of_the_attempt_that_was_interrupted_is_named(self):
        full = {'ok': False, 'code': rdr.REMOTE_HOST_BUSY,
                'launch_state': rdr.LAUNCH_STATE_NOT_LAUNCHED}
        interruption = KeyboardInterrupt()
        raised, developer, calls = self._run(
            HOSTS, (full, interruption), expect_clean=2)
        self.assertIs(raised, interruption)
        self.assertEqual(calls['remote'], 2)
        self.assertEqual(developer['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertEqual(developer['error_code'], 'OPENCODE_INTERRUPTED')
        self.assertEqual(developer['run_place'], {'where': 'HOST', 'alias': 'buildbox'})

    def test_an_interruption_before_the_remote_attempt_names_no_place(self):
        def interrupted_check():
            raise KeyboardInterrupt()

        raised, developer, calls = self._run(
            HOSTS[:1], (), prelaunch=interrupted_check, expect_clean=0)
        self.assertIsInstance(raised, KeyboardInterrupt)
        self.assertEqual(calls['remote'], 0)
        self.assertEqual(developer['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertEqual(developer['error_code'], 'OPENCODE_INTERRUPTED')
        self.assertNotIn('run_place', developer)


if __name__ == '__main__':
    unittest.main()
