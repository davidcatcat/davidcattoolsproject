"""#3347 child B: persist bounded snapshot/Git-state refusal facts on developer records."""

import ast
import contextlib
import hashlib
import io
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


class _FakeBoundary:
    def prepare(self, root, paths, state_dirs=()):
        return (), POLICY_SHA

    def verify(self, root, paths, state_dirs=(), *, runner):
        return {'verified': True, 'policy_sha256': POLICY_SHA}


def _make_task_record(root, route_name, *, task_id, run_id):
    prompt = 'Update target.py'
    record = task_submission_cli._record(
        task_id, run_id, 'pm-test', 'codex', prompt,
        state='PM_RESPONDED', provider_type='openai-compatible',
        model='gpt-5', backend='EPHEMERAL_SINGLE_CALL',
        request_sha=hashlib.sha256(prompt.encode('utf-8')).hexdigest(),
    )
    record['pm_route_binding'] = {
        'type': 'openai-compatible',
        'model': 'gpt-5',
        'base_url': None,
    }
    assignment = {
        'route': route_name,
        'risk': 'LOW',
        'goal': 'Update target.py',
        'acceptance': ['Done'],
    }
    record['response'] = json.dumps({
        'schema_version': 1,
        'summary': 'ok',
        'developer_assignment': assignment,
    })
    record['pm_assignment'] = {'schema_version': 1, **assignment}
    return record


def _make_registration(root, agent_id):
    return SimpleNamespace(
        task_id='d6-test',
        trusted_agent_id=agent_id,
        root=str(root),
        common_dir=str(root / '.git'),
        branch='task-branch',
        session_ref='sess-1',
        native_session_id=None,
        source_sha=HEAD_SHA,
        result_sha=HEAD_SHA,
        state='ACTIVE',
    )


def _make_snapshot(root):
    return SimpleNamespace(
        root=str(root),
        common_dir=str(root / '.git'),
        branch='task-branch',
        head=HEAD_SHA,
        clean=True,
    )


def _run_agy_case(store, root, task_id, exc):
    args = SimpleNamespace(
        task_id=task_id,
        provider='agy',
        mode='direct',
        selection_source='PM',
        executor_task='d6-test',
        read_path=['target.py'],
        write_path=['target.py'],
        acceptance=['Done'],
        egress_basis='test',
        owner_ref=None,
        timeout=30,
    )
    registration = _make_registration(root, 'agy-developer')
    snapshot = _make_snapshot(root)
    route_config = {
        'routes': {
            'agy': {
                'executable': 'agy',
                'denied_dirs': [],
                'default_timeout': 600,
                'max_timeout': 18000,
                'max_prompt_bytes': 5 * 1024 * 1024,
            },
        },
    }

    def failing_runner(*_args, **_kwargs):
        raise exc

    with contextlib.ExitStack() as stack:
        stack.enter_context(mock.patch.object(
            task_submission_cli, '_delegate_d6_binding', return_value=(registration, snapshot)))
        stack.enter_context(mock.patch.object(
            task_submission_cli.task_completion, 'bind_executor_task',
            return_value=(registration, snapshot)))
        stack.enter_context(mock.patch.object(
            task_submission_cli.worker_dispatch, 'evaluate',
            return_value=task_submission_cli.worker_dispatch.PolicyDecision(
                'agy', True, 'OWNER_POLICY_ALLOWED', POLICY_SHA)))
        stack.enter_context(mock.patch.object(
            task_submission_cli.worker_dispatch, 'authorize_dispatch', return_value=None))
        stack.enter_context(mock.patch.object(
            task_submission_cli, 'load_route_config', return_value=route_config))
        stack.enter_context(mock.patch.object(
            task_submission_cli, '_agy_developer_profile',
            return_value=('gemini-2.5-pro', 'medium')))
        stack.enter_context(mock.patch.object(
            task_submission_cli.shutil, 'which', return_value='/fake/agy'))
        stack.enter_context(mock.patch.object(
            task_submission_cli, '_developer_card_prefix', return_value=('', 'c' * 64)))
        stack.enter_context(mock.patch.object(
            task_submission_cli, '_remote_receipt_test_policy', return_value='LOCAL'))
        stack.enter_context(mock.patch.object(
            task_submission_cli, 'for_platform', return_value=_FakeBoundary()))
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        rc = task_submission_cli.run_task_agy_delegate(
            args, store=store, route_runner=failing_runner)
    return rc, store.get(task_id)['developer']


def _run_claude_case(store, root, task_id, exc):
    args = SimpleNamespace(
        task_id=task_id,
        provider='claude',
        mode='direct',
        selection_source='PM',
        executor_task='d6-test',
        read_path=['target.py'],
        write_path=['target.py'],
        acceptance=['Done'],
        egress_basis='test',
        owner_ref=None,
        timeout=30,
    )
    registration = _make_registration(root, 'claude-developer')
    snapshot = _make_snapshot(root)
    route_config = {
        'routes': {
            'claude': {
                'executable': 'claude',
                'denied_dirs': [],
                'default_timeout': 600,
                'max_timeout': 18000,
                'max_prompt_bytes': 5 * 1024 * 1024,
            },
        },
    }

    def failing_runner(*_args, **_kwargs):
        raise exc

    with contextlib.ExitStack() as stack:
        stack.enter_context(mock.patch.object(
            task_submission_cli, '_delegate_d6_binding', return_value=(registration, snapshot)))
        stack.enter_context(mock.patch.object(
            task_submission_cli.task_completion, 'bind_executor_task',
            return_value=(registration, snapshot)))
        stack.enter_context(mock.patch.object(
            task_submission_cli.worker_dispatch, 'evaluate',
            return_value=task_submission_cli.worker_dispatch.PolicyDecision(
                'claude-developer', True, 'OWNER_POLICY_ALLOWED', POLICY_SHA)))
        stack.enter_context(mock.patch.object(
            task_submission_cli.worker_dispatch, 'authorize_dispatch', return_value=None))
        stack.enter_context(mock.patch.object(
            task_submission_cli, 'load_route_config', return_value=route_config))
        stack.enter_context(mock.patch.object(
            task_submission_cli, '_claude_developer_profile',
            return_value=('claude-sonnet-4-20250514', 'medium', str(root))))
        stack.enter_context(mock.patch.object(
            task_submission_cli.shutil, 'which', return_value='/fake/claude'))
        stack.enter_context(mock.patch.object(
            task_submission_cli, '_developer_card_prefix', return_value=('', 'c' * 64)))
        stack.enter_context(mock.patch.object(
            task_submission_cli, '_remote_receipt_test_policy', return_value='LOCAL'))
        stack.enter_context(mock.patch.object(
            task_submission_cli, 'for_platform', return_value=_FakeBoundary()))
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        rc = task_submission_cli.run_task_claude_delegate(
            args, store=store, route_runner=failing_runner)
    return rc, store.get(task_id)['developer']


def _run_gw_agent_case(store, root, task_id, exc):
    args = SimpleNamespace(
        task_id=task_id,
        provider='gw-agent',
        mode='direct',
        selection_source='PM',
        executor_task='d6-test',
        read_path=['target.py'],
        write_path=['target.py'],
        acceptance=['Done'],
        egress_basis='test',
        data_class='SYNTHETIC',
        timeout=30,
    )
    registration = _make_registration(root, 'gw-agent-developer')
    snapshot = _make_snapshot(root)
    route_config = {
        'routes': {
            'gw-agent': {
                'profile': {
                    'context_cap_tokens': 32768,
                    'max_output_tokens': 4096,
                },
                'budgets': {
                    'max_turns': 10,
                    'max_input_tokens': 100000,
                    'max_output_tokens': 10000,
                    'max_wall_seconds': 600,
                    'max_tool_result_bytes': 65536,
                    'max_sent_bytes': 1048576,
                },
                'allowed_data_classes': ['synthetic'],
                'package_path': str(root),
                'default_timeout': 600,
                'max_timeout': 18000,
            },
        },
    }
    fake_site = SimpleNamespace(
        is_repair=False,
        route_fields=lambda: {
            'session_home': str(root / 'gw-home'),
            'audit_copy_path': str(root / 'gw-audit.jsonl'),
        },
    )
    site_cm = mock.MagicMock()
    site_cm.__enter__.return_value = fake_site
    site_cm.__exit__.return_value = False

    def failing_runner(*_args, **_kwargs):
        raise exc

    with contextlib.ExitStack() as stack:
        stack.enter_context(mock.patch.object(
            task_submission_cli.worker_availability, 'gw_agent_refusal', return_value=None))
        stack.enter_context(mock.patch.object(
            task_submission_cli.worker_availability, 'record_gw_agent_failure', return_value=None))
        stack.enter_context(mock.patch.object(
            task_submission_cli, '_delegate_d6_binding', return_value=(registration, snapshot)))
        stack.enter_context(mock.patch.object(
            task_submission_cli.task_completion, 'bind_executor_task',
            return_value=(registration, snapshot)))
        stack.enter_context(mock.patch.object(
            task_submission_cli.worker_dispatch, 'evaluate',
            return_value=task_submission_cli.worker_dispatch.PolicyDecision(
                'gw-agent', True, 'OWNER_POLICY_ALLOWED', POLICY_SHA)))
        stack.enter_context(mock.patch.object(
            task_submission_cli.worker_dispatch, 'authorize_dispatch', return_value=None))
        stack.enter_context(mock.patch.object(
            task_submission_cli, 'load_route_config', return_value=route_config))
        stack.enter_context(mock.patch.object(
            task_submission_cli, '_gw_agent_endpoint',
            return_value=(
                {'type': 'openai-compatible', 'model': 'qwen-test',
                 'base_url': 'https://gateway.invalid'},
                {'max_tokens': 4096},
            )))
        stack.enter_context(mock.patch.object(
            task_submission_cli, 'installed_gateway_stale', return_value=False))
        stack.enter_context(mock.patch.object(
            task_submission_cli, '_gw_agent_developer_profile',
            return_value=('qwen-test', 'low')))
        stack.enter_context(mock.patch.object(
            task_submission_cli, '_remote_receipt_test_policy', return_value='LOCAL'))
        stack.enter_context(mock.patch.object(
            task_submission_cli, 'for_platform', return_value=_FakeBoundary()))
        stack.enter_context(mock.patch.object(
            task_submission_cli.gw_agent_callsite, 'SessionCallSite', return_value=site_cm))
        stack.enter_context(mock.patch.object(
            task_submission_cli, 'cleanup_audit_copies', return_value=None))
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        rc = task_submission_cli.run_task_gw_agent_delegate(
            args, store=store, route_runner=failing_runner)
    return rc, store.get(task_id)['developer']


# Every place in task_submission_cli.py that records a RouteError of a direct Developer run.
# Tuple: (function_name, route_name, runner_helper, expected_state, error_prefix)
ROUTE_ERROR_RECORD_PLACES = (
    ('run_task_agy_delegate', 'agy', _run_agy_case, 'BLOCKED', ''),
    ('run_task_claude_delegate', 'claude', _run_claude_case, 'BLOCKED', ''),
    ('run_task_gw_agent_delegate', 'gw-agent', _run_gw_agent_case,
     'DEVELOPER_UNAVAILABLE', 'DEVELOPER_'),
)


def _is_route_error_type(node):
    if isinstance(node, ast.Name):
        return node.id == 'RouteError'
    if isinstance(node, ast.Tuple):
        return any(_is_route_error_type(item) for item in node.elts)
    return False


class SnapshotRefusalRecordTests(unittest.TestCase):
    def test_table_covers_every_direct_route_error_record_place(self):
        source_path = Path(task_submission_cli.__file__)
        tree = ast.parse(source_path.read_text(encoding='utf-8'))
        found_with_binding = set()
        found_without_binding = []
        for node in tree.body:
            if not isinstance(node, ast.FunctionDef):
                continue
            for child in ast.walk(node):
                if isinstance(child, ast.ExceptHandler) and _is_route_error_type(child.type):
                    if child.name is not None:
                        found_with_binding.add(node.name)
                    elif node.name.startswith('run_task_') and node.name.endswith('_delegate'):
                        found_without_binding.append(node.name)
        self.assertEqual(
            found_with_binding,
            {entry[0] for entry in ROUTE_ERROR_RECORD_PLACES},
        )
        # Only pre-run config validation in run_task_gw_agent_delegate catches bare RouteError.
        self.assertEqual(found_without_binding, ['run_task_gw_agent_delegate'])

    def test_refusal_with_and_without_facts_across_all_routes(self):
        full_facts = {
            'snapshot_step': 'head',
            'inner_code': 'GIT_INSPECTION_FAILED',
            'git_subcommand': 'rev-parse',
            'git_exit_status': 128,
            'git_state_label': 'SNAPSHOT',
        }
        subset_facts = {
            'snapshot_step': 'status',
            'inner_code': 'GIT_INSPECTION_UNAVAILABLE',
        }
        for index, (fn_name, route_name, runner_fn, expected_state, prefix) in enumerate(
            ROUTE_ERROR_RECORD_PLACES
        ):
            with self.subTest(place=fn_name):
                with tempfile.TemporaryDirectory() as temp:
                    root = Path(temp) / 'worktree'
                    root.mkdir()
                    (root / 'target.py').write_text('value = 1\n', encoding='utf-8')
                    store = task_store.TaskStore(root=Path(temp) / 'store')

                    # 1. Full 5 facts
                    task_id_1 = f'{index}1' * 16
                    store.create(_make_task_record(
                        root, route_name, task_id=task_id_1, run_id='a' * 32))
                    rc, dev = runner_fn(
                        store, root, task_id_1,
                        RouteError('ROUTE_GIT_INSPECTION_FAILED', facts=full_facts),
                    )
                    self.assertEqual(rc, 1)
                    self.assertEqual(dev['state'], expected_state)
                    self.assertEqual(dev['error_code'], prefix + 'ROUTE_GIT_INSPECTION_FAILED')
                    self.assertEqual(dev['snapshot_refusal_detail'], full_facts)

                    # 2. Subset of facts
                    task_id_2 = f'{index}2' * 16
                    store.create(_make_task_record(
                        root, route_name, task_id=task_id_2, run_id='b' * 32))
                    rc, dev_sub = runner_fn(
                        store, root, task_id_2,
                        RouteError('ROUTE_GIT_INSPECTION_FAILED', facts=subset_facts),
                    )
                    self.assertEqual(rc, 1)
                    self.assertEqual(dev_sub['state'], expected_state)
                    self.assertEqual(dev_sub['snapshot_refusal_detail'], subset_facts)

                    # 3. Refusal without snapshot refusal facts leaves record as on main
                    task_id_3 = f'{index}3' * 16
                    store.create(_make_task_record(
                        root, route_name, task_id=task_id_3, run_id='c' * 32))
                    rc, dev_plain = runner_fn(
                        store, root, task_id_3,
                        RouteError(f'{route_name.upper().replace("-", "_")}_EXIT_NONZERO'),
                    )
                    self.assertEqual(rc, 1)
                    self.assertEqual(dev_plain['state'], expected_state)
                    self.assertNotIn('snapshot_refusal_detail', dev_plain)

    def test_non_conforming_facts_are_dropped(self):
        mixed_facts = {
            'snapshot_step': 'branch_ref',
            'inner_code': 'GIT_OUTPUT_INVALID',
            'git_subcommand': 'rev parse',  # invalid: space
            'git_exit_status': True,        # invalid: bool, not int
            'git_state_label': 'PRE_SPAWN_SNAPSHOT',
            'changed_files': ['secret.txt'],
            'extra_key': 'bad-value',
        }
        only_invalid_facts = {
            'snapshot_step': 'BAD STEP',
            'inner_code': 'lowercase',
            'git_subcommand': '/usr/bin/git',
            'git_exit_status': '128',
            'git_state_label': 'bad-label',
            'unknown': 'value',
        }
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'worktree'
            root.mkdir()
            (root / 'target.py').write_text('value = 1\n', encoding='utf-8')
            store = task_store.TaskStore(root=Path(temp) / 'store')

            task_id_1 = 'd' * 32
            store.create(_make_task_record(root, 'agy', task_id=task_id_1, run_id='e' * 32))
            rc, dev = _run_agy_case(
                store, root, task_id_1,
                RouteError('AGY_GIT_STATE_CHANGED_PRE_SPAWN_SNAPSHOT', facts=mixed_facts),
            )
            self.assertEqual(rc, 1)
            self.assertEqual(
                dev['snapshot_refusal_detail'],
                {
                    'snapshot_step': 'branch_ref',
                    'inner_code': 'GIT_OUTPUT_INVALID',
                    'git_state_label': 'PRE_SPAWN_SNAPSHOT',
                },
            )

            task_id_2 = 'f' * 32
            store.create(_make_task_record(root, 'agy', task_id=task_id_2, run_id='0' * 32))
            rc, dev_none = _run_agy_case(
                store, root, task_id_2,
                RouteError('ROUTE_GIT_INSPECTION_FAILED', facts=only_invalid_facts),
            )
            self.assertEqual(rc, 1)
            self.assertNotIn('snapshot_refusal_detail', dev_none)

    def test_task_store_validation_and_size_bound(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'worktree'
            root.mkdir()
            record = _make_task_record(root, 'agy', task_id='1' * 32, run_id='2' * 32)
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
                'read_paths': ['target.py'],
                'write_paths': ['target.py'],
                'acceptance': ['Done'],
                'context_sha256': '5' * 64,
                'egress_basis': 'test',
                'input_bytes': 100,
                'max_tokens': None,
                'artifact_format': 'unified_diff',
                'artifact': None,
                'artifact_sha256': None,
                'usage': None,
                'error_code': 'ROUTE_GIT_INSPECTION_FAILED',
                'execution': None,
                'created_at': record['created_at'],
                'owner_assignment_ref': None,
            }

            # Existing record without snapshot_refusal_detail remains valid.
            baseline = json.loads(json.dumps(record))
            baseline['record_sha256'] = task_store._digest(baseline)
            task_store._validate(baseline)

            # Valid detail with all 5 keys is accepted and within the stated size bound.
            valid_detail = {
                'snapshot_step': 'head',
                'inner_code': 'GIT_INSPECTION_FAILED',
                'git_subcommand': 'rev-parse',
                'git_exit_status': 128,
                'git_state_label': 'SNAPSHOT',
            }
            encoded = json.dumps(
                valid_detail, ensure_ascii=True, sort_keys=True, separators=(',', ':')
            ).encode('ascii')
            self.assertLessEqual(len(encoded), task_store.SNAPSHOT_REFUSAL_DETAIL_MAX_BYTES)
            accepted = json.loads(json.dumps(record))
            accepted['developer']['snapshot_refusal_detail'] = valid_detail
            accepted['record_sha256'] = task_store._digest(accepted)
            task_store._validate(accepted)

            # Invalid details are rejected by the store.
            bad_details = (
                {},
                ['head'],
                'head',
                {'snapshot_step': 'head', 'unknown_key': 'x'},
                {'snapshot_step': 'BAD_STEP'},
                {'inner_code': 'lowercase'},
                {'git_subcommand': 'rev parse'},
                {'git_exit_status': True},
                {'git_exit_status': '128'},
                {'git_exit_status': 100000},
                {'git_state_label': 'bad-label'},
            )
            for bad in bad_details:
                candidate = json.loads(json.dumps(record))
                candidate['developer']['snapshot_refusal_detail'] = bad
                candidate['record_sha256'] = task_store._digest(candidate)
                with self.assertRaises(LLMToolError):
                    task_store._validate(candidate)


if __name__ == '__main__':
    unittest.main()
