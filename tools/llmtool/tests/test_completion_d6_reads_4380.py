"""Count real store reads for completion_d6_task_ids under a command store.

Synthetic data only; no password-, API-key-, token- or other credential-shaped
string is used.
"""

import collections
import hashlib
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

_LLMTOOL_ROOT = Path(__file__).resolve().parent.parent
if str(_LLMTOOL_ROOT) not in sys.path:
    sys.path.insert(0, str(_LLMTOOL_ROOT))

from llmtool import task_store as task_store_module
from llmtool import trust
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore, new_id
from llmtool.task_verification import AcceptanceCriterion, CriterionKind, TaskContract


PROJECT = 'completion-project-a'
OTHER_PROJECT = 'completion-project-b'
EXECUTOR = 'executor-d6'


def _record(executor=EXECUTOR):
    task_id, run_id = new_id(), new_id()
    request = 'Synthetic completion lookup request'
    request_sha = hashlib.sha256(request.encode()).hexdigest()
    contract = TaskContract(
        schema_version=1, task_id=task_id, contract_version=1,
        previous_digest=None, goal='PM intake request sha256:' + request_sha,
        authorized_scope=('pm-planning',), forbidden_scope=(),
        criteria=(AcceptanceCriterion('pm_response', CriterionKind.ARTIFACT,
                                      'Record the PM reply or unavailable status.'),),
    )
    completion = {
        'state': 'WAITING_EXECUTOR', 'executor_task_id': executor,
        'reviewer_task_id': None, 'evidence': None, 'missing_gates': [],
        'pm_dispatch': 'NOT_STARTED', 'pm_response': None,
        'pm_recommendation': None, 'pm_usage': None, 'pm_error_code': None,
    }
    return {
        'schema_version': 2, 'task_id': task_id, 'run_id': run_id,
        'pm_session_id': 'pm-' + new_id(), 'pm_provider_profile': 'pm',
        'pm_provider_type': 'codex-cli', 'pm_model': 'gpt-6-luna',
        'backend_session_semantics': 'EPHEMERAL_SINGLE_CALL', 'native_session_id': None,
        'state': 'PM_PENDING', 'created_at': '2026-12-16T00:00:00Z',
        'updated_at': '2026-12-16T00:00:00Z', 'task_contract': contract.to_dict(),
        'task_binding': contract.binding(run_id).to_dict(), 'request': request,
        'request_sha256': request_sha, 'response': None, 'usage': None,
        'error_code': None, 'record_sha256': None, 'developer': None,
        'pm_assignment': None, 'completion': completion,
    }


def _trust(project_id):
    return SimpleNamespace(project_id=project_id, binding_sha256='1' * 64,
                           sha256='2' * 64)


class CompletionD6ReadTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / 'tasks'
        env = patch.dict(os.environ, {trust.PROJECT_ENV: PROJECT})
        env.start()
        self.addCleanup(env.stop)
        self.selected = [PROJECT]
        selected = patch.object(TaskStore, '_selected_trust',
                                staticmethod(lambda: _trust(self.selected[0])))
        selected.start()
        self.addCleanup(selected.stop)
        self.store = TaskStore(self.root)
        self.matching = sorted([
            self.store.create(_record())['task_id'],
            self.store.create(_record())['task_id'],
        ])
        self.other_executor = self.store.create(_record('executor-other'))['task_id']
        self.selected[0] = OTHER_PROJECT
        self.foreign = TaskStore(self.root).create(_record())['task_id']
        self.selected[0] = PROJECT

    def _main_lookup(self, executor=EXECUTOR):
        """The unchanged listing-then-reading path used on main."""
        task_ids = self.store.task_ids()
        directory = self.store._dirfd(create=False)
        if directory is None:
            return []
        try:
            matching = []
            for task_id in task_ids:
                record = self.store._read_at(directory, task_id, validate=False)
                completion = record.get('completion')
                if (type(completion) is dict and
                        completion.get('executor_task_id') == executor):
                    matching.append(task_id)
        finally:
            os.close(directory)
        return sorted(matching)

    def _read_counts(self, call):
        counts = collections.Counter()
        original = TaskStore._read_raw_at

        def counting(store, directory, task_id):
            counts[task_id] += 1
            return original(store, directory, task_id)

        with patch.object(TaskStore, '_read_raw_at', counting):
            call()
        return dict(counts)

    @staticmethod
    def _refusal(call):
        try:
            call()
        except LLMToolError as exc:
            return type(exc), getattr(exc, 'task_store_error_code', None), str(exc)
        raise AssertionError('lookup did not refuse')

    def test_command_lookup_reads_each_record_once_and_matches_main(self):
        main = self._main_lookup()
        self.assertEqual(main, self.matching)
        self.assertNotIn(self.foreign, main)
        self.assertNotIn(self.other_executor, main)
        result = None

        def lookup():
            nonlocal result
            result = self.store.completion_d6_task_ids(EXECUTOR)

        counts = self._read_counts(lookup)
        self.assertEqual(result, main)
        self.assertEqual(counts, {task_id: 1 for task_id in (
            self.matching + [self.other_executor, self.foreign])})
        self.assertEqual(self.store.completion_d6_task_ids('absent-d6'), [])

    def test_unreadable_record_refuses_same_as_main(self):
        bad_id = 'f' * 32
        path = self.root / (bad_id + '.json')
        path.write_text('{', encoding='utf-8')
        os.chmod(path, 0o600)
        self.assertGreater(bad_id, self.foreign)
        main = self._refusal(self._main_lookup)
        new = self._refusal(lambda: self.store.completion_d6_task_ids(EXECUTOR))
        self.assertEqual(new, main)
        counts = self._read_counts(
            lambda: self._refusal(lambda: self.store.completion_d6_task_ids(EXECUTOR)))
        self.assertEqual(counts, {task_id: 1 for task_id in (
            self.matching + [self.other_executor, self.foreign, bad_id])})


if __name__ == '__main__':
    unittest.main()
