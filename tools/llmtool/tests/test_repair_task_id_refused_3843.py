"""#3843: task review-dispatch, task advance (--plan) and task drive refuse repair Task IDs."""
import io
import json
import unittest
from contextlib import redirect_stdout
from unittest import mock

from llmtool import review_dispatch, task_advance, task_submission_cli
from llmtool.cli import parser_for_cli
from llmtool.errors import LLMToolError

NATIVE = '3f2b8c1e-4d5a-4b6c-8d7e-9f0a1b2c3d4e'
PM_SESSION = 'pm-' + NATIVE
ROOT_ID = 'a' * 32
REPAIR_ID = 'b' * 32
PLAIN_ID = 'c' * 32


class _FakeStore:
    def __init__(self, records, *, task_ids_error=None, get_errors=None):
        self._records = dict(records)
        self._task_ids_error = task_ids_error
        self._get_errors = dict(get_errors or {})
        self.writes = []

    def task_ids(self):
        if self._task_ids_error is not None:
            raise self._task_ids_error
        return list(self._records)

    def get(self, task_id):
        if task_id in self._get_errors:
            raise self._get_errors[task_id]
        return self._records[task_id]

    def update(self, task_id, **kwargs):
        self.writes.append(('update', task_id, kwargs))
        return self._records[task_id]

    def compare_and_update(self, task_id, **kwargs):
        self.writes.append(('compare_and_update', task_id, kwargs))
        return self._records[task_id]


def _base_records():
    return {
        ROOT_ID: {
            'task_id': ROOT_ID,
            'pm_session_id': PM_SESSION,
            'review_repair_claims': [
                {'repair_task_id': REPAIR_ID, 'state': 'DISPATCHED', 'pr': 17},
            ],
        },
        REPAIR_ID: {
            'task_id': REPAIR_ID,
            'pm_session_id': PM_SESSION,
        },
        PLAIN_ID: {
            'task_id': PLAIN_ID,
            'pm_session_id': PM_SESSION,
        },
    }


def _parse_single_json(output):
    lines = [line for line in output.splitlines() if line.strip()]
    assert len(lines) == 1, f'expected 1 output line, got {len(lines)}: {output!r}'
    return json.loads(lines[0])


class RepairTaskIdRefusedTests(unittest.TestCase):
    def _env(self):
        return mock.patch.dict(
            'os.environ', {'CLAUDE_CODE_SESSION_ID': '', 'CODEX_THREAD_ID': ''})

    def test_review_dispatch_refuses_repair_task_id(self):
        store = _FakeStore(_base_records())
        args = parser_for_cli().parse_args([
            'task', 'review-dispatch', REPAIR_ID,
            '--executor-task', 'e-1', '--pr', '17', '--pm-session', NATIVE,
        ])
        out = io.StringIO()
        with self._env(), \
                mock.patch.object(review_dispatch, 'cli_test_gate_allows',
                                  side_effect=AssertionError('must not check test gate')), \
                mock.patch.object(review_dispatch, 'dispatch_review',
                                  side_effect=AssertionError('must not dispatch')), \
                redirect_stdout(out):
            code = task_submission_cli.run_task_review_dispatch(args, store=store)
        self.assertNotEqual(code, 0)
        payload = _parse_single_json(out.getvalue())
        self.assertEqual(payload['step'], 'REFUSED')
        self.assertEqual(payload['codes'], ['REPAIR_ROOT_TASK_REQUIRED'])
        self.assertEqual(payload['root_task_id'], ROOT_ID)
        self.assertIn(ROOT_ID, json.dumps(payload))
        self.assertEqual(store.writes, [])

    def test_advance_and_advance_plan_refuse_repair_task_id(self):
        for extra in ([], ['--plan']):
            with self.subTest(extra=extra):
                store = _FakeStore(_base_records())
                args = parser_for_cli().parse_args([
                    'task', 'advance', REPAIR_ID, '--pm-session', NATIVE, *extra,
                ])
                out = io.StringIO()
                with self._env(), \
                        mock.patch.object(task_advance, 'advance',
                                          side_effect=AssertionError('must not advance')), \
                        mock.patch.object(task_advance, 'plan_advance',
                                          side_effect=AssertionError('must not plan')), \
                        redirect_stdout(out):
                    code = task_submission_cli.run_task_advance(args, store=store)
                self.assertNotEqual(code, 0)
                payload = _parse_single_json(out.getvalue())
                self.assertEqual(payload['step'], 'REFUSED')
                self.assertEqual(payload['codes'], ['REPAIR_ROOT_TASK_REQUIRED'])
                self.assertEqual(payload['root_task_id'], ROOT_ID)
                self.assertIn(ROOT_ID, json.dumps(payload))
                self.assertEqual(store.writes, [])

    def test_drive_refuses_repair_task_id(self):
        store = _FakeStore(_base_records())
        args = parser_for_cli().parse_args([
            'task', 'drive', REPAIR_ID, '--pm-session', NATIVE,
        ])
        out = io.StringIO()
        with self._env(), \
                mock.patch('llmtool.source_freshness.code_tree', return_value='d' * 64), \
                redirect_stdout(out):
            code = task_submission_cli.run_task_drive(
                args, store=store,
                advance_call=lambda **_kwargs: (_ for _ in ()).throw(
                    AssertionError('must not drive')))
        self.assertNotEqual(code, 0)
        payload = _parse_single_json(out.getvalue())
        self.assertEqual(payload['step'], 'REFUSED')
        self.assertEqual(payload['codes'], ['REPAIR_ROOT_TASK_REQUIRED'])
        self.assertEqual(payload['root_task_id'], ROOT_ID)
        self.assertIn(ROOT_ID, json.dumps(payload))
        self.assertEqual(store.writes, [])

    def test_root_and_non_repair_tasks_behave_as_before(self):
        for task_id in (ROOT_ID, PLAIN_ID):
            with self.subTest(task_id=task_id):
                store = _FakeStore(_base_records())

                rd_args = parser_for_cli().parse_args([
                    'task', 'review-dispatch', task_id,
                    '--executor-task', 'e-1', '--pr', '17', '--pm-session', NATIVE,
                ])
                rd_out = io.StringIO()
                with self._env(), \
                        mock.patch.object(review_dispatch, 'cli_test_gate_allows',
                                          return_value=True), \
                        mock.patch.object(review_dispatch, 'dispatch_review',
                                          return_value={'task_id': task_id,
                                                        'state': 'DISPATCHED'}), \
                        redirect_stdout(rd_out):
                    rd_code = task_submission_cli.run_task_review_dispatch(
                        rd_args, store=store)
                self.assertIsNone(rd_code)
                self.assertEqual(_parse_single_json(rd_out.getvalue())['state'], 'DISPATCHED')

                for plan in (False, True):
                    adv_argv = ['task', 'advance', task_id, '--pm-session', NATIVE]
                    if plan:
                        adv_argv.append('--plan')
                    adv_args = parser_for_cli().parse_args(adv_argv)
                    adv_out = io.StringIO()
                    target = 'plan_advance' if plan else 'advance'
                    with self._env(), \
                            mock.patch.object(task_advance, target,
                                              return_value={'task_id': task_id,
                                                            'step': 'CLOSED',
                                                            'codes': []}), \
                            redirect_stdout(adv_out):
                        adv_code = task_submission_cli.run_task_advance(
                            adv_args, store=store)
                    self.assertEqual(adv_code, 0)
                    self.assertEqual(_parse_single_json(adv_out.getvalue())['step'], 'CLOSED')

                drv_args = parser_for_cli().parse_args([
                    'task', 'drive', task_id, '--pm-session', NATIVE,
                ])
                drv_out = io.StringIO()
                with self._env(), \
                        mock.patch('llmtool.source_freshness.code_tree',
                                   return_value='d' * 64), \
                        redirect_stdout(drv_out):
                    drv_code = task_submission_cli.run_task_drive(
                        drv_args, store=store,
                        advance_call=lambda **_kwargs: {
                            'task_id': task_id, 'step': 'CLOSED', 'codes': []})
                self.assertEqual(drv_code, 0)
                self.assertEqual(_parse_single_json(drv_out.getvalue())['step'], 'CLOSED')

    def test_unreadable_record_refused_not_admitted(self):
        cases = (
            ('task_ids_fails', _FakeStore(
                {PLAIN_ID: {'task_id': PLAIN_ID, 'pm_session_id': PM_SESSION}},
                task_ids_error=LLMToolError('unreadable'))),
            ('other_record_fails', _FakeStore(
                {PLAIN_ID: {'task_id': PLAIN_ID, 'pm_session_id': PM_SESSION},
                 ROOT_ID: {'task_id': ROOT_ID, 'pm_session_id': PM_SESSION}},
                get_errors={ROOT_ID: LLMToolError('corrupt')})),
            ('malformed_claims', _FakeStore(
                {PLAIN_ID: {'task_id': PLAIN_ID, 'pm_session_id': PM_SESSION},
                 ROOT_ID: {'task_id': ROOT_ID, 'pm_session_id': PM_SESSION,
                           'review_repair_claims': 'not-a-list'}})),
        )
        for label, store in cases:
            with self.subTest(case=label):
                rd_args = parser_for_cli().parse_args([
                    'task', 'review-dispatch', PLAIN_ID,
                    '--executor-task', 'e-1', '--pr', '17', '--pm-session', NATIVE,
                ])
                rd_out = io.StringIO()
                with self._env(), \
                        mock.patch.object(review_dispatch, 'dispatch_review',
                                          side_effect=AssertionError('must not dispatch')), \
                        redirect_stdout(rd_out):
                    rd_code = task_submission_cli.run_task_review_dispatch(
                        rd_args, store=store)
                self.assertNotEqual(rd_code, 0)
                self.assertEqual(_parse_single_json(rd_out.getvalue())['codes'],
                                 ['REPAIR_COUNT_UNAVAILABLE'])

                for plan in (False, True):
                    adv_argv = ['task', 'advance', PLAIN_ID, '--pm-session', NATIVE]
                    if plan:
                        adv_argv.append('--plan')
                    adv_args = parser_for_cli().parse_args(adv_argv)
                    adv_out = io.StringIO()
                    with self._env(), \
                            mock.patch.object(task_advance, 'advance',
                                              side_effect=AssertionError('must not advance')), \
                            mock.patch.object(task_advance, 'plan_advance',
                                              side_effect=AssertionError('must not plan')), \
                            redirect_stdout(adv_out):
                        adv_code = task_submission_cli.run_task_advance(
                            adv_args, store=store)
                    self.assertNotEqual(adv_code, 0)
                    self.assertEqual(_parse_single_json(adv_out.getvalue())['codes'],
                                     ['REPAIR_COUNT_UNAVAILABLE'])

                drv_args = parser_for_cli().parse_args([
                    'task', 'drive', PLAIN_ID, '--pm-session', NATIVE,
                ])
                drv_out = io.StringIO()
                with self._env(), \
                        mock.patch('llmtool.source_freshness.code_tree',
                                   return_value='d' * 64), \
                        redirect_stdout(drv_out):
                    drv_code = task_submission_cli.run_task_drive(
                        drv_args, store=store,
                        advance_call=lambda **_kwargs: (_ for _ in ()).throw(
                            AssertionError('must not drive')))
                self.assertNotEqual(drv_code, 0)
                self.assertEqual(_parse_single_json(drv_out.getvalue())['codes'],
                                 ['REPAIR_COUNT_UNAVAILABLE'])


if __name__ == '__main__':
    unittest.main()
