"""#3490: an empty continuation result is refused when advance takes it.

A continuation Task starts on its predecessor's commit. When its Developer
changes nothing, the result used to be accepted and was refused only at
completion, after test, review and repair steps were spent. Advance now refuses
it at the step that takes the result, with CONTINUATION_RESULT_EMPTY, using the
#2974 empty-diff classification. The refused Task is not written, so a new
continuation or an abandon still works. Other Tasks are handled as before.
"""
import unittest
from unittest.mock import patch

from llmtool import task_advance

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

    def test_continuation_that_carried_without_a_run_change_is_refused(self):
        result, publish = _advance(_record(_carried_developer()))
        publish.assert_not_called()
        self.assertEqual(result['codes'], [task_advance.CONTINUATION_RESULT_EMPTY])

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


if __name__ == '__main__':
    unittest.main()
