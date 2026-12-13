"""Developer stop markers take precedence over a deliverable diff (#4144).

A run that changed files but whose final answer starts with the Developer
card's BLOCKED: or SPEC_MISMATCH: marker is stored as a stop of its route, not
as a delivery: the reply is kept for the PM, the edits stay in the D6, and the
next advance publishes nothing. Claude, OpenCode, AGY, the home LLM tool route
(gw-agent) and Codex each have their own stop code.

Every OpenCode, AGY, gw-agent and Codex case below writes to a real TaskStore,
so the stored record also passes the store's validation. No test value here
looks like a credential (Owner #763 A).
"""

import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from llmtool import (opencode_direct_developer, start_failure, task_advance, task_status,
                     task_store, task_submission_cli, worker_availability, worker_dispatch)
from llmtool.opencode_direct_developer import DirectResult
import test_agy_route_wiring as agy_wiring
import test_claude_route_wiring as wiring
import test_gw_agent_route_wiring as gw_wiring
import test_task_codex_delegate as codex_wiring
import test_task_submission_cli as submission_base


setUpModule = wiring.setUpModule
tearDownModule = wiring.tearDownModule


def _borrow(test_class, *names):
    """Helpers of another module's TestCase, without collecting its tests here."""
    return {name: test_class.__dict__[name] for name in names}


def _assert_stop_record(test, record, code, reply):
    """The stored stop: BLOCKED under the route's own code, the reply kept, no artifact."""
    developer = record['developer']
    test.assertEqual(developer['state'], 'BLOCKED')
    test.assertEqual(developer['error_code'], code)
    test.assertIsNone(developer['artifact'])
    test.assertIsNone(developer['artifact_sha256'])
    test.assertEqual(developer['reported']['summary'], reply)
    test.assertEqual(task_status.derive_state(record), 'BLOCKED')
    test.assertFalse(start_failure.record_checks(record).start_failure)
    test.assertFalse(start_failure.is_account_side_failure(developer))
    test.assertFalse(worker_availability.route_failure(record))


def _assert_advance_stops(test, store, task_id, reply, root):
    """The next advance commits, pushes and opens nothing and returns the reply."""
    developer = store.get(task_id)['developer']
    outside = Mock(side_effect=AssertionError('unexpected external action'))
    d6 = {'root': str(root), 'dirty': True, 'result_head': developer['source_sha']}
    with patch.object(task_advance, '_d6_snapshot', return_value=d6):
        result = task_advance.advance(
            task_id=task_id, store=store, publish_git_runner=outside,
            publish_gh_runner=outside, github_get=outside)
    outside.assert_not_called()
    test.assertEqual(result['step'], 'DEVELOPER_ATTENTION')
    task_submission_cli._attach_advance_no_change_reply(result, store, task_id)
    test.assertEqual(result['developer_reported']['summary'], reply)


class StopMarkerTests(unittest.TestCase):
    def test_only_a_leading_card_marker_counts(self):
        for text, expected in (('BLOCKED: x', True), ('  \nSPEC_MISMATCH: x', True),
                               ('Done.\nBLOCKED: x', False), ('BLOCKED on x', False),
                               ('', False), (None, False)):
            with self.subTest(text=text):
                self.assertIs(task_submission_cli._starts_with_stop_marker(text), expected)

    def test_each_route_has_its_own_stop_code_the_store_accepts(self):
        self.assertEqual(task_store.BLOCKED_RESULT_CODES, {
            'claude': 'CLAUDE_BLOCKED_RESULT', 'agy': 'AGY_BLOCKED_RESULT',
            'opencode': 'OPENCODE_BLOCKED_RESULT', 'gw-agent': 'GW_AGENT_BLOCKED_RESULT',
            'codex': 'CODEX_BLOCKED_RESULT'})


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


_OPENCODE_SESSION = 'ses_Abc123'


def _opencode_result(*step_texts):
    """A DirectResult parsed from real OpenCode JSON events, one step per text.

    ``text`` and ``final_text`` come from the module's own parsers, so the
    test pins which text decides a stop, not a hand-built field."""
    events = []
    for text in step_texts:
        events += [
            {'type': 'step_start', 'sessionID': _OPENCODE_SESSION},
            {'type': 'text', 'sessionID': _OPENCODE_SESSION, 'part': {'text': text}},
            {'type': 'step_finish', 'sessionID': _OPENCODE_SESSION,
             'part': {'tokens': {'input': 3, 'output': 2}}}]
    raw = b''.join(json.dumps(event).encode('utf-8') + b'\n' for event in events)
    session, text, usage = opencode_direct_developer.parse_json_events(raw)
    return DirectResult(0, session, text, usage, 'CLI_REPORTED', hashlib.sha256(raw).hexdigest(),
                        32, 'CONFIRMED', 'opencode v2.0.32', 10, 1, 'b' * 64,
                        final_text=opencode_direct_developer.final_answer(raw))


class OpenCodeBlockedResultTests(unittest.TestCase):
    # The real OpenCode delegate fixtures (D6 registry, TaskStore, PM task).
    locals().update(_borrow(submission_base.TaskSubmissionCLITests, 'setUp', 'invoke',
                            '_pm_task_with_opencode_assignment', '_opencode_delegate_args'))

    def _run(self, result, *, edit=True):
        task = self._pm_task_with_opencode_assignment()
        args = self._opencode_delegate_args(task)
        edited = self.executor_root / 'sample.py'

        def execute(**_kwargs):
            if edit:
                edited.write_text('VALUE = 2\n', encoding='utf-8')
            return result

        with patch.dict(os.environ, {'HOME': str(self.home)}), \
                patch.object(task_submission_cli.opencode_direct_developer, 'run',
                             side_effect=execute), \
                patch.object(task_submission_cli, 'run_task_direct_result_event',
                             return_value=0) as event, \
                contextlib.redirect_stdout(io.StringIO()):
            code = task_submission_cli.run_task_delegate(args)
        store = task_store.TaskStore(Path(self.home) / '.local/state/llmtool/tasks')
        return code, store, task['task_id'], event, edited

    def test_final_answer_marker_stops_and_advance_publishes_nothing(self):
        # Kept text is the whole run's text; only its last text event decides.
        result = _opencode_result('Reading the files first.\n',
                                  'BLOCKED: item two needs other.py.')
        whole = 'Reading the files first.\nBLOCKED: item two needs other.py.'
        self.assertEqual(result.text, whole)
        code, store, task_id, event, edited = self._run(result)
        self.assertEqual(code, 1)
        event.assert_not_called()
        _assert_stop_record(self, store.get(task_id), 'OPENCODE_BLOCKED_RESULT', whole)
        self.assertEqual(edited.read_text(encoding='utf-8'), 'VALUE = 2\n')
        with patch.dict(os.environ, {'HOME': str(self.home)}):
            _assert_advance_stops(self, store, task_id, whole, self.executor_root)
        self.assertEqual(edited.read_text(encoding='utf-8'), 'VALUE = 2\n')

    def _assert_delivered(self, *steps):
        code, store, task_id, event, _ = self._run(_opencode_result(*steps))
        developer = store.get(task_id)['developer']
        self.assertEqual(code, 0)
        event.assert_called_once()
        self.assertEqual(developer['state'], 'DEVELOPER_RESPONDED')
        self.assertIn('+VALUE = 2', developer['artifact'])
        self.assertEqual(developer['reported']['summary'], ''.join(steps).strip())

    def test_marker_in_text_before_the_final_answer_still_delivers(self):
        # The kept whole text starts with a marker; the final answer does not.
        self._assert_delivered('SPEC_MISMATCH: checking the scope first.\n',
                               'Updated sample.py.')

    def test_marker_inside_the_final_answer_still_delivers(self):
        self._assert_delivered('Updated sample.py.\nBLOCKED: item two remains.')

    def test_no_change_with_a_leading_marker_is_stored_as_on_main(self):
        reply = 'SPEC_MISMATCH: acceptance A2 needs a path outside read_paths.'
        code, store, task_id, event, _ = self._run(_opencode_result(reply), edit=False)
        developer = store.get(task_id)['developer']
        self.assertEqual(code, 0)
        event.assert_called_once()
        self.assertEqual(developer['state'], 'DEVELOPER_RESPONDED')
        self.assertEqual(developer['artifact'], '')
        self.assertIsNone(developer['error_code'])


class AgyBlockedResultTests(unittest.TestCase):
    locals().update(_borrow(agy_wiring.AgyRouteWiringTests, '_run_agy_delegate'))

    def _run(self, **kwargs):
        decision = worker_dispatch.PolicyDecision(
            worker_key='agy', allowed=True, reason_code='OWNER_POLICY_ALLOWED',
            policy_sha256='f' * 64)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        store = task_store.TaskStore(Path(temporary.name).resolve() / 'tasks')
        with patch.object(task_submission_cli, '_agy_developer_profile',
                          return_value=('gemini-test', 'high')):
            status, _task, events, _ = self._run_agy_delegate(
                store=store, decisions=(decision,) * 4, **kwargs)
        return status, store, 'a' * 32, events

    def test_final_answer_marker_stops_and_advance_publishes_nothing(self):
        reply = 'SPEC_MISMATCH: item two needs agy.py outside read_paths.'
        status, store, task_id, events = self._run(summary=reply)
        self.assertEqual(status, 1)
        self.assertEqual(events, [])
        _assert_stop_record(self, store.get(task_id), 'AGY_BLOCKED_RESULT', reply)
        _assert_advance_stops(self, store, task_id, reply, '/registered/root')

    def test_marker_inside_the_answer_still_delivers(self):
        reply = 'Fixed F1.\nBLOCKED: F2 needs review_result.py.'
        status, store, task_id, events = self._run(summary=reply)
        developer = store.get(task_id)['developer']
        self.assertEqual(status, 0)
        self.assertEqual(len(events), 1)
        self.assertEqual(developer['state'], 'DEVELOPER_RESPONDED')
        self.assertTrue(developer['artifact'])
        self.assertEqual(developer['reported'], {'summary': reply})

    def test_no_change_with_a_leading_marker_is_stored_as_on_main(self):
        for reply, state, code in (('SPEC_MISMATCH: A2 needs agy.py.', 'DEVELOPER_RESPONDED', None),
                                   ('BLOCKED: A2 needs agy.py.', 'BLOCKED', 'AGY_BLOCKED')):
            with self.subTest(reply=reply):
                _status, store, task_id, _events = self._run(
                    summary=reply, diff_bytes=b'', changed_paths=[])
                developer = store.get(task_id)['developer']
                self.assertEqual(developer['state'], state)
                self.assertEqual(developer['error_code'], code)


class GwAgentBlockedResultTests(unittest.TestCase):
    """The home LLM tool route: real gateway process, fake model, real TaskStore."""
    locals().update(_borrow(gw_wiring.GwAgentRealStoreTests, '_cleanup_temp', '_close_server',
                            'setUp', '_git', '_register_d6', '_active_pm_task', '_delegate',
                            '_reloaded'))

    def test_final_answer_marker_stops_and_advance_publishes_nothing(self):
        target = 'gw-agent-stop.md'
        reply = 'BLOCKED: item two needs other.py outside read_paths.'
        with patch.object(task_submission_cli, 'run_task_direct_result_event') as event:
            code, task = self._delegate(target, finish_summary=reply)
        self.assertEqual(code, 1)
        event.assert_not_called()
        _assert_stop_record(self, task, 'GW_AGENT_BLOCKED_RESULT', reply)
        # The dispatched alias stays the record's model; the served one is kept.
        self.assertEqual(task['developer']['model_provenance']['provider_model'],
                         'qwen3.8-27b')
        self.assertEqual((self.root / target).read_text(), 'hello synthetic\n')
        self.assertEqual(self._git('status', '--porcelain'), f'?? {target}')
        _assert_advance_stops(self, self.store, self.task_id, reply, self.root)
        self.assertEqual((self.root / target).read_text(), 'hello synthetic\n')

    def test_marker_inside_the_answer_still_delivers(self):
        target = 'gw-agent-later.md'
        reply = 'Created the file.\nBLOCKED: the second item needs other.py.'
        with patch.object(task_submission_cli, 'run_task_direct_result_event',
                          return_value=0) as event:
            code, task = self._delegate(target, finish_summary=reply)
        self.assertEqual(code, 0)
        event.assert_called_once()
        self.assertEqual(task['developer']['state'], 'DEVELOPER_RESPONDED')
        self.assertIn('+hello synthetic\n', task['developer']['artifact'])
        self.assertEqual(task['developer']['reported'], {'summary': reply})

    def test_no_change_with_a_leading_marker_is_stored_as_on_main(self):
        reply = 'SPEC_MISMATCH: acceptance A2 needs a path outside read_paths.'
        # The model finishes at once; the scripted edit after it is never used.
        self.server.script.append(self.reply(self.tool_call('finish', summary=reply),
                                             model='qwen3.8-27b', usage=(1026, 49)))
        with patch.object(task_submission_cli, 'run_task_direct_result_event',
                          return_value=0) as event:
            code, task = self._delegate('gw-agent-none.md')
        self.assertEqual(code, 0)
        event.assert_called_once()
        self.assertEqual(task['developer']['state'], 'DEVELOPER_RESPONDED')
        self.assertEqual(task['developer']['artifact'], '')
        self.assertEqual(task['developer']['changed_files'], [])


class CodexBlockedResultTests(unittest.TestCase):
    locals().update(_borrow(codex_wiring.CodexDelegateTests, 'setUp', '_git', '_completion_git',
                            '_registered_worktree', '_task', '_fake_codex',
                            '_wait_for_release', '_dispatch'))

    def _run(self, summary, *, edit=True):
        task = self._task()
        result = task_submission_cli.codex_direct_developer.DirectResult(
            status='DONE', summary=summary, tests=(), self_review='Reviewed.',
            blocked_reason=None, exit_code=0,
            thread_id='12345678-1234-4234-8234-123456789abc', stdout_sha256='a' * 64,
            elapsed_ms=1, cleanup_status='CONFIRMED', usage=None)

        def done(**_kwargs):
            if edit:
                (self.root / 'src.py').write_text('VALUE = 2\n')
            return result

        with contextlib.redirect_stdout(io.StringIO()):
            code, saved, callback = self._dispatch(task, codex_error=done)
        return code, saved, callback

    def test_final_answer_marker_stops_and_advance_publishes_nothing(self):
        reply = 'SPEC_MISMATCH: item two needs other.py outside read_paths.'
        code, saved, callback = self._run(reply)
        self.assertEqual(code, 1)
        callback.assert_not_called()
        _assert_stop_record(self, saved, 'CODEX_BLOCKED_RESULT', reply)
        self.assertEqual((self.root / 'src.py').read_text(), 'VALUE = 2\n')
        _assert_advance_stops(self, self.store, saved['task_id'], reply, self.root)
        self.assertEqual((self.root / 'src.py').read_text(), 'VALUE = 2\n')

    def test_marker_inside_the_answer_still_delivers(self):
        reply = 'Updated src.py.\nBLOCKED: item two remains.'
        code, saved, callback = self._run(reply)
        self.assertEqual(code, 0)
        callback.assert_called_once()
        self.assertEqual(saved['developer']['state'], 'DEVELOPER_RESPONDED')
        self.assertIn('+VALUE = 2', saved['developer']['artifact'])

    def test_no_change_with_a_leading_marker_is_stored_as_on_main(self):
        code, saved, callback = self._run('BLOCKED: A2 needs other.py.', edit=False)
        self.assertEqual(code, 1)
        callback.assert_not_called()
        self.assertEqual(saved['developer']['state'], 'DEVELOPER_OUTPUT_REJECTED')
        self.assertEqual(saved['developer']['error_code'], 'DEVELOPER_OUTPUT_INVALID_ENVELOPE')


if __name__ == '__main__':
    unittest.main()
