"""#2793: WorkerDispatchDenied includes its fixed refusal code in the default message."""

import hashlib
import io
import json
import os
import tempfile
import unittest
from argparse import Namespace
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

_MODULE_HOME = tempfile.TemporaryDirectory()
_IMPORT_HOME_PATCH = patch.dict(os.environ, {'HOME': _MODULE_HOME.name})
_IMPORT_HOME_PATCH.start()
os.environ.pop('XDG_CONFIG_HOME', None)
os.environ.pop('XDG_STATE_HOME', None)
from llmtool import cli, own_repository_trust, trust, worker_dispatch
from llmtool import task_submission_cli
from llmtool.task_store import TaskStore, new_id
from llmtool.task_submission_cli import _record
from review_trust_fixture import start_module as _start_trust_fixture
from review_trust_fixture import stop_module as _stop_trust_fixture
import worker_policy_fixture
_IMPORT_HOME_PATCH.stop()


SAMPLE_POLICY_TEXT = 'SAMPLE_POLICY_REASON_MARKER_NO_DIGEST_OR_PATH'


def setUpModule():
    _start_trust_fixture()
    global _MODULE_HOME_PATCH
    _MODULE_HOME_PATCH = patch.dict(os.environ, {'HOME': _MODULE_HOME.name})
    _MODULE_HOME_PATCH.start()
    os.environ.pop('XDG_CONFIG_HOME', None)
    os.environ.pop('XDG_STATE_HOME', None)
    user_config = Path(_MODULE_HOME.name) / '.config' / 'llmtool' / 'config.yaml'
    user_config.parent.mkdir(parents=True, exist_ok=True)
    user_config.write_text('generation: {}\n', encoding='utf-8')


def tearDownModule():
    _MODULE_HOME_PATCH.stop()
    _stop_trust_fixture()
    _MODULE_HOME.cleanup()


def _sha1(text):
    return hashlib.sha1(text.encode('utf-8')).hexdigest()


def _sha256(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


class WorkerDispatchDeniedMessageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.policy_path = worker_policy_fixture.install(self)
        self.policy = worker_policy_fixture.read(self.policy_path)
        repo_patch = patch.object(
            worker_dispatch, 'repository_config',
            return_value={'slug': 'davidcatcat/davidcattoolsproject',
                          'dispatch_issue': 289, 'dispatch_evidence_pr': 283})
        repo_patch.start()
        self.addCleanup(repo_patch.stop)
        self.store = TaskStore(self.root / 'tasks')
        request = 'Bounded non-sensitive Developer task.'
        task_id, run_id = new_id(), new_id()
        self.task = _record(
            task_id, run_id, 'pm-' + new_id(), 'pm-profile', request,
            state='PM_RESPONDED', provider_type='openai-compatible',
            model='pm-model', backend='NO_NATIVE_SESSION_ID_EXPOSED',
            request_sha=_sha256(request),
        )
        self.task.update(
            pm_route_binding={'type': 'openai-compatible', 'model': 'pm-model',
                              'base_url': None},
            response='PM accepted a bounded request.', error_code=None,
            pm_assignment={'schema_version': 1, 'route': 'agy', 'risk': 'LOW',
                           'goal': 'Write a short note.', 'acceptance': ['note is written']},
        )
        self.store.create(self.task)

    def _pending_agy(self):
        return {
            'assignment_id': new_id(), 'selection_source': 'PM',
            'state': 'DEVELOPER_PENDING', 'provider_profile': 'agy',
            'provider_type': None, 'model': None,
            'backend_session_semantics': 'NO_NATIVE_SESSION_ID_EXPOSED',
            'session_id': 'dev-' + new_id(), 'source_sha': 'a' * 40,
            'source_sha_binding': 'D6_REGISTRY_OBSERVED',
            'read_paths': ['src.py'], 'write_paths': ['src.py'],
            'acceptance': ['note is written'], 'context_sha256': 'b' * 64,
            'egress_basis': 'Approved non-sensitive test context.', 'input_bytes': 10,
            'max_tokens': 64, 'artifact_format': 'unified_diff', 'artifact': None,
            'artifact_sha256': None, 'usage': None, 'error_code': None,
            'created_at': '2026-12-23T00:00:00Z',
        }

    def test_paused_worker_includes_code_without_policy_text(self):
        worker_policy_fixture.set_dispatch(self.policy, 'agy', 'PAUSED')
        self.policy['workers']['agy']['reason'] = SAMPLE_POLICY_TEXT
        self.policy_path.write_text(json.dumps(self.policy), encoding='utf-8')
        current = self.store.get(self.task['task_id'])
        denied = worker_dispatch.authorize_task_store_change(
            current, {'developer': self._pending_agy()})
        self.assertIsInstance(denied, worker_dispatch.WorkerDispatchDenied)
        self.assertEqual(denied.dispatch_code, 'OWNER_PAUSED')
        self.assertIn('worker dispatch denied; details omitted', str(denied))
        self.assertEqual(str(denied), 'worker dispatch denied; details omitted (OWNER_PAUSED)')
        self.assertNotIn(SAMPLE_POLICY_TEXT, str(denied))
        self.assertEqual(current['dispatch_audit'][-1]['reason_code'], 'OWNER_PAUSED')

    def test_refused_policy_file_includes_code_without_policy_text(self):
        self.policy_path.write_text(
            '{"schema_version": 1, "note": "' + SAMPLE_POLICY_TEXT + '"',
            encoding='utf-8')
        current = self.store.get(self.task['task_id'])
        denied = worker_dispatch.authorize_task_store_change(
            current, {'developer': self._pending_agy()})
        self.assertIsInstance(denied, worker_dispatch.WorkerDispatchDenied)
        self.assertEqual(denied.dispatch_code, 'WORKER_POLICY_INVALID')
        self.assertEqual(
            str(denied),
            'worker dispatch denied; details omitted (WORKER_POLICY_INVALID)')
        self.assertNotIn(SAMPLE_POLICY_TEXT, str(denied))
        self.assertEqual(current['dispatch_audit'][-1]['reason_code'], 'WORKER_POLICY_INVALID')

    def test_non_fixed_code_keeps_present_message_without_parentheses(self):
        bad_codes = (
            None,
            123,
            '',
            'owner_paused',
            'OWNER PAUSED',
            'OWNER-PAUSED',
            'OWNER_PAUSED\n',
            '/tmp/policy/path',
            'A' * 65,
            'free text with ' + SAMPLE_POLICY_TEXT,
        )
        for code in bad_codes:
            with self.subTest(code=code):
                denied = worker_dispatch.WorkerDispatchDenied(code)
                self.assertEqual(denied.dispatch_code, code)
                self.assertEqual(str(denied), 'worker dispatch denied; details omitted')

    def test_caller_supplied_message_stays_unchanged(self):
        custom = 'caller message: ' + SAMPLE_POLICY_TEXT
        denied = worker_dispatch.WorkerDispatchDenied('OWNER_PAUSED', custom)
        self.assertEqual(denied.dispatch_code, 'OWNER_PAUSED')
        self.assertEqual(str(denied), custom)

    def test_start_command_shows_denied_code_and_hides_policy_text(self):
        worker_policy_fixture.set_dispatch(self.policy, 'agy', 'PAUSED')
        self.policy['workers']['agy']['reason'] = SAMPLE_POLICY_TEXT
        self.policy_path.write_text(json.dumps(self.policy), encoding='utf-8')
        head = _sha1('dispatch denied fixture head')
        d6 = 'dispatch-denied-d6'
        registration = SimpleNamespace(
            task_id=d6, trusted_agent_id='agy-developer', session_ref='AGY session',
            native_session_id=None, root='/nonexistent/d6', common_dir='/nonexistent/common',
            branch='feat/deny-msg', source_sha=head,
        )
        snapshot = SimpleNamespace(
            head=head, root='/nonexistent/d6', common_dir='/nonexistent/common',
            branch='feat/deny-msg',
        )
        boundary = SimpleNamespace(
            prepare=lambda root, paths, state_dirs=(): ('fixture-policy', True),
            verify=lambda root, paths, state_dirs=(), *, runner: {'verified': True},
        )
        with ExitStack() as stack:
            stack.enter_context(patch.object(
                task_submission_cli, '_delegate_d6_binding',
                return_value=(registration, snapshot)))
            stack.enter_context(patch.object(
                task_submission_cli.task_completion, 'validate_task_binding',
                return_value=None))
            stack.enter_context(patch.object(
                task_submission_cli.task_completion, 'bind_executor_task',
                return_value=(registration, snapshot)))
            stack.enter_context(patch.object(
                task_submission_cli, '_delegate_timeout', return_value=600))
            stack.enter_context(patch.object(
                task_submission_cli, 'load_route_config',
                return_value={'routes': {'agy': {'denied_dirs': [], 'executable': 'agy'}}}))
            stack.enter_context(patch.object(
                task_submission_cli, '_agy_developer_profile',
                return_value=('fixture-agy-model', 'medium')))
            stack.enter_context(patch.object(
                task_submission_cli.shutil, 'which', return_value='/nonexistent/bin/agy'))
            stack.enter_context(patch.object(
                task_submission_cli, 'AgyRoute',
                side_effect=lambda cfg: SimpleNamespace(route='agy')))
            stack.enter_context(patch.object(
                task_submission_cli, 'resolve_route_max_prompt_bytes',
                return_value=1 << 16))
            stack.enter_context(patch.object(
                task_submission_cli, 'for_platform', return_value=boundary))
            stack.enter_context(patch.object(
                task_submission_cli, '_developer_card_prefix',
                return_value=('', _sha256(''))))
            stack.enter_context(patch.object(
                task_submission_cli, '_record_skill_delivery', return_value=None))
            stack.enter_context(patch.object(
                task_submission_cli, '_delegate_chain_gate',
                side_effect=lambda args, store, d6_binding, claim: claim()))
            stack.enter_context(patch.object(
                task_submission_cli, '_check_delegate_repair_cap', return_value=None))
            stack.enter_context(patch.object(
                task_submission_cli.worker_availability, 'quota_refusal',
                return_value=None))
            stack.enter_context(patch('llmtool.pm_caller.check_caller', return_value=None))

            delegate_args = Namespace(
                task_id=self.task['task_id'], provider='agy', mode='direct',
                selection_source='PM', executor_task=d6, read_path=['src.py'],
                write_path=['src.py'], acceptance=['note is written'],
                egress_basis='Approved non-sensitive test context.',
                owner_ref=None, repair_packet=None, context_stdin=False,
                timeout=None, reassign_from=None,
            )
            with self.assertRaises(worker_dispatch.WorkerDispatchDenied) as raised:
                task_submission_cli.run_task_agy_delegate(delegate_args, store=self.store)
            self.assertEqual(raised.exception.dispatch_code, 'OWNER_PAUSED')
            self.assertEqual(
                str(raised.exception),
                'worker dispatch denied; details omitted (OWNER_PAUSED)')
            self.assertNotIn(SAMPLE_POLICY_TEXT, str(raised.exception))

            out, err = io.StringIO(), io.StringIO()
            repo_root = str(Path(cli.__file__).resolve().parents[3])
            source_trust = trust.TrustConfig(
                1, repo_root, str(self.root / 'workspaces'), str(self.root / 'tasks'),
                {'slug': 'davidcatcat/davidcattoolsproject',
                 'allowed_origins': ('https://github.com/davidcatcat/davidcattoolsproject.git',)},
                {}, {}, '0' * 64, '1' * 64,
            )
            stack.enter_context(patch.object(
                own_repository_trust, 'load_own_repository_trust',
                return_value=source_trust))
            stack.enter_context(patch.object(
                trust, 'load_trust', return_value=source_trust))
            if hasattr(cli, 'load_own_repository_trust'):
                stack.enter_context(patch.object(
                    cli, 'load_own_repository_trust', return_value=source_trust))
            if hasattr(cli, 'load_trust'):
                stack.enter_context(patch.object(
                    cli, 'load_trust', return_value=source_trust))
            with patch.object(task_submission_cli, 'run_task_delegate',
                              side_effect=lambda _args: task_submission_cli.run_task_agy_delegate(
                                  delegate_args, store=self.store)), \
                    redirect_stdout(out), redirect_stderr(err):
                status = cli.main([
                    'task', 'delegate', self.task['task_id'],
                    '--provider', 'agy', '--mode', 'direct',
                    '--selection-source', 'PM', '--executor-task', d6,
                    '--read-path', 'src.py', '--write-path', 'src.py',
                    '--acceptance', 'note is written',
                    '--egress-basis', 'Approved non-sensitive test context.',
                ])
            self.assertEqual(status, 1)
            self.assertIn('worker dispatch denied; details omitted (OWNER_PAUSED)', err.getvalue())
            self.assertNotIn(SAMPLE_POLICY_TEXT, err.getvalue())


if __name__ == '__main__':
    unittest.main()
