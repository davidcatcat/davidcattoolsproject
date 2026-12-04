"""#3347 child B: persist fixed-shape snapshot/Git refusal facts on developer records."""

import ast
import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from llmtool import task_store, task_submission_cli
from llmtool.developer_routes import RouteError
from llmtool.errors import LLMToolError


ROUTE_ERROR_RECORD_PLACES = (
    ('run_task_agy_delegate', 1),
    ('run_task_claude_delegate', 1),
    ('run_task_gw_agent_delegate', 1),
    ('run_task_gw_agent_delegate', 2),
)

FULL_FACTS = {
    'snapshot_step': 'refs',
    'inner_code': 'GIT_OUTPUT_INVALID',
    'git_subcommand': 'for-each-ref',
    'git_exit_status': 0,
    'git_state_label': 'PRE_SPAWN_SNAPSHOT',
}


def _catches_route_error(handler):
    exc_type = handler.type
    if isinstance(exc_type, ast.Name):
        return exc_type.id == 'RouteError'
    if isinstance(exc_type, ast.Tuple):
        return any(isinstance(elt, ast.Name) and elt.id == 'RouteError' for elt in exc_type.elts)
    return False


def _records_developer_outcome(handler):
    for node in ast.walk(handler):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id == 'persist_failure':
                return True
            if isinstance(func, ast.Attribute) and func.attr in ('update', 'compare_and_update'):
                if any(kw.arg == 'developer' for kw in node.keywords):
                    return True
    return False


def _create_pm_task(store, route_name):
    response = json.dumps({
        'schema_version': 1,
        'summary': 'PM summary',
        'developer_assignment': {
            'route': route_name,
            'risk': 'LOW',
            'goal': 'Fix snapshot detail persistence',
            'acceptance': ['Keep fixed-shape refusal facts on developer record'],
        },
    })
    args = SimpleNamespace(
        pm_session_id=None, pm_runtime=None, pm_cwd=None, issue=None, continues=None,
    )
    stream = io.StringIO(json.dumps({'request': 'Fix snapshot detail', 'response': response}))
    return task_submission_cli.run_task_record_pm(
        args, store=store, input_stream=stream, return_record=True,
    )


class _FakeBoundary:
    def prepare(self, root, write_paths, state_dirs=()):
        return ['/boundary'], 'a' * 64

    def verify(self, root, write_paths, state_dirs=(), *, runner):
        return {'verified': True, 'policy_sha256': 'a' * 64}


class _FakeSite:
    is_repair = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def route_fields(self):
        return {}


class SnapshotRefusalRecordTests(unittest.TestCase):
    def test_table_covers_every_route_error_recording_place(self):
        cli_path = Path(task_submission_cli.__file__).resolve()
        tree = ast.parse(cli_path.read_text(encoding='utf-8'), filename=str(cli_path))
        discovered = set()
        for node in tree.body:
            if not isinstance(node, ast.FunctionDef):
                continue
            handlers = sorted(
                (
                    inner for inner in ast.walk(node)
                    if (isinstance(inner, ast.ExceptHandler) and
                        _catches_route_error(inner) and
                        _records_developer_outcome(inner))
                ),
                key=lambda handler: (handler.lineno, handler.col_offset),
            )
            for index, _handler in enumerate(handlers, start=1):
                discovered.add((node.name, index))
        self.assertEqual(discovered, set(ROUTE_ERROR_RECORD_PLACES))

    def test_store_accepts_valid_detail_rejects_invalid_and_reads_existing_unchanged(self):
        with tempfile.TemporaryDirectory() as temp:
            store = task_store.TaskStore(Path(temp).resolve())
            legacy = _create_pm_task(store, 'agy')
            legacy_dev = {
                'assignment_id': task_store.new_id(),
                'selection_source': 'PM',
                'state': 'BLOCKED',
                'provider_profile': 'agy',
                'provider_type': 'agy-cli',
                'model': 'm',
                'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
                'session_id': 'dev-' + task_store.new_id(),
                'source_sha': 'a' * 40,
                'source_sha_binding': 'D6_REGISTRY_OBSERVED',
                'read_paths': ['a.py'],
                'write_paths': ['a.py'],
                'acceptance': ['Done'],
                'context_sha256': 'b' * 64,
                'egress_basis': 'Non-sensitive test',
                'input_bytes': 10,
                'max_tokens': None,
                'artifact_format': 'unified_diff',
                'artifact': None,
                'artifact_sha256': None,
                'usage': None,
                'error_code': 'AGY_GIT_STATE_CHANGED_SNAPSHOT',
                'created_at': '2026-12-04T00:00:00Z',
                'owner_assignment_ref': None,
            }
            with mock.patch('llmtool.worker_dispatch.authorize_task_store_change', return_value=None):
                store.update(legacy['task_id'], developer=legacy_dev)
                reloaded_legacy = store.get(legacy['task_id'])
                self.assertNotIn('route_refusal_detail', reloaded_legacy['developer'])

                task = _create_pm_task(store, 'agy')
                with_detail = dict(legacy_dev, route_refusal_detail=dict(FULL_FACTS))
                saved = store.update(task['task_id'], developer=with_detail)
                self.assertEqual(saved['developer']['route_refusal_detail'], FULL_FACTS)
                self.assertEqual(
                    store.get(task['task_id'])['developer']['route_refusal_detail'],
                    FULL_FACTS,
                )

                for status in (-256, 256, 65535):
                    with self.subTest(exit_status=status):
                        wide_detail = dict(FULL_FACTS, git_exit_status=status)
                        wide_task = _create_pm_task(store, 'agy')
                        wide_saved = store.update(
                            wide_task['task_id'],
                            developer=dict(legacy_dev, route_refusal_detail=wide_detail),
                        )
                        self.assertEqual(
                            wide_saved['developer']['route_refusal_detail'],
                            wide_detail,
                        )

                bad_details = (
                    {},
                    'refs',
                    {'snapshot_step': 'refs', 'unknown_key': 'value'},
                    {'snapshot_step': 'BadStep'},
                    {'inner_code': 'bad-code'},
                    {'git_subcommand': 'status --porcelain'},
                    {'git_exit_status': True},
                    {'git_exit_status': 1.5},
                    {'git_exit_status': '0'},
                    {'git_exit_status': 10 ** 600},
                    {'git_state_label': 'bad_label'},
                )
                for bad in bad_details:
                    with self.subTest(bad=bad):
                        with self.assertRaises(LLMToolError) as caught:
                            store.update(
                                task['task_id'],
                                developer=dict(legacy_dev, route_refusal_detail=bad),
                            )
                        self.assertEqual(
                            caught.exception.task_store_error_code,
                            'TASK_ROUTE_REFUSAL_DETAIL_INVALID',
                        )

    def test_detail_size_bound_and_filtering(self):
        self.assertEqual(len(task_store.ROUTE_REFUSAL_DETAIL_KEYS), 5)
        self.assertEqual(task_store.ROUTE_REFUSAL_DETAIL_MAX_BYTES, 512)
        exc = RouteError('AGY_GIT_STATE_CHANGED_SNAPSHOT', facts={
            **FULL_FACTS,
            'extra_secret': 'should_be_dropped',
            'path': '/tmp/secret',
        })
        self.assertEqual(task_submission_cli._route_refusal_detail(exc), FULL_FACTS)
        partial_bad = RouteError('AGY_GIT_STATE_CHANGED_SNAPSHOT', facts={
            'snapshot_step': 'refs',
            'inner_code': 'not-uppercase',
            'git_subcommand': 'git status',
            'git_exit_status': False,
            'git_state_label': 'bad label',
        })
        self.assertEqual(
            task_submission_cli._route_refusal_detail(partial_bad),
            {'snapshot_step': 'refs'},
        )
        self.assertEqual(
            task_submission_cli._route_refusal_detail(
                RouteError('ROUTE_GIT_INSPECTION_FAILED', facts={'git_exit_status': 256}),
            ),
            {'git_exit_status': 256},
        )
        self.assertEqual(
            task_submission_cli._route_refusal_detail(
                RouteError('ROUTE_GIT_INSPECTION_FAILED', facts={'git_exit_status': -256}),
            ),
            {'git_exit_status': -256},
        )
        self.assertIsNone(task_submission_cli._route_refusal_detail(
            RouteError('AGY_RUNNER_FAILED', facts={'exception_type': 'RuntimeError'}),
        ))

    def _run_delegate(self, place, store, exc):
        func_name, site_index = place
        task = _create_pm_task(
            store,
            'agy' if func_name == 'run_task_agy_delegate'
            else 'claude' if func_name == 'run_task_claude_delegate'
            else 'gw-agent',
        )
        repo_root = Path(store.root) / 'repo'
        repo_root.mkdir(exist_ok=True)
        pkg_dir = Path(store.root) / 'gw_pkg'
        (pkg_dir / 'api_agent_gateway').mkdir(parents=True, exist_ok=True)
        os.chmod(pkg_dir, 0o700)
        os.chmod(pkg_dir / 'api_agent_gateway', 0o700)
        agent_id = (
            'agy' if func_name == 'run_task_agy_delegate'
            else 'claude-developer' if func_name == 'run_task_claude_delegate'
            else 'gw-agent'
        )
        registration = SimpleNamespace(
            task_id='d6-' + agent_id,
            trusted_agent_id=agent_id,
            session_ref='s-' + agent_id,
            native_session_id=None,
            root=str(repo_root),
            common_dir=str(repo_root / '.git'),
            branch='task',
            source_sha='a' * 40,
            result_sha='a' * 40,
        )
        snapshot = SimpleNamespace(
            root=str(repo_root),
            common_dir=str(repo_root / '.git'),
            branch='task',
            head='a' * 40,
            clean=True,
        )
        decision = SimpleNamespace(allowed=True, reason_code='OWNER_POLICY_ALLOWED')
        route_cfg = {
            'routes': {
                'agy': {
                    'executable': 'agy', 'denied_dirs': (), 'default_model': 'm',
                    'default_effort': 'low', 'default_timeout': 120, 'max_timeout': 600,
                },
                'claude': {
                    'denied_dirs': (), 'default_model': 'm',
                    'default_effort': 'low', 'default_timeout': 120, 'max_timeout': 600,
                },
                'gw-agent': {
                    'profile_name': 'default',
                    'authorization_ref': '#120',
                    'profile': {
                        'adapter': 'openai-chat-tools',
                        'auth_env': None,
                        'allowed_data_classes': ['synthetic'],
                        'context_cap_tokens': 8192,
                        'max_output_tokens': 1024,
                    },
                    'budgets': {
                        'max_turns': 5, 'max_input_tokens': 10000,
                        'max_output_tokens': 2000, 'max_wall_seconds': 120,
                        'max_tool_result_bytes': 4096, 'max_sent_bytes': 16384,
                    },
                    'allowed_data_classes': ['synthetic'],
                    'default_model': 'm', 'default_effort': 'low',
                    'default_timeout': 120, 'max_timeout': 600,
                    'package_path': str(pkg_dir),
                },
            },
        }
        args = SimpleNamespace(
            task_id=task['task_id'],
            provider=('agy' if func_name == 'run_task_agy_delegate'
                      else 'claude' if func_name == 'run_task_claude_delegate'
                      else 'gw-agent'),
            mode='direct',
            context_stdin=False,
            selection_source='PM',
            executor_task=registration.task_id,
            read_path=['a.py'],
            write_path=['a.py'],
            acceptance=['Keep fixed-shape refusal facts on developer record'],
            egress_basis='Non-sensitive test',
            owner_ref=None,
            timeout=120,
            reassign_from=None,
            repair_packet=None,
            data_class='SYNTHETIC',
            high_debug_ref=None,
            high_debug_task=None,
            high_debug_family=None,
        )

        def failing_runner(*_args, **_kwargs):
            raise exc

        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(
                task_submission_cli, '_delegate_d6_binding', return_value=(registration, snapshot)))
            stack.enter_context(mock.patch(
                'llmtool.worker_dispatch.evaluate', return_value=decision))
            stack.enter_context(mock.patch(
                'llmtool.worker_dispatch.authorize_task_store_change', return_value=None))
            stack.enter_context(mock.patch(
                'llmtool.worker_dispatch.authorize_dispatch', return_value=None))
            stack.enter_context(mock.patch.object(
                task_submission_cli, '_validate_delegate_workflow_grants', return_value=None))
            stack.enter_context(mock.patch.object(
                task_submission_cli, 'load_route_config', return_value=route_cfg))
            stack.enter_context(mock.patch.object(
                task_submission_cli, 'for_platform', return_value=_FakeBoundary()))
            stack.enter_context(mock.patch.object(
                task_submission_cli, '_developer_card_prefix', return_value=('cards', 'b' * 64)))
            stack.enter_context(mock.patch.object(
                task_submission_cli, 'resolve_route_max_prompt_bytes', return_value=1024 * 1024))
            stack.enter_context(mock.patch.object(
                task_submission_cli.task_completion, 'bind_executor_task',
                return_value=(registration, snapshot)))
            stack.enter_context(mock.patch.object(
                task_submission_cli.shutil, 'which', return_value='/fake/cli'))
            stack.enter_context(mock.patch.object(
                task_submission_cli, '_agy_developer_profile', return_value=('m', 'low')))
            stack.enter_context(mock.patch.object(
                task_submission_cli, '_claude_developer_profile',
                return_value=('m', 'low', '/tmp/claude-cfg')))
            stack.enter_context(mock.patch.object(
                task_submission_cli.worker_availability, 'gw_agent_refusal', return_value=None))
            stack.enter_context(mock.patch.object(
                task_submission_cli, '_gw_agent_endpoint',
                return_value=({'type': 'openai-compatible', 'model': 'm',
                               'base_url': 'http://127.0.0.1:8080'}, {'max_tokens': 512})))
            stack.enter_context(mock.patch.object(
                task_submission_cli, 'installed_gateway_stale', return_value=False))
            stack.enter_context(mock.patch.object(
                task_submission_cli, '_gw_agent_developer_profile', return_value=('m', 'low')))
            stack.enter_context(mock.patch.object(
                task_submission_cli.repair_policy, 'gw_agent_max_turns', return_value=5))
            stack.enter_context(mock.patch.object(
                task_submission_cli.gw_agent_callsite, 'SessionCallSite',
                return_value=_FakeSite()))
            stack.enter_context(mock.patch.object(
                task_submission_cli, 'cleanup_audit_copies', return_value=None))
            stack.enter_context(mock.patch.object(task_submission_cli, '_print'))
            if func_name == 'run_task_gw_agent_delegate' and site_index == 1:
                stack.enter_context(mock.patch.object(
                    task_submission_cli.GwAgentRoute, 'validate_profile',
                    side_effect=exc))
            rc = getattr(task_submission_cli, func_name)(
                args, store=store, route_runner=failing_runner,
            )
        self.assertEqual(rc, 1)
        return store.get(task['task_id'])['developer']

    def test_every_route_error_place_records_facts_and_preserves_plain_refusals(self):
        with tempfile.TemporaryDirectory() as temp:
            store = task_store.TaskStore(Path(temp).resolve())
            for place in ROUTE_ERROR_RECORD_PLACES:
                func_name, _site_index = place
                is_gw_config = place == ('run_task_gw_agent_delegate', 1)
                with self.subTest(place=place):
                    with_facts = self._run_delegate(
                        place,
                        store,
                        RouteError('ROUTE_GIT_INSPECTION_FAILED', facts={
                            **FULL_FACTS,
                            'unlisted': 'drop-me',
                        }),
                    )
                    self.assertEqual(with_facts['route_refusal_detail'], FULL_FACTS)
                    expected_state = (
                        'DEVELOPER_UNAVAILABLE'
                        if func_name == 'run_task_gw_agent_delegate'
                        else 'BLOCKED'
                    )
                    expected_code = (
                        'DEVELOPER_GW_AGENT_CONFIG_INVALID'
                        if is_gw_config
                        else 'DEVELOPER_ROUTE_GIT_INSPECTION_FAILED'
                        if func_name == 'run_task_gw_agent_delegate'
                        else 'ROUTE_GIT_INSPECTION_FAILED'
                    )
                    self.assertEqual(with_facts['state'], expected_state)
                    self.assertEqual(with_facts['error_code'], expected_code)

                    without_facts = self._run_delegate(
                        place,
                        store,
                        RouteError('ROUTE_RUNNER_FAILED', facts={'exception_type': 'RuntimeError'}),
                    )
                    self.assertNotIn('route_refusal_detail', without_facts)
                    self.assertEqual(without_facts['state'], expected_state)
                    expected_plain_code = (
                        'DEVELOPER_GW_AGENT_CONFIG_INVALID'
                        if is_gw_config
                        else 'DEVELOPER_ROUTE_RUNNER_FAILED'
                        if func_name == 'run_task_gw_agent_delegate'
                        else 'ROUTE_RUNNER_FAILED'
                    )
                    self.assertEqual(without_facts['error_code'], expected_plain_code)


if __name__ == '__main__':
    unittest.main()
