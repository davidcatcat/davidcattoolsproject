"""Claude Developer stop markers take precedence over a deliverable diff."""

import contextlib
import hashlib
import io
import shutil
import subprocess
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from llmtool import (start_failure, task_advance, task_completion, task_status,
                     task_submission_cli as cli, worker_availability)
from llmtool.developer_routes import claude as claude_module
from llmtool.developer_routes import run_route
from llmtool.task_store import TaskStore
import test_agy_route_wiring as agy_wiring
import test_claude_failure_evidence as claude_run
import test_claude_route_wiring as wiring


setUpModule = wiring.setUpModule
tearDownModule = wiring.tearDownModule


class ClaudeBlockedResultTests(unittest.TestCase):
    def test_marker_stops_delivery_and_advance_leaves_edits_for_pm(self):
        for marker in ('BLOCKED:', 'SPEC_MISMATCH:'):
            with self.subTest(marker=marker), tempfile.TemporaryDirectory() as root:
                reply = marker + ' Item two needs another file.'
                cli, store, args, registration, _, _, _, patches, runner = (
                    wiring.ClaudeRouteWiringTests()._setup(root=root))
                edited = Path(registration.root) / 'src.py'

                def stopped(route, request, **kwargs):
                    result = runner(route, request, **kwargs)
                    edited.write_text('partial = True\n', encoding='utf-8')
                    route.parsed_cli_result = {'type': 'result', 'result': reply}
                    return result

                with contextlib.ExitStack() as stack:
                    for item in patches:
                        stack.enter_context(item)
                    status = cli.run_task_claude_delegate(args, store=store, route_runner=stopped)
                    cli.run_task_direct_result_event.assert_not_called()
                self.assertEqual(status, 1)
                record = store.get(args.task_id)
                developer = record['developer']
                self.assertEqual(developer['state'], 'BLOCKED')
                self.assertEqual(developer['execution']['status'], 'BLOCKED')
                self.assertEqual(developer['error_code'], 'CLAUDE_BLOCKED_RESULT')
                self.assertIsNone(developer['artifact'])
                self.assertIsNone(developer['artifact_sha256'])
                self.assertEqual(developer['reported'], {'summary': reply})
                self.assertEqual(task_status.derive_state(record), 'BLOCKED')
                self.assertFalse(start_failure.record_checks(record).start_failure)
                self.assertFalse(start_failure.is_account_side_failure(developer))
                self.assertFalse(worker_availability.route_failure(record))
                self.assertEqual(edited.read_text(encoding='utf-8'), 'partial = True\n')

                outside = Mock(side_effect=AssertionError('unexpected external action'))
                d6 = {'root': root, 'dirty': True, 'result_head': developer['source_sha']}
                with patch.object(task_advance, '_d6_snapshot', return_value=d6):
                    result = task_advance.advance(
                        task_id=args.task_id, store=store, publish_git_runner=outside,
                        publish_gh_runner=outside, github_get=outside)
                outside.assert_not_called()
                self.assertEqual(result['step'], 'DEVELOPER_ATTENTION')
                cli._attach_advance_no_change_reply(result, store, args.task_id)
                self.assertEqual(result['developer_reported']['summary'], reply)
                self.assertEqual(edited.read_text(encoding='utf-8'), 'partial = True\n')

    def test_later_marker_and_partial_work_prose_still_deliver(self):
        reply = 'Changed src.py. Partial result.\nBLOCKED: item two is still blocked.'
        _, status, developer = wiring.ClaudeRouteWiringTests()._run_with_reply(reply)
        self.assertEqual(status, 0)
        self.assertEqual(developer['state'], 'DEVELOPER_RESPONDED')
        self.assertTrue(developer['artifact'])
        self.assertEqual(developer['reported'], {'summary': reply})

    def _run_route_with_reply(self, route, reply):
        if route == 'claude':
            _, status, developer = wiring.ClaudeRouteWiringTests()._run_with_reply(reply)
            return status, developer
        status, record, _, _ = agy_wiring.AgyRouteWiringTests()._run_agy_delegate(summary=reply)
        return status, record['developer']

    def test_marker_with_none_reason_delivers_for_claude_and_agy(self):
        replies = (
            'BLOCKED: none. Changed src.py.',
            'SPEC_MISMATCH: NONE, Changed src.py.',
            '  BLOCKED:  None ; Changed src.py.',
            'SPEC_MISMATCH: none\nChanged src.py.',
            'BLOCKED: none',
        )
        for route in ('claude', 'agy'):
            for reply in replies:
                with self.subTest(route=route, reply=reply):
                    status, developer = self._run_route_with_reply(route, reply)
                    self.assertEqual(status, 0)
                    self.assertEqual(developer['state'], 'DEVELOPER_RESPONDED')
                    self.assertIsNone(developer['error_code'])
                    self.assertTrue(developer['artifact'])
                    self.assertEqual(developer['reported'], {'summary': reply.strip()})

    def test_marker_with_real_empty_or_prefix_reason_still_stops(self):
        replies = (
            'BLOCKED: Item two needs another file.',
            'SPEC_MISMATCH: Item two needs another file.',
            'BLOCKED:',
            'SPEC_MISMATCH:   ',
            'BLOCKED:\nChanged src.py.',
            'BLOCKED: nonetheless, item two failed.',
            'SPEC_MISMATCH: none-existent file.',
            'BLOCKED: none of the files matched.',
        )
        expected_codes = {
            'claude': 'CLAUDE_BLOCKED_RESULT',
            'agy': 'AGY_BLOCKED_RESULT',
        }
        for route, expected_code in expected_codes.items():
            for reply in replies:
                with self.subTest(route=route, reply=reply):
                    status, developer = self._run_route_with_reply(route, reply)
                    self.assertEqual(status, 1)
                    self.assertEqual(developer['state'], 'BLOCKED')
                    self.assertEqual(developer['error_code'], expected_code)
                    self.assertIsNone(developer['artifact'])
                    self.assertIsNone(developer['artifact_sha256'])
                    self.assertEqual(developer['reported'], {'summary': reply.strip()})


class ClaudeNoEditCarryMarkerTests(unittest.TestCase):
    """#4144: a marker reply at an unchanged committed head is a stop, not a carry."""

    TASK_ID = claude_run._TASK_ID

    def _run(self, reply):
        temp = tempfile.TemporaryDirectory(prefix='marker-carry-')
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        root = base / 'd6'
        root.mkdir()
        git = shutil.which('git') or '/usr/bin/git'
        subprocess.run([git, 'init', str(root)], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        (root / 'src.py').write_text('before\n', encoding='utf-8')
        claude_run._git(root, 'add', 'src.py')
        claude_run._git(root, 'commit', '-m', 'initial')
        base_sha = task_completion.collect_git_snapshot(str(root)).head
        (root / 'src.py').write_text('carried\n', encoding='utf-8')
        claude_run._git(root, 'add', 'src.py')
        claude_run._git(root, 'commit', '-m', 'committed lineage work')
        snapshot = task_completion.collect_git_snapshot(str(root))
        registration = SimpleNamespace(
            task_id=claude_run._EXECUTOR_ID, trusted_agent_id='claude-developer',
            session_ref='session-ref', native_session_id=None, root=snapshot.root,
            common_dir=snapshot.common_dir, branch=snapshot.branch,
            source_sha=base_sha, result_sha=snapshot.head)
        store = TaskStore(base / 'tasks')
        request = 'Bounded Claude Task.'
        run_id = hashlib.sha256((self.TASK_ID + 'run').encode()).hexdigest()[:32]
        task = cli._record(
            self.TASK_ID, run_id, 'pm-' + 'e' * 32, 'pm-profile', request,
            state='PM_RESPONDED', provider_type='openai-compatible', model='pm-model',
            backend='NO_NATIVE_SESSION_ID_EXPOSED',
            request_sha=hashlib.sha256(request.encode()).hexdigest())
        task.update(
            pm_route_binding={'type': 'openai-compatible', 'model': 'pm-model',
                              'base_url': None},
            response='PM accepted a bounded Claude assignment.', error_code=None,
            pm_assignment={'schema_version': 1, 'route': 'claude', 'risk': 'LOW',
                           'goal': 'Complete the bounded change.',
                           'acceptance': list(claude_run._ACCEPTANCE)})
        store.create(task)
        args = SimpleNamespace(
            task_id=self.TASK_ID, owner_ref=claude_run._OWNER_REF, mode='direct',
            context_stdin=False, selection_source='PM',
            acceptance=list(claude_run._ACCEPTANCE),
            read_path=['src.py'], write_path=['src.py'],
            egress_basis='Approved non-sensitive Task context.', repair_packet=None,
            executor_task=claude_run._EXECUTOR_ID)
        events = []

        def route_runner(route, request, **kwargs):
            return run_route(route, request,
                             runner=claude_run._process(
                                 0, claude_run._cli(result=reply)), **kwargs)

        patches = (
            patch.object(cli, 'worker_dispatch', claude_run._Dispatch()),
            patch.object(cli, 'shutil', claude_run._Shutil()),
            patch.object(cli, '_delegate_d6_binding',
                         return_value=(registration, snapshot)),
            patch.object(cli, 'load_route_config',
                         return_value={'routes': {'claude': {'denied_dirs': []}}}),
            patch.object(cli, '_claude_developer_profile',
                         return_value=(claude_run._MODEL, 'low', '/fake/claude-config')),
            patch.object(cli, 'for_platform', return_value=claude_run._Boundary()),
            patch.object(cli, '_developer_card_prefix', return_value=('', 'b' * 64)),
            patch.object(cli, '_remote_receipt_test_policy', return_value='LOCAL'),
            patch.object(cli, '_delegate_chain_gate',
                         side_effect=lambda _args, _store, _binding, claim: claim()),
            patch.object(cli, '_record_skill_delivery'),
            patch.object(cli, 'run_task_direct_result_event',
                         side_effect=lambda *a, **k: events.append((a, k)) or 0),
            patch.object(task_completion, 'bind_executor_task',
                         return_value=(registration, snapshot)),
            patch.object(task_completion, 'read_d6_registration',
                         return_value=registration),
            patch.object(claude_module.github_identity, 'ai_github_env',
                         side_effect=lambda env, _home: env),
        )
        with contextlib.ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            status = cli.run_task_claude_delegate(
                args, store=store, route_runner=route_runner)
        return status, store, root, snapshot, base_sha, events

    def _status(self, root):
        git = shutil.which('git') or '/usr/bin/git'
        return subprocess.check_output(
            [git, '-C', str(root), 'status', '--porcelain', '--untracked-files=all'],
            text=True)

    def test_no_edit_marker_reply_at_committed_head_stops_without_carry(self):
        for marker in ('BLOCKED:', 'SPEC_MISMATCH:'):
            with self.subTest(marker=marker):
                reply = marker + ' item two needs another file.'
                status, store, root, snapshot, _base_sha, events = self._run(reply)
                record = store.get(self.TASK_ID)
                developer = record['developer']
                self.assertEqual(status, 1)
                self.assertEqual(events, [])
                self.assertEqual(developer['state'], 'BLOCKED')
                self.assertEqual(developer['execution']['status'], 'BLOCKED')
                self.assertEqual(developer['error_code'], cli.CLAUDE_BLOCKED_RESULT)
                self.assertIsNone(developer['artifact'])
                self.assertIsNone(developer['artifact_sha256'])
                self.assertEqual(developer['reported'], {'summary': reply})
                self.assertEqual(
                    developer['direct_result_callback']['evidence']['source_sha'],
                    snapshot.head)
                self.assertEqual(
                    record['completion']['evidence']['source_sha'], snapshot.head)
                self.assertEqual(task_completion.collect_git_snapshot(
                    str(root)).head, snapshot.head)
                self.assertEqual(self._status(root), '')
                self.assertEqual(
                    (root / 'src.py').read_text(encoding='utf-8'), 'carried\n')

    def test_no_edit_ordinary_reply_at_committed_head_is_carried(self):
        for reply in ('The committed change already satisfies the task.',
                      'BLOCKED: none. The committed change is complete.'):
            with self.subTest(reply=reply):
                status, store, root, snapshot, base_sha, events = self._run(reply)
                record = store.get(self.TASK_ID)
                developer = record['developer']
                self.assertEqual(status, 0)
                self.assertEqual(len(events), 1)
                self.assertEqual(developer['state'], 'DEVELOPER_RESPONDED')
                self.assertIsNone(developer['error_code'])
                self.assertEqual(developer['source_sha'], base_sha)
                self.assertTrue(developer['artifact'])
                self.assertEqual(developer['reported'], {'summary': reply})
                self.assertEqual(
                    developer['direct_result_callback']['evidence']['carried_result'],
                    {'mode': 'NO_RUN_CHANGES',
                     'assignment_id': developer['assignment_id'],
                     'd6_base': base_sha, 'carried_head': snapshot.head})
                self.assertEqual(
                    record['completion']['evidence']['source_sha'], base_sha)
                self.assertEqual(task_completion.collect_git_snapshot(
                    str(root)).head, snapshot.head)
                self.assertEqual(self._status(root), '')
