"""#4344 Codex spec corrections through the delegate, launch and TaskStore."""

import contextlib
import dataclasses
import hashlib
import io
import json
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from llmtool import codex_direct_developer as codex
from llmtool import repair_policy, task_store, task_submission_cli as cli
from llmtool.task_store import TaskStore

import review_trust_fixture
import test_codex_blocked_leftover_4353 as answers
import test_opencode_store_sensitive_3839 as fixture
import test_spec_correction_unchanged_head_4344 as piece1
import test_spec_correction_unchanged_head_opencode_4344 as piece3
import worker_policy_fixture


def setUpModule():
    review_trust_fixture.start_module()
    piece1.setUpModule()


def tearDownModule():
    piece1.tearDownModule()
    review_trust_fixture.stop_module()


class CodexDelegateCarryTests(unittest.TestCase):
    def setUp(self):
        worker_policy_fixture.install(self, {'codex-developer': 'ALLOWED'})

    def _run(self, *, answer='DONE', repair=False, limit=1, prior=None,
             race=False, sensitive=False):
        temp = tempfile.TemporaryDirectory(prefix='codex-carry-')
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        (root / 'd6').mkdir()
        store = TaskStore(root / 'tasks')
        task = piece3._task()
        task['pm_assignment']['route'] = 'codex'
        response = json.loads(task['response'])
        response['developer_assignment']['route'] = 'codex'
        task['response'] = json.dumps(response)
        store.create(task)
        registration = piece3._Registration(
            task_id=fixture._EXECUTOR_ID, root=str(root / 'd6'),
            trusted_agent_id='codex-developer')
        snapshot = SimpleNamespace(root=registration.root, common_dir=registration.common_dir,
                                   branch=registration.branch, head=piece3.HEAD)
        args = Namespace(task_id=task['task_id'], selection_source='PM', provider='codex',
                         executor_task=registration.task_id, read_path=['src.py'],
                         write_path=['src.py'], acceptance=list(fixture._ACCEPTANCE),
                         egress_basis='Sample change.', timeout=None,
                         repair_packet=piece3.REPAIR_PACKET if repair else None)
        current = registration

        def bind(original, thread):
            nonlocal current
            current = dataclasses.replace(original, native_session_id=thread)
            return 'BOUND'

        def provider(**kwargs):
            kwargs['prelaunch_validate']()
            kwargs['launch_callback'](12345, fixture._now_utc(), 12345)
            if answer == 'INVALID':
                raise codex.DirectCodexError(
                    'CODEX_FINAL_JSON_INVALID', attempted=True, process_exit_code=0,
                    native_session_id=str(uuid4()), stdout_sha256='a' * 64,
                    elapsed_ms=1, cleanup_status='CONFIRMED', final_message='incomplete')
            return answers._result(answer, summary=piece3.REPLY)

        def diff(_root, base):
            if base == piece3.HEAD:
                return [], b''
            return ['src.py'], (piece3.MARK_DIFF if sensitive else piece3.DIFF).encode()

        real_compare = store.compare_and_update
        attempts = []

        def compare(task_id, *, expected, **changes):
            proposed = changes.get('developer') or {}
            if proposed.get('state') == 'DEVELOPER_RESPONDED':
                attempts.append(expected['developer']['execution']['status'])
                if race:
                    # A competing writer records a terminal result after launch.
                    competing = dict(store.get(task_id)['developer'],
                                     state='DEVELOPER_OUTPUT_REJECTED',
                                     execution=proposed['execution'],
                                     error_code='DEVELOPER_OUTPUT_INVALID_DIFF')
                    store.update(task_id, developer=competing)
            return real_compare(task_id, expected=expected, **changes)

        event = Mock(return_value=0)
        patches = [
            patch.object(cli, '_delegate_chain_gate',
                         side_effect=lambda _args, _store, _binding, claim: claim()),
            patch.object(cli, '_codex_developer_profile',
                         return_value=({'model': 'gpt-6-luna'}, 'high')),
            patch.object(cli, 'codex_direct_timeout', return_value=600),
            patch.object(cli, '_assignment_paths', return_value=(['src.py'], ['src.py'])),
            patch.object(cli, '_bootstrap_registered_d6'),
            patch.object(cli, '_refresh_d6_binding_after_bootstrap', return_value=registration),
            patch.object(cli, '_ignored_file_fingerprints', return_value={}),
            patch.object(cli, '_revision_sources', return_value={'src.py': 'before\n'}),
            patch.object(cli, '_bind_codex_native_session', side_effect=bind),
            patch.object(cli.task_completion, 'bind_executor_task',
                         return_value=(registration, snapshot)),
            patch.object(cli.task_completion, 'read_d6_registration',
                         side_effect=lambda *_: current),
            patch.object(cli.task_completion, 'collect_git_snapshot', return_value=snapshot),
            patch.object(cli.task_completion, '_worktree_diff', side_effect=diff),
            patch.object(cli.task_completion, '_git', return_value=b''),
            patch.object(cli.task_completion, '_committed_changed_paths', return_value=['src.py']),
            patch.object(codex, 'run', side_effect=provider),
            patch.object(cli, 'run_task_direct_result_event', event),
            patch.object(repair_policy, 'committed_result_carries_max', return_value=limit),
            patch.object(store, 'compare_and_update', side_effect=compare),
        ]
        if prior is not None:
            get = store.get
            patches.append(patch.object(store, 'get', side_effect=lambda tid:
                prior if tid == task['continues'] else get(tid)))
        if sensitive:
            screen = task_store._emitted_sensitive
            patches.append(patch.object(task_store, '_emitted_sensitive',
                side_effect=lambda value: piece3.MARK in value or screen(value)))
        output = io.StringIO()
        with contextlib.ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            stack.enter_context(contextlib.redirect_stdout(output))
            stack.enter_context(contextlib.redirect_stderr(output))
            status = cli.run_task_codex_delegate(
                args, store=store, d6_binding=(registration, snapshot))
        record = store.get(task['task_id'])
        return SimpleNamespace(status=status, record=record, developer=record['developer'],
                               attempts=attempts, event=event, shown=output.getvalue())

    def test_carry_reaches_result_gate_and_advance(self):
        run = self._run()
        self.assertEqual(run.status, 0)
        run.event.assert_called_once()
        self.assertEqual(run.attempts, ['RUNNING'])
        dev = run.developer
        self.assertEqual((dev['state'], dev['error_code'], dev['source_sha'], dev['artifact']),
                         ('DEVELOPER_RESPONDED', None, piece3.BASE, piece3.DIFF))
        self.assertEqual(dev['artifact_sha256'], hashlib.sha256(piece3.DIFF.encode()).hexdigest())
        self.assertNotIn('rejected_output_capture', dev)
        evidence = dev['direct_result_callback']['evidence']
        self.assertEqual(evidence['carried_result'], {
            'mode': 'NO_RUN_CHANGES', 'assignment_id': dev['assignment_id'],
            'd6_base': piece3.BASE, 'carried_head': piece3.HEAD})
        for item in (evidence, run.record['completion']['evidence']):
            self.assertEqual((item['source_sha'], item['result_head'],
                              item['executor_native_session_id']),
                             (piece3.BASE, piece3.HEAD, dev['execution']['native_session_id']))
        self.assertEqual([(e['worker_key'], e['decision']) for e in piece3._carry_entries(run.record)],
                         [('codex-developer', 'ALLOWED')])
        response = run.record['response']
        status, printed, _, _ = piece1._run_event(piece1._event_record(dev, response=response))
        self.assertEqual((status, printed), ('GATE_REACHED', ''))
        result, publish, _ = piece1._run_advance(piece1._advance_record(dev, response=response))
        publish.assert_called_once()
        self.assertEqual(result['codes'], [])

    def _assert_stopped(self, run, code, state='DEVELOPER_OUTPUT_REJECTED'):
        self.assertEqual(run.status, 1)
        run.event.assert_not_called()
        self.assertEqual((run.developer['state'], run.developer['error_code']), (state, code))
        self.assertNotIn('carried_result', run.developer['direct_result_callback']['evidence'])

    def test_repair_blocked_and_invalid_answers_keep_their_outcomes(self):
        for options in ({'repair': True}, {'answer': 'INVALID'}, {'answer': 'BLOCKED'}):
            with self.subTest(options=options):
                run = self._run(**options)
                self.assertEqual(run.attempts, [])
                if options.get('answer') == 'BLOCKED':
                    self._assert_stopped(run, 'CODEX_BLOCKED', 'DEVELOPER_OUTCOME_UNKNOWN')
                else:
                    self._assert_stopped(run, 'DEVELOPER_OUTPUT_INVALID_ENVELOPE')

    def test_predecessor_carry_and_store_limit_keep_empty_diff_rejection(self):
        first = self._run()
        self.assertEqual(first.status, 0)
        prior = dict(first.record, task_id=piece3.PREDECESSOR)
        prior.pop('continues')
        second = self._run(prior=prior)
        self._assert_stopped(second, 'DEVELOPER_OUTPUT_INVALID_ENVELOPE')
        self.assertEqual(second.attempts, [])
        denied = self._run(limit=0)
        self._assert_stopped(denied, 'DEVELOPER_OUTPUT_INVALID_ENVELOPE')
        self.assertEqual(piece3._carry_entries(denied.record)[0]['reason_code'],
                         'WORKER_COMMITTED_CARRY_LIMIT')

    def test_concurrent_result_survives_carry_and_fallback(self):
        run = self._run(race=True)
        self.assertEqual(run.attempts, ['RUNNING'])
        self._assert_stopped(run, 'DEVELOPER_OUTPUT_INVALID_DIFF')

    def test_store_screen_stops_without_replaying_rejection_or_retaining_text(self):
        run = self._run(sensitive=True)
        self.assertEqual(run.attempts, ['RUNNING'])
        self._assert_stopped(run, 'CODEX_RESULT_PERSISTENCE_REJECTED',
                             'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertIsNone(run.developer['artifact'])
        self.assertNotIn(piece3.MARK, json.dumps(run.record) + run.shown)
