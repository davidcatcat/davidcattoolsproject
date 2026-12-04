"""#3347: persist fixed snapshot/git refusal detail on Task developer records."""

import ast
import contextlib
import copy
import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from llmtool import task_store
from llmtool import task_submission_cli
from llmtool.developer_routes import RouteError
from llmtool.errors import LLMToolError


HEAD_SHA = 'a' * 40
POLICY_SHA = 'b' * 64

# Every function in task_submission_cli.py that records a RouteError of a direct
# Developer run onto a Task's developer record.
ROUTE_ERROR_RECORD_PLACES = (
    'run_task_agy_delegate',
    'run_task_claude_delegate',
    'run_task_gw_agent_delegate',
)


class _FakeBoundary:
    def prepare(self, root, paths, state_dirs=()):
        return (), POLICY_SHA

    def verify(self, root, paths, state_dirs=(), *, runner):
        return {'verified': True, 'policy_sha256': POLICY_SHA}


def _make_task_record(store, route_name, worktree):
    task_id = '1' * 32
    run_id = '2' * 32
    prompt = 'Fix snapshot refusal recording'
    response = json.dumps({
        'schema_version': 1,
        'summary': 'Dispatch to Developer',
        'developer_assignment': {
            'route': route_name,
            'risk': 'LOW',
            'goal': 'Fix bug',
            'acceptance': ['Done'],
        },
    })
    record = task_submission_cli._record(
        task_id, run_id, 'pm-' + ('9' * 32), 'active-pm-runtime', prompt,
        state='PM_RESPONDED', provider_type='active-pm-runtime', model=None,
        backend='ACTIVE_PM_RUNTIME_NO_PROVIDER_CALL',
        request_sha=hashlib.sha256(prompt.encode('utf-8')).hexdigest(),
    )
    record.update(
        pm_route_binding={'type': 'active-pm-runtime', 'model': None, 'base_url': None},
        response=response,
        pm_assignment={
            'schema_version': 1,
            'route': route_name,
            'risk': 'LOW',
            'goal': 'Fix bug',
            'acceptance': ['Done'],
        },
        pm_provenance={
            'source': 'ACTIVE_PM_RUNTIME',
            'provider_invoked': False,
            'native_session_id_status': 'UNAVAILABLE',
            'usage_status': 'UNKNOWN',
            'session_restored': False,
            'automatic_callback': False,
        },
    )
    record['record_sha256'] = task_store._digest(record)
    store._write(record, create=True)
    return task_id, run_id


def _make_args(task_id, route_name):
    return SimpleNamespace(
        task_id=task_id,
        provider=route_name,
        mode='direct',
        context_stdin=False,
        selection_source='PM',
        executor_task='d6-test',
        read_path=['out.txt'],
        write_path=['out.txt'],
        acceptance=['Done'],
        egress_basis='Unit test synthetic basis',
        data_class='SYNTHETIC' if route_name == 'gw-agent' else None,
        owner_ref=None,
        timeout=None,
        reassign_from=None,
        repair_packet=None,
        quota_basis=None,
    )


def _node_handles_route_error_and_writes_developer(func_node):
    """Return True if func_node has an `except RouteError` that persists developer."""
    for child in ast.walk(func_node):
        if not isinstance(child, ast.ExceptHandler):
            continue
        exc_type = child.type
        if isinstance(exc_type, ast.Name) and exc_type.id == 'RouteError':
            src = ast.unparse(child)
            if ('compare_and_update' in src or 'store.update' in src or
                    'persist_failure' in src):
                return True
    return False


class SnapshotRefusalRecord3347Tests(unittest.TestCase):
    def test_table_covers_every_route_error_recording_place(self):
        cli_path = (
            Path(__file__).resolve().parent.parent /
            'llmtool' / 'task_submission_cli.py'
        )
        tree = ast.parse(cli_path.read_text(encoding='utf-8'))
        found = {
            node.name
            for node in tree.body
            if isinstance(node, ast.FunctionDef) and
            _node_handles_route_error_and_writes_developer(node)
        }
        self.assertEqual(found, set(ROUTE_ERROR_RECORD_PLACES))

    def _run_route_error_case(self, route_name, exc):
        with tempfile.TemporaryDirectory() as temp:
            tmp = Path(temp)
            store = task_store.TaskStore(tmp / 'store')
            worktree = tmp / 'worktree'
            worktree.mkdir()
            (worktree / 'out.txt').write_text('ok\n', encoding='utf-8')
            config_dir = tmp / 'claude_cfg'
            config_dir.mkdir()
            pkg_dir = tmp / 'gateway_pkg'
            gateway_dir = pkg_dir / 'api_agent_gateway'
            gateway_dir.mkdir(parents=True)
            pkg_dir.chmod(0o755)
            gateway_dir.chmod(0o755)
            task_id, _run_id = _make_task_record(store, route_name, worktree)
            args = _make_args(task_id, route_name)

            agent_id = {
                'agy': 'agy-developer',
                'claude': 'claude-developer',
                'gw-agent': 'gw-agent',
            }[route_name]
            registration = SimpleNamespace(
                task_id='d6-test',
                trusted_agent_id=agent_id,
                session_ref='sess-1',
                native_session_id=None,
                root=str(worktree),
                common_dir=str(worktree / '.git'),
                branch='task-branch',
                source_sha=HEAD_SHA,
                result_sha=HEAD_SHA,
                env2_pass_marker=None,
            )
            snapshot = SimpleNamespace(
                root=str(worktree),
                common_dir=str(worktree / '.git'),
                branch='task-branch',
                head=HEAD_SHA,
                clean=True,
            )
            route_cfg = copy.deepcopy(task_submission_cli.load_route_config())
            route_cfg['routes']['gw-agent']['package_path'] = str(pkg_dir)

            def failing_runner(*_args, **_kwargs):
                raise exc

            stack = contextlib.ExitStack()
            with stack:
                stack.enter_context(mock.patch.object(
                    task_submission_cli, '_delegate_d6_binding',
                    return_value=(registration, snapshot)))
                stack.enter_context(mock.patch.object(
                    task_submission_cli.task_completion, 'bind_executor_task',
                    return_value=(registration, snapshot)))
                stack.enter_context(mock.patch.object(
                    task_submission_cli, '_delegate_chain_gate',
                    side_effect=lambda _a, _s, _b, claim: claim()))
                stack.enter_context(mock.patch.object(
                    task_submission_cli, '_developer_card_prefix',
                    return_value=('', 'c' * 64)))
                stack.enter_context(mock.patch.object(
                    task_submission_cli.worker_dispatch, 'evaluate',
                    side_effect=lambda worker_key, *_args, **_kwargs: (
                        task_submission_cli.worker_dispatch.PolicyDecision(
                            worker_key, True, 'OWNER_POLICY_ALLOWED', POLICY_SHA))))
                stack.enter_context(mock.patch.object(
                    task_submission_cli.worker_dispatch, 'authorize_dispatch',
                    return_value=None))
                stack.enter_context(mock.patch.object(
                    task_submission_cli, 'for_platform',
                    return_value=_FakeBoundary()))
                stack.enter_context(mock.patch.object(
                    task_submission_cli.shutil, 'which',
                    return_value='/fake/cli'))
                stack.enter_context(mock.patch.object(
                    task_submission_cli, 'load_route_config',
                    return_value=route_cfg))
                stack.enter_context(mock.patch.object(
                    task_submission_cli, '_agy_developer_profile',
                    return_value=('gemini-2.5-pro', 'low')))
                stack.enter_context(mock.patch.object(
                    task_submission_cli, '_claude_developer_profile',
                    return_value=('claude-sonnet-4-20250514', 'medium', str(config_dir))))
                stack.enter_context(mock.patch.object(
                    task_submission_cli, '_gw_agent_developer_profile',
                    return_value=('qwen3-coder', 'low')))
                stack.enter_context(mock.patch.object(
                    task_submission_cli.worker_availability, 'gw_agent_refusal',
                    return_value=None))
                stack.enter_context(mock.patch.object(
                    task_submission_cli.worker_availability, 'record_gw_agent_failure',
                    return_value=None))
                stack.enter_context(mock.patch.object(
                    task_submission_cli, '_gw_agent_endpoint',
                    return_value=(
                        {'type': 'openai-compatible', 'model': 'qwen3-coder',
                         'base_url': 'http://127.0.0.1:8080'},
                        {'max_tokens': 4096},
                    )))
                stack.enter_context(mock.patch.object(
                    task_submission_cli, 'installed_gateway_stale',
                    return_value=False))
                stack.enter_context(mock.patch.object(
                    task_submission_cli.repair_policy, 'gw_agent_max_turns',
                    return_value=10))
                stack.enter_context(mock.patch.object(
                    task_submission_cli, 'cleanup_audit_copies',
                    return_value=None))
                stack.enter_context(mock.patch.object(
                    task_submission_cli.gw_agent_callsite, 'SessionCallSite',
                    return_value=contextlib.nullcontext(SimpleNamespace(
                        is_repair=False,
                        route_fields=lambda: {},
                    ))))
                stack.enter_context(mock.patch.object(
                    task_submission_cli, '_print',
                    return_value=None))

                runner_fn = {
                    'run_task_agy_delegate': task_submission_cli.run_task_agy_delegate,
                    'run_task_claude_delegate': task_submission_cli.run_task_claude_delegate,
                    'run_task_gw_agent_delegate': task_submission_cli.run_task_gw_agent_delegate,
                }[f'run_task_{route_name.replace("-", "_")}_delegate']
                rc = runner_fn(args, store=store, route_runner=failing_runner)
                self.assertEqual(rc, 1)
                return store.get(task_id)['developer']

    def test_all_route_error_places_record_facts_when_present_and_omit_when_absent(self):
        facts = {
            'git_state_label': 'PRE_SPAWN_SNAPSHOT',
            'snapshot_step': 'refs',
            'git_subcommand': 'for-each-ref',
            'git_exit_status': 1,
            'inner_code': 'GIT_INSPECTION_FAILED',
        }
        place_to_route = {
            'run_task_agy_delegate': ('agy', 'AGY'),
            'run_task_claude_delegate': ('claude', 'CLAUDE'),
            'run_task_gw_agent_delegate': ('gw-agent', 'GW_AGENT'),
        }
        self.assertEqual(set(place_to_route), set(ROUTE_ERROR_RECORD_PLACES))

        for place, (route_name, prefix) in place_to_route.items():
            with self.subTest(place=place, case='with_facts'):
                dev = self._run_route_error_case(
                    route_name,
                    RouteError(f'{prefix}_GIT_STATE_CHANGED_PRE_SPAWN_SNAPSHOT', facts=facts),
                )
                expected_code = (
                    f'DEVELOPER_{prefix}_GIT_STATE_CHANGED_PRE_SPAWN_SNAPSHOT'
                    if route_name == 'gw-agent'
                    else f'{prefix}_GIT_STATE_CHANGED_PRE_SPAWN_SNAPSHOT'
                )
                expected_state = (
                    'DEVELOPER_UNAVAILABLE' if route_name == 'gw-agent' else 'BLOCKED'
                )
                self.assertEqual(dev['state'], expected_state)
                self.assertEqual(dev['error_code'], expected_code)
                self.assertEqual(dev['refusal_detail'], facts)

            with self.subTest(place=place, case='without_facts'):
                dev = self._run_route_error_case(
                    route_name,
                    RouteError(f'{prefix}_RUNNER_FAILED',
                               facts={'exception_type': 'RuntimeError'}),
                )
                expected_code = (
                    f'DEVELOPER_{prefix}_RUNNER_FAILED'
                    if route_name == 'gw-agent'
                    else f'{prefix}_RUNNER_FAILED'
                )
                expected_state = (
                    'DEVELOPER_UNAVAILABLE' if route_name == 'gw-agent' else 'BLOCKED'
                )
                self.assertEqual(dev['state'], expected_state)
                self.assertEqual(dev['error_code'], expected_code)
                self.assertNotIn('refusal_detail', dev)

    def test_extract_refusal_detail_drops_unknown_keys_and_invalid_shapes(self):
        exc = RouteError('AGY_GIT_STATE_CHANGED_SNAPSHOT', facts={
            'snapshot_step': 'refs',
            'inner_code': 'GIT_INSPECTION_FAILED',
            'git_subcommand': 'for-each-ref',
            'git_exit_status': 128,
            'git_state_label': 'SNAPSHOT',
            'extra_key': 'secret',
            'changed_files': ['out.txt'],
        })
        self.assertEqual(task_submission_cli._extract_refusal_detail(exc), {
            'snapshot_step': 'refs',
            'inner_code': 'GIT_INSPECTION_FAILED',
            'git_subcommand': 'for-each-ref',
            'git_exit_status': 128,
            'git_state_label': 'SNAPSHOT',
        })

        partial_bad = RouteError('AGY_GIT_STATE_CHANGED_SNAPSHOT', facts={
            'snapshot_step': 'BAD STEP!',
            'inner_code': 'lowercase',
            'git_subcommand': 'status;bad',
            'git_exit_status': True,
            'git_state_label': 'SNAPSHOT',
        })
        self.assertEqual(task_submission_cli._extract_refusal_detail(partial_bad), {
            'git_state_label': 'SNAPSHOT',
        })

        all_bad = RouteError('AGY_GIT_STATE_CHANGED_SNAPSHOT', facts={
            'snapshot_step': 'BAD',
            'git_exit_status': '128',
            'exception_type': 'OSError',
        })
        self.assertIsNone(task_submission_cli._extract_refusal_detail(all_bad))

    def test_store_validates_refusal_detail_and_reads_existing_records_unchanged(self):
        with tempfile.TemporaryDirectory() as temp:
            store = task_store.TaskStore(Path(temp) / 'store')
            task_id, _run_id = _make_task_record(store, 'agy', Path(temp))
            record = store.get(task_id)
            record['developer'] = {
                'assignment_id': '3' * 32,
                'selection_source': 'PM',
                'state': 'BLOCKED',
                'provider_profile': 'agy',
                'provider_type': 'agy-cli',
                'model': 'gemini-2.5-pro',
                'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
                'session_id': 'dev-' + ('4' * 32),
                'source_sha': HEAD_SHA,
                'source_sha_binding': 'D6_REGISTRY_OBSERVED',
                'read_paths': ['out.txt'],
                'write_paths': ['out.txt'],
                'acceptance': ['Done'],
                'context_sha256': '5' * 64,
                'egress_basis': 'test',
                'input_bytes': 100,
                'max_tokens': None,
                'artifact_format': 'unified_diff',
                'artifact': None,
                'artifact_sha256': None,
                'usage': None,
                'error_code': 'AGY_GIT_STATE_CHANGED_SNAPSHOT',
                'execution': None,
                'created_at': record['created_at'],
                'owner_assignment_ref': None,
            }

            # Existing record without refusal_detail validates and reads unchanged.
            legacy = json.loads(json.dumps(record))
            legacy['record_sha256'] = task_store._digest(legacy)
            task_store._validate(legacy)
            store._write(legacy, create=False)
            self.assertNotIn('refusal_detail', store.get(task_id)['developer'])

            # Record with valid refusal_detail validates and reads back.
            valid_detail = {
                'snapshot_step': 'refs',
                'inner_code': 'GIT_INSPECTION_FAILED',
                'git_subcommand': 'for-each-ref',
                'git_exit_status': 1,
                'git_state_label': 'PRE_SPAWN_SNAPSHOT',
            }
            with_detail = json.loads(json.dumps(record))
            with_detail['developer']['refusal_detail'] = valid_detail
            with_detail['record_sha256'] = task_store._digest(with_detail)
            task_store._validate(with_detail)
            store._write(with_detail, create=False)
            self.assertEqual(store.get(task_id)['developer']['refusal_detail'], valid_detail)

            # Invalid refusal_detail shapes and unknown keys are rejected.
            bad_details = (
                {},
                'not-a-dict',
                {'snapshot_step': 'refs', 'unknown': 'x'},
                {'snapshot_step': 'UPPER'},
                {'inner_code': 'lower'},
                {'git_subcommand': 'status bad'},
                {'git_exit_status': True},
                {'git_exit_status': '1'},
                {'git_state_label': 'lower'},
                {'snapshot_step': 'a' * 65},
            )
            for bad in bad_details:
                with self.subTest(bad=bad):
                    candidate = json.loads(json.dumps(record))
                    candidate['developer']['refusal_detail'] = bad
                    candidate['record_sha256'] = task_store._digest(candidate)
                    with self.assertRaises(LLMToolError):
                        task_store._validate(candidate)


if __name__ == '__main__':
    unittest.main()
