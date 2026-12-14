"""Tests for TASK_STORE_INVALID source-place reporting (#4139)."""

from contextlib import ExitStack, redirect_stderr, redirect_stdout
import hashlib
from io import StringIO
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from pathlib import Path

from llmtool import cli, task_store, task_submission_cli
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore, new_id
from llmtool.task_verification import AcceptanceCriterion, CriterionKind, TaskContract


def _sample_record(request='Implement a bounded store check'):
    task_id, run_id = new_id(), new_id()
    request_sha = hashlib.sha256(request.encode('utf-8')).hexdigest()
    contract = TaskContract(
        schema_version=1,
        task_id=task_id,
        contract_version=1,
        previous_digest=None,
        goal='PM intake request sha256:' + request_sha,
        authorized_scope=('pm-planning',),
        forbidden_scope=(),
        criteria=(AcceptanceCriterion(
            'pm_response',
            CriterionKind.ARTIFACT,
            'Record the PM reply or unavailable status.',
        ),),
    )
    return {
        'schema_version': 1,
        'task_id': task_id,
        'run_id': run_id,
        'pm_session_id': 'pm-' + new_id(),
        'pm_provider_profile': 'pm',
        'pm_provider_type': 'codex-cli',
        'pm_model': 'gpt-6-luna',
        'backend_session_semantics': 'EPHEMERAL_SINGLE_CALL',
        'native_session_id': None,
        'state': 'PM_PENDING',
        'created_at': '2026-10-21T00:00:00Z',
        'updated_at': '2026-10-21T00:00:00Z',
        'task_contract': contract.to_dict(),
        'task_binding': contract.binding(run_id).to_dict(),
        'request': request,
        'request_sha256': request_sha,
        'response': None,
        'usage': None,
        'error_code': None,
        'record_sha256': None,
    }


class StoreRefusalPlaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = TaskStore(Path(self.temp.name).resolve() / 'tasks')

    def test_two_invalid_checks_give_distinct_places_naming_check(self):
        bad_schema = dict(_sample_record(), schema_version=99)
        with self.assertRaises(LLMToolError) as first:
            self.store.create(bad_schema)

        bad_state = dict(_sample_record(), state='NOT_A_VALID_STATE')
        with self.assertRaises(LLMToolError) as second:
            self.store.create(bad_state)

        for caught in (first, second):
            err = caught.exception
            self.assertEqual(err.task_store_error_code, 'TASK_STORE_INVALID')
            self.assertEqual(err.task_store_code, 'INVALID')
            self.assertEqual(str(err), 'task store unavailable: TASK_STORE_INVALID; details omitted')

        place1 = first.exception.task_store_place
        place2 = second.exception.task_store_place
        self.assertNotEqual(place1, place2)
        self.assertRegex(place1, r'^_validate:\d+$')
        self.assertRegex(place2, r'^_validate:\d+$')

    def test_place_and_message_hold_no_record_content(self):
        marker = 'MARKER_RECORD_CONTENT_4139_XYZ'
        bad_record = dict(_sample_record(request=marker), state='BAD_' + marker)
        with self.assertRaises(LLMToolError) as caught:
            self.store.create(bad_record)

        err = caught.exception
        self.assertEqual(err.task_store_error_code, 'TASK_STORE_INVALID')
        self.assertNotIn(marker, err.task_store_place)
        self.assertNotIn(marker, str(err))

    def test_other_refusal_codes_behave_as_on_main(self):
        for code, expected_category in (
            ('TASK_STORE_CONFLICT', 'CONFLICT'),
            ('HIGH_DEBUG_INVALID', 'INVALID'),
            ('TASK_STORE_BUSY', 'BUSY'),
        ):
            with self.subTest(code=code):
                with self.assertRaises(LLMToolError) as caught:
                    task_store._fail(code)
                err = caught.exception
                self.assertEqual(err.task_store_error_code, code)
                self.assertEqual(err.task_store_code, expected_category)
                self.assertEqual(str(err), f'task store unavailable: {code}; details omitted')
                self.assertFalse(hasattr(err, 'task_store_place'))

    def test_delegate_final_write_invalid_shows_code_and_place(self):
        bad_record = dict(_sample_record(), state='INVALID_STATE')
        with self.assertRaises(LLMToolError) as caught:
            self.store.create(bad_record)
        store_err = caught.exception
        expected_place = store_err.task_store_place

        failing_store = SimpleNamespace(
            compare_and_update=lambda *_args, **_kwargs: (_ for _ in ()).throw(store_err),
            get=lambda _task_id: {},
        )
        task = {'task_id': new_id()}
        developer = {'state': 'DEVELOPER_DISPATCHING'}
        expected_developer = {'state': 'DEVELOPER_DISPATCHING'}

        def run_gw_final_write(_args):
            return task_submission_cli._persist_gw_agent_failure(
                failing_store,
                task,
                developer,
                expected_developer,
                'DEVELOPER_RESULT_PERSISTENCE_REJECTED',
                state='DEVELOPER_OUTCOME_UNKNOWN',
                refusal_exc=store_err,
            )

        args = SimpleNamespace(command='task', action='delegate')
        stdout = StringIO()
        stderr = StringIO()
        with ExitStack() as stack:
            stack.enter_context(patch.object(
                cli, 'parser_for_cli',
                return_value=SimpleNamespace(parse_args=lambda _argv: args)))
            stack.enter_context(patch('llmtool.source_freshness.require_fresh_source'))
            stack.enter_context(patch.object(
                cli.task_submission_cli, 'run_task_delegate_checked',
                side_effect=run_gw_final_write))
            stack.enter_context(redirect_stdout(stdout))
            stack.enter_context(redirect_stderr(stderr))
            exit_code = cli.main([])

        self.assertEqual(exit_code, 1)
        self.assertEqual(stdout.getvalue(), '')
        self.assertEqual(
            stderr.getvalue(),
            f'llmtool: delegate refused: TASK_STORE_INVALID ({expected_place})\n',
        )


if __name__ == '__main__':
    unittest.main()
