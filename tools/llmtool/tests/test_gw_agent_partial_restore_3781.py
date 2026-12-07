"""#3781: gw-agent partial diff save and D6 restore on ended failure.

Test data (Owner #763 A): plain English prose and synthetic sentinel markers
only. Sensitive-screen redaction tests monkeypatch ``_emitted_sensitive`` and
contain no credential-shaped strings.
"""

from argparse import Namespace
from contextlib import ExitStack, redirect_stdout
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from llmtool import gw_agent_partial_restore as partial_restore
from llmtool import task_advance
from llmtool import task_store
from llmtool import task_submission_cli as cli
from llmtool import worker_dispatch
from llmtool.developer_routes import RouteError
from llmtool.task_store import TaskStore


MODEL = 'fixture-home-model'
D6 = 'home-partial-restore-d6'
SESSION_REF = 'home partial restore fixture session'
EGRESS = 'Synthetic fixture prose only.'
DATA_CLASS = 'SYNTHETIC'
ACCEPTANCE = ['Restore touched write paths on ended gw-agent failure.']
POLICY_SHA = hashlib.sha256(b'home partial restore fixture policy').hexdigest()
ROUTE_CONFIG = {
    'profile': {'context_cap_tokens': 32768, 'max_output_tokens': 4096},
    'allowed_data_classes': ['synthetic', 'public_repo'],
    'budgets': {
        'max_turns': 8,
        'max_input_tokens': 200000,
        'max_output_tokens': 20000,
        'max_wall_seconds': 600,
        'max_tool_result_bytes': 8192,
        'max_sent_bytes': 1048576,
    },
    'package_path': '/nonexistent/home-partial-restore-gateway',
}


def _git(root, *args):
    env = {
        'PATH': '/usr/bin:/bin',
        'LC_ALL': 'C',
        'GIT_CONFIG_NOSYSTEM': '1',
        'GIT_CONFIG_GLOBAL': '/dev/null',
        'GIT_AUTHOR_NAME': 'Fixture User',
        'GIT_AUTHOR_EMAIL': 'fixture@example.invalid',
        'GIT_COMMITTER_NAME': 'Fixture User',
        'GIT_COMMITTER_EMAIL': 'fixture@example.invalid',
    }
    res = subprocess.run(
        ['/usr/bin/git', *args],
        cwd=str(root),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if res.returncode != 0:
        raise AssertionError(f'git {args} failed: {res.stderr.decode("utf-8", "replace")}')
    return res.stdout.decode('utf-8', 'replace')


class _FakeSite:
    def __init__(self, store_root, *, executor_task_id, task_id, repair_excerpt=None,
                 data_class=None):
        self.is_repair = False

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def route_fields(self):
        return {'session_home': '/nonexistent/home-session', 'session_id': None}

    def check_scope(self, _task_input):
        return None

    def after_result(self, _session_id, _task_input):
        return True


def _make_task(*, route='gw-agent'):
    task_id, run_id = task_store.new_id(), task_store.new_id()
    prompt = 'Repair the bounded fixture module.'
    record = cli._record(
        task_id, run_id, 'pm-' + task_store.new_id(), 'active-pm-runtime', prompt,
        state='PM_RESPONDED', provider_type='active-pm-runtime', model=None,
        backend='ACTIVE_PM_RUNTIME_NO_PROVIDER_CALL',
        request_sha=hashlib.sha256(prompt.encode()).hexdigest(),
    )
    assignment = {
        'route': route,
        'risk': 'LOW',
        'goal': 'Repair the bounded fixture module.',
        'acceptance': list(ACCEPTANCE),
    }
    record.update(
        pm_route_binding={'type': 'active-pm-runtime', 'model': None, 'base_url': None},
        response=json.dumps({
            'schema_version': 1,
            'summary': 'bounded',
            'developer_assignment': assignment,
        }),
        usage=None,
        error_code=None,
        pm_assignment={'schema_version': 1, **assignment},
        pm_provenance={
            'source': 'ACTIVE_PM_RUNTIME',
            'provider_invoked': False,
            'native_session_id_status': 'UNAVAILABLE',
            'usage_status': 'UNKNOWN',
            'session_restored': False,
            'automatic_callback': False,
        },
    )
    return record


class GwAgentPartialRestoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.store = TaskStore(base / 'tasks')
        self.d6_root = base / 'd6'
        self.d6_root.mkdir()
        _git(self.d6_root, 'init', '-b', 'task-branch')
        (self.d6_root / 'changed.py').write_text('value = 1\n', encoding='utf-8')
        (self.d6_root / 'outside.py').write_text('outside = 1\n', encoding='utf-8')
        _git(self.d6_root, 'add', 'changed.py', 'outside.py')
        _git(self.d6_root, 'commit', '-m', 'initial fixture')
        self.start_head = _git(self.d6_root, 'rev-parse', '--verify', 'HEAD').strip()

        self.registration = SimpleNamespace(
            task_id=D6,
            trusted_agent_id='gw-agent-developer',
            session_ref=SESSION_REF,
            native_session_id=None,
            root=str(self.d6_root),
            common_dir=str(self.d6_root / '.git'),
            branch='task-branch',
            source_sha=self.start_head,
        )
        self.snapshot = SimpleNamespace(
            head=self.start_head,
            root=str(self.d6_root),
            common_dir=str(self.d6_root / '.git'),
            branch='task-branch',
            clean=True,
        )
        self.write_paths = ['changed.py', 'created.py']
        self.read_paths = ['changed.py', 'created.py']

        stack = ExitStack()
        self.addCleanup(stack.close)
        for patcher in (
            patch('llmtool.gw_agent_sessions.sweep_quietly', return_value=None),
            patch.object(cli.worker_availability, 'gw_agent_refusal', return_value=None),
            patch.object(cli.worker_availability, 'record_gw_agent_failure', return_value=None),
            patch.object(cli.worker_availability, 'quota_refusal', return_value=None),
            patch.object(cli, '_delegate_d6_binding',
                         side_effect=lambda _a: (self.registration, self.snapshot)),
            patch.object(cli.task_completion, 'bind_executor_task',
                         side_effect=lambda *a, **k: (self.registration, self.snapshot)),
            patch.object(cli.task_completion, 'read_d6_registration',
                         side_effect=lambda *a, **k: self.registration),
            patch.object(cli.task_completion, 'collect_git_snapshot',
                         side_effect=lambda *a, **k: self.snapshot),
            patch.object(cli, '_delegate_timeout', return_value=600),
            patch.object(cli, 'load_route_config',
                         side_effect=lambda: {'routes': {'gw-agent': copy.deepcopy(ROUTE_CONFIG)}}),
            patch.object(cli, '_gw_agent_endpoint', return_value=(
                {'type': 'openai-compatible', 'model': MODEL,
                 'base_url': 'https://gateway.example.invalid'},
                {'max_tokens': 4096},
            )),
            patch.object(cli, 'installed_gateway_stale', return_value=False),
            patch.object(cli, '_gw_agent_developer_profile', return_value=(MODEL, 'low')),
            patch.object(cli, 'GwAgentRoute', side_effect=lambda _cfg: SimpleNamespace(
                route='gw-agent',
                validate_profile=lambda _m, _e: None,
                audit_copy_path=None,
                _result=None,
            )),
            patch.object(cli.gw_agent_callsite, 'SessionCallSite', _FakeSite),
            patch.object(cli, '_record_gw_agent_skill_not_delivered', return_value=None),
            patch.object(cli, 'cleanup_audit_copies', return_value=None),
            patch.object(cli, 'for_platform', return_value=SimpleNamespace()),
            patch.object(cli, 'capture_snapshot', return_value={}),
            patch.object(cli.worker_dispatch, 'evaluate',
                         return_value=worker_dispatch.PolicyDecision(
                             'gw-agent', True, 'OWNER_POLICY_ALLOWED', POLICY_SHA)),
            patch.object(cli.worker_dispatch, 'authorize_dispatch', return_value=None),
            patch.object(cli.worker_dispatch, 'authorize_task_store_change', return_value=None),
            patch.object(cli, '_delegate_chain_gate',
                         side_effect=lambda _a, _s, _b, claim: claim()),
            patch.object(cli.repair_policy, 'gw_agent_max_turns', return_value=8),
        ):
            stack.enter_context(patcher)

    def _create_task(self):
        record = _make_task()
        return self.store.create(record)

    def _delegate_args(self, task_id):
        return Namespace(
            task_id=task_id,
            provider='gw-agent',
            mode='direct',
            context_stdin=False,
            egress_basis=EGRESS,
            data_class=DATA_CLASS,
            selection_source='PM',
            executor_task=D6,
            read_path=list(self.read_paths),
            write_path=list(self.write_paths),
            acceptance=list(ACCEPTANCE),
        )

    def _saved_diff_files(self):
        diff_dir = self.store.root / partial_restore._PARTIAL_DIFF_DIR
        if not diff_dir.exists():
            return []
        return sorted(p for p in diff_dir.iterdir() if not p.name.startswith('.tmp-'))

    def test_budget_exceeded_saves_partial_diff_and_restores_write_paths(self):
        task = self._create_task()

        def runner(_route, _request, *, gate, boundary, snapshot, on_launch):
            (self.d6_root / 'changed.py').write_text('value = 2\n', encoding='utf-8')
            (self.d6_root / 'created.py').write_text('created = True\n', encoding='utf-8')
            raise RouteError('GW_AGENT_BUDGET_EXCEEDED', facts={'gateway_code': 'OUTPUT_TRUNCATED'})

        out = io.StringIO()
        with redirect_stdout(out):
            rc = cli.run_task_gw_agent_delegate(
                self._delegate_args(task['task_id']), store=self.store, route_runner=runner)

        self.assertEqual(rc, 1)
        self.assertEqual(_git(self.d6_root, 'status', '--porcelain'), '')
        self.assertEqual(_git(self.d6_root, 'rev-parse', '--verify', 'HEAD').strip(),
                         self.start_head)
        self.assertEqual((self.d6_root / 'changed.py').read_text(encoding='utf-8'), 'value = 1\n')
        self.assertFalse((self.d6_root / 'created.py').exists())

        diff_files = self._saved_diff_files()
        self.assertEqual(len(diff_files), 1)
        self.assertEqual(stat.S_IMODE(diff_files[0].lstat().st_mode), 0o600)
        diff_text = diff_files[0].read_text(encoding='utf-8')
        self.assertIn('changed.py', diff_text)
        self.assertIn('created.py', diff_text)
        self.assertIn('[REDACTED_UNVERIFIED_CONTENT]', diff_text)
        self.assertNotIn('+value = 2', diff_text)
        self.assertNotIn('+created = True', diff_text)
        self.assertNotIn(str(self.d6_root), diff_text)

        printed = out.getvalue()
        self.assertNotIn('+value = 2', printed)
        self.assertNotIn('+created = True', printed)
        self.assertNotIn(str(diff_files[0]), printed)

        saved = self.store.get(task['task_id'])['developer']
        self.assertEqual(saved['state'], 'DEVELOPER_UNAVAILABLE')
        self.assertEqual(saved['error_code'], 'DEVELOPER_GW_AGENT_BUDGET_EXCEEDED_OUTPUT_TRUNCATED')
        self.assertIsNone(saved['artifact'])
        self.assertNotEqual(saved.get('error_cause'), partial_restore.D6_DIRTY_AFTER_FAILURE)

    def test_next_advance_plan_not_refused_for_artifact_chain(self):
        repair_task = self._create_task()

        def runner(_route, _request, *, gate, boundary, snapshot, on_launch):
            (self.d6_root / 'changed.py').write_text('value = 2\n', encoding='utf-8')
            (self.d6_root / 'created.py').write_text('created = True\n', encoding='utf-8')
            raise RouteError('GW_AGENT_BUDGET_EXCEEDED', facts={'gateway_code': 'OUTPUT_TRUNCATED'})

        with redirect_stdout(io.StringIO()):
            cli.run_task_gw_agent_delegate(
                self._delegate_args(repair_task['task_id']), store=self.store, route_runner=runner)

        root_task = _make_task()
        root_id = root_task['task_id']
        root_task.update(
            developer={
                'assignment_id': task_store.new_id(),
                'selection_source': 'PM',
                'state': 'DEVELOPER_RESPONDED',
                'provider_profile': 'gw-agent',
                'provider_type': 'gw-agent-cli',
                'model': MODEL,
                'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
                'session_id': 'dev-' + task_store.new_id(),
                'source_sha': self.start_head,
                'source_sha_binding': 'D6_REGISTRY_OBSERVED',
                'read_paths': ['changed.py'],
                'write_paths': ['changed.py'],
                'acceptance': list(ACCEPTANCE),
                'context_sha256': 'a' * 64,
                'egress_basis': EGRESS,
                'input_bytes': 10,
                'max_tokens': 100,
                'artifact_format': 'unified_diff',
                'artifact': '',
                'artifact_sha256': hashlib.sha256(b'').hexdigest(),
                'usage': None,
                'error_code': None,
                'execution': None,
                'created_at': '2026-12-07T00:00:00Z',
            },
            completion={
                'state': 'PM_EVIDENCE_READY',
                'executor_task_id': D6,
                'reviewer_task_id': None,
                'evidence': {
                    'root': str(self.d6_root),
                    'common_dir': str(self.d6_root / '.git'),
                    'branch': 'task-branch',
                    'source_sha': self.start_head,
                    'result': {'result_head': self.start_head},
                    'review_pr_ci': {'pr_number': 3781},
                },
                'missing_gates': [],
                'pm_dispatch': 'NOT_STARTED',
                'pm_response': None,
                'pm_recommendation': None,
                'pm_usage': None,
                'pm_error_code': None,
            },
            published_pr={'pr': 3781, 'head_sha': self.start_head},
            review_dispatch_claim=[{
                'executor_task': D6,
                'pr': 3781,
                'head_sha': self.start_head,
                'version': 1,
                'state': 'COMPLETED',
                'reviewer_task': 'rev-3781',
                'native_session_id': 'codex-rev-1',
                'account_mode': 'CODEX_CLI',
                'claimed_at': '2026-12-07T00:01:00Z',
                'updated_at': '2026-12-07T00:02:00Z',
            }],
            review_repair_claims=[{
                'executor_task': D6,
                'pr': 3781,
                'head_sha': self.start_head,
                'version': 1,
                'attempt': 1,
                'family': 'pr-3781',
                'state': 'DISPATCHED',
                'repair_task_id': repair_task['task_id'],
                'comment_id': 9001,
                'packet_sha256': 'b' * 64,
                'claimed_at': '2026-12-07T00:03:00Z',
            }],
        )

        real_store = self.store

        class _PlanStore:
            def get(self, tid):
                if tid == root_id:
                    return copy.deepcopy(root_task)
                return real_store.get(tid)

            def completion_d6_task_ids(self, executor_task_id):
                return real_store.completion_d6_task_ids(executor_task_id)

        d6_clean = {
            'state': 'CLEAN',
            'dirty': False,
            'root': str(self.d6_root),
            'common_dir': str(self.d6_root / '.git'),
            'branch': 'task-branch',
            'base_sha': self.start_head,
            'result_head': self.start_head,
            'recorded_result_head': self.start_head,
        }
        pr_snapshot = {
            'number': 3781,
            'state': 'open',
            'merged': False,
            'head': {'sha': self.start_head, 'ref': 'task-branch'},
        }
        review_events = [{
            'source': 'REVIEWER',
            'source_sha': self.start_head,
            'outcome': 'REVIEW_FAIL',
            'findings_count': 1,
        }]
        with patch.object(task_advance, '_d6_snapshot', return_value=d6_clean), \
                patch.object(task_advance, '_pr_snapshot', return_value=pr_snapshot), \
                patch.object(task_advance, '_review_outcomes', return_value=review_events):
            plan = task_advance.plan_advance(
                task_id=root_id,
                store=_PlanStore(),
            )

        self.assertNotEqual(plan.get('step'), 'REFUSED')
        self.assertNotIn('DEVELOPER_ARTIFACT_CHAIN_INVALID', plan.get('codes', []))
        self.assertEqual(plan.get('step'), 'REPAIR_RETRY')

    def test_unknown_outcome_keeps_writes_and_sets_dirty_cause(self):
        task = self._create_task()

        def runner(_route, _request, *, gate, boundary, snapshot, on_launch):
            (self.d6_root / 'changed.py').write_text('value = 99\n', encoding='utf-8')
            (self.d6_root / 'created.py').write_text('kept = True\n', encoding='utf-8')
            raise RuntimeError('connection lost')

        with redirect_stdout(io.StringIO()):
            rc = cli.run_task_gw_agent_delegate(
                self._delegate_args(task['task_id']), store=self.store, route_runner=runner)

        self.assertEqual(rc, 1)
        self.assertEqual((self.d6_root / 'changed.py').read_text(encoding='utf-8'), 'value = 99\n')
        self.assertTrue((self.d6_root / 'created.py').exists())
        self.assertEqual(self._saved_diff_files(), [])

        saved = self.store.get(task['task_id'])['developer']
        self.assertEqual(saved['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertEqual(saved['error_code'], 'DEVELOPER_RESULT_UNKNOWN')
        self.assertEqual(saved.get('error_cause'), partial_restore.D6_DIRTY_AFTER_FAILURE)

    def test_restore_failure_deletes_nothing_more_and_sets_dirty_cause(self):
        task = self._create_task()

        def runner(_route, _request, *, gate, boundary, snapshot, on_launch):
            (self.d6_root / 'changed.py').write_text('value = 3\n', encoding='utf-8')
            (self.d6_root / 'created.py').write_text('still_here = True\n', encoding='utf-8')
            raise RouteError('GW_AGENT_BUDGET_EXCEEDED', facts={'gateway_code': 'OUTPUT_TRUNCATED'})

        real_git = partial_restore._default_git_runner

        def failing_checkout(root, args):
            if args and args[0] == 'checkout':
                return subprocess.CompletedProcess(args, 1, stdout=b'', stderr=b'checkout failed')
            return real_git(root, args)

        with patch.object(partial_restore, '_default_git_runner', side_effect=failing_checkout), \
                redirect_stdout(io.StringIO()):
            rc = cli.run_task_gw_agent_delegate(
                self._delegate_args(task['task_id']), store=self.store, route_runner=runner)

        self.assertEqual(rc, 1)
        self.assertEqual((self.d6_root / 'changed.py').read_text(encoding='utf-8'), 'value = 3\n')
        self.assertTrue((self.d6_root / 'created.py').exists())

        saved = self.store.get(task['task_id'])['developer']
        self.assertEqual(saved.get('error_cause'), partial_restore.D6_DIRTY_AFTER_FAILURE)

    def test_outside_write_paths_never_restored_or_removed(self):
        task = self._create_task()

        def runner(_route, _request, *, gate, boundary, snapshot, on_launch):
            (self.d6_root / 'changed.py').write_text('value = 4\n', encoding='utf-8')
            (self.d6_root / 'created.py').write_text('temp = True\n', encoding='utf-8')
            (self.d6_root / 'outside.py').write_text('outside = 4\n', encoding='utf-8')
            (self.d6_root / 'outside_new.py').write_text('outside_new = True\n', encoding='utf-8')
            raise RouteError('GW_AGENT_BUDGET_EXCEEDED', facts={'gateway_code': 'OUTPUT_TRUNCATED'})

        with redirect_stdout(io.StringIO()):
            rc = cli.run_task_gw_agent_delegate(
                self._delegate_args(task['task_id']), store=self.store, route_runner=runner)

        self.assertEqual(rc, 1)
        self.assertEqual((self.d6_root / 'changed.py').read_text(encoding='utf-8'), 'value = 1\n')
        self.assertFalse((self.d6_root / 'created.py').exists())
        self.assertEqual((self.d6_root / 'outside.py').read_text(encoding='utf-8'), 'outside = 4\n')
        self.assertTrue((self.d6_root / 'outside_new.py').exists())

        diff_files = self._saved_diff_files()
        self.assertEqual(len(diff_files), 1)
        diff_text = diff_files[0].read_text(encoding='utf-8')
        self.assertNotIn('outside.py', diff_text)
        self.assertNotIn('outside_new.py', diff_text)

        saved = self.store.get(task['task_id'])['developer']
        self.assertEqual(saved['state'], 'DEVELOPER_UNAVAILABLE')
        self.assertEqual(saved['error_code'], 'DEVELOPER_GW_AGENT_WRITE_SCOPE_VIOLATION')

    def test_saved_diff_redacts_sensitive_content_and_is_not_printed(self):
        task = self._create_task()
        sentinel = 'SENSITIVE_SENTINEL_MARKER_3781'

        def runner(_route, _request, *, gate, boundary, snapshot, on_launch):
            (self.d6_root / 'changed.py').write_text(f'note = "{sentinel}"\n', encoding='utf-8')
            raise RouteError('GW_AGENT_BUDGET_EXCEEDED', facts={'gateway_code': 'OUTPUT_TRUNCATED'})

        out = io.StringIO()
        with patch.object(partial_restore, '_emitted_sensitive',
                          side_effect=lambda text: sentinel in text), \
                redirect_stdout(out):
            rc = cli.run_task_gw_agent_delegate(
                self._delegate_args(task['task_id']), store=self.store, route_runner=runner)

        self.assertEqual(rc, 1)
        diff_files = self._saved_diff_files()
        self.assertEqual(len(diff_files), 1)
        diff_text = diff_files[0].read_text(encoding='utf-8')
        self.assertNotIn(sentinel, diff_text)
        self.assertIn('[REDACTED_SENSITIVE_DIFF]', diff_text)
        self.assertNotIn(str(self.d6_root), diff_text)

        printed = out.getvalue()
        self.assertNotIn(sentinel, printed)
        self.assertNotIn('[REDACTED_SENSITIVE_DIFF]', printed)
        self.assertNotIn(str(diff_files[0]), printed)

    def test_dirty_d6_keeps_dirty_cause_over_snapshot_facts(self):
        task = self._create_task()

        def runner(_route, _request, *, gate, boundary, snapshot, on_launch):
            (self.d6_root / 'changed.py').write_text('value = 5\n', encoding='utf-8')
            raise RouteError(
                'GW_AGENT_D6_BINDING_INVALID',
                facts={
                    'snapshot_step': 'status',
                    'inner_code': 'GIT_INSPECTION_FAILED',
                    'git_subcommand': 'status',
                    'git_exit_status': 128,
                },
            )

        real_git = partial_restore._default_git_runner

        def failing_checkout(root, args):
            if args and args[0] == 'checkout':
                return subprocess.CompletedProcess(args, 1, stdout=b'', stderr=b'checkout failed')
            return real_git(root, args)

        with patch.object(partial_restore, '_default_git_runner', side_effect=failing_checkout), \
                redirect_stdout(io.StringIO()):
            rc = cli.run_task_gw_agent_delegate(
                self._delegate_args(task['task_id']), store=self.store, route_runner=runner)

        self.assertEqual(rc, 1)
        saved = self.store.get(task['task_id'])['developer']
        self.assertEqual(saved.get('error_cause'), partial_restore.D6_DIRTY_AFTER_FAILURE)

    def test_dirty_d6_keeps_dirty_cause_over_partial_usage(self):
        task = self._create_task()

        def runner(_route, _request, *, gate, boundary, snapshot, on_launch):
            (self.d6_root / 'changed.py').write_text('value = 6\n', encoding='utf-8')
            raise RouteError(
                'GW_AGENT_BUDGET_EXCEEDED',
                facts={
                    'gateway_code': 'OUTPUT_TRUNCATED',
                    'usage': {
                        'prompt_tokens': 12,
                        'completion_tokens': None,
                        'total_tokens': None,
                    },
                },
            )

        real_git = partial_restore._default_git_runner

        def failing_checkout(root, args):
            if args and args[0] == 'checkout':
                return subprocess.CompletedProcess(args, 1, stdout=b'', stderr=b'checkout failed')
            return real_git(root, args)

        with patch.object(partial_restore, '_default_git_runner', side_effect=failing_checkout), \
                redirect_stdout(io.StringIO()):
            rc = cli.run_task_gw_agent_delegate(
                self._delegate_args(task['task_id']), store=self.store, route_runner=runner)

        self.assertEqual(rc, 1)
        saved = self.store.get(task['task_id'])['developer']
        self.assertEqual(saved.get('error_cause'), partial_restore.D6_DIRTY_AFTER_FAILURE)
        self.assertIsNone(saved.get('usage'))

    def test_saved_diff_redacts_external_paths(self):
        task = self._create_task()

        def runner(_route, _request, *, gate, boundary, snapshot, on_launch):
            (self.d6_root / 'changed.py').write_text(
                'hosts = "/etc/hosts"\n'
                'log_uri = "file:///var/log/app.log"\n'
                'unicode_first = "/私人/foo"\n'
                'unicode_later = "/tmp/私人/日志.txt"\n'
                'unicode_uri = "file:///私人/日志/app.log"\n',
                encoding='utf-8',
            )
            (self.d6_root / 'created.py').write_text('created = True\n', encoding='utf-8')
            raise RouteError('GW_AGENT_BUDGET_EXCEEDED', facts={'gateway_code': 'OUTPUT_TRUNCATED'})

        with redirect_stdout(io.StringIO()):
            rc = cli.run_task_gw_agent_delegate(
                self._delegate_args(task['task_id']), store=self.store, route_runner=runner)

        self.assertEqual(rc, 1)
        diff_files = self._saved_diff_files()
        self.assertEqual(len(diff_files), 1)
        diff_text = diff_files[0].read_text(encoding='utf-8')
        self.assertNotIn('/etc/hosts', diff_text)
        self.assertNotIn('/var/log/app.log', diff_text)
        self.assertNotIn('/私人/foo', diff_text)
        self.assertNotIn('/私人/日志.txt', diff_text)
        self.assertNotIn('/私人/日志/app.log', diff_text)
        self.assertNotIn('/foo', diff_text)
        self.assertNotIn('日志.txt', diff_text)
        self.assertIn('[REDACTED_UNVERIFIED_CONTENT]', diff_text)
        self.assertIn('--- /dev/null', diff_text)
        self.assertIn('changed.py', diff_text)
        self.assertIn('created.py', diff_text)

    def test_oversized_diff_retains_writes_and_sets_dirty_cause(self):
        task = self._create_task()
        large_line = 'text = "' + ('x' * 300) + '"\n'

        def runner(_route, _request, *, gate, boundary, snapshot, on_launch):
            (self.d6_root / 'changed.py').write_text(large_line, encoding='utf-8')
            (self.d6_root / 'created.py').write_text('retained = True\n', encoding='utf-8')
            raise RouteError('GW_AGENT_BUDGET_EXCEEDED', facts={'gateway_code': 'OUTPUT_TRUNCATED'})

        with patch.object(partial_restore, '_MAX_PARTIAL_DIFF_BYTES', 256), \
                redirect_stdout(io.StringIO()):
            rc = cli.run_task_gw_agent_delegate(
                self._delegate_args(task['task_id']), store=self.store, route_runner=runner)

        self.assertEqual(rc, 1)
        self.assertEqual((self.d6_root / 'changed.py').read_text(encoding='utf-8'), large_line)
        self.assertTrue((self.d6_root / 'created.py').exists())
        self.assertEqual(self._saved_diff_files(), [])
        saved = self.store.get(task['task_id'])['developer']
        self.assertEqual(saved.get('error_cause'), partial_restore.D6_DIRTY_AFTER_FAILURE)

    def test_ignored_created_write_path_saved_and_removed(self):
        (self.d6_root / '.gitignore').write_text('created.py\n', encoding='utf-8')
        _git(self.d6_root, 'add', '.gitignore')
        _git(self.d6_root, 'commit', '-m', 'ignore created fixture')
        self.start_head = _git(self.d6_root, 'rev-parse', '--verify', 'HEAD').strip()
        self.registration.source_sha = self.start_head
        self.snapshot.head = self.start_head

        task = self._create_task()

        def runner(_route, _request, *, gate, boundary, snapshot, on_launch):
            (self.d6_root / 'created.py').write_text('ignored_created = True\n', encoding='utf-8')
            raise RouteError('GW_AGENT_BUDGET_EXCEEDED', facts={'gateway_code': 'OUTPUT_TRUNCATED'})

        with redirect_stdout(io.StringIO()):
            rc = cli.run_task_gw_agent_delegate(
                self._delegate_args(task['task_id']), store=self.store, route_runner=runner)

        self.assertEqual(rc, 1)
        self.assertFalse((self.d6_root / 'created.py').exists())
        self.assertEqual(_git(self.d6_root, 'status', '--porcelain', '--ignored'), '')
        diff_files = self._saved_diff_files()
        self.assertEqual(len(diff_files), 1)
        diff_text = diff_files[0].read_text(encoding='utf-8')
        self.assertIn('created.py', diff_text)
        self.assertIn('[REDACTED_UNVERIFIED_CONTENT]', diff_text)
        self.assertNotIn('+ignored_created = True', diff_text)
        saved = self.store.get(task['task_id'])['developer']
        self.assertNotEqual(saved.get('error_cause'), partial_restore.D6_DIRTY_AFTER_FAILURE)

    def test_persistence_rejected_keeps_writes_and_store_error_cause_when_d6_dirty(self):
        task = self._create_task()
        expected_developer = {
            'assignment_id': task_store.new_id(),
            'selection_source': 'PM',
            'state': 'DEVELOPER_DISPATCHING',
            'provider_profile': 'gw-agent',
            'provider_type': 'gw-agent-cli',
            'model': MODEL,
            'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
            'session_id': 'dev-' + task_store.new_id(),
            'source_sha': self.start_head,
            'source_sha_binding': 'D6_REGISTRY_OBSERVED',
            'read_paths': list(self.read_paths),
            'write_paths': list(self.write_paths),
            'acceptance': list(ACCEPTANCE),
            'context_sha256': 'a' * 64,
            'egress_basis': EGRESS,
            'input_bytes': 10,
            'max_tokens': None,
            'artifact_format': 'unified_diff',
            'artifact': None,
            'artifact_sha256': None,
            'usage': None,
            'error_code': None,
            'execution': None,
            'created_at': '2026-12-07T00:00:00Z',
        }
        task = self.store.update(task['task_id'], developer=expected_developer)
        (self.d6_root / 'changed.py').write_text('value = 7\n', encoding='utf-8')
        (self.d6_root / 'created.py').write_text('kept = True\n', encoding='utf-8')

        with redirect_stdout(io.StringIO()):
            rc = cli._persist_gw_agent_failure(
                self.store,
                task,
                copy.deepcopy(expected_developer),
                copy.deepcopy(expected_developer),
                'DEVELOPER_RESULT_PERSISTENCE_REJECTED',
                state='DEVELOPER_OUTCOME_UNKNOWN',
                error_cause='TASK_STORE_CONFLICT',
                d6_root=str(self.d6_root),
            )

        self.assertEqual(rc, 1)
        self.assertEqual((self.d6_root / 'changed.py').read_text(encoding='utf-8'), 'value = 7\n')
        self.assertTrue((self.d6_root / 'created.py').exists())
        saved = self.store.get(task['task_id'])['developer']
        self.assertEqual(saved['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertEqual(saved['error_code'], 'DEVELOPER_RESULT_PERSISTENCE_REJECTED')
        self.assertEqual(saved.get('error_cause'), 'TASK_STORE_CONFLICT')

    def test_persistence_rejected_keeps_store_error_cause_when_d6_clean(self):
        task = self._create_task()
        expected_developer = {
            'assignment_id': task_store.new_id(),
            'selection_source': 'PM',
            'state': 'DEVELOPER_DISPATCHING',
            'provider_profile': 'gw-agent',
            'provider_type': 'gw-agent-cli',
            'model': MODEL,
            'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
            'session_id': 'dev-' + task_store.new_id(),
            'source_sha': self.start_head,
            'source_sha_binding': 'D6_REGISTRY_OBSERVED',
            'read_paths': list(self.read_paths),
            'write_paths': list(self.write_paths),
            'acceptance': list(ACCEPTANCE),
            'context_sha256': 'a' * 64,
            'egress_basis': EGRESS,
            'input_bytes': 10,
            'max_tokens': None,
            'artifact_format': 'unified_diff',
            'artifact': None,
            'artifact_sha256': None,
            'usage': None,
            'error_code': None,
            'execution': None,
            'created_at': '2026-12-07T00:00:00Z',
        }
        task = self.store.update(task['task_id'], developer=expected_developer)

        with redirect_stdout(io.StringIO()):
            rc = cli._persist_gw_agent_failure(
                self.store,
                task,
                copy.deepcopy(expected_developer),
                copy.deepcopy(expected_developer),
                'DEVELOPER_RESULT_PERSISTENCE_REJECTED',
                state='DEVELOPER_OUTCOME_UNKNOWN',
                error_cause='TASK_STORE_CONFLICT',
                d6_root=str(self.d6_root),
            )

        self.assertEqual(rc, 1)
        saved = self.store.get(task['task_id'])['developer']
        self.assertEqual(saved['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertEqual(saved['error_code'], 'DEVELOPER_RESULT_PERSISTENCE_REJECTED')
        self.assertEqual(saved.get('error_cause'), 'TASK_STORE_CONFLICT')

    def test_budget_exceeded_retains_binary_writes_without_saving_diff(self):
        original_bytes = b'\x00\x01\x02\x03original-binary'
        modified_bytes = b'\x00\xff\x02\x03modified-binary'
        created_bytes = b'\x89PNG\r\n\x1a\n\x00\x01created-binary'
        (self.d6_root / 'changed.bin').write_bytes(original_bytes)
        _git(self.d6_root, 'add', 'changed.bin')
        _git(self.d6_root, 'commit', '-m', 'add binary fixture')
        self.start_head = _git(self.d6_root, 'rev-parse', '--verify', 'HEAD').strip()
        self.registration.source_sha = self.start_head
        self.snapshot.head = self.start_head
        self.write_paths = ['changed.bin', 'created.bin']
        self.read_paths = ['changed.bin', 'created.bin']

        task = self._create_task()

        def runner(_route, _request, *, gate, boundary, snapshot, on_launch):
            (self.d6_root / 'changed.bin').write_bytes(modified_bytes)
            (self.d6_root / 'created.bin').write_bytes(created_bytes)
            raise RouteError('GW_AGENT_BUDGET_EXCEEDED', facts={'gateway_code': 'OUTPUT_TRUNCATED'})

        out = io.StringIO()
        with redirect_stdout(out):
            rc = cli.run_task_gw_agent_delegate(
                self._delegate_args(task['task_id']), store=self.store, route_runner=runner)

        self.assertEqual(rc, 1)
        self.assertEqual((self.d6_root / 'changed.bin').read_bytes(), modified_bytes)
        self.assertTrue((self.d6_root / 'created.bin').exists())
        self.assertEqual((self.d6_root / 'created.bin').read_bytes(), created_bytes)
        self.assertEqual(self._saved_diff_files(), [])

        printed = out.getvalue()
        self.assertNotIn('GIT binary patch', printed)

        saved = self.store.get(task['task_id'])['developer']
        self.assertEqual(saved['state'], 'DEVELOPER_UNAVAILABLE')
        self.assertEqual(saved['error_code'], 'DEVELOPER_GW_AGENT_BUDGET_EXCEEDED_OUTPUT_TRUNCATED')
        self.assertEqual(saved.get('error_cause'), partial_restore.D6_DIRTY_AFTER_FAILURE)

    def test_saved_diff_suppresses_unrecognized_content_and_hunk_context(self):
        (self.d6_root / 'changed.py').write_text(
            'def helper_marker_3781():\n'
            '    value = 1\n',
            encoding='utf-8',
        )
        _git(self.d6_root, 'add', 'changed.py')
        _git(self.d6_root, 'commit', '-m', 'add function fixture')
        self.start_head = _git(self.d6_root, 'rev-parse', '--verify', 'HEAD').strip()
        self.registration.source_sha = self.start_head
        self.snapshot.head = self.start_head

        task = self._create_task()
        unverified = 'UNVERIFIED_BODY_MARKER_3781'

        def runner(_route, _request, *, gate, boundary, snapshot, on_launch):
            (self.d6_root / 'changed.py').write_text(
                'def helper_marker_3781():\n'
                f'    CUSTOM_SETTING = "{unverified}"\n',
                encoding='utf-8',
            )
            raise RouteError('GW_AGENT_BUDGET_EXCEEDED', facts={'gateway_code': 'OUTPUT_TRUNCATED'})

        with patch.object(partial_restore, '_emitted_sensitive', return_value=False), \
                redirect_stdout(io.StringIO()):
            rc = cli.run_task_gw_agent_delegate(
                self._delegate_args(task['task_id']), store=self.store, route_runner=runner)

        self.assertEqual(rc, 1)
        self.assertEqual(_git(self.d6_root, 'status', '--porcelain'), '')
        diff_files = self._saved_diff_files()
        self.assertEqual(len(diff_files), 1)
        diff_text = diff_files[0].read_text(encoding='utf-8')
        self.assertIn('changed.py', diff_text)
        self.assertIn('[REDACTED_UNVERIFIED_CONTENT]', diff_text)
        self.assertNotIn(unverified, diff_text)
        self.assertNotIn('CUSTOM_SETTING', diff_text)
        self.assertNotIn('helper_marker_3781', diff_text)

    def test_restore_failure_created_first_preserves_created_file_and_sets_dirty_cause(self):
        self.write_paths = ['created.py', 'changed.py']
        self.read_paths = ['created.py', 'changed.py']
        task = self._create_task()

        def runner(_route, _request, *, gate, boundary, snapshot, on_launch):
            (self.d6_root / 'created.py').write_text('still_here = True\n', encoding='utf-8')
            (self.d6_root / 'changed.py').write_text('value = 3\n', encoding='utf-8')
            raise RouteError('GW_AGENT_BUDGET_EXCEEDED', facts={'gateway_code': 'OUTPUT_TRUNCATED'})

        real_git = partial_restore._default_git_runner

        def failing_checkout(root, args):
            if args and args[0] == 'checkout':
                return subprocess.CompletedProcess(args, 1, stdout=b'', stderr=b'checkout failed')
            return real_git(root, args)

        with patch.object(partial_restore, '_default_git_runner', side_effect=failing_checkout), \
                redirect_stdout(io.StringIO()):
            rc = cli.run_task_gw_agent_delegate(
                self._delegate_args(task['task_id']), store=self.store, route_runner=runner)

        self.assertEqual(rc, 1)
        self.assertTrue((self.d6_root / 'created.py').exists())
        self.assertEqual((self.d6_root / 'created.py').read_text(encoding='utf-8'),
                         'still_here = True\n')
        self.assertEqual((self.d6_root / 'changed.py').read_text(encoding='utf-8'), 'value = 3\n')

        saved = self.store.get(task['task_id'])['developer']
        self.assertEqual(saved.get('error_cause'), partial_restore.D6_DIRTY_AFTER_FAILURE)

    def test_restore_failure_after_tracked_checkout_rolls_back_tracked_write(self):
        self.write_paths = ['changed.py', 'created.py']
        self.read_paths = ['changed.py', 'created.py']
        task = self._create_task()

        def runner(_route, _request, *, gate, boundary, snapshot, on_launch):
            (self.d6_root / 'changed.py').write_text('value = 3\n', encoding='utf-8')
            (self.d6_root / 'created.py').write_text('still_here = True\n', encoding='utf-8')
            _git(self.d6_root, 'add', 'created.py')
            raise RouteError('GW_AGENT_BUDGET_EXCEEDED', facts={'gateway_code': 'OUTPUT_TRUNCATED'})

        real_git = partial_restore._default_git_runner

        def failing_reset(root, args):
            if args and args[0] == 'reset':
                return subprocess.CompletedProcess(args, 1, stdout=b'', stderr=b'reset failed')
            return real_git(root, args)

        with patch.object(partial_restore, '_default_git_runner', side_effect=failing_reset), \
                redirect_stdout(io.StringIO()):
            rc = cli.run_task_gw_agent_delegate(
                self._delegate_args(task['task_id']), store=self.store, route_runner=runner)

        self.assertEqual(rc, 1)
        self.assertEqual((self.d6_root / 'changed.py').read_text(encoding='utf-8'), 'value = 3\n')
        self.assertTrue((self.d6_root / 'created.py').exists())
        self.assertEqual((self.d6_root / 'created.py').read_text(encoding='utf-8'),
                         'still_here = True\n')

        saved = self.store.get(task['task_id'])['developer']
        self.assertEqual(saved.get('error_cause'), partial_restore.D6_DIRTY_AFTER_FAILURE)

    def test_budget_exceeded_retains_mixed_text_and_binary_writes(self):
        created_bytes = b'\x89PNG\r\n\x1a\n\x00\x01created-binary'
        self.write_paths = ['changed.py', 'created.bin']
        self.read_paths = ['changed.py', 'created.bin']

        task = self._create_task()

        def runner(_route, _request, *, gate, boundary, snapshot, on_launch):
            (self.d6_root / 'changed.py').write_text('value = 2\n', encoding='utf-8')
            (self.d6_root / 'created.bin').write_bytes(created_bytes)
            raise RouteError('GW_AGENT_BUDGET_EXCEEDED', facts={'gateway_code': 'OUTPUT_TRUNCATED'})

        out = io.StringIO()
        with redirect_stdout(out):
            rc = cli.run_task_gw_agent_delegate(
                self._delegate_args(task['task_id']), store=self.store, route_runner=runner)

        self.assertEqual(rc, 1)
        self.assertEqual((self.d6_root / 'changed.py').read_text(encoding='utf-8'), 'value = 2\n')
        self.assertTrue((self.d6_root / 'created.bin').exists())
        self.assertEqual((self.d6_root / 'created.bin').read_bytes(), created_bytes)
        self.assertEqual(self._saved_diff_files(), [])

        saved = self.store.get(task['task_id'])['developer']
        self.assertEqual(saved['state'], 'DEVELOPER_UNAVAILABLE')
        self.assertEqual(saved['error_code'], 'DEVELOPER_GW_AGENT_BUDGET_EXCEEDED_OUTPUT_TRUNCATED')
        self.assertEqual(saved.get('error_cause'), partial_restore.D6_DIRTY_AFTER_FAILURE)

    def test_saved_diff_suppresses_unrecognized_content_and_hunk_context(self):
        (self.d6_root / 'changed.py').write_text(
            'def helper_marker_3781():\n'
            '    value = 1\n',
            encoding='utf-8',
        )
        _git(self.d6_root, 'add', 'changed.py')
        _git(self.d6_root, 'commit', '-m', 'add function fixture')
        self.start_head = _git(self.d6_root, 'rev-parse', '--verify', 'HEAD').strip()
        self.registration.source_sha = self.start_head
        self.snapshot.head = self.start_head

        task = self._create_task()
        unverified = 'UNVERIFIED_BODY_MARKER_3781'

        def runner(_route, _request, *, gate, boundary, snapshot, on_launch):
            (self.d6_root / 'changed.py').write_text(
                'def helper_marker_3781():\n'
                f'    CUSTOM_SETTING = "{unverified}"\n',
                encoding='utf-8',
            )
            raise RouteError('GW_AGENT_BUDGET_EXCEEDED', facts={'gateway_code': 'OUTPUT_TRUNCATED'})

        with patch.object(partial_restore, '_emitted_sensitive', return_value=False), \
                redirect_stdout(io.StringIO()):
            rc = cli.run_task_gw_agent_delegate(
                self._delegate_args(task['task_id']), store=self.store, route_runner=runner)

        self.assertEqual(rc, 1)
        self.assertEqual(_git(self.d6_root, 'status', '--porcelain'), '')
        diff_files = self._saved_diff_files()
        self.assertEqual(len(diff_files), 1)
        diff_text = diff_files[0].read_text(encoding='utf-8')
        self.assertIn('changed.py', diff_text)
        self.assertIn('[REDACTED_UNVERIFIED_CONTENT]', diff_text)
        self.assertNotIn(unverified, diff_text)
        self.assertNotIn('CUSTOM_SETTING', diff_text)
        self.assertNotIn('helper_marker_3781', diff_text)

    def test_restore_failure_created_first_preserves_created_file_and_sets_dirty_cause(self):
        self.write_paths = ['created.py', 'changed.py']
        self.read_paths = ['created.py', 'changed.py']
        task = self._create_task()

        def runner(_route, _request, *, gate, boundary, snapshot, on_launch):
            (self.d6_root / 'created.py').write_text('still_here = True\n', encoding='utf-8')
            (self.d6_root / 'changed.py').write_text('value = 3\n', encoding='utf-8')
            raise RouteError('GW_AGENT_BUDGET_EXCEEDED', facts={'gateway_code': 'OUTPUT_TRUNCATED'})

        real_git = partial_restore._default_git_runner

        def failing_checkout(root, args):
            if args and args[0] == 'checkout':
                return subprocess.CompletedProcess(args, 1, stdout=b'', stderr=b'checkout failed')
            return real_git(root, args)

        with patch.object(partial_restore, '_default_git_runner', side_effect=failing_checkout), \
                redirect_stdout(io.StringIO()):
            rc = cli.run_task_gw_agent_delegate(
                self._delegate_args(task['task_id']), store=self.store, route_runner=runner)

        self.assertEqual(rc, 1)
        self.assertTrue((self.d6_root / 'created.py').exists())
        self.assertEqual((self.d6_root / 'created.py').read_text(encoding='utf-8'),
                         'still_here = True\n')
        self.assertEqual((self.d6_root / 'changed.py').read_text(encoding='utf-8'), 'value = 3\n')

        saved = self.store.get(task['task_id'])['developer']
        self.assertEqual(saved.get('error_cause'), partial_restore.D6_DIRTY_AFTER_FAILURE)

    def test_restore_failure_after_tracked_checkout_rolls_back_tracked_write(self):
        self.write_paths = ['changed.py', 'created.py']
        self.read_paths = ['changed.py', 'created.py']
        task = self._create_task()

        def runner(_route, _request, *, gate, boundary, snapshot, on_launch):
            (self.d6_root / 'changed.py').write_text('value = 3\n', encoding='utf-8')
            (self.d6_root / 'created.py').write_text('still_here = True\n', encoding='utf-8')
            _git(self.d6_root, 'add', 'created.py')
            raise RouteError('GW_AGENT_BUDGET_EXCEEDED', facts={'gateway_code': 'OUTPUT_TRUNCATED'})

        real_git = partial_restore._default_git_runner

        def failing_reset(root, args):
            if args and args[0] == 'reset':
                return subprocess.CompletedProcess(args, 1, stdout=b'', stderr=b'reset failed')
            return real_git(root, args)

        with patch.object(partial_restore, '_default_git_runner', side_effect=failing_reset), \
                redirect_stdout(io.StringIO()):
            rc = cli.run_task_gw_agent_delegate(
                self._delegate_args(task['task_id']), store=self.store, route_runner=runner)

        self.assertEqual(rc, 1)
        self.assertEqual((self.d6_root / 'changed.py').read_text(encoding='utf-8'), 'value = 3\n')
        self.assertTrue((self.d6_root / 'created.py').exists())
        self.assertEqual((self.d6_root / 'created.py').read_text(encoding='utf-8'),
                         'still_here = True\n')

        saved = self.store.get(task['task_id'])['developer']
        self.assertEqual(saved.get('error_cause'), partial_restore.D6_DIRTY_AFTER_FAILURE)


if __name__ == '__main__':
    unittest.main()
