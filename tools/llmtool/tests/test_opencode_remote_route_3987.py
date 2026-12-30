"""#3987: the OpenCode Developer dispatch follows the route setting.

The setting file is always under one temporary directory. The provider is
faked, so no OpenCode process, SSH, network or host access happens. Fixed,
non-secret values only (Owner #763 A).
"""

from __future__ import annotations

import contextlib
import json
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import settings_migration
from llmtool import task_submission_cli as submission_cli
from llmtool.errors import LLMToolError
from llmtool.opencode_direct_developer import DirectOpenCodeError

from test_claude_route_wiring import _CardGit
from test_opencode_route_wiring import (
    _ACCEPTANCE, _CARDS, _HEAD, _MAIN_PIN, _MODEL, _RUN_ID, _SESSION, _TASK_ID,
    _Store, _result,
)

_REMOTE_EXECUTABLE = '/usr/local/bin/opencode'
_REMOTE_SIGNIN_DIR = '/srv/opencode'
_DIFF = b'diff --git a/src.py b/src.py\n'


def _host_entry():
    return {
        'host': 'opencode-host.example',
        'user': 'runner',
        'repo_path': '/srv/repo',
        'executable': _REMOTE_EXECUTABLE,
        # The pair reads OpenCode's one sign-in directory as its data directory.
        'config_dirs': {'acct-alpha': _REMOTE_SIGNIN_DIR},
        'signin_dir': _REMOTE_SIGNIN_DIR,
    }


def _setting(route):
    return json.dumps(route).encode('utf-8')


def _repair_packet():
    return {
        'task': _TASK_ID, 'pr': 17, 'executor_task': 'executor-d6',
        'failed_head': 'e' * 40, 'version': 1,
        'verdict_comment_id': 1234, 'findings_count': 1,
        'reviewer_text_excerpt_untrusted_data': 'Finding: F1 [Low] src.py note',
    }


class _Task:
    def __init__(self):
        self.task = {
            'schema_version': 2, 'task_id': _TASK_ID, 'run_id': _RUN_ID,
            'state': 'PM_RESPONDED', 'request': 'Update the sample value.',
            'response': 'Route the change to OpenCode.', 'developer': None,
            'completion': None, 'task_binding': {'contract_digest': 'c' * 64},
            'pm_assignment': {'route': 'opencode', 'risk': 'LOW',
                              'goal': 'Update the sample value.',
                              'acceptance': list(_ACCEPTANCE)},
        }


class _Dispatch:
    """One OpenCode delegate run with a temporary setting and a fake provider."""

    def __init__(self, tmp, *, setting=None, outcome=None, repair_packet=None,
                 store=None, name='a'):
        self.setting_path = tmp / name / 'route-input.json'
        self.setting_path.parent.mkdir()
        if setting is not None:
            from test_settings_migration import write_routes
            write_routes(self.setting_path.parent, opencode=setting)
        self.store = _Store(_Task().task) if store is None else store
        self.outcome = _result() if outcome is None else outcome
        self.repair_packet = repair_packet
        self.prompts = []
        self.runs = []
        registration = SimpleNamespace(
            task_id='executor-d6', root='/registered/root',
            common_dir='/repo/.git', branch='task-branch',
            trusted_agent_id='opencode-developer', session_ref='session-ref',
            native_session_id=None, source_sha=_HEAD)
        self.registration = registration
        self.snapshot = SimpleNamespace(
            root=registration.root, common_dir=registration.common_dir,
            branch=registration.branch, head=_HEAD)
        self.args = Namespace(
            task_id=_TASK_ID, provider='opencode', selection_source='PM',
            executor_task='executor-d6', read_path=['src.py'],
            write_path=['src.py'], acceptance=list(_ACCEPTANCE),
            egress_basis='Synthetic test context.', context_stdin=False,
            timeout=None, repair_packet=repair_packet)
        self.patches = [
            patch.object(submission_cli, '_opencode_developer_profile',
                         return_value=(_MODEL, 12)),
            patch.object(submission_cli.task_completion, 'bind_executor_task',
                         return_value=(registration, self.snapshot)),
            patch.object(submission_cli, '_bootstrap_registered_d6'),
            patch.object(submission_cli, '_refresh_d6_binding_after_bootstrap',
                         return_value=registration),
            patch.object(submission_cli.task_completion, 'collect_git_snapshot',
                         return_value=self.snapshot),
            patch.object(submission_cli.task_completion, '_worktree_diff',
                         return_value=(['src.py'], _DIFF)),
            patch.object(submission_cli, '_developer_output_rejection',
                         return_value=None),
            patch.object(submission_cli, '_assignment_paths',
                         return_value=(['src.py'], ['src.py'])),
            patch.object(submission_cli, '_direct_result_callback',
                         return_value={'state': 'WAITING_EXECUTOR'}),
            patch.object(submission_cli, '_bind_direct_native_session',
                         return_value=False),
            patch.object(submission_cli, 'run_task_direct_result_event',
                         return_value=0),
            patch.object(submission_cli, '_task_view', return_value={}),
            patch.object(submission_cli.opencode_direct_developer, 'run',
                         side_effect=self._provider_run),
            patch.object(submission_cli.skill_manifest, '_run_git', _CardGit(_CARDS)),
            patch.object(submission_cli.source_freshness, '_fetch_origin_main',
                         return_value=True),
            patch.object(submission_cli.skill_ledger, 'pin_dispatch',
                         return_value=_MAIN_PIN),
            patch.object(submission_cli.skill_ledger, 'record_card_delivery',
                         return_value='receipt'),
            patch.object(submission_cli.skill_ledger, 'record',
                         side_effect=AssertionError('generic ledger record used')),
        ]

    def _provider_run(self, **kwargs):
        self.prompts.append(kwargs['prompt'])
        self.runs.append(kwargs)
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome

    def dispatch(self, **kwargs):
        with contextlib.ExitStack() as stack:
            for item in self.patches:
                stack.enter_context(item)
            return submission_cli.run_task_opencode_delegate(
                self.args, store=self.store,
                d6_binding=(self.registration, self.snapshot),
                route_setting_path=self.setting_path, **kwargs)


class MacSelectionTests(unittest.TestCase):
    def setUp(self):
        handle = tempfile.TemporaryDirectory()
        self.addCleanup(handle.cleanup)
        self.tmp = Path(handle.name).resolve()

    def _assert_local(self, run):
        self.assertEqual(run.dispatch(), 0)
        self.assertEqual(run.runs[0]['host_entry'], None)
        developer = run.store.task['developer']
        self.assertNotIn('commands', developer)
        self.assertEqual(developer['state'], 'DEVELOPER_RESPONDED')
        self.assertEqual(developer['execution']['native_session_id'], _SESSION)

    def test_no_setting_runs_on_the_mac_as_before(self):
        run = _Dispatch(self.tmp)
        self.assertFalse(run.setting_path.exists())
        self._assert_local(run)

    def test_a_mac_setting_runs_on_the_mac_as_before(self):
        for name, setting in (('absent', {}), ('on', {'remote_commands': 'on'})):
            run = _Dispatch(self.tmp, name=name, setting=_setting({'route': 'mac', **setting}))
            self._assert_local(run)
            # The delegate hands the run its selection; the Mac's decision is off.
            self.assertFalse(run.runs[0]['selection'].decide(0).enabled)


class RemoteSelectionTests(unittest.TestCase):
    def setUp(self):
        handle = tempfile.TemporaryDirectory()
        self.addCleanup(handle.cleanup)
        self.tmp = Path(handle.name).resolve()

    def test_a_remote_setting_runs_there_and_records_the_result(self):
        entry = _host_entry()
        run = _Dispatch(self.tmp, setting=_setting({'route': 'remote',
                                                   'host_entry': entry}))
        self.assertEqual(run.dispatch(), 0)
        self.assertEqual(len(run.runs), 1)
        self.assertEqual(run.runs[0]['host_entry'], entry)
        self.assertEqual(run.runs[0]['head_sha'], _HEAD)
        self.assertEqual(run.runs[0]['ref'], 'task-branch')
        developer = run.store.task['developer']
        self.assertEqual(developer['state'], 'DEVELOPER_RESPONDED')
        self.assertEqual(developer['execution']['native_session_id'], _SESSION)
        self.assertEqual(developer['artifact'], _DIFF.decode('utf-8'))

    def test_a_repair_run_follows_the_remote_setting(self):
        entry = _host_entry()
        run = _Dispatch(self.tmp, setting=_setting({'route': 'remote',
                                                   'host_entry': entry}),
                        repair_packet=_repair_packet())
        self.assertEqual(run.dispatch(), 0)
        self.assertEqual(run.runs[0]['host_entry'], entry)

    def test_a_wrong_setting_refuses_before_any_provider_run(self):
        for name, setting in (
                ('json', b'{"route": '),
                ('entry', _setting({'route': 'remote',
                                    'host_entry': {**_host_entry(), 'user': 'root'}}))):
            with self.subTest(name=name):
                from test_settings_migration import put_old_route
                run = _Dispatch(self.tmp, setting={'route': 'mac'}, name=name)
                put_old_route(run.setting_path.parent, 'opencode', setting)
                with self.assertRaises(settings_migration.SettingsFilesRetired):
                    run.dispatch()
                self.assertEqual(run.runs, [])
                self.assertIsNone(run.store.task['developer'])

    def test_an_unreadable_setting_refuses_before_any_provider_run(self):
        run = _Dispatch(self.tmp, setting=_setting({'route': 'mac'}),
                        name='unreadable')
        with patch.object(settings_migration, 'read_new_settings',
                          side_effect=PermissionError()):
            self.assertEqual(run.dispatch(), 1)
        self.assertEqual(run.runs, [])
        developer = run.store.task['developer']
        self.assertEqual(developer['state'], 'DEVELOPER_UNAVAILABLE')
        self.assertEqual(developer['error_code'], 'ROUTE_SETTING_UNREADABLE')

    def test_a_remote_failure_keeps_its_own_code(self):
        error = DirectOpenCodeError('REMOTE_PROCESS_CLEANUP_UNCONFIRMED',
                                    attempted=True, cleanup_status='UNKNOWN',
                                    launch_state='UNCERTAIN')
        run = _Dispatch(self.tmp, setting=_setting({'route': 'remote',
                                                   'host_entry': _host_entry()}),
                        outcome=error)
        self.assertEqual(run.dispatch(), 1)
        developer = run.store.task['developer']
        self.assertEqual(developer['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertEqual(developer['error_code'],
                         'REMOTE_PROCESS_CLEANUP_UNCONFIRMED')
        self.assertEqual(len(run.runs), 1)

        # The uncertain run stays the Task's one run: the same Task is never
        # dispatched again by itself, and the provider is not called twice.
        with self.assertRaises(LLMToolError):
            run.dispatch()
        self.assertEqual(len(run.runs), 1)

    def test_an_unconfirmed_end_keeps_the_first_fixed_code_as_error_cause(self):
        error = DirectOpenCodeError('REMOTE_PROCESS_CLEANUP_UNCONFIRMED',
                                    attempted=True, cleanup_status='UNKNOWN',
                                    launch_state='UNCERTAIN',
                                    underlying_code='REMOTE_CONNECTION_LOST')
        run = _Dispatch(self.tmp, setting=_setting({'route': 'remote',
                                                   'host_entry': _host_entry()}),
                        outcome=error)
        self.assertEqual(run.dispatch(), 1)
        developer = run.store.task['developer']
        self.assertEqual(developer['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertEqual(developer['error_code'],
                         'REMOTE_PROCESS_CLEANUP_UNCONFIRMED')
        self.assertEqual(developer['error_cause'], 'REMOTE_CONNECTION_LOST')

    def test_an_unconfirmed_end_without_a_valid_first_code_keeps_no_cause(self):
        cases = (('missing', None), ('empty', ''), ('text', 'not a code'),
                 ('lower', 'remote_connection_lost'))
        for name, underlying in cases:
            with self.subTest(name=name):
                kwargs = {} if name == 'missing' else {'underlying_code': underlying}
                error = DirectOpenCodeError('REMOTE_PROCESS_CLEANUP_UNCONFIRMED',
                                            attempted=True, cleanup_status='UNKNOWN',
                                            launch_state='UNCERTAIN', **kwargs)
                run = _Dispatch(self.tmp, setting=_setting({
                    'route': 'remote', 'host_entry': _host_entry()}),
                    outcome=error, name=name)
                self.assertEqual(run.dispatch(), 1)
                developer = run.store.task['developer']
                self.assertEqual(developer['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
                self.assertEqual(developer['error_code'],
                                 'REMOTE_PROCESS_CLEANUP_UNCONFIRMED')
                self.assertNotIn('error_cause', developer)

    def test_an_unconfirmed_removal_keeps_the_first_fixed_code_as_error_cause(self):
        error = DirectOpenCodeError('REMOTE_REMOVAL_UNCONFIRMED',
                                    attempted=True, cleanup_status='CONFIRMED',
                                    launch_state='LAUNCHED',
                                    underlying_code='REMOTE_CONNECTION_LOST')
        run = _Dispatch(self.tmp, setting=_setting({'route': 'remote',
                                                   'host_entry': _host_entry()}),
                        outcome=error)
        self.assertEqual(run.dispatch(), 1)
        developer = run.store.task['developer']
        self.assertEqual(developer['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertEqual(developer['error_code'], 'REMOTE_REMOVAL_UNCONFIRMED')
        self.assertEqual(developer['error_cause'], 'REMOTE_CONNECTION_LOST')

    def test_an_unconfirmed_removal_without_a_first_code_keeps_no_cause(self):
        cases = (('missing', None), ('empty', ''), ('text', 'not a code'),
                 ('lower', 'remote_connection_lost'))
        for name, underlying in cases:
            with self.subTest(name=name):
                kwargs = {} if name == 'missing' else {'underlying_code': underlying}
                error = DirectOpenCodeError('REMOTE_REMOVAL_UNCONFIRMED',
                                            attempted=True, cleanup_status='CONFIRMED',
                                            launch_state='LAUNCHED', **kwargs)
                run = _Dispatch(self.tmp, setting=_setting({
                    'route': 'remote', 'host_entry': _host_entry()}),
                    outcome=error, name=name)
                self.assertEqual(run.dispatch(), 1)
                developer = run.store.task['developer']
                self.assertEqual(developer['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
                self.assertEqual(developer['error_code'], 'REMOTE_REMOVAL_UNCONFIRMED')
                self.assertNotIn('error_cause', developer)

    def test_a_not_launched_remote_failure_is_unavailable(self):
        error = DirectOpenCodeError('REMOTE_SANDBOX_UNAVAILABLE',
                                    attempted=False, cleanup_status='CONFIRMED',
                                    launch_state='NOT_LAUNCHED')
        run = _Dispatch(self.tmp, setting=_setting({'route': 'remote',
                                                   'host_entry': _host_entry()}),
                        outcome=error)
        self.assertEqual(run.dispatch(), 1)
        developer = run.store.task['developer']
        self.assertEqual(developer['state'], 'DEVELOPER_UNAVAILABLE')
        self.assertEqual(developer['error_code'], 'REMOTE_SANDBOX_UNAVAILABLE')


if __name__ == '__main__':
    unittest.main()
