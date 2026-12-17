"""#4475: TaskStore admits AGY quota START_RETRY from STARTING -> None, and refuses others.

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
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore


def _sha1(text):
    return hashlib.sha1(text.encode('utf-8')).hexdigest()


def _sha256(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


D6 = 'agy-quota-retry-4475-d6'
HEAD = _sha1('agy quota boundary 4475 fixture head')
POLICY_SHA = _sha256('agy quota boundary 4475 fixture policy')
PM_SESSION = 'pm-agy-quota-retry-4475'
ROOT = '/nonexistent/agy-quota-retry-4475-d6'
COMMON = '/nonexistent/agy-quota-retry-4475-common'
BRANCH = 'feat/agy-quota-retry-4475'
SESSION_REF = 'AGY quota boundary 4475 fixture session'
MODEL = 'fixture-agy-model'
WRITE = 'docs/agy_quota_retry_note.md'
READ = ['docs/agy_quota_retry_context.md', WRITE]
ACCEPTANCE = ['The note states the AGY quota retry outcome.']
EGRESS = 'Synthetic fixture prose only.'
DIFF = ('diff --git a/docs/agy_quota_retry_note.md b/docs/agy_quota_retry_note.md\n'
        '--- a/docs/agy_quota_retry_note.md\n+++ b/docs/agy_quota_retry_note.md\n'
        '@@ -1 +1 @@\n-Old note.\n+New note.\n')
CARD = '\nREQUIRED_SKILL_BEGIN path=card\nFixture rules.\nREQUIRED_SKILL_END path=card'
QUOTA_SESSION = 'synthetic-agy-session-0001'

REGISTRATION = SimpleNamespace(
    task_id=D6, trusted_agent_id='agy-developer', session_ref=SESSION_REF,
    native_session_id=None, root=ROOT, common_dir=COMMON, branch=BRANCH, source_sha=HEAD)
SNAPSHOT = SimpleNamespace(head=HEAD, root=ROOT, common_dir=COMMON, branch=BRANCH)


class _Interrupted(BaseException):
    """Stop the delegate at STARTING without letting its handler overwrite it."""


class AgyRunner:
    """Fake AGY route runner: launches to STARTING, optionally interrupting or succeeding."""

    def __init__(self, *, interrupt=False):
        self.interrupt = interrupt
        self.calls = []

    def __call__(self, route, request, *, gate, boundary, snapshot, on_launch, on_child,
                 max_stdout_bytes, max_stderr_bytes):
        self.calls.append((route, dict(request)))
        gate()
        on_launch()
        if self.interrupt:
            raise _Interrupted()
        return SimpleNamespace(
            model=MODEL, session_id='agy-quota-retry-4475-session', exit_code=0,
            stdout_sha256=_sha256('agy quota retry 4475 output'), elapsed_ms=800,
            cleanup_status='CONFIRMED', usage=None, provider_evidence=None,
            summary='Updated the quota retry note.', stderr_excerpt=None)


class Boundary:
    def prepare(self, root, paths, state_dirs=()):
        return ('fixture-policy', True)

    def verify(self, root, paths, state_dirs=(), *, runner):
        return {'verified': True, 'policy_sha256': _sha256('fixture boundary')}


def clean_probe(source_sha, write_paths=None):
    return source_sha == HEAD


class AgyQuotaRetryBoundaryTaskStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = TaskStore(Path(self.temp.name).resolve() / 'tasks')

        def evaluate(worker_key, owner_assignment_ref=None, task_id=None):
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
        request = 'Write one short note about the AGY quota retry outcome.'
        record = cli._record(
            task_id, run_id, PM_SESSION, 'pm-profile', request,
            state='PM_RESPONDED', provider_type='openai-compatible', model='pm-model',
            backend='NO_NATIVE_SESSION_ID_EXPOSED',
            request_sha=_sha256(request))
        record.update(
            pm_route_binding={'type': 'openai-compatible', 'model': 'pm-model',
                              'base_url': None},
            response='{"summary":"Write the AGY quota retry note."}',
            error_code=None,
            pm_assignment={'schema_version': 1, 'route': route, 'risk': 'LOW',
                           'goal': 'Write the AGY quota retry note.',
                           'acceptance': list(ACCEPTANCE)},
        )
        return self.store.create(record)

    def _agy_args(self, task_id):
        return Namespace(
            task_id=task_id, provider='agy', mode='direct', selection_source='PM',
            executor_task=D6, read_path=list(READ), write_path=[WRITE],
            acceptance=list(ACCEPTANCE), egress_basis=EGRESS, owner_ref=None,
            repair_packet=None, context_stdin=False, timeout=None, reassign_from=None)

    def _build_starting_blocked_agy(self, *, code, with_quota_progress=False):
        task = self._create_task(route='agy')
        runner = AgyRunner(interrupt=True)
        with self.assertRaises(_Interrupted):
            cli.run_task_agy_delegate(
                self._agy_args(task['task_id']), store=self.store, route_runner=runner)
        starting = self.store.get(task['task_id'])
        self.assertEqual(starting['developer']['dispatch_boundary'], 'STARTING')
        failed = dict(starting['developer'], state='BLOCKED', error_code=code,
                      execution={
                          'status': 'BLOCKED',
                          'native_session_id': QUOTA_SESSION if with_quota_progress else None,
                          'process_exit_code': 1, 'stdout_sha256': None, 'elapsed_ms': 10,
                          'cleanup_status': 'CONFIRMED', 'usage_source': 'UNKNOWN',
                          'source_bytes': None, 'source_file_count': None,
                          'source_manifest_sha256': None})
        if with_quota_progress:
            failed['progress'] = {
                'state': 'QUOTA_EXHAUSTED',
                'head_sha': HEAD,
                'changed_files': [],
                'unfinished_checks': ['test_repair'],
                'session_id': QUOTA_SESSION,
            }
        saved = self.store.update(task['task_id'], developer=failed)
        self.assertEqual(saved['developer']['state'], 'BLOCKED')
        self.assertEqual(saved['developer']['error_code'], code)
        self.assertEqual(saved['developer']['dispatch_boundary'], 'STARTING')
        return saved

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

    def test_agy_quota_stop_at_starting_retry_write_is_accepted(self):
        record = self._build_starting_blocked_agy(
            code=start_failure.QUOTA_STOP_CODES['agy'], with_quota_progress=True)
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
        self.assertEqual(
            (last_audit['worker_key'], last_audit['action'],
             last_audit['decision'], last_audit['reason_code']),
            ('agy', 'START_RETRY', 'ALLOWED', start_failure.ACCOUNT_SIDE_RETRY_REASON_CODE))

    def test_agy_quota_stop_at_starting_end_to_end_retry_start_succeeds(self):
        record = self._build_starting_blocked_agy(
            code=start_failure.QUOTA_STOP_CODES['agy'], with_quota_progress=True)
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
        start_entries = [item for item in after['dispatch_audit']
                         if item['action'] == 'START_RETRY']
        self.assertEqual([(item['worker_key'], item['decision'], item['reason_code'])
                          for item in start_entries],
                         [('agy', 'ALLOWED', start_failure.ACCOUNT_SIDE_RETRY_REASON_CODE)])

    def test_agy_at_starting_with_other_error_code_is_refused(self):
        for code in ('AGY_CONFIG_INVALID', 'AGY_EXIT_NONZERO', 'AGY_BLOCKED'):
            with self.subTest(code=code):
                record = self._build_starting_blocked_agy(code=code)
                replacement = self._pending_replacement(record['developer'])
                entry = self._start_failure_entry(record, replacement)
                self._assert_boundary_forbidden(
                    record, {'developer': replacement, 'start_failures': [entry]})

    def test_agy_quota_stop_at_starting_without_gate_attestation_is_refused(self):
        record = self._build_starting_blocked_agy(
            code=start_failure.QUOTA_STOP_CODES['agy'], with_quota_progress=True)
        replacement = self._pending_replacement(record['developer'])
        entry = self._start_failure_entry(record, replacement)

        self._assert_boundary_forbidden(record, {'developer': replacement})

        with patch.object(worker_dispatch, 'task_store_attempts',
                          return_value=[('agy', 'RETRY')]):
            self._assert_boundary_forbidden(
                record, {'developer': replacement, 'start_failures': [entry]})


if __name__ == '__main__':
    unittest.main()
