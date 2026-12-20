"""PR 4648: completion evidence of a large remote-receipt Task fits the store.

`task complete` writes one deferred test entry per test path of the read list.
With 257 test paths the evidence was 86,924 bytes, over the earlier 64 KiB
store bound, so every complete (and every advance calling it) was refused with
TASK_STORE_INVALID. The bound is now MAX_EVIDENCE_BYTES.
"""

import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from llmtool import task_submission_cli
from llmtool.errors import LLMToolError
from llmtool.task_store import MAX_EVIDENCE_BYTES, TaskStore, _json_bytes, new_id


HEAD = 'a' * 40
EMPTY_SHA256 = hashlib.sha256(b'').hexdigest()


def _deferred_tests(count):
    return [{'status': 'DEFERRED_REMOTE_RECEIPT',
             'path': 'tools/llmtool/tests/test_sample_module_%04d.py' % index,
             'source_sha': HEAD, 'exit_code': 0, 'output_sha256': EMPTY_SHA256,
             'result_head': HEAD, 'diff_sha256': None}
            for index in range(count)]


def _completion(evidence):
    return {
        'state': 'WAITING_REVIEW',
        'executor_task_id': 'executor-1',
        'reviewer_task_id': None,
        'evidence': evidence,
        'missing_gates': [],
        'pm_dispatch': 'NOT_STARTED',
        'pm_response': None,
        'pm_recommendation': None,
        'pm_usage': None,
        'pm_error_code': None,
    }


def _create_task(store):
    task_id = new_id()
    run_id = new_id()
    request = 'Fix production logic.'
    record = task_submission_cli._record(
        task_id, run_id, 'pm-' + new_id(), 'pm-profile', request,
        state='PM_RESPONDED', provider_type='openai-compatible',
        model='pm-model', backend='NO_NATIVE_SESSION_ID_EXPOSED',
        request_sha=hashlib.sha256(request.encode()).hexdigest(),
    )
    record.update(
        pm_route_binding={'type': 'openai-compatible', 'model': 'pm-model', 'base_url': None},
        response='PM reply.',
        error_code=None,
        pm_assignment={
            'schema_version': 1,
            'route': 'agy',
            'risk': 'LOW',
            'goal': 'Fix production logic.',
            'acceptance': ['tests pass'],
        },
        developer={
            'assignment_id': new_id(),
            'selection_source': 'PM',
            'state': 'DEVELOPER_RESPONDED',
            'provider_profile': 'agy',
            'provider_type': 'agy-cli',
            'model': 'gemini-3.8-flash-medium',
            'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
            'session_id': 'dev-' + new_id(),
            'source_sha': HEAD,
            'source_sha_binding': 'D6_REGISTRY_OBSERVED',
            'read_paths': ['tools/llmtool/llmtool/task_advance.py',
                           'tools/llmtool/tests/test_alpha.py'],
            'write_paths': ['tools/llmtool/llmtool/task_advance.py'],
            'acceptance': ['tests pass'],
            'context_sha256': 'c' * 64,
            'egress_basis': 'PUBLIC_REPO',
            'input_bytes': 128,
            'max_tokens': None,
            'artifact_format': 'unified_diff',
            'artifact': 'diff --git a/x b/x\n',
            'artifact_sha256': hashlib.sha256(b'diff --git a/x b/x\n').hexdigest(),
            'usage': None,
            'error_code': None,
            'created_at': '2026-12-20T00:00:00Z',
            'owner_assignment_ref': None,
            'executor_task_id': 'executor-1',
        },
        completion=_completion({'result': {'result_head': HEAD}}),
    )
    with patch.object(TaskStore, '_gate_created_developer', return_value=None):
        store.create(record)
    return task_id


class CompletionEvidenceCapTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        # The store refuses a symlinked path component; macOS temp dirs sit under /var.
        self.store = TaskStore(Path(self.temp.name).resolve() / 'tasks')
        self.task_id = _create_task(self.store)

    def test_bound_is_the_live_pm_packet_bound(self):
        self.assertEqual(MAX_EVIDENCE_BYTES, task_submission_cli.ACTIVE_PM_PACKET_MAX_BYTES)

    def test_evidence_of_257_deferred_tests_is_stored(self):
        evidence = {'result': {'result_head': HEAD}, 'tests': _deferred_tests(257)}
        self.assertGreater(len(_json_bytes(evidence)), 64 * 1024)
        saved = self.store.update(self.task_id, completion=_completion(evidence))
        self.assertEqual(saved['completion']['evidence'], evidence)
        self.assertEqual(self.store.get(self.task_id)['completion']['evidence'], evidence)

    def test_evidence_over_the_bound_is_refused(self):
        count = MAX_EVIDENCE_BYTES // 250 + 1
        evidence = {'result': {'result_head': HEAD}, 'tests': _deferred_tests(count)}
        self.assertGreater(len(_json_bytes(evidence)), MAX_EVIDENCE_BYTES)
        with self.assertRaises(LLMToolError) as caught:
            self.store.update(self.task_id, completion=_completion(evidence))
        self.assertEqual(caught.exception.task_store_error_code, 'TASK_STORE_INVALID')
        self.assertEqual(self.store.get(self.task_id)['completion']['evidence'],
                         {'result': {'result_head': HEAD}})


if __name__ == '__main__':
    unittest.main()
