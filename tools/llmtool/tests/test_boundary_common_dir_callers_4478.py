"""Tests for #4478: Developer boundary callers pass registration.common_dir in project mode."""

import contextlib
import copy
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import task_completion, task_submission_cli, worker_availability, worker_dispatch
from llmtool.developer_routes import (
    RouteError,
    resolve_route_max_diff_bytes,
)


import review_trust_fixture
import worker_policy_fixture


_SHIPPED_AGY_MAX_DIFF = resolve_route_max_diff_bytes('agy')
_SHIPPED_CLAUDE_MAX_DIFF = resolve_route_max_diff_bytes('claude')
_OWNER_REF = 'https://github.com/davidcatcat/davidcattoolsproject/issues/289#issuecomment-1'


def setUpModule():
    review_trust_fixture.start_module()
    worker_policy_fixture.start_module()


def tearDownModule():
    worker_policy_fixture.stop_module()
    review_trust_fixture.stop_module()


class _BoundaryRecorder:
    """Stand-in for write_boundary.for_platform that records every call."""

    def __init__(self):
        self.calls = []

    def __call__(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return SimpleNamespace(
            prepare=lambda *_a: ((), 'f' * 64),
            verify=lambda *_a, **_kw: {'verified': True, 'policy_sha256': 'f' * 64},
        )


class _MemoryStore:
    """Minimal in-memory Task store for delegate boundary wiring tests."""

    def __init__(self, task):
        self._temp = tempfile.TemporaryDirectory(prefix='boundary-callers-4478-')
        self.root = Path(self._temp.name) / 'tasks'
        self.task = copy.deepcopy(task)

    def cleanup(self):
        self._temp.cleanup()

    def task_ids(self):
        return [self.task['task_id']]

    def get(self, _task_id):
        return copy.deepcopy(self.task)

    def compare_and_update(self, _task_id, *, expected, **updates):
        self.task.update(copy.deepcopy(updates))
        return copy.deepcopy(self.task)

    def d6_bind_compare_and_update(self, task_id, *, executor_task_id, expected, **updates):
        return self.compare_and_update(task_id, expected=expected, **updates)

    def prepare_direct_dispatch(self, task_id, *, expected_developer, developer):
        return self.compare_and_update(
            task_id,
            expected={'developer': expected_developer},
            developer=dict(developer, dispatch_boundary='PREPARED'),
        )

    def authorize_direct_spawn(self, task_id, *, expected_developer):
        return self.compare_and_update(
            task_id,
            expected={'developer': expected_developer},
            developer=dict(expected_developer, dispatch_boundary='STARTING'),
        )

    def update(self, _task_id, **updates):
        self.task.update(copy.deepcopy(updates))
        return copy.deepcopy(self.task)


def _registration(*, trusted_agent_id, project_id, common_dir='/project/.git'):
    fields = dict(
        task_id='executor-d6',
        root='/registered/root',
        common_dir=common_dir,
        branch='task-branch',
        result_sha='d' * 40,
        source_sha='d' * 40,
        trusted_agent_id=trusted_agent_id,
        session_ref='session-ref',
        native_session_id=None,
    )
    if project_id is not None:
        fields.update(
            project_id=project_id,
            llmtool_environment='NONE_PROJECT_WORKTREE',
            env2_pass_marker=None,
            env2_approved_tooling_sha=None,
        )
    return SimpleNamespace(**fields)


def _task(route, *, project_id=None, request='bounded task'):
    task = {
        'schema_version': 2,
        'task_id': 'a' * 32,
        'run_id': 'b' * 32,
        'state': 'PM_RESPONDED',
        'response': 'PM response',
        'request': request,
        'task_binding': {'contract_digest': 'c' * 64},
        'pm_assignment': {
            'route': route,
            'risk': 'LOW',
            'goal': 'bounded goal',
            'acceptance': ['record the result'],
        },
        'pm_route_binding': {
            'type': 'openai-compatible',
            'model': 'pm-model',
            'base_url': None,
        },
        'developer': None,
        'completion': None,
    }
    if project_id is not None:
        task['project_id'] = project_id
    return task


class BoundaryCommonDirCallersTests(unittest.TestCase):
    def _start_check_patches(self, registration, project_id):
        """#4478 F1: the start binding of a project Task reads the root's Git
        pointer and the registration by file reads, then checks the worktree.
        The fixture root is not a real worktree, so all three are stand-ins;
        the check must run on the registered root and common directory."""
        if project_id is None:
            return []

        def check(checked, checked_project):
            self.assertEqual((checked.root, checked.common_dir, checked_project),
                             (registration.root, registration.common_dir, project_id))
        return [
            patch.object(task_submission_cli, '_git_pointer_common_dir',
                         return_value=registration.common_dir),
            patch.object(task_completion, 'read_d6_registration', return_value=registration),
            patch.object(task_submission_cli, '_project_worktree_check', side_effect=check),
        ]

    def _run_agy(self, *, project_id, common_dir='/project/.git'):
        task = _task('agy', project_id=project_id)
        store = _MemoryStore(task)
        self.addCleanup(store.cleanup)
        registration = _registration(
            trusted_agent_id='codex',
            project_id=project_id,
            common_dir=common_dir,
        )
        snapshot = SimpleNamespace(
            root=registration.root,
            common_dir=registration.common_dir,
            branch=registration.branch,
            head=registration.source_sha,
            clean=True,
        )
        args = Namespace(
            task_id=task['task_id'],
            provider='agy',
            mode='direct',
            owner_ref=_OWNER_REF,
            context_stdin=False,
            selection_source='PM',
            acceptance=['record the result'],
            egress_basis='Approved non-sensitive Task context.',
            executor_task=registration.task_id,
            cwd=registration.root,
            read_path=['src.py'],
            write_path=['src.py'],
            repair_packet=None,
        )
        recorder = _BoundaryRecorder()
        allowed = SimpleNamespace(allowed=True, reason_code='OWNER_ASSIGNMENT_MATCHED')

        def fake_runner(_route, _request, *, gate, on_launch, **_kwargs):
            gate()
            on_launch()
            raise RouteError('AGY_TIMEOUT')

        patches = [
            patch.object(worker_dispatch, 'evaluate', return_value=allowed),
            patch.object(task_completion, 'validate_task_binding'),
            patch.object(task_completion, '_check_worktree_env'),
            patch.object(task_completion, 'collect_git_snapshot', return_value=snapshot),
            patch.object(task_completion, 'bind_executor_task', return_value=(registration, snapshot)),
            patch.object(task_submission_cli, '_assignment_paths', return_value=(['src.py'], ['src.py'])),
            patch.object(task_submission_cli, '_remote_receipt_test_policy', return_value='LOCAL'),
            patch.object(task_submission_cli, '_direct_result_callback', return_value={}),
            patch.object(task_submission_cli, '_developer_card_prefix', return_value=('\nCARD\n', 'e' * 64)),
            patch.object(task_submission_cli, '_agy_developer_profile', return_value=('gemini-test', 'high')),
            patch.object(task_submission_cli, 'load_route_config', return_value={
                'routes': {
                    'agy': {
                        'executable': 'agy',
                        'default_model': 'gemini-test',
                        'allowed_models': ['gemini-test'],
                        'default_effort': 'high',
                        'denied_dirs': ['.gemini'],
                        'state_dirs': {'policy': 'private-temp-only'},
                        'max_diff_bytes': _SHIPPED_AGY_MAX_DIFF,
                    },
                },
            }),
            patch.object(task_submission_cli.shutil, 'which', return_value='/usr/bin/agy'),
            patch.object(task_submission_cli, 'for_platform', side_effect=recorder),
            patch.object(task_submission_cli, '_task_view', return_value={}),
            *self._start_check_patches(registration, project_id),
        ]
        with contextlib.ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            status = task_submission_cli.run_task_agy_delegate(
                args, store=store, route_runner=fake_runner,
            )
        self.assertEqual(status, 1)
        return recorder.calls

    def _run_claude(self, *, project_id, common_dir='/project/.git', retry=False):
        task = _task('claude', project_id=project_id)
        failed = None
        if retry:
            failed = {
                'assignment_id': 'prev-assign',
                'provider_profile': 'claude',
                'state': 'BLOCKED',
                'error_code': 'CLAUDE_TIMEOUT',
                'source_sha': 'd' * 40,
                'executor_task_id': 'executor-d6',
                'read_paths': ['src.py'],
                'write_paths': ['src.py'],
                'acceptance': ['record the result'],
            }
            task['developer'] = dict(failed)
        store = _MemoryStore(task)
        self.addCleanup(store.cleanup)
        registration = _registration(
            trusted_agent_id='claude-developer',
            project_id=project_id,
            common_dir=common_dir,
        )
        snapshot = SimpleNamespace(
            root=registration.root,
            common_dir=registration.common_dir,
            branch=registration.branch,
            head=registration.source_sha,
            clean=True,
        )
        args = Namespace(
            task_id=task['task_id'],
            provider='claude',
            mode='direct',
            owner_ref=_OWNER_REF,
            context_stdin=False,
            selection_source='PM',
            acceptance=['record the result'],
            egress_basis='Approved non-sensitive Task context.',
            executor_task=registration.task_id,
            cwd=registration.root,
            read_path=['src.py'],
            write_path=['src.py'],
            repair_packet=None,
        )
        recorder = _BoundaryRecorder()
        allowed = SimpleNamespace(allowed=True, reason_code='OWNER_ASSIGNMENT_MATCHED')

        def fake_runner(_route, _request, *, gate, **_kwargs):
            gate()
            raise RouteError('CLAUDE_TIMEOUT')

        patches = [
            patch.object(worker_dispatch, 'evaluate', return_value=allowed),
            patch.object(task_completion, 'validate_task_binding'),
            patch.object(task_completion, '_check_worktree_env'),
            patch.object(task_completion, 'collect_git_snapshot', return_value=snapshot),
            patch.object(task_completion, 'bind_executor_task', return_value=(registration, snapshot)),
            patch.object(task_submission_cli, '_assignment_paths', return_value=(['src.py'], ['src.py'])),
            patch.object(task_submission_cli, '_remote_receipt_test_policy', return_value='LOCAL'),
            patch.object(task_submission_cli, '_direct_result_callback', return_value={}),
            patch.object(task_submission_cli, '_developer_card_prefix', return_value=('\nCARD\n', 'e' * 64)),
            patch.object(task_submission_cli, 'load_route_config', return_value={
                'routes': {
                    'claude': {
                        'default_model': 'claude-test-1',
                        'allowed_models': ['claude-test-1'],
                        'default_effort': 'high',
                        'denied_dirs': ['.claude'],
                        'max_diff_bytes': _SHIPPED_CLAUDE_MAX_DIFF,
                    },
                },
            }),
            patch.object(task_submission_cli.role_config, 'resolve_role', return_value={
                'model': None,
                'effort': None,
                'config_dir': '/tmp/claude-config',
            }),
            patch.object(task_submission_cli.shutil, 'which', return_value='/usr/bin/claude'),
            patch.object(task_submission_cli, 'for_platform', side_effect=recorder),
            patch.object(task_submission_cli, '_task_view', return_value={}),
            *self._start_check_patches(registration, project_id),
        ]
        if retry:
            patches.append(
                patch.object(
                    task_submission_cli,
                    '_start_retry_claim',
                    return_value=lambda: store.task,
                )
            )
        missing_setting = store.root / 'no-claude-route.json'
        with contextlib.ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            status = task_submission_cli.run_task_claude_delegate(
                args,
                store=store,
                route_runner=fake_runner,
                expected_failed_developer=failed,
                route_setting_path=missing_setting,
            )
        self.assertEqual(status, 1)
        return recorder.calls

    def _run_gw_agent(self, *, project_id, common_dir='/project/.git'):
        task = _task('gw-agent', project_id=project_id)
        store = _MemoryStore(task)
        self.addCleanup(store.cleanup)
        registration = _registration(
            trusted_agent_id='codex',
            project_id=project_id,
            common_dir=common_dir,
        )
        snapshot = SimpleNamespace(
            root=registration.root,
            common_dir=registration.common_dir,
            branch=registration.branch,
            head=registration.source_sha,
            clean=True,
        )
        args = Namespace(
            task_id=task['task_id'],
            mode='direct',
            context_stdin=False,
            data_class='PUBLIC_REPO',
            egress_basis='Public repository test context.',
            acceptance=['record the result'],
            selection_source='PM',
            executor_task=registration.task_id,
            cwd=registration.root,
            read_path=['src.py'],
            write_path=['src.py'],
        )
        recorder = _BoundaryRecorder()
        decision = worker_dispatch.PolicyDecision(
            'gw-agent', True, 'OWNER_POLICY_ALLOWED', 'f' * 64,
        )

        def fake_runner(_route, _request, *, gate, on_launch, **_kwargs):
            gate()
            on_launch()
            raise RouteError('GW_AGENT_TIMEOUT')

        patches = [
            patch.object(worker_availability, 'gw_agent_refusal', return_value=None),
            patch.object(worker_dispatch, 'authorize_dispatch'),
            patch.object(worker_dispatch, 'evaluate', return_value=decision),
            patch.object(task_completion, 'validate_task_binding'),
            patch.object(task_completion, '_check_worktree_env'),
            patch.object(task_completion, 'bind_executor_task', return_value=(registration, snapshot)),
            patch.object(task_submission_cli, '_delegate_d6_binding', return_value=(registration, snapshot)),
            patch.object(task_submission_cli, '_assignment_paths', return_value=(['src.py'], ['src.py'])),
            patch.object(task_submission_cli, '_remote_receipt_test_policy', return_value='REMOTE_RECEIPT'),
            patch.object(task_submission_cli, '_direct_result_callback', return_value={}),
            patch.object(
                task_submission_cli,
                '_gw_agent_endpoint',
                return_value=(
                    {'type': 'openai-compatible', 'model': 'qwen-authorized', 'base_url': 'https://authorized.example'},
                    {'max_tokens': 49152},
                ),
            ),
            patch.object(task_submission_cli, 'installed_gateway_stale', return_value=False),
            patch.object(task_submission_cli, '_gw_agent_developer_profile', return_value=('qwen-authorized', 'low')),
            patch.object(task_submission_cli, '_gw_agent_command_decision', return_value=None),
            patch.object(task_submission_cli.skill_ledger, 'record_not_delivered'),
            patch.object(task_submission_cli, 'GwAgentRoute', return_value=SimpleNamespace(validate_profile=lambda *_a: None)),
            patch.object(task_submission_cli, 'for_platform', side_effect=recorder),
            patch.object(task_submission_cli, '_task_view', return_value={}),
        ]
        with contextlib.ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            status = task_submission_cli.run_task_gw_agent_delegate(
                args, store=store, route_runner=fake_runner,
            )
        self.assertEqual(status, 1)
        return recorder.calls

    def test_project_task_passes_registration_common_dir_for_all_three_routes(self):
        common_dir = '/project/repo/.git'
        self.assertEqual(
            self._run_agy(project_id='alpha', common_dir=common_dir),
            [((), {'denied_dirs': ['.gemini'], 'common_dir': common_dir})],
        )
        self.assertEqual(
            self._run_claude(project_id='alpha', common_dir=common_dir, retry=False),
            [((), {'denied_dirs': ['.claude'], 'allow_claude_tmp': True, 'common_dir': common_dir})],
        )
        self.assertEqual(
            self._run_claude(project_id='alpha', common_dir=common_dir, retry=True),
            [((), {'denied_dirs': ['.claude'], 'allow_claude_tmp': True, 'common_dir': common_dir})],
        )
        self.assertEqual(
            self._run_gw_agent(project_id='alpha', common_dir=common_dir),
            [((), {'common_dir': common_dir})],
        )

    def test_own_task_calls_boundary_builder_exactly_as_on_main(self):
        self.assertEqual(
            self._run_agy(project_id=None),
            [((), {'denied_dirs': ['.gemini']})],
        )
        self.assertEqual(
            self._run_claude(project_id=None, retry=False),
            [((), {'denied_dirs': ['.claude'], 'allow_claude_tmp': True})],
        )
        self.assertEqual(
            self._run_claude(project_id=None, retry=True),
            [((), {'denied_dirs': ['.claude'], 'allow_claude_tmp': True})],
        )
        self.assertEqual(
            self._run_gw_agent(project_id=None),
            [((), {})],
        )

    def test_claude_mac_write_boundary_helper_respects_common_dir(self):
        route_config = {'denied_dirs': ['.claude']}
        recorder = _BoundaryRecorder()
        with patch.object(task_submission_cli, 'for_platform', side_effect=recorder):
            task_submission_cli._claude_mac_write_boundary(
                route_config, '/registered/root', ['src.py'],
            )
            task_submission_cli._claude_mac_write_boundary(
                route_config, '/registered/root', ['src.py'], common_dir='/project/.git',
            )
        self.assertEqual(
            recorder.calls,
            [
                ((), {'denied_dirs': ['.claude'], 'allow_claude_tmp': True}),
                ((), {'denied_dirs': ['.claude'], 'allow_claude_tmp': True, 'common_dir': '/project/.git'}),
            ],
        )


if __name__ == '__main__':
    unittest.main()
