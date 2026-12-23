"""#3000 step 2: keep Claude Developer outside-read observations on the Task."""

import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from llmtool import task_submission_cli, worker_dispatch
from llmtool.task_store import (
    MAX_OUTSIDE_READ_COUNT,
    MAX_OUTSIDE_READ_TARGET_CHARS,
    MAX_OUTSIDE_READ_TARGETS,
    TaskStore,
    valid_outside_reads,
)


def _create_pm_task(store):
    """Create one minimal, valid PM_RESPONDED Task in ``store``."""
    task_id = 'a' * 32
    run_id = 'b' * 32
    request = 'Outside reads record test request.'
    request_sha = hashlib.sha256(request.encode('utf-8')).hexdigest()
    contract = task_submission_cli._contract(task_id, request_sha)
    record = task_submission_cli._record(
        task_id, run_id, 'pm-test', 'claude', request,
        state='PM_RESPONDED', provider_type='claude-cli',
        backend='EPHEMERAL_SINGLE_CALL', request_sha=request_sha, contract=contract)
    record['response'] = '{"schema_version":1,"summary":"ok","developer_assignment":null}'
    record['pm_route_binding'] = {'type': 'claude-cli', 'model': None, 'base_url': None}
    store.create(record)
    return task_id


def _pending_developer():
    """A minimal TaskStore-valid Claude record without outside_reads."""
    return {
        'assignment_id': 'c' * 32,
        'selection_source': 'PM',
        'state': 'DEVELOPER_PENDING',
        'provider_profile': 'claude',
        'provider_type': None,
        'model': None,
        'backend_session_semantics': 'NO_NATIVE_SESSION_ID_EXPOSED',
        'session_id': 'dev-test',
        'source_sha': 'd' * 40,
        'source_sha_binding': 'D6_REGISTRY_OBSERVED',
        'read_paths': ['source.py'],
        'write_paths': ['source.py'],
        'acceptance': ['The change is made.'],
        'context_sha256': 'e' * 64,
        'egress_basis': 'Synthetic repository files only.',
        'input_bytes': 1,
        'max_tokens': None,
        'artifact_format': 'unified_diff',
        'artifact': None,
        'artifact_sha256': None,
        'usage': None,
        'error_code': None,
        'created_at': '2026-12-03T00:00:00Z',
        'owner_assignment_ref': None,
    }


# A synthetic repository identity and policy let the real dispatch gate run
# without depending on the Owner's trust.json or checked-out assignments.
_TEST_REPOSITORY = {
    'slug': 'example/project',
    'dispatch_issue': 1,
    'dispatch_evidence_pr': 2,
}


def _write_allowed_policy(path):
    """Write a synthetic Owner policy that allows every Developer worker.

    The store's real dispatch gate still runs; this fixture only supplies the
    repository identity and Owner policy file the gate reads, so the test does
    not depend on the checked-out repository's task assignments.
    """
    evidence = f"https://github.com/{_TEST_REPOSITORY['slug']}/pull/" \
               f"{_TEST_REPOSITORY['dispatch_evidence_pr']}"
    workers = {}
    for worker in worker_dispatch.WORKERS:
        if worker == 'gw-agent':
            workers[worker] = {
                'dispatch': 'PAUSED', 'decided_by': 'PM',
                'decided_at': '2026-12-03',
                'reason': 'Synthetic test policy.',
                'evidence': worker_dispatch._gw_agent_refs(
                    _TEST_REPOSITORY['slug'])[0],
            }
        else:
            workers[worker] = {
                'dispatch': 'ALLOWED', 'decided_by': 'Owner',
                'decided_at': '2026-12-03',
                'reason': 'Synthetic test policy.',
                'evidence': evidence,
            }
    path.write_text(json.dumps({'schema_version': 1, 'workers': workers}),
                    encoding='utf-8')
    return path


class OutsideReadsStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        # Resolve before TaskStore opens the root: macOS temp dirs live under
        # /var, a symlink, and TaskStore rejects symlinked path components.
        self.root = Path(self.temp.name).resolve() / 'store'
        self.root.mkdir(mode=0o700)
        self.policy_path = _write_allowed_policy(
            Path(self.temp.name) / 'worker-dispatch.json')
        self.repository = mock.patch.object(
            worker_dispatch, 'repository_config', return_value=_TEST_REPOSITORY)
        self.repository.start()
        self.policy = mock.patch.object(
            worker_dispatch, '_POLICY_PATH', self.policy_path)
        self.policy.start()

    def tearDown(self):
        self.policy.stop()
        self.repository.stop()
        self.temp.cleanup()

    def test_valid_outside_reads_enforces_route_bounds(self):
        self.assertTrue(valid_outside_reads(
            {'count': 2, 'targets': ['pkg/a.py', '[outside-repo]']}))
        invalid = (
            {'count': 0, 'targets': []},
            {'count': 1, 'targets': 'pkg/a.py'},
            {'count': 1, 'targets': [123]},
            {'count': 1, 'targets': ['pkg/a\nb.py']},
            {'count': 1, 'targets': ['x' * (MAX_OUTSIDE_READ_TARGET_CHARS + 1)]},
            {'count': MAX_OUTSIDE_READ_TARGETS + 1,
             'targets': tuple(f'target{i}.py' for i in range(MAX_OUTSIDE_READ_TARGETS + 1))},
            {'count': 2, 'targets': ['pkg/a.py', 'pkg/a.py']},
            {'count': 1, 'targets': ['pkg/a.py', 'pkg/b.py']},
            {'count': MAX_OUTSIDE_READ_COUNT + 1, 'targets': []},
            {'count': 1, 'targets': ['pkg/a.py'], 'extra': True},
        )
        for value in invalid:
            with self.subTest(value=value):
                self.assertFalse(valid_outside_reads(value))

    def test_attach_keeps_exact_count_and_targets_on_reload(self):
        store = TaskStore(self.root)
        task_id = _create_pm_task(store)
        developer = _pending_developer()
        task_submission_cli._attach_outside_reads(
            developer, {'count': 3, 'targets': ('pkg/a.py', '[outside-repo]')})
        saved = store.update(task_id, developer=developer)
        self.assertEqual(saved['developer']['outside_reads'],
                         {'count': 3, 'targets': ['pkg/a.py', '[outside-repo]']})
        # A separate store instance proves the persisted record validates again.
        reloaded = TaskStore(self.root).get(task_id)
        self.assertEqual(reloaded['developer']['outside_reads'],
                         {'count': 3, 'targets': ['pkg/a.py', '[outside-repo]']})

    def test_zero_or_malformed_outside_reads_is_not_stored(self):
        values = (
            None,
            {'count': 0, 'targets': ()},
            {'count': '2', 'targets': ('pkg/a.py',)},
            {'count': 1, 'targets': 'pkg/a.py'},
            {'count': 1, 'targets': (123,)},
            {'count': 1, 'targets': ('pkg/a\nb.py',)},
            {'count': 1, 'targets': ('x' * (MAX_OUTSIDE_READ_TARGET_CHARS + 1),)},
            {'count': 1, 'targets': ('pkg/a.py',), 'extra': True},
        )
        for value in values:
            with self.subTest(value=value):
                developer = {}
                task_submission_cli._attach_outside_reads(developer, value)
                self.assertEqual(developer, {})

    def test_malformed_outside_reads_never_blocks_the_developer_record(self):
        store = TaskStore(self.root)
        task_id = _create_pm_task(store)
        developer = _pending_developer()
        task_submission_cli._attach_outside_reads(
            developer, {'count': 'not-a-count', 'targets': ('pkg/a.py',)})
        saved = store.update(task_id, developer=developer)
        self.assertNotIn('outside_reads', saved['developer'])
        self.assertEqual(saved['developer']['state'], 'DEVELOPER_PENDING')

    def test_developer_without_outside_reads_still_validates(self):
        store = TaskStore(self.root)
        task_id = _create_pm_task(store)
        saved = store.update(task_id, developer=_pending_developer())
        self.assertNotIn('outside_reads', saved['developer'])


class OutsideReadsPacketTests(unittest.TestCase):
    def test_packet_labels_outside_reads_next_to_developer_reported(self):
        task = {
            'task_id': 'a' * 32,
            'run_id': 'b' * 32,
            'task_binding': {'contract_digest': 'c' * 64},
            'request': 'request',
            'response': 'response',
            'pm_assignment': None,
        }
        developer = {
            'provider_profile': 'claude',
            'model': 'claude-opus-5-5',
            'session_id': 'dev-test',
            'usage': None,
            'execution': {'native_session_id': 'native-test', 'usage_source': 'UNKNOWN'},
            'reported': {'summary': 'Done.'},
            'outside_reads': {'count': 2, 'targets': ['pkg/a.py', '[outside-repo]']},
        }
        evidence = {
            'executor_identity': 'claude-developer',
            'executor_session_ref': 'session-ref',
            'executor_native_session': 'VERIFIED',
            'result': {
                'source_sha': 'd' * 40,
                'changed_paths': ['source.py'],
                'diff_sha256': 'f' * 64,
            },
            'tests': [{
                'path': 'source.py',
                'exit_code': 0,
                'source_sha': 'd' * 40,
                'output_sha256': '0' * 64,
            }],
            'review_pr_ci': {'stage': 'EXECUTOR_RESULT'},
        }
        packet = task_submission_cli._direct_result_packet(
            task, developer, 'executor-task', evidence)
        self.assertEqual(packet['developer_reported'],
                         {'label': 'Developer-reported, unverified', 'summary': 'Done.'})
        self.assertEqual(packet['developer_outside_reads'], {
            'label': 'Developer-runtime, unverified',
            'count': 2,
            'targets': ['pkg/a.py', '[outside-repo]'],
        })

    def test_packet_omits_zero_outside_reads(self):
        task = {
            'task_id': 'a' * 32,
            'run_id': 'b' * 32,
            'task_binding': {'contract_digest': 'c' * 64},
            'request': 'request',
            'response': 'response',
            'pm_assignment': None,
        }
        developer = {
            'provider_profile': 'claude',
            'model': 'claude-opus-5-5',
            'session_id': 'dev-test',
            'usage': None,
            'execution': {'native_session_id': 'native-test', 'usage_source': 'UNKNOWN'},
            'outside_reads': {'count': 0, 'targets': []},
        }
        evidence = {
            'executor_identity': 'claude-developer',
            'executor_session_ref': 'session-ref',
            'executor_native_session': 'VERIFIED',
            'result': {
                'source_sha': 'd' * 40,
                'changed_paths': ['source.py'],
                'diff_sha256': 'f' * 64,
            },
            'tests': [{
                'path': 'source.py',
                'exit_code': 0,
                'source_sha': 'd' * 40,
                'output_sha256': '0' * 64,
            }],
            'review_pr_ci': {'stage': 'EXECUTOR_RESULT'},
        }
        packet = task_submission_cli._direct_result_packet(
            task, developer, 'executor-task', evidence)
        self.assertNotIn('developer_outside_reads', packet)


if __name__ == '__main__':
    unittest.main()
