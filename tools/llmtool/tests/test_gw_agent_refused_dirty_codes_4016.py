"""#4016: a refused gw-agent result write with a dirty D6 keeps both codes."""

from contextlib import redirect_stdout
import copy
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from llmtool import gw_agent_partial_restore as partial_restore
from llmtool import task_store
from llmtool import task_submission_cli as submission_cli
from llmtool import worker_dispatch
from llmtool.errors import LLMToolError

DIRTY = partial_restore.DIRTY_AFTER_FAILURE
TASK_ID = 'a' * 32
RUN_ID = 'b' * 32
ASSIGNMENT_ID = 'c' * 32
TARGET_PATH = 'tools/pkg/guard.py'
WRITE_PATHS = [TARGET_PATH]
ORIGINAL = 'line one\nline two\n'


def _git(root, *args):
    return subprocess.run(
        ['git', '-c', 'user.name=fixture', '-c', 'user.email=fixture@example.invalid',
         '-c', 'commit.gpgsign=false', *args],
        cwd=root, check=True, capture_output=True, text=True).stdout


def _make_d6(base):
    root = (Path(base) / 'd6').resolve()
    root.mkdir()
    _git(root, 'init', '-q')
    _git(root, 'checkout', '-q', '-b', 'task-branch')
    (root / 'tools/pkg').mkdir(parents=True)
    (root / TARGET_PATH).write_text(ORIGINAL, encoding='utf-8')
    _git(root, 'add', '-A')
    _git(root, 'commit', '-q', '-m', 'start')
    return str(root), _git(root, 'rev-parse', 'HEAD').strip()


def _make_task_record(head):
    contract_data = {
        'schema_version': 1, 'contract_version': 1, 'task_id': TASK_ID,
        'goal': 'Run the bounded gw-agent task.', 'authorized_scope': ['pm-planning'],
        'forbidden_scope': [], 'criteria': [{
            'criterion_id': 'result', 'description': 'Record the result.',
            'kind': 'ARTIFACT',
        }],
        'previous_digest': None,
    }
    contract = task_store.parse_task_contract(json.dumps(contract_data))
    binding = vars(contract.binding(RUN_ID))
    record = {
        'schema_version': 2, 'task_id': TASK_ID, 'run_id': RUN_ID,
        'pm_session_id': 'pm-test', 'pm_provider_profile': 'test-provider',
        'pm_provider_type': 'test-provider', 'pm_model': 'test-model',
        'backend_session_semantics': 'EPHEMERAL_SINGLE_CALL',
        'native_session_id': None, 'state': 'PM_RESPONDED',
        'created_at': '2026-01-01T00:00:00Z',
        'updated_at': '2026-01-01T00:00:00Z',
        'task_contract': contract_data, 'task_binding': binding,
        'request': 'bounded request',
        'request_sha256': hashlib.sha256(b'bounded request').hexdigest(),
        'response': 'PM response', 'usage': None, 'error_code': None,
        'developer': None,
        'pm_assignment': {
            'schema_version': 1, 'route': 'gw-agent', 'risk': 'LOW',
            'goal': 'Run the bounded gw-agent task.',
            'acceptance': ['Record the result.'],
        },
    }
    record['record_sha256'] = task_store._digest(record)
    return record


def _make_dispatching_developer(head):
    return {
        'assignment_id': ASSIGNMENT_ID, 'selection_source': 'PM',
        'state': 'DEVELOPER_DISPATCHING', 'provider_profile': 'gw-agent',
        'provider_type': 'gw-agent-cli', 'model': 'qwen-agent-default',
        'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
        'session_id': 'dev-' + 'd' * 32, 'source_sha': head,
        'source_sha_binding': 'D6_REGISTRY_OBSERVED',
        'read_paths': list(WRITE_PATHS), 'write_paths': list(WRITE_PATHS),
        'acceptance': ['Record the result.'], 'context_sha256': '1' * 64,
        'egress_basis': 'Synthetic test context.', 'input_bytes': 128,
        'max_tokens': None, 'artifact_format': 'unified_diff',
        'artifact': None, 'artifact_sha256': None, 'usage': None,
        'error_code': None, 'execution': None, 'created_at': '2026-01-01T00:00:00Z',
    }


class GwAgentRefusedDirtyCodesTests(unittest.TestCase):

    def _seed_store(self, base, head):
        store = task_store.TaskStore((Path(base) / 'tasks').resolve())
        store.create(_make_task_record(head))
        dispatching = _make_dispatching_developer(head)
        pending = dict(dispatching, state='DEVELOPER_PENDING', provider_type=None, model=None)
        store.compare_and_update(TASK_ID, expected={'developer': None}, developer=pending)
        decision = worker_dispatch.PolicyDecision(
            'gw-agent', True, 'OWNER_POLICY_ALLOWED', 'f' * 64)
        with patch.object(worker_dispatch, 'evaluate', return_value=decision):
            saved = store.compare_and_update(
                TASK_ID, expected={'developer': pending}, developer=dispatching)
        return store, saved['developer']

    def _persist_failure(self, *, dirty, error_cause, cleanup_status='UNKNOWN',
                         result_recorded=False):
        with tempfile.TemporaryDirectory() as base:
            root, head = _make_d6(base)
            if dirty:
                (Path(root) / TARGET_PATH).write_text(ORIGINAL + 'dirty change\n',
                                                      encoding='utf-8')
            store, dispatching = self._seed_store(base, head)
            task = store.get(TASK_ID)
            hook = submission_cli._gw_agent_partial_hook(
                store, task, dispatching, root, head, WRITE_PATHS)
            out = io.StringIO()
            with patch.object(submission_cli.worker_availability,
                              'record_gw_agent_failure'), \
                 redirect_stdout(out):
                code = submission_cli._persist_gw_agent_failure(
                    store, task, copy.deepcopy(dispatching), copy.deepcopy(dispatching),
                    'DEVELOPER_RESULT_PERSISTENCE_REJECTED',
                    state='DEVELOPER_OUTCOME_UNKNOWN',
                    error_cause=error_cause,
                    partial_restore=hook,
                    cleanup_status=cleanup_status,
                    result_recorded=result_recorded)
            self.assertEqual(code, 1)
            return store.get(TASK_ID)['developer']

    def test_refused_write_with_dirty_worktree_keeps_dirty_and_store_codes(self):
        first = self._persist_failure(dirty=True, error_cause='TASK_STORE_BUSY')
        second = self._persist_failure(
            dirty=True, error_cause='TASK_STORE_ARTIFACT_SENSITIVE')

        for record, expected_detail in (
                (first, 'TASK_STORE_BUSY'),
                (second, 'TASK_STORE_ARTIFACT_SENSITIVE')):
            self.assertEqual(record['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
            self.assertEqual(record['error_code'], 'DEVELOPER_RESULT_PERSISTENCE_REJECTED')
            self.assertEqual(record['error_cause'], DIRTY)
            self.assertEqual(record['error_cause_detail'], expected_detail)

        self.assertNotEqual(first, second)

    def test_clean_worktree_and_dirty_without_store_code_match_main(self):
        clean = self._persist_failure(
            dirty=True, error_cause='TASK_STORE_BUSY',
            cleanup_status='CONFIRMED', result_recorded=False)
        self.assertEqual(clean['error_cause'], 'TASK_STORE_BUSY')
        self.assertNotIn('error_cause_detail', clean)

        dirty_no_code = self._persist_failure(dirty=True, error_cause=None)
        self.assertEqual(dirty_no_code['error_cause'], DIRTY)
        self.assertNotIn('error_cause_detail', dirty_no_code)

        dirty_same_code = self._persist_failure(dirty=True, error_cause=DIRTY)
        self.assertEqual(dirty_same_code['error_cause'], DIRTY)
        self.assertNotIn('error_cause_detail', dirty_same_code)

    def test_non_code_error_cause_detail_is_never_saved_or_accepted(self):
        for bad in ('lowercase_code', 'TASK_STORE_BUSY: leaked text',
                    'bad shape with spaces', '', 'A' * 65, 123):
            with self.subTest(bad=bad):
                saved = self._persist_failure(dirty=True, error_cause=bad)
                self.assertEqual(saved['error_cause'], DIRTY)
                self.assertNotIn('error_cause_detail', saved)

        with tempfile.TemporaryDirectory() as base:
            _root, head = _make_d6(base)
            store, dispatching = self._seed_store(base, head)
            for bad in ('lowercase_code', 'TASK_STORE_BUSY: leaked text',
                        'bad shape with spaces', '', 'A' * 65, 123, None):
                with self.subTest(store_bad=bad):
                    candidate = copy.deepcopy(dispatching)
                    candidate.update(
                        state='DEVELOPER_OUTCOME_UNKNOWN',
                        error_code='DEVELOPER_RESULT_PERSISTENCE_REJECTED',
                        error_cause=DIRTY,
                        error_cause_detail=bad)
                    with self.assertRaises(LLMToolError):
                        store.compare_and_update(
                            TASK_ID, expected={'developer': dispatching},
                            developer=candidate)

            without_primary = copy.deepcopy(dispatching)
            without_primary.update(
                state='DEVELOPER_OUTCOME_UNKNOWN',
                error_code='DEVELOPER_RESULT_PERSISTENCE_REJECTED',
                error_cause_detail='TASK_STORE_BUSY')
            with self.assertRaises(LLMToolError):
                store.compare_and_update(
                    TASK_ID, expected={'developer': dispatching},
                    developer=without_primary)


if __name__ == '__main__':
    unittest.main()
