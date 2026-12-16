"""#3490: an empty continuation result is refused when the result is taken.

A continuation Task starts on its predecessor's commit. When its Developer
changes nothing, the result used to be accepted and was refused only at
completion, after test, review and repair steps were spent. The result event
(run_task_direct_result_event) and advance now both refuse it, with
CONTINUATION_RESULT_EMPTY, using the one #2974 empty-diff classification
(task_advance._continuation_result_empty). The result event refuses before any
claim, test run or review hand-off. The refused Task is not written, so a new
continuation or an abandon still works. Other Tasks are handled as before.
"""
import contextlib
import io
import json
import unittest
from unittest.mock import patch

from llmtool import task_advance, task_submission_cli

import test_task_advance as advance_fixture


def setUpModule():
    advance_fixture.setUpModule()


def tearDownModule():
    advance_fixture.tearDownModule()


HEAD = advance_fixture.HEAD
PREDECESSOR = '4' * 32


def _developer(artifact='', **changes):
    developer = {'state': 'DEVELOPER_RESPONDED', 'provider_profile': 'agy',
                 'artifact_format': 'unified_diff', 'artifact': artifact,
                 'write_paths': ['allowed.txt']}
    developer.update(changes)
    return developer


def _carried_developer():
    return {'state': 'DEVELOPER_RESPONDED', 'provider_profile': 'claude',
            'write_paths': ['allowed.txt'],
            'direct_result_callback': {'evidence': {'carried_result': {
                'mode': 'NO_RUN_CHANGES', 'd6_base': 'b' * 40, 'carried_head': HEAD}}}}


def _record(developer, *, continues=PREDECESSOR):
    changes = {'developer': developer}
    if continues is not None:
        changes['continues'] = continues
    return advance_fixture.base_record(**changes)


class _Store:
    """A store that keeps every PR-record write, so a test can assert on writes.

    A published Task records its PR (the accepted path); a refused Task must not
    reach this call at all.
    """

    def __init__(self, record):
        self.record = record
        self.writes = []

    def get(self, _task_id):
        return self.record

    def record_published_pr(self, *args):
        self.writes.append(args)


def _advance(record):
    result, publish, _store = _advance_with_store(record)
    return result, publish


def _advance_with_store(record):
    store = _Store(record)
    binding = {'root': '/d6', 'common_dir': '/canonical/.git', 'branch': 'feat/task',
               'task_id': '3' * 32, 'result_head': HEAD, 'recorded_result_head': None,
               'dirty': True, 'state': 'DIRTY'}
    with patch.object(task_advance, '_d6_snapshot', return_value=binding), \
         patch.object(task_advance, '_review_outcomes', return_value=[]), \
         patch.object(task_advance, '_publish_task',
                      return_value={'pr': 17, 'head': HEAD}) as publish:
        result = task_advance.advance(
            task_id=record['task_id'], store=store,
            publish_git_runner=lambda *_args: None,
            publish_gh_runner=lambda *_args: None,
            record_result_call=lambda **_kwargs: None)
    return result, publish, store


class EmptyContinuationResultTests(unittest.TestCase):
    def test_empty_continuation_result_is_refused_with_the_code(self):
        result, publish = _advance(_record(_developer('')))
        publish.assert_not_called()
        self.assertEqual(result['step'], 'REFUSED')
        self.assertEqual(result['codes'], [task_advance.CONTINUATION_RESULT_EMPTY])
        self.assertEqual(task_advance.CONTINUATION_RESULT_EMPTY, 'CONTINUATION_RESULT_EMPTY')

    def test_refusal_names_the_legal_next_commands(self):
        result, _ = _advance(_record(_developer('')))
        self.assertEqual(result['result']['next_commands'], ['new continuation', 'abandon'])
        self.assertIn('unchanged', result['result']['reason'])

    def test_refusal_writes_no_record(self):
        record = _record(_developer(''))
        before = repr(record)
        _result, _publish, store = _advance_with_store(record)
        self.assertEqual(store.writes, [])
        self.assertEqual(repr(record), before)

    def test_spec_correction_that_carried_without_a_run_change_is_not_refused(self):
        record = _record(_carried_developer())
        record['response'] = json.dumps({
            'schema_version': 1, 'summary': 'Spec correction.',
            'developer_assignment': {
                'route': 'claude', 'risk': 'LOW', 'goal': 'Fix spec.',
                'acceptance': ['Acceptance item.']}})
        with patch.object(_Store, 'task_ids', create=True,
                          return_value=[record['task_id']]):
            result, publish, store = _advance_with_store(record)
        publish.assert_called_once()
        self.assertEqual(store.writes, [(record['task_id'], 17, HEAD)])
        self.assertEqual(result, {'task_id': record['task_id'], 'codes': [],
                                  'pr': 17, 'head': HEAD})

    def test_empty_check_uses_the_2974_classification(self):
        empty = _developer('')
        self.assertTrue(task_advance._empty_direct_diff(empty))
        self.assertEqual(task_advance.derive_repair_state({'developer': empty}), 'BLOCKED')
        self.assertFalse(task_advance._repair_has_result(empty))
        self.assertTrue(task_advance._continuation_result_empty(_record(empty)))


class NotRefusedTests(unittest.TestCase):
    def test_non_empty_continuation_result_is_accepted(self):
        record = _record(_developer('diff --git a/x b/x\n'))
        result, publish, store = _advance_with_store(record)
        publish.assert_called_once()
        self.assertEqual(store.writes, [(record['task_id'], 17, HEAD)])
        self.assertEqual(result, {'task_id': record['task_id'], 'codes': [],
                                  'pr': 17, 'head': HEAD})

    def test_empty_result_of_a_non_continuation_is_unchanged(self):
        record = _record(_developer(''), continues=None)
        self.assertFalse(task_advance._continuation_result_empty(record))
        result, publish = _advance(record)
        self.assertNotIn(task_advance.CONTINUATION_RESULT_EMPTY, result.get('codes', []))
        publish.assert_called_once()

    def test_continuation_without_a_responded_developer_is_not_judged(self):
        for developer in (None, {'state': 'DEVELOPER_DISPATCHING'},
                          {'state': 'BLOCKED', 'artifact_format': 'unified_diff',
                           'artifact': ''}):
            with self.subTest(developer=developer):
                self.assertFalse(
                    task_advance._continuation_result_empty(_record(developer)))

    def test_other_responded_shapes_are_not_empty(self):
        for developer in (
                {'state': 'DEVELOPER_RESPONDED'},
                _developer(None),
                _developer('', artifact_format='text'),
                {'state': 'DEVELOPER_RESPONDED', 'direct_result_callback': {
                    'evidence': {'carried_result': {'mode': 'OTHER'}}}}):
            with self.subTest(developer=developer):
                self.assertFalse(
                    task_advance._continuation_result_empty(_record(developer)))

    def test_non_string_continues_is_not_a_continuation(self):
        for continues in (None, 5, ['x']):
            record = advance_fixture.base_record(developer=_developer(''), continues=continues)
            self.assertFalse(task_advance._continuation_result_empty(record))


class _FailingWriteStore:
    """A store whose every write fails the test: a refused result writes nothing."""

    def __init__(self, record):
        self.record = record
        self.writes = []

    def get(self, _task_id):
        return self.record

    def __getattr__(self, name):
        def write(*_args, **_kwargs):
            self.writes.append(name)
            raise AssertionError('store write ' + name)
        return write


class _GateReached(Exception):
    """Raised by the patched card gate: the result event went past the #3490 check."""


def _event_record(artifact, *, continues=PREDECESSOR):
    record = {'task_id': '5' * 32, 'schema_version': 2, 'state': 'PM_RESPONDED',
              'run_id': 'run-3490', 'pm_route_binding': {'route': 'fixed'},
              'task_binding': {'contract_digest': 'd' * 64},
              'developer': {'state': 'DEVELOPER_RESPONDED', 'provider_profile': 'claude',
                            'artifact_format': 'unified_diff', 'artifact': artifact,
                            'execution': {'status': 'DONE', 'process_exit_code': 0},
                            'write_paths': ['allowed.txt']}}
    if continues is not None:
        record['continues'] = continues
    return record


def _run_event(record):
    """Run the result event with every later step patched, and report what ran."""
    store = _FailingWriteStore(record)
    out = io.StringIO()
    with patch.object(task_submission_cli.skill_gate, 'check_completion',
                      side_effect=_GateReached) as gate, \
            patch.object(task_submission_cli.task_completion,
                         'collect_executor_worktree_result') as collect, \
            patch.object(task_submission_cli, '_direct_result_tests') as tests, \
            patch.object(task_submission_cli, '_resume_reviewer_handoff') as handoff, \
            patch.object(task_submission_cli, '_persist_direct_callback') as persist, \
            contextlib.redirect_stdout(out):
        try:
            status = task_submission_cli.run_task_direct_result_event(
                record['task_id'], 'executor-d6', store=store)
        except _GateReached:
            status = 'GATE_REACHED'
    calls = {'gate': gate, 'collect': collect, 'tests': tests, 'handoff': handoff,
             'persist': persist}
    return status, out.getvalue(), calls, store


class ResultEventTests(unittest.TestCase):
    def test_empty_continuation_result_is_refused_by_the_result_event(self):
        status, printed, _calls, store = _run_event(_event_record(''))
        self.assertEqual(status, 1)
        shown = json.loads(printed)
        self.assertEqual(shown['codes'], [task_advance.CONTINUATION_RESULT_EMPTY])
        self.assertEqual(shown['step'], 'REFUSED')
        self.assertEqual(store.writes, [])

    def test_refusal_names_the_legal_next_commands(self):
        _status, printed, _calls, _store = _run_event(_event_record(''))
        shown = json.loads(printed)
        self.assertEqual(shown['result']['next_commands'], ['new continuation', 'abandon'])
        self.assertIn('unchanged', shown['result']['reason'])

    def test_neither_result_tests_nor_review_handoff_start(self):
        _status, _printed, calls, store = _run_event(_event_record(''))
        for name, call in calls.items():
            with self.subTest(step=name):
                call.assert_not_called()
        self.assertEqual(store.writes, [])

    def test_event_and_advance_refuse_with_the_same_refusal(self):
        record = _event_record('')
        _status, printed, _calls, _store = _run_event(record)
        self.assertEqual(json.loads(printed),
                         task_advance._continuation_empty_refusal(record['task_id']))

    def test_non_empty_continuation_result_passes_the_check(self):
        status, printed, _calls, _store = _run_event(_event_record('diff --git a/x b/x\n'))
        self.assertEqual((status, printed), ('GATE_REACHED', ''))

    def test_empty_result_of_a_non_continuation_passes_the_check(self):
        status, printed, _calls, _store = _run_event(_event_record('', continues=None))
        self.assertEqual((status, printed), ('GATE_REACHED', ''))


if __name__ == '__main__':
    unittest.main()
