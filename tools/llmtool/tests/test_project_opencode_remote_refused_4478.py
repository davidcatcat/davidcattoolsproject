"""#4478: a project Task on a remote OpenCode host is refused before any Git.

A project Task on the OpenCode Developer route is refused
PROJECT_DEVELOPER_ROUTE_UNSUPPORTED by run_task_delegate when the OpenCode
place selection names any remote host, tried before the Mac or with overflow
to the Mac. The refusal reads only the place selection and the Task, ahead of
the D6 session check and the repair-cap check, so no Git, no transport and no
Task or worktree write happens. The Mac selection, and every own-repository
Task, go on as on main.

Git (the D6 binding and task_completion's Git runner), the remote transport
(opencode_direct_developer.run), program starts and the OpenCode delegate are
stand-ins that fail the test if called.
"""

import copy
import subprocess
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import opencode_direct_developer
from llmtool import task_completion
from llmtool import task_submission_cli as cli
from llmtool.errors import LLMToolError


TASK_ID = '1' * 32
RUN_ID = '2' * 32
CONTRACT_DIGEST = '4' * 64
EXECUTOR = 'executor-1'
PROJECT = 'alpha'
HOST_ONE = {'host': 'build-host-1', 'user': 'builder'}
HOST_TWO = {'host': 'build-host-2', 'user': 'builder'}


class _GuardPassed(Exception):
    """Raised by the step after the refusal: the dispatch went on."""


class _ReadOnlyStore:
    """A TaskStore that serves one Task and fails the test on any write."""

    def __init__(self, record):
        self.record = copy.deepcopy(record)
        self.reads = 0

    def get(self, task_id):
        if task_id != self.record['task_id']:
            raise AssertionError('unexpected Task read')
        self.reads += 1
        return copy.deepcopy(self.record)

    def _write(self, *_args, **_kwargs):
        raise AssertionError('Task write')

    compare_and_update = update = d6_bind_compare_and_update = _write
    prepare_direct_dispatch = authorize_direct_spawn = record_opencode_launch = _write


def task(*, project=True):
    record = {
        'schema_version': 2, 'task_id': TASK_ID, 'run_id': RUN_ID,
        'state': 'PM_RESPONDED', 'response': 'PM response', 'request': 'request',
        'task_binding': {'contract_digest': CONTRACT_DIGEST},
        'pm_assignment': {'route': 'opencode', 'risk': 'LOW', 'goal': 'goal',
                          'acceptance': ['a.txt is changed']},
        'developer': None, 'completion': None,
    }
    if project:
        record['project_id'] = PROJECT
    return record


def selection(entries, *, overflow_to_local=False):
    return SimpleNamespace(entries=tuple(entries), overflow_to_local=overflow_to_local, error=None)


# The remote selections: one host tried before the Mac, one host with
# overflow to the Mac, and several hosts with overflow to the Mac.
REMOTE_SELECTIONS = (
    ('remote-only', lambda: selection([HOST_ONE])),
    ('overflow-to-mac', lambda: selection([HOST_ONE], overflow_to_local=True)),
    ('several-hosts', lambda: selection([HOST_ONE, HOST_TWO], overflow_to_local=True)),
)


class ProjectOpenCodeRemoteRefusedTests(unittest.TestCase):

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.worktree = Path(temp.name) / 'd6'
        self.worktree.mkdir()
        (self.worktree / 'a.txt').write_text('unchanged\n', encoding='utf-8')
        self.setting_path = Path(temp.name) / 'opencode-route.json'

        def fail(name):
            return AssertionError(name + ' was called')

        self.patch(cli, '_delegate_timeout', return_value=60)
        self.patch(cli, 'opencode_route_setting_path', return_value=self.setting_path)
        self.select = self.patch(cli.developer_place_selection, 'select',
                                 return_value=selection([]))
        # Git, transport and program starts: stand-ins that fail if called.
        self.binding = self.patch(cli, '_delegate_d6_binding', side_effect=fail('D6 binding'))
        self.git = self.patch(task_completion, '_git', side_effect=fail('Git'))
        self.transport = self.patch(opencode_direct_developer, 'run',
                                    side_effect=fail('transport'))
        self.popen = self.patch(subprocess, 'Popen', side_effect=fail('program start'))
        self.delegate = self.patch(cli, 'run_task_opencode_delegate',
                                   side_effect=fail('OpenCode delegate'))
        self.dispatch = self.patch(cli.worker_dispatch, 'evaluate',
                                   side_effect=fail('dispatch gate'))
        # The step after the refusal: reaching it means the dispatch went on.
        self.session_check = self.patch(cli, '_refuse_other_route_session_for_dispatch',
                                        side_effect=_GuardPassed)
        self.repair_cap = self.patch(cli, '_check_delegate_repair_cap',
                                     side_effect=fail('repair cap'))

    def patch(self, target, name, **kwargs):
        patcher = patch.object(target, name, **kwargs)
        mocked = patcher.start()
        self.addCleanup(patcher.stop)
        return mocked

    def args(self, *, background=False):
        return Namespace(
            task_id=TASK_ID, provider='opencode', mode='proposal', background=background,
            executor_task=EXECUTOR, cwd=str(self.worktree), selection_source='PM',
            acceptance=['a.txt is changed'], read_path=['a.txt'], write_path=['a.txt'],
            egress_basis='Approved bounded fixture.', context_stdin=False,
            repair_packet=None, reassign_from=None, timeout=None, data_class=None)

    def assert_nothing_started(self):
        self.binding.assert_not_called()
        self.git.assert_not_called()
        self.transport.assert_not_called()
        self.popen.assert_not_called()
        self.delegate.assert_not_called()
        self.dispatch.assert_not_called()
        self.repair_cap.assert_not_called()
        self.assertEqual((self.worktree / 'a.txt').read_text(encoding='utf-8'),
                         'unchanged\n')
        self.assertEqual(sorted(p.name for p in self.worktree.iterdir()), ['a.txt'])

    def test_project_task_on_a_remote_host_is_refused_before_any_git(self):
        for name, make in REMOTE_SELECTIONS:
            for background in (False, True):
                with self.subTest(selection=name, background=background):
                    self.select.reset_mock()
                    self.select.return_value = make()
                    store = _ReadOnlyStore(task())
                    with self.assertRaises(LLMToolError) as caught:
                        cli.run_task_delegate(self.args(background=background), store=store)
                    error = caught.exception
                    self.assertEqual(error.code, cli.PROJECT_DEVELOPER_ROUTE_UNSUPPORTED)
                    self.assertEqual(error.completion_code,
                                     cli.PROJECT_DEVELOPER_ROUTE_UNSUPPORTED)
                    self.assertIs(error.prelaunch_refusal, True)
                    self.assertIn('OpenCode', str(error))
                    self.assertNotIn('Claude', str(error))
                    self.select.assert_called_once_with('opencode', self.setting_path)
                    self.session_check.assert_not_called()
                    self.assertIsNone(store.record['developer'])
                    self.assert_nothing_started()

    def test_project_task_on_the_mac_goes_on_as_on_main(self):
        self.select.return_value = selection([])
        store = _ReadOnlyStore(task())
        args = self.args()
        with self.assertRaises(_GuardPassed):
            cli.run_task_delegate(args, store=store)
        self.session_check.assert_called_once_with(args, 'opencode', store)
        self.assert_nothing_started()

    def test_own_repository_task_goes_on_as_on_main(self):
        for name, make in (('mac', lambda: selection([])), *REMOTE_SELECTIONS):
            with self.subTest(selection=name):
                self.session_check.reset_mock()
                self.select.return_value = make()
                store = _ReadOnlyStore(task(project=False))
                args = self.args()
                with self.assertRaises(_GuardPassed):
                    cli.run_task_delegate(args, store=store)
                self.session_check.assert_called_once_with(args, 'opencode', store)
                self.assert_nothing_started()

    def test_unreadable_selection_is_left_to_the_delegate(self):
        self.select.return_value = SimpleNamespace(
            entries=(), overflow_to_local=False, error='ROUTE_SETTING_UNREADABLE')
        store = _ReadOnlyStore(task())
        with self.assertRaises(_GuardPassed):
            cli.run_task_delegate(self.args(), store=store)
        self.assert_nothing_started()


if __name__ == '__main__':
    unittest.main()
