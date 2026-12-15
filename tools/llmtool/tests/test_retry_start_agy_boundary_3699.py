"""#3699: TaskStore admits AGY START_RETRY from PREPARED + BLOCKED, and refuses others.

Tests run against the real TaskStore in a TemporaryDirectory; nothing is written
outside it. External runtime/CLI dependencies (D6 registry, Git, AGY runner,
Owner policy evaluation, quota, card prefix) are injected or patched in-memory.

Test data (Owner #763 A): plain English prose and SHA digests of fixed prose
only. No credential-shaped strings.
"""

import hashlib
import io
import tempfile
import unittest
from argparse import Namespace
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import start_failure
from llmtool import task_store
from llmtool import task_submission_cli as cli
from llmtool import worker_dispatch
from llmtool.developer_routes import RouteError
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore


def _sha1(text):
    return hashlib.sha1(text.encode('utf-8')).hexdigest()


def _sha256(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


D6 = 'retry-start-agy-3699-d6'
HEAD = _sha1('agy boundary 3699 fixture head')
POLICY_SHA = _sha256('agy boundary 3699 fixture policy')
PM_SESSION = 'pm-retry-start-agy-3699'
ROOT = '/nonexistent/retry-start-agy-3699-d6'
COMMON = '/nonexistent/retry-start-agy-3699-common'
BRANCH = 'feat/retry-start-agy-3699'
SESSION_REF = 'AGY boundary 3699 fixture session'
MODEL = 'fixture-agy-model'
WRITE = 'docs/agy_retry_note.md'
READ = ['docs/agy_retry_context.md', WRITE]
ACCEPTANCE = ['The note states the AGY retry outcome.']
EGRESS = 'Synthetic fixture prose only.'
DIFF = ('diff --git a/docs/agy_retry_note.md b/docs/agy_retry_note.md\n'
        '--- a/docs/agy_retry_note.md\n+++ b/docs/agy_retry_note.md\n'
        '@@ -1 +1 @@\n-Old note.\n+New note.\n')
CARD = '\nREQUIRED_SKILL_BEGIN path=card\nFixture rules.\nREQUIRED_SKILL_END path=card'

REGISTRATION = SimpleNamespace(
    task_id=D6, trusted_agent_id='agy-developer', session_ref=SESSION_REF,
    native_session_id=None, root=ROOT, common_dir=COMMON, branch=BRANCH, source_sha=HEAD)
SNAPSHOT = SimpleNamespace(head=HEAD, root=ROOT, common_dir=COMMON, branch=BRANCH)


class AgyRunner:
    """Fake AGY route runner: raises RouteError pre-spawn, or launches and succeeds."""

    def __init__(self, error=None):
        self.error = error
        self.calls = []

    def __call__(self, route, request, *, gate, boundary, snapshot, on_launch, on_child,
                 max_stdout_bytes, max_stderr_bytes):
        self.calls.append((route, dict(request)))
        if self.error is not None:
            raise RouteError(self.error)
        gate()
        on_launch()
        return SimpleNamespace(
            model=MODEL, session_id='agy-retry-3699-session', exit_code=0,
            stdout_sha256=_sha256('agy retry 3699 output'), elapsed_ms=800,
            cleanup_status='CONFIRMED', usage=None, provider_evidence=None,
            summary='Updated the retry note.', stderr_excerpt=None)


class Boundary:
    def prepare(self, root, paths, state_dirs=()):
        return ('fixture-policy', True)

    def verify(self, root, paths, state_dirs=(), *, runner):
        return {'verified': True, 'policy_sha256': _sha256('fixture boundary')}


def clean_probe(source_sha, write_paths=None):
    return source_sha == HEAD


class AgyRetryBoundaryTaskStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = TaskStore(Path(self.temp.name).resolve() / 'tasks')
        self.policy = 'ALLOWED'

        def evaluate(worker_key, owner_assignment_ref=None, task_id=None):
            if self.policy == 'PAUSED':
                return worker_dispatch.PolicyDecision(
                    worker_key, False, 'OWNER_PAUSED', POLICY_SHA)
            return worker_dispatch.PolicyDecision(
                worker_key, True, 'OWNER_POLICY_ALLOWED', POLICY_SHA)

        stack = ExitStack()
        self.addCleanup(stack.close)
        for patcher in (
                patch.object(cli, '_delegate_d6_binding',
                             return_value=(REGISTRATION, SNAPSHOT)),
                patch.object(cli.task_completion, 'validate_task_binding', return_value=None),
                patch.object(cli.task_completion, 'bind_executor_task',
                             return_value=(REGISTRATION, SNAPSHOT)),
                patch.object(cli.task_completion, 'read_d6_registration',
                             return_value=REGISTRATION),
                patch.object(cli.task_completion, 'collect_git_snapshot', return_value=SNAPSHOT),
                patch.object(cli.task_completion, '_worktree_diff',
                             return_value=([WRITE], DIFF.encode('utf-8'))),
                patch.object(cli, '_delegate_timeout', return_value=600),
                patch.object(cli, 'load_route_config', return_value={
                    'routes': {'agy': {'denied_dirs': [], 'executable': 'agy'}}}),
                patch.object(cli, '_agy_developer_profile', return_value=(MODEL, 'medium')),
                patch.object(cli.shutil, 'which', return_value='/nonexistent/bin/agy'),
                patch.object(cli, 'AgyRoute',
                             side_effect=lambda config: SimpleNamespace(route='agy')),
                patch.object(cli, 'resolve_route_max_prompt_bytes', return_value=1 << 16),
                patch.object(cli, 'for_platform', return_value=Boundary()),
                patch.object(cli, '_developer_card_prefix',
                             return_value=(CARD, _sha256(CARD))),
                patch.object(cli, '_record_skill_delivery', return_value=None),
                patch.object(cli, '_bind_codex_native_session', return_value='SKIPPED'),
                patch.object(cli, 'resolve_route_max_diff_bytes', return_value=1 << 20),
                patch.object(cli, 'run_task_direct_result_event', return_value=0),
                patch.object(cli, '_task_view',
                             side_effect=lambda record: {'task_id': record['task_id']}),
                patch.object(cli, '_delegate_chain_gate',
                             side_effect=lambda args, store, d6_binding, claim: claim()),
                patch.object(cli, '_check_delegate_repair_cap', return_value=None),
                patch.object(cli.worker_availability, 'quota_refusal', return_value=None),
                patch.object(worker_dispatch, 'evaluate', side_effect=evaluate),
                patch('llmtool.pm_caller.check_caller', return_value=None),
                redirect_stdout(io.StringIO())):
            stack.enter_context(patcher)

    def _create_task(self, *, route='agy'):
        task_id = task_store.new_id()
        run_id = task_store.new_id()
        request = 'Write one short note about the AGY retry outcome.'
        record = cli._record(
            task_id, run_id, PM_SESSION, 'pm-profile', request,
            state='PM_RESPONDED', provider_type='openai-compatible', model='pm-model',
            backend='NO_NATIVE_SESSION_ID_EXPOSED',
            request_sha=_sha256(request))
        record.update(
            pm_route_binding={'type': 'openai-compatible', 'model': 'pm-model',
                              'base_url': None},
            response='{"summary":"Write the AGY retry note."}',
            error_code=None,
            pm_assignment={'schema_version': 1, 'route': route, 'risk': 'LOW',
                           'goal': 'Write the AGY retry note.',
                           'acceptance': list(ACCEPTANCE)},
        )
        return self.store.create(record)

    def _agy_args(self, task_id):
        return Namespace(
            task_id=task_id, provider='agy', mode='direct', selection_source='PM',
            executor_task=D6, read_path=list(READ), write_path=[WRITE],
            acceptance=list(ACCEPTANCE), egress_basis=EGRESS, owner_ref=None,
            repair_packet=None, context_stdin=False, timeout=None, reassign_from=None)

    def _build_prepared_blocked_agy(self, *, code='AGY_CONFIG_INVALID'):
        task = self._create_task(route='agy')
        runner = AgyRunner(error=code)
        exit_code = cli.run_task_agy_delegate(
            self._agy_args(task['task_id']), store=self.store, route_runner=runner)
        self.assertEqual(exit_code, 1)
        record = self.store.get(task['task_id'])
        self.assertEqual(record['developer']['state'], 'BLOCKED')
        self.assertEqual(record['developer']['error_code'], code)
        self.assertEqual(record['developer']['dispatch_boundary'], 'PREPARED')
        return record

    def _pending_replacement(self, failed):
        return {
            'assignment_id': task_store.new_id(),
            'selection_source': failed['selection_source'],
            'state': 'DEVELOPER_PENDING',
            'provider_profile': failed['provider_profile'],
            'provider_type': None,
            'model': None,
            'backend_session_semantics': failed['backend_session_semantics'],
            'session_id': 'dev-' + task_store.new_id(),
            'source_sha': failed['source_sha'],
            'source_sha_binding': failed['source_sha_binding'],
            'read_paths': list(failed['read_paths']),
            'write_paths': list(failed['write_paths']),
            'acceptance': list(failed['acceptance']),
            'context_sha256': failed['context_sha256'],
            'egress_basis': failed['egress_basis'],
            'input_bytes': failed['input_bytes'],
            'max_tokens': None,
            'artifact_format': failed['artifact_format'],
            'artifact': None,
            'artifact_sha256': None,
            'usage': None,
            'error_code': None,
            'execution': None,
            'created_at': '2026-12-08T00:00:00Z',
            **({'owner_assignment_ref': failed['owner_assignment_ref']}
               if 'owner_assignment_ref' in failed else {}),
            'timeout_seconds': failed['timeout_seconds'],
            'quota_basis': failed['quota_basis'],
            'direct_result_callback': failed['direct_result_callback'],
        }

    def _start_failure_entry(self, record, new_developer):
        return {
            'failed_developer': record['developer'],
            'record_sha256': record['record_sha256'],
            'retry_assignment_id': new_developer['assignment_id'],
            'd6_head': HEAD,
            'retried_at': '2026-12-08T00:01:00Z',
            'pm_session_id': PM_SESSION,
        }

    def _assert_boundary_forbidden(self, record, changes):
        before = self.store.get(record['task_id'])
        with self.assertRaises(LLMToolError) as raised:
            self.store.d6_bind_compare_and_update(
                record['task_id'], executor_task_id=D6,
                expected={'developer': record['developer'],
                          'completion': record['completion']},
                d6_unchanged=clean_probe, **changes)
        self.assertEqual(raised.exception.task_store_error_code,
                         'DIRECT_DISPATCH_BOUNDARY_FORBIDDEN')
        self.assertEqual(self.store.get(record['task_id']), before)

    # -- Acceptance 1 ----------------------------------------------------

    def test_agy_prepared_blocked_start_retry_is_admitted_by_task_store(self):
        record = self._build_prepared_blocked_agy(code='AGY_CONFIG_INVALID')
        failed = record['developer']
        replacement = self._pending_replacement(failed)
        self.assertNotIn('dispatch_boundary', replacement)
        entry = self._start_failure_entry(record, replacement)

        saved = self.store.d6_bind_compare_and_update(
            record['task_id'], executor_task_id=D6,
            expected={'developer': failed, 'completion': record['completion']},
            d6_unchanged=clean_probe, developer=replacement, start_failures=[entry])

        self.assertEqual(saved['developer'], replacement)
        self.assertNotIn('dispatch_boundary', saved['developer'])
        self.assertEqual(saved['start_failures'], [entry])
        last_audit = saved['dispatch_audit'][-1]
        self.assertEqual((last_audit['worker_key'], last_audit['action'], last_audit['decision']),
                         ('agy', 'START_RETRY', 'ALLOWED'))

    # -- Acceptance 2 ----------------------------------------------------

    def test_refused_when_error_code_is_not_listed_agy_start_failure_code(self):
        record = self._build_prepared_blocked_agy(code='AGY_EXIT_NONZERO')
        replacement = self._pending_replacement(record['developer'])
        entry = self._start_failure_entry(record, replacement)
        self._assert_boundary_forbidden(
            record, {'developer': replacement, 'start_failures': [entry]})

    def _build_opencode_record(self, *, state='DEVELOPER_UNAVAILABLE',
                               error_code='OPENCODE_CONFIG_INVALID',
                               dispatch_boundary='PREPARED'):
        task = self._create_task(route='opencode')
        completion = {
            'state': 'WAITING_EXECUTOR', 'executor_task_id': D6, 'reviewer_task_id': None,
            'evidence': {
                'task_id': task['task_id'], 'run_id': task['run_id'],
                'contract_digest': task['task_binding']['contract_digest'],
                'executor_task_id': D6,
                'executor_identity': 'opencode-developer',
                'executor_session_ref': SESSION_REF,
                'executor_native_session_id': None,
                'executor_native_session': 'UNKNOWN',
                'execution_mode': 'DIRECT_D6',
                'root': ROOT, 'common_dir': COMMON, 'branch': BRANCH,
                'source_sha': HEAD, 'result_head': None},
            'missing_gates': [], 'pm_dispatch': 'NOT_STARTED', 'pm_response': None,
            'pm_recommendation': None, 'pm_usage': None, 'pm_error_code': None,
        }
        failed = {
            'assignment_id': task_store.new_id(), 'selection_source': 'PM',
            'state': state, 'provider_profile': 'opencode', 'provider_type': 'opencode-cli',
            'model': 'opencode/fixture-opencode-model',
            'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
            'session_id': 'dev-' + task_store.new_id(), 'source_sha': HEAD,
            'source_sha_binding': 'D6_REGISTRY_OBSERVED',
            'read_paths': list(READ), 'write_paths': [WRITE],
            'acceptance': list(ACCEPTANCE), 'context_sha256': _sha256('opencode prompt'),
            'egress_basis': EGRESS, 'input_bytes': 1024, 'max_tokens': None,
            'artifact_format': 'unified_diff', 'artifact': None, 'artifact_sha256': None,
            'usage': None, 'error_code': error_code,
            'execution': {
                'status': 'FAILED', 'native_session_id': None, 'process_exit_code': 1,
                'stdout_sha256': None, 'elapsed_ms': 10, 'cleanup_status': 'CONFIRMED',
                'usage_source': 'UNKNOWN', 'source_bytes': None, 'source_file_count': None,
                'source_manifest_sha256': None},
            'created_at': '2026-12-08T00:00:00Z',
            'timeout_seconds': 600,
            'quota_basis': cli._unknown_quota_basis(
                worker_dispatch.worker_key_for('opencode')),
            'direct_result_callback': {
                'state': 'WAITING_EXECUTOR', 'executor_task_id': D6,
                'evidence': dict(completion['evidence'], verification_state='NOT_STARTED',
                                 test_policy='LOCAL'),
                'missing_gates': [], 'pm_dispatch': 'NOT_STARTED',
                'pm_response': None, 'pm_recommendation': None,
                'pm_usage': None, 'pm_error_code': None},
            'dispatch_boundary': dispatch_boundary,
        }
        stored = dict(task, developer=failed, completion=completion)
        return self.store._write(stored, create=False)

    def test_refused_when_route_is_not_agy(self):
        record = self._build_opencode_record()
        replacement = self._pending_replacement(record['developer'])
        entry = self._start_failure_entry(record, replacement)
        self._assert_boundary_forbidden(
            record, {'developer': replacement, 'start_failures': [entry]})

    def test_refused_when_boundary_is_starting_or_stopped(self):
        for boundary in ('STARTING', 'STOPPED'):
            with self.subTest(boundary=boundary):
                if boundary == 'STARTING':
                    base = self._build_prepared_blocked_agy(code='AGY_CONFIG_INVALID')
                    moved = dict(base, developer=dict(base['developer'],
                                                      dispatch_boundary='STARTING'))
                    record = self.store._write(moved, create=False)
                else:
                    record = self._build_opencode_record(
                        state='DEVELOPER_OUTCOME_UNKNOWN',
                        error_code='OPENCODE_INTERRUPTED',
                        dispatch_boundary='STOPPED')
                replacement = self._pending_replacement(record['developer'])
                entry = self._start_failure_entry(record, replacement)
                self._assert_boundary_forbidden(
                    record, {'developer': replacement, 'start_failures': [entry]})

    def test_agy_stopped_boundary_refused(self):
        base = self._build_prepared_blocked_agy(code='AGY_CONFIG_INVALID')
        stopped = dict(base['developer'], dispatch_boundary='STOPPED')
        moved = dict(base, developer=stopped)
        with self.assertRaises(LLMToolError) as raised:
            self.store._write(moved, create=False)
        self.assertEqual(raised.exception.task_store_error_code,
                         'DIRECT_DISPATCH_BOUNDARY_INVALID')

        replacement = self._pending_replacement(stopped)
        entry = self._start_failure_entry(moved, replacement)
        self.assertFalse(task_store._agy_start_retry_boundary_admitted(
            moved, {'developer': replacement, 'start_failures': [entry]},
            stopped, replacement, 'STOPPED', None))

    def test_refused_when_start_retry_append_is_missing(self):
        record = self._build_prepared_blocked_agy(code='AGY_CONFIG_INVALID')
        replacement = self._pending_replacement(record['developer'])
        self._assert_boundary_forbidden(record, {'developer': replacement})

    # -- Acceptance 3 ----------------------------------------------------

    def test_agy_retry_start_succeeds_end_to_end_through_task_store(self):
        record = self._build_prepared_blocked_agy(code='AGY_CONFIG_INVALID')
        failed = record['developer']
        completion = record['completion']
        runner = AgyRunner()

        exit_code = cli.run_task_retry_start(
            Namespace(task_id=record['task_id'], executor_task=D6, pm_session=PM_SESSION),
            store=self.store, route_runner=runner, d6_unchanged=clean_probe)

        self.assertEqual(exit_code, 0)
        self.assertEqual(len(runner.calls), 1)
        after = self.store.get(record['task_id'])
        developer = after['developer']
        self.assertEqual(developer['state'], 'DEVELOPER_RESPONDED')
        self.assertEqual(developer['provider_profile'], 'agy')
        self.assertEqual(developer['dispatch_boundary'], 'STARTING')
        self.assertNotEqual(developer['assignment_id'], failed['assignment_id'])
        self.assertEqual(after['completion'], completion)
        self.assertEqual(len(after['start_failures']), 1)
        self.assertEqual(after['start_failures'][0]['failed_developer'], failed)
        self.assertEqual(after['start_failures'][0]['retry_assignment_id'],
                         developer['assignment_id'])
        audit = after['dispatch_audit']
        start_entries = [item for item in audit if item['action'] == 'START_RETRY']
        self.assertEqual([(item['worker_key'], item['decision']) for item in start_entries],
                         [('agy', 'ALLOWED')])
        dispatch_entries = [item for item in audit if item['action'] == 'DISPATCH' and
                            item.get('assignment_id') == developer['assignment_id']]
        self.assertEqual([(item['worker_key'], item['decision']) for item in dispatch_entries],
                         [('agy', 'ALLOWED')])


if __name__ == '__main__':
    unittest.main()
