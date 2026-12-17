"""#4139: TASK_STORE_INVALID carries its store check place and delegates log it."""

from contextlib import ExitStack, redirect_stderr, redirect_stdout
import hashlib
import io
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from llmtool import task_store
from llmtool import task_submission_cli as submission_cli
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore, new_id
from llmtool.task_verification import AcceptanceCriterion, CriterionKind, TaskContract


def _v2_record(request='Implement a small tested feature'):
    task_id, run_id = new_id(), new_id()
    request_sha = hashlib.sha256(request.encode()).hexdigest()
    contract = TaskContract(
        schema_version=1, task_id=task_id, contract_version=1,
        previous_digest=None, goal='PM intake request sha256:' + request_sha,
        authorized_scope=('pm-planning',), forbidden_scope=(),
        criteria=(AcceptanceCriterion('pm_response', CriterionKind.ARTIFACT,
                                      'Record the PM reply or unavailable status.'),),
    )
    return {
        'schema_version': 2, 'task_id': task_id, 'run_id': run_id,
        'pm_session_id': 'pm-' + new_id(), 'pm_provider_profile': 'pm',
        'pm_provider_type': 'codex-cli', 'pm_model': 'gpt-6-luna',
        'backend_session_semantics': 'EPHEMERAL_SINGLE_CALL', 'native_session_id': None,
        'state': 'PM_RESPONDED', 'created_at': '2026-10-21T00:00:00Z',
        'updated_at': '2026-10-21T00:00:00Z', 'task_contract': contract.to_dict(),
        'task_binding': contract.binding(run_id).to_dict(), 'request': request,
        'request_sha256': request_sha, 'response': '{"ok":true}',
        'pm_route_binding': {'type': 'codex-cli', 'model': 'gpt-6-luna', 'base_url': None},
        'pm_assignment': None, 'developer': None,
        'usage': None, 'error_code': None, 'record_sha256': None,
    }


def _git(root, *args):
    return subprocess.run(
        ['git', '-c', 'user.name=fixture', '-c', 'user.email=fixture@example.invalid',
         '-c', 'commit.gpgsign=false', *args],
        cwd=root, check=True, capture_output=True, text=True).stdout


class _FinalWriteInvalidStore(TaskStore):
    """Real TaskStore whose final DEVELOPER_RESPONDED write triggers real _validate."""

    def compare_and_update(self, task_id, *, expected, **changes):
        developer = changes.get('developer')
        if (type(developer) is dict and
                developer.get('state') == 'DEVELOPER_RESPONDED'):
            changes = dict(changes, developer=dict(developer, created_at='not-a-timestamp'))
        return super().compare_and_update(task_id, expected=expected, **changes)


class StoreRefusalPlaceTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve() / 'tasks'
        self.store = TaskStore(self.root)

    def test_two_different_checks_give_different_places_naming_check(self):
        rec = _v2_record()
        with self.assertRaises(LLMToolError) as first:
            self.store.create(dict(rec, state='NOT_A_STATE'))
        with self.assertRaises(LLMToolError) as second:
            self.store.create(dict(rec, created_at='not-a-timestamp'))
        self.store.create(rec)
        with self.assertRaises(LLMToolError) as third:
            self.store.get('not-a-task-id')

        self.assertEqual(third.exception.task_store_error_code, 'TASK_STORE_INVALID')
        place1 = getattr(first.exception, 'task_store_refusal_place', None)
        place2 = getattr(second.exception, 'task_store_refusal_place', None)
        place3 = getattr(third.exception, 'task_store_refusal_place', None)

        self.assertIsInstance(place1, str)
        self.assertIsInstance(place2, str)
        self.assertIsInstance(place3, str)
        self.assertNotEqual(place1, place2)
        self.assertNotEqual(place1, place3)
        self.assertIn('_validate', place1)
        self.assertIn('_validate', place2)
        self.assertIn('_name', place3)

    def test_place_and_message_contain_no_record_content(self):
        marker = 'MARKER_RECORD_TEXT_4139'
        rec = _v2_record(request='Implement ' + marker)
        with self.assertRaises(LLMToolError) as caught:
            self.store.create(dict(rec, created_at='not-a-timestamp'))
        place = getattr(caught.exception, 'task_store_refusal_place', '')
        self.assertNotIn(marker, place)
        self.assertNotIn(marker, str(caught.exception))

    def test_message_code_category_unchanged_and_other_codes_have_no_place(self):
        with self.assertRaises(LLMToolError) as invalid:
            self.store.create(dict(_v2_record(), state='NOT_A_STATE'))
        self.assertEqual(str(invalid.exception),
                         'task store unavailable: TASK_STORE_INVALID; details omitted')
        self.assertEqual(invalid.exception.task_store_error_code, 'TASK_STORE_INVALID')
        self.assertEqual(invalid.exception.task_store_code, 'INVALID')

        with self.assertRaises(LLMToolError) as busy:
            task_store._fail('TASK_STORE_BUSY')
        self.assertFalse(hasattr(busy.exception, 'task_store_refusal_place'))
        self.assertEqual(str(busy.exception),
                         'task store unavailable: TASK_STORE_BUSY; details omitted')
        self.assertEqual(busy.exception.task_store_error_code, 'TASK_STORE_BUSY')
        self.assertEqual(busy.exception.task_store_code, 'BUSY')

        stderr = io.StringIO()
        with redirect_stderr(stderr):
            submission_cli._write_store_invalid_refusal(busy.exception)
        self.assertEqual(stderr.getvalue(), '')

    def test_opencode_delegate_final_write_refused_writes_code_and_place_to_stderr(self):
        store = _FinalWriteInvalidStore(self.root)
        rec = _v2_record()
        store.create(rec)

        d6_root = (Path(self.temp.name) / 'd6').resolve()
        d6_root.mkdir()
        _git(d6_root, 'init', '-q')
        _git(d6_root, 'checkout', '-q', '-b', 'task-branch')
        target = d6_root / 'a.py'
        target.write_text('x = 1\n')
        _git(d6_root, 'add', '-A')
        _git(d6_root, 'commit', '-q', '-m', 'init')
        head = _git(d6_root, 'rev-parse', 'HEAD').strip()
        common_dir = str((d6_root / '.git').resolve())

        registration = SimpleNamespace(
            task_id='executor-1', trusted_agent_id='opencode-developer',
            session_ref='ses-ref', native_session_id=None,
            root=str(d6_root), common_dir=common_dir, branch='task-branch',
            source_sha=head, result_sha=head, env2_pass_marker=None,
            env2_approved_tooling_sha=None,
        )
        snapshot = SimpleNamespace(
            root=str(d6_root), common_dir=common_dir, branch='task-branch',
            head=head, clean=True,
        )
        args = SimpleNamespace(
            task_id=rec['task_id'], executor_task='executor-1',
            provider='opencode', mode='direct', selection_source='USER',
            read_path=['a.py'], write_path=['a.py'],
            acceptance=['Do the change.'], egress_basis='test basis',
            timeout=None, reassign_from=None, context_stdin=False,
        )
        run_result = SimpleNamespace(
            status='SUCCEEDED', session_id='ses_test_1', exit_code=0,
            stdout_sha256='a' * 64, elapsed_ms=10, cleanup_status='CONFIRMED',
            usage_source='UNKNOWN', usage=None, source_bytes=6,
            source_file_count=1, source_manifest_sha256='b' * 64,
            text='Done.', final_reply='Done.', stderr_excerpt=None,
        )
        selection = SimpleNamespace(
            error=None, entries=(),
            first=SimpleNamespace(enabled=False, refusal=None),
            in_run_tests=lambda: None,
            result=lambda: ('MAC', None, None, False, False),
        )

        def fake_opencode_run(**_kwargs):
            target.write_text('x = 2\n')
            return run_result

        stderr = io.StringIO()
        stdout = io.StringIO()
        with ExitStack() as stack:
            stack.enter_context(patch.object(
                submission_cli.worker_dispatch, 'evaluate',
                side_effect=lambda worker, *_args, **_kwargs: (
                    submission_cli.worker_dispatch.PolicyDecision(
                        worker, True, 'OWNER_POLICY_ALLOWED', 'd' * 64))))
            stack.enter_context(patch.object(submission_cli.developer_place_selection, 'select',
                                             return_value=selection))
            stack.enter_context(patch.object(submission_cli.developer_place_selection, 'record'))
            stack.enter_context(patch.object(submission_cli, '_reject_claude_reserved_d6'))
            stack.enter_context(patch.object(submission_cli, '_validate_delegate_workflow_grants'))
            stack.enter_context(patch.object(submission_cli, '_opencode_developer_profile',
                                             return_value=('opencode/test-model', 10)))
            stack.enter_context(patch.object(submission_cli, '_developer_card_prefix',
                                             return_value=('', 'c' * 64)))
            stack.enter_context(patch.object(submission_cli, '_remote_receipt_test_policy',
                                             return_value='LOCAL'))
            stack.enter_context(patch.object(
                submission_cli, '_dispatch_quota_basis',
                return_value={'worker_key': 'opencode-developer', 'status': 'UNKNOWN',
                              'observation': None,
                              'unknown_reason': submission_cli.QUOTA_BASIS_UNKNOWN_REASON}))
            stack.enter_context(patch.object(submission_cli, '_delegate_chain_gate',
                                             side_effect=lambda _a, _s, _b, fn: fn()))
            stack.enter_context(patch.object(store, 'd6_bind_compare_and_update',
                                             side_effect=lambda tid, **kw: store.compare_and_update(
                                                 tid, expected=kw['expected'],
                                                 developer=kw['developer'],
                                                 completion=kw['completion'])))
            stack.enter_context(patch.object(submission_cli, '_bootstrap_registered_d6'))
            stack.enter_context(patch.object(submission_cli, '_refresh_d6_binding_after_bootstrap',
                                             return_value=registration))
            stack.enter_context(patch.object(submission_cli.task_completion, 'bind_executor_task',
                                             return_value=(registration, snapshot)))
            stack.enter_context(patch.object(submission_cli.task_completion, 'collect_git_snapshot',
                                             return_value=snapshot))
            stack.enter_context(patch.object(submission_cli, '_record_skill_delivery'))
            stack.enter_context(patch.object(submission_cli, '_bind_direct_native_session',
                                             return_value=False))
            stack.enter_context(patch.object(submission_cli.opencode_direct_developer, 'run',
                                             side_effect=fake_opencode_run))
            stack.enter_context(redirect_stdout(stdout))
            stack.enter_context(redirect_stderr(stderr))
            with self.assertRaises(LLMToolError) as caught:
                submission_cli.run_task_opencode_delegate(
                    args, store=store, d6_binding=(registration, snapshot))

        self.assertEqual(caught.exception.task_store_error_code, 'TASK_STORE_INVALID')
        place = getattr(caught.exception, 'task_store_refusal_place', '')
        self.assertIn('_validate', place)
        lines = [line for line in stderr.getvalue().splitlines() if 'TASK_STORE_INVALID' in line]
        self.assertEqual(len(lines), 1)
        self.assertIn(place, lines[0])


if __name__ == '__main__':
    unittest.main()
