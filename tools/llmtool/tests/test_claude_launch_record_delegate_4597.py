"""#4597 item 2, piece B: the Claude delegate records its local launch.

Option 1 of docs/design/claude-launched-interruption-4597.md. Pins, through a
real TaskStore and task_submission_cli.run_task_claude_delegate, with an
injected route runner that crosses the launch boundary (on_launch) and then
gives the child callback (on_child) the live process id of a short child
process it starts in a new session:

- while the run is in flight, the stored developer carries the child launch
  facts (process id, start time, process group) at the STARTING boundary, and
  the delegate's binding check accepts that stored post-launch record;
- a run that then ends normally, by a route refusal, or by an unexpected
  failure is stored with its usual state and code and with no child launch
  facts left in the record;
- an injected runner without the child callback records nothing.

No timing assertion: the child sleeps until the runner kills it. Every value
is a fixed, non-secret placeholder (Owner #763 A).
"""

from __future__ import annotations

from argparse import Namespace
from contextlib import ExitStack, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

from llmtool import task_store, task_submission_cli as cli, worker_dispatch
from llmtool.developer_routes import RouteError
from llmtool.task_store import TaskStore

import worker_policy_fixture

HEAD = 'a' * 40
D6 = 'executor-claude-launch'
PM_NATIVE_ID = '12345678-1234-1234-1234-123456789abc'
ROOT_PATH = '/nonexistent/claude-launch-d6'
COMMON_PATH = '/nonexistent/claude-launch-common'
BRANCH = 'feat/claude-launch-record'
WRITE = 'docs/launch_note.md'
ACCEPTANCE = ['Update the launch note.']
REQUEST = 'Update the launch note.'
DIFF = (
    'diff --git a/docs/launch_note.md b/docs/launch_note.md\n'
    '--- a/docs/launch_note.md\n+++ b/docs/launch_note.md\n'
    '@@ -1 +1 @@\n-Old note.\n+New note.\n'
)
CARD = '\nREQUIRED_SKILL_BEGIN path=card\nFixture rules.\nREQUIRED_SKILL_END path=card'
LAUNCH_FIELDS = ('child_pid', 'child_start_time', 'child_pgid')

REGISTRATION = types.SimpleNamespace(
    task_id=D6, trusted_agent_id='claude-developer', session_ref='claude-launch-session',
    native_session_id=None, root=ROOT_PATH, common_dir=COMMON_PATH, branch=BRANCH,
    source_sha=HEAD, result_sha=HEAD)
SNAPSHOT = types.SimpleNamespace(head=HEAD, root=ROOT_PATH, common_dir=COMMON_PATH,
                                 branch=BRANCH)


def _sha256(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


class _Boundary:
    def prepare(self, root, paths, state_dirs=()):
        return ('fixture-policy', True)

    def verify(self, root, paths, state_dirs=(), *, runner):
        return {'verified': True, 'policy_sha256': _sha256('fixture boundary')}


def _result():
    return types.SimpleNamespace(
        session_id='12345678-1234-1234-1234-123456789abd', exit_code=0,
        stdout_sha256=_sha256('launch run output'), elapsed_ms=500,
        cleanup_status='CONFIRMED', usage=None, provider_evidence=None)


def _task_record(task_id):
    run_id = task_store.new_id()
    contract = cli._contract(task_id, _sha256(REQUEST))
    assignment = {'route': 'claude', 'risk': 'LOW', 'goal': REQUEST,
                  'acceptance': list(ACCEPTANCE)}
    response = json.dumps({'schema_version': 1, 'summary': 'Dispatch the note update.',
                           'developer_assignment': assignment},
                          ensure_ascii=True, separators=(',', ':'))
    return {
        'schema_version': 2, 'task_id': task_id, 'run_id': run_id,
        'pm_session_id': 'pm-' + PM_NATIVE_ID,
        'pm_provider_profile': 'active-pm-runtime', 'pm_provider_type': 'active-pm-runtime',
        'pm_model': None,
        'pm_route_binding': {'type': 'active-pm-runtime', 'model': None, 'base_url': None},
        'backend_session_semantics': 'ACTIVE_PM_RUNTIME_NO_PROVIDER_CALL',
        'native_session_id': None, 'state': 'PM_RESPONDED',
        'created_at': '2026-12-01T00:00:00Z', 'updated_at': '2026-12-01T00:00:00Z',
        'task_contract': contract.to_dict(), 'task_binding': contract.binding(run_id).to_dict(),
        'request': REQUEST, 'request_sha256': _sha256(REQUEST), 'response': response,
        'usage': None, 'error_code': None,
        'pm_assignment': {'schema_version': 1, **assignment},
        'pm_provenance': {
            'source': 'ACTIVE_PM_RUNTIME', 'provider_invoked': False,
            'native_session_id_status': 'LOCAL_SESSION_FILE_OBSERVED',
            'pm_runtime': 'claude-code', 'pm_native_session_id': PM_NATIVE_ID,
            'pm_cwd': '/nonexistent/pm', 'usage_status': 'UNKNOWN',
            'session_restored': False, 'automatic_callback': False},
        'developer': None, 'completion': None,
    }


def _start_child():
    """A short child in its own session, as run_route's default runner starts one."""
    return subprocess.Popen([sys.executable, '-I', '-c', 'import time; time.sleep(600)'],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True)


class ClaudeDelegateLaunchRecordTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        store_dir = Path(temp.name).resolve() / 'store'
        store_dir.mkdir(mode=0o700)
        self.store = TaskStore(store_dir)
        worker_policy_fixture.install(self)
        stack = ExitStack()
        self.addCleanup(stack.close)
        for patcher in (
                mock.patch.object(
                    worker_dispatch, 'evaluate',
                    side_effect=lambda worker, *_args, **_kw: worker_dispatch.PolicyDecision(
                        worker, True, 'OWNER_POLICY_ALLOWED', 'e' * 64)),
                mock.patch.object(cli, '_delegate_d6_binding',
                                  return_value=(REGISTRATION, SNAPSHOT)),
                mock.patch.object(cli.task_completion, 'validate_task_binding',
                                  return_value=None),
                mock.patch.object(cli.task_completion, 'bind_executor_task',
                                  return_value=(REGISTRATION, SNAPSHOT)),
                mock.patch.object(cli.task_completion, 'read_d6_registration',
                                  return_value=REGISTRATION),
                mock.patch.object(cli.task_completion, 'collect_git_snapshot',
                                  return_value=SNAPSHOT),
                mock.patch.object(cli.task_completion, '_worktree_diff',
                                  return_value=([WRITE], DIFF.encode('utf-8'))),
                mock.patch.object(cli, '_delegate_timeout', return_value=600),
                mock.patch.object(cli, 'load_route_config',
                                  return_value={'routes': {'claude': {'denied_dirs': []}}}),
                mock.patch.object(cli, '_claude_developer_profile',
                                  return_value=('fixture-model', 'medium', '/nonexistent/config')),
                mock.patch.object(cli.shutil, 'which', return_value='/nonexistent/bin/claude'),
                mock.patch.object(cli, '_DiagnosedClaudeRoute',
                                  side_effect=lambda config: types.SimpleNamespace()),
                mock.patch.object(cli, 'for_platform', return_value=_Boundary()),
                mock.patch.object(cli, '_developer_card_prefix',
                                  return_value=(CARD, _sha256(CARD))),
                mock.patch.object(cli, '_record_skill_delivery', return_value=None),
                mock.patch.object(cli, 'resolve_route_max_diff_bytes', return_value=1 << 20),
                mock.patch.object(cli, 'run_task_direct_result_event', return_value=0),
                mock.patch.object(cli, '_task_view',
                                  side_effect=lambda record: {'task_id': record['task_id']}),
                mock.patch.object(cli, '_delegate_chain_gate',
                                  side_effect=lambda args, store, d6_binding, claim: claim()),
                mock.patch.object(cli.worker_availability, 'quota_refusal', return_value=None),
                mock.patch('llmtool.pm_caller.check_caller', return_value=None),
                redirect_stdout(io.StringIO())):
            stack.enter_context(patcher)

    def _run_one(self, runner):
        """One delegate run of a fresh Task; returns (status, stored developer)."""
        task_id = task_store.new_id()
        self._current = task_id
        self.store.create(_task_record(task_id))
        args = Namespace(
            task_id=task_id, provider='claude', mode='direct', selection_source='PM',
            executor_task=D6, read_path=[WRITE], write_path=[WRITE],
            acceptance=list(ACCEPTANCE), egress_basis='Plain project text only.',
            owner_ref=None, repair_packet=None, context_stdin=False, timeout=None)
        status = cli.run_task_claude_delegate(args, store=self.store, route_runner=runner)
        return status, self.store.get(task_id)['developer']

    def _launching_runner(self, end):
        """A route runner that launches a live child, then ends as ``end`` says."""
        seen = {}

        def runner(route, request, *, gate, on_launch, on_child, **_kwargs):
            on_launch()
            child = _start_child()
            try:
                seen['pid'] = child.pid
                on_child(child.pid)
                seen['in_flight'] = self.store.get(self._current)['developer']
                # The binding check run after the launch accepts the stored
                # post-launch record.
                seen['gate'] = gate()
                if end == 'route':
                    raise RouteError('CLAUDE_CONFIG_INVALID')
                if end == 'unexpected':
                    raise RuntimeError('fixture failure')
                return _result()
            finally:
                child.kill()
                child.wait()
        return runner, seen

    def assert_no_launch_facts(self, developer):
        execution = developer.get('execution')
        self.assertTrue(execution is None or
                        not any(field in execution for field in LAUNCH_FIELDS), execution)

    def test_a_launched_child_is_recorded_and_no_end_keeps_its_facts(self):
        ends = (('normal', 0, 'DEVELOPER_RESPONDED', None),
                ('route', 1, 'BLOCKED', 'CLAUDE_CONFIG_INVALID'),
                ('unexpected', 1, 'BLOCKED', 'CLAUDE_RESULT_UNKNOWN'))
        for end, status, state, code in ends:
            with self.subTest(end=end):
                runner, seen = self._launching_runner(end)
                status_seen, developer = self._run_one(runner)
                in_flight = seen['in_flight']
                self.assertEqual(in_flight['state'], 'DEVELOPER_DISPATCHING')
                self.assertEqual(in_flight['dispatch_boundary'], 'STARTING')
                execution = in_flight['execution']
                self.assertEqual(execution['status'], 'RUNNING')
                self.assertEqual(execution['child_pid'], seen['pid'])
                # The child leads its own session, as run_route's default runner starts it.
                self.assertEqual(execution['child_pgid'], seen['pid'])
                self.assertRegex(execution['child_start_time'], r'^[0-9A-Za-z :_-]+$')
                self.assertTrue(seen['gate'])
                self.assertEqual(status_seen, status)
                self.assertEqual(developer['state'], state)
                self.assertEqual(developer['error_code'], code)
                self.assertEqual(developer['dispatch_boundary'], 'STARTING')
                self.assert_no_launch_facts(developer)

    def test_a_runner_without_the_child_callback_records_nothing(self):
        seen = {}

        def runner(route, request, *, gate, on_launch, **_kwargs):
            on_launch()
            seen['in_flight'] = self.store.get(self._current)['developer']
            return _result()

        status, developer = self._run_one(runner)
        self.assertEqual(seen['in_flight']['dispatch_boundary'], 'STARTING')
        self.assertIsNone(seen['in_flight']['execution'])
        self.assertEqual(status, 0)
        self.assertEqual(developer['state'], 'DEVELOPER_RESPONDED')
        self.assert_no_launch_facts(developer)


if __name__ == '__main__':
    unittest.main()
