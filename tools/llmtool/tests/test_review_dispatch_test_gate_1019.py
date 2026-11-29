"""#1019: direct formal review dispatch enforces task_advance's pre-review test gate."""

import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from llmtool import review_dispatch, task_advance, task_store, worker_dispatch
from llmtool.developer_routes import load_route_config
from llmtool.errors import LLMToolError
from llmtool.task_store import _json_bytes

import review_trust_fixture
import worker_policy_fixture


TASK = 'a' * 32
RUN = 'b' * 32
HEAD = 'c' * 40
EXECUTOR = 'executor-d6'
PR = 42
_ROLES = load_route_config()['roles']
CODEX_REVIEW_MODEL = _ROLES['codex-reviewer']['allowed_models'][0]
AGY_REVIEW_MODEL = _ROLES['agy-reviewer']['allowed_models'][0]
_STUB_RULES_PREFIX = 'RULES stub for review dispatch test gate\nRULES_END\n\n'
_STUB_RULES_SHA256 = hashlib.sha256(_STUB_RULES_PREFIX.encode('utf-8')).hexdigest()


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


def _signed_receipt(record, *, result='PASS', modules=('test_review_dispatch',),
                    ran_total=1, failures=(), final=('OK',), source_sha=HEAD):
    receipt = {
        'task_id': record['task_id'],
        'run_id': record['run_id'],
        'executor_task': EXECUTOR,
        'source_sha': source_sha,
        'result': result,
        'modules': list(modules),
        'ran_total': ran_total,
        'elapsed_s': 0.1,
        'failures': list(failures),
        'final': list(final),
    }
    receipt['receipt_digest'] = hashlib.sha256(_json_bytes(receipt)).hexdigest()
    return receipt


def _make_store(root, *, read_paths=('tools/llmtool/tests/test_review_dispatch.py',),
                receipts=None, outcomes=None, claims=None):
    contract = {
        'schema_version': 1, 'contract_version': 1, 'task_id': TASK,
        'goal': 'verify pre-review test gate', 'authorized_scope': ['pm-planning'],
        'criteria': [{'criterion_id': 'pm_response', 'description': 'Record result.',
                      'kind': 'ARTIFACT'}], 'forbidden_scope': [], 'previous_digest': None,
    }
    parsed = task_store.parse_task_contract(json.dumps(contract))
    stamp = '2026-11-29T00:00:00Z'
    record = {
        'schema_version': 2, 'task_id': TASK, 'run_id': RUN,
        'pm_session_id': 'pm-test', 'pm_provider_profile': 'test',
        'pm_provider_type': 'test', 'pm_model': None,
        'pm_route_binding': {'type': 'test', 'model': None, 'base_url': None},
        'backend_session_semantics': 'NOT_STARTED', 'native_session_id': None,
        'state': 'PM_PENDING', 'created_at': stamp, 'updated_at': stamp,
        'task_contract': contract, 'task_binding': vars(parsed.binding(RUN)),
        'request': 'verify pre-review test gate',
        'request_sha256': hashlib.sha256(b'verify pre-review test gate').hexdigest(),
        'response': None, 'usage': None, 'error_code': None,
        'developer': {
            'assignment_id': 'e' * 32, 'selection_source': 'PM',
            'state': 'DEVELOPER_RESPONDED',
            'provider_profile': 'codex', 'provider_type': 'codex-cli',
            'model': 'gpt-6-luna',
            'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
            'session_id': 'dev-session', 'source_sha': HEAD,
            'source_sha_binding': 'D6_REGISTRY_OBSERVED',
            'read_paths': list(read_paths), 'write_paths': ['tools/llmtool'],
            'acceptance': ['Enforce pre-review test gate.'], 'context_sha256': 'f' * 64,
            'egress_basis': 'Bounded task context', 'input_bytes': 1,
            'max_tokens': None, 'artifact_format': 'unified_diff',
            'artifact': 'diff',
            'artifact_sha256': hashlib.sha256(b'diff').hexdigest(),
            'usage': None, 'error_code': None, 'created_at': stamp,
        },
        'pm_assignment': None,
        'completion': {
            'state': 'WAITING_REVIEW',
            'executor_task_id': EXECUTOR,
            'evidence': {'common_dir': '/repo/.git'},
        },
    }
    if receipts is not None:
        record['remote_test_receipts'] = receipts
    if outcomes is not None:
        record['remote_test_outcomes'] = outcomes
    if claims is not None:
        record['review_dispatch_claim'] = claims
    store = task_store.TaskStore(Path(root).resolve())
    store.create(record)
    return store


def _github_get_for(files, *, pr_state='open', merged=False):
    def get(path):
        if path == f'pulls/{PR}':
            return {
                'number': PR,
                'head': {'sha': HEAD},
                'base': {'sha': 'd' * 40},
                'state': pr_state,
                'merged': merged,
                'changed_files': len(files),
            }
        if path == f'pulls/{PR}/files?per_page=100':
            return files
        return []
    return get


class ReviewDispatchTestGateTests(unittest.TestCase):
    """R1-R4: direct formal review dispatch matches task_advance's pre-review test gate."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        worker_policy_fixture.install(self)
        repo_patch = patch.object(
            worker_dispatch, 'repository_config',
            return_value={
                'slug': 'davidcatcat/davidcattoolsproject',
                'dispatch_issue': 289,
                'dispatch_evidence_pr': 283,
            },
        )
        repo_patch.start()
        self.addCleanup(repo_patch.stop)
        self.executor = SimpleNamespace(
            root='/repo/worktree', common_dir='/repo/.git',
            branch='task-branch', result_sha=HEAD)
        self.reviewer = SimpleNamespace(root='/repo/reviewer')
        self.post_dir = Path(self.temp.name).resolve() / 'posts'

    def _run_dispatch(self, store, *, github_get, reviewer=None, agy_runner=None):
        role = ({'provider': 'agy', 'config_dir': None,
                 'model': AGY_REVIEW_MODEL, 'effort': 'medium', 'source': 'roles'}
                if reviewer == 'agy-reviewer' else
                {'provider': 'claude', 'config_dir': '/private/reviewer-account',
                 'model': _ROLES['claude-reviewer']['allowed_models'][0],
                 'source': 'roles'})
        create_mock = Mock()
        send_mock = Mock(return_value='native-session')
        bind_mock = Mock()
        preflight = (store.get(TASK), self.executor, HEAD, 'd' * 40,
                     reviewer or 'claude-reviewer')
        with patch.object(review_dispatch, '_preflight', side_effect=[preflight, preflight]), \
                patch.object(review_dispatch.worker_dispatch, 'evaluate',
                             return_value=SimpleNamespace(allowed=True, reason_code='')), \
                patch.object(review_dispatch.task_completion, '_github_get',
                             side_effect=github_get), \
                patch.object(review_dispatch, '_resolve_github_login',
                             return_value='reviewer-user'), \
                patch.object(review_dispatch, '_review_rules',
                             return_value=(_STUB_RULES_PREFIX, _STUB_RULES_SHA256)), \
                patch.object(review_dispatch.role_config, 'resolve_role',
                             return_value=role), \
                patch.object(review_dispatch.task_completion, 'read_d6_registration',
                             return_value=self.reviewer), \
                patch.object(review_dispatch, '_verdict_post_dir',
                             lambda _store: review_dispatch._private_post_dir(self.post_dir)):
            result = review_dispatch.dispatch_review(
                store=store, task_id=TASK, executor_task=EXECUTOR,
                pr_number=PR, version=1, reviewer=reviewer,
                create_d6=create_mock, dispatch_session=send_mock,
                bind_session=bind_mock, prompt_renderer=lambda *_: 'bound prompt',
                agy_runner=agy_runner)
        return result, create_mock, send_mock, bind_mock

    def _assert_refused(self, store, *, github_get, reviewer=None):
        create_mock = Mock()
        send_mock = Mock()
        bind_mock = Mock()
        codex_mock = Mock()
        agy_mock = Mock()
        preflight = (store.get(TASK), self.executor, HEAD, 'd' * 40,
                     reviewer or 'claude-reviewer')
        with patch.object(review_dispatch, '_preflight', return_value=preflight), \
                patch.object(review_dispatch.worker_dispatch, 'evaluate',
                             return_value=SimpleNamespace(allowed=True, reason_code='')), \
                patch.object(review_dispatch.task_completion, '_github_get',
                             side_effect=github_get), \
                patch.object(review_dispatch, '_resolve_github_login',
                             side_effect=AssertionError('login resolved before test gate')), \
                patch.object(review_dispatch, '_review_rules',
                             side_effect=AssertionError('rules read before test gate')):
            with self.assertRaises(LLMToolError) as raised:
                review_dispatch.dispatch_review(
                    store=store, task_id=TASK, executor_task=EXECUTOR,
                    pr_number=PR, version=1, reviewer=reviewer,
                    create_d6=create_mock, dispatch_session=send_mock,
                    bind_session=bind_mock, codex_runner=codex_mock,
                    agy_runner=agy_mock)
        self.assertEqual(raised.exception.review_dispatch_code,
                         review_dispatch.REVIEW_REMOTE_TEST_REQUIRED)
        self.assertNotIn('review_dispatch_claim', store.get(TASK))
        for m in (create_mock, send_mock, bind_mock, codex_mock, agy_mock):
            m.assert_not_called()
        return raised.exception

    def test_r1_r2_no_receipt_for_code_change_refused(self):
        store = _make_store(Path(self.temp.name) / 'no_receipt')
        files = [{'filename': 'tools/llmtool/llmtool/review_dispatch.py', 'status': 'modified'}]
        self._assert_refused(store, github_get=_github_get_for(files))

    def test_r2_partial_pass_not_covering_all_required_modules_refused(self):
        store = _make_store(
            Path(self.temp.name) / 'partial_pass',
            read_paths=(
                'tools/llmtool/tests/test_review_dispatch.py',
                'tools/llmtool/tests/test_task_advance.py',
            ),
        )
        record = store.get(TASK)
        partial = _signed_receipt(record, result='PASS', modules=('test_review_dispatch',))
        store.compare_and_update(
            TASK, expected={'record_sha256': record['record_sha256']},
            remote_test_receipts=[partial])
        files = [{'filename': 'tools/llmtool/llmtool/review_dispatch.py', 'status': 'modified'}]
        self._assert_refused(store, github_get=_github_get_for(files))

    def test_r2_newer_fail_after_older_pass_refused(self):
        store = _make_store(Path(self.temp.name) / 'newer_fail')
        record = store.get(TASK)
        passed = _signed_receipt(record, result='PASS')
        failed = _signed_receipt(record, result='FAIL', failures=('test_review_dispatch',),
                                 final=('FAILED (failures=1)',))
        store.compare_and_update(
            TASK, expected={'record_sha256': record['record_sha256']},
            remote_test_receipts=[passed, failed])
        files = [{'filename': 'tools/llmtool/llmtool/review_dispatch.py', 'status': 'modified'}]
        self._assert_refused(store, github_get=_github_get_for(files))

    def test_r2_complete_valid_pass_allows_dispatch(self):
        store = _make_store(Path(self.temp.name) / 'valid_pass')
        record = store.get(TASK)
        passed = _signed_receipt(record, result='PASS')
        store.compare_and_update(
            TASK, expected={'record_sha256': record['record_sha256']},
            remote_test_receipts=[passed])
        files = [{'filename': 'tools/llmtool/llmtool/review_dispatch.py', 'status': 'modified'}]
        result, create_mock, send_mock, bind_mock = self._run_dispatch(
            store, github_get=_github_get_for(files))
        self.assertEqual(result['state'], 'DISPATCHED')
        create_mock.assert_called_once()
        send_mock.assert_called_once()
        bind_mock.assert_called_once()

    def test_r2_docs_only_change_allows_dispatch_without_receipt(self):
        store = _make_store(Path(self.temp.name) / 'docs_only')
        files = [{'filename': 'docs/guide.md', 'status': 'modified'}]
        result, create_mock, send_mock, bind_mock = self._run_dispatch(
            store, github_get=_github_get_for(files))
        self.assertEqual(result['state'], 'DISPATCHED')
        create_mock.assert_called_once()
        send_mock.assert_called_once()
        bind_mock.assert_called_once()

    def test_r2_no_admissible_test_module_allows_dispatch(self):
        store = _make_store(
            Path(self.temp.name) / 'no_admissible',
            read_paths=('tools/llmtool/llmtool/review_dispatch.py',),
            outcomes=[{
                'result': 'ADMISSION_DENIED', 'code': 'MODULE_NOT_ADMITTED',
                'executor_task': EXECUTOR, 'sha': HEAD, 'modules': [],
                'at': '2026-11-29T00:00:00Z',
            }],
        )
        files = [{'filename': 'tools/llmtool/llmtool/review_dispatch.py', 'status': 'modified'}]
        result, create_mock, send_mock, bind_mock = self._run_dispatch(
            store, github_get=_github_get_for(files))
        self.assertEqual(result['state'], 'DISPATCHED')
        create_mock.assert_called_once()

    def test_r2_timeout_and_unreachable_refused(self):
        files = [{'filename': 'tools/llmtool/llmtool/review_dispatch.py', 'status': 'modified'}]
        for idx, outcome in enumerate((
                {'result': 'TIMEOUT', 'code': 'SSH_TIMEOUT',
                 'executor_task': EXECUTOR, 'sha': HEAD, 'modules': ['test_review_dispatch'],
                 'at': '2026-11-29T00:00:00Z'},
                {'result': 'UNAVAILABLE', 'code': 'SSH_UNAVAILABLE',
                 'executor_task': EXECUTOR, 'sha': HEAD, 'modules': ['test_review_dispatch'],
                 'at': '2026-11-29T00:00:00Z'})):
            with self.subTest(outcome=outcome['result']):
                store = _make_store(
                    Path(self.temp.name) / f'outcome_{idx}',
                    outcomes=[outcome],
                )
                self._assert_refused(store, github_get=_github_get_for(files))

    def test_r2_pr_added_test_module_requires_coverage_in_pass_receipt(self):
        store = _make_store(Path(self.temp.name) / 'pr_added_test')
        record = store.get(TASK)
        passed_declared_only = _signed_receipt(
            record, result='PASS', modules=('test_review_dispatch',))
        store.compare_and_update(
            TASK, expected={'record_sha256': record['record_sha256']},
            remote_test_receipts=[passed_declared_only])
        files = [
            {'filename': 'tools/llmtool/llmtool/review_dispatch.py', 'status': 'modified'},
            {'filename': 'tools/llmtool/tests/test_new_gate.py', 'status': 'added'},
        ]
        # Refused when the PASS receipt does not cover the PR-added test module.
        self._assert_refused(store, github_get=_github_get_for(files))

        # Allowed when the PASS receipt covers both declared and PR-added test modules.
        passed_all = _signed_receipt(
            record, result='PASS',
            modules=('test_new_gate', 'test_review_dispatch'),
            final=('OK', 'OK'))
        current = store.get(TASK)
        store.compare_and_update(
            TASK, expected={'record_sha256': current['record_sha256']},
            remote_test_receipts=[passed_all])
        result, _, _, _ = self._run_dispatch(store, github_get=_github_get_for(files))
        self.assertEqual(result['state'], 'DISPATCHED')

    def test_r3_replay_of_completed_verdict_never_needs_gate(self):
        contract_digest = 'd' * 64
        review_text = (
            '<!-- activity: type=review_verdict actor=Codex target=PM status=PASS -->\n'
            f'Verdict: PASS | Version: v1 | HEAD: {HEAD}\n'
            'FORMAL SECURITY/FUNCTIONAL/QA ACCEPT\n'
            f'LLMTOOL-REVIEW-BINDING v1 task={TASK} run={RUN} '
            f'contract={contract_digest} head={HEAD}'
        )
        claim = {
            'executor_task': EXECUTOR, 'pr': PR, 'head_sha': HEAD,
            'version': 1, 'state': 'COMPLETED', 'reviewer_task': 'reviewer-' + '1' * 20,
            'native_session_id': '0123456789abcdef', 'account_mode': 'CODEX_CLI',
            'claimed_at': '2026-11-29T00:00:00Z', 'updated_at': '2026-11-29T00:00:00Z',
            'review_kind': 'formal',
            'review_result': {
                'task_id': TASK, 'run_id': RUN,
                'contract_digest': contract_digest, 'head': HEAD,
                'verdict': 'PASS', 'review_text': review_text,
            },
        }
        store = _make_store(Path(self.temp.name) / 'replay', claims=[claim])
        preflight = (store.get(TASK), self.executor, HEAD, 'd' * 40, 'codex-reviewer')
        with patch.object(review_dispatch, '_preflight', return_value=preflight), \
                patch.object(review_dispatch.worker_dispatch, 'evaluate',
                             return_value=SimpleNamespace(allowed=True, reason_code='')), \
                patch.object(review_dispatch, '_pre_review_test_gate',
                             side_effect=AssertionError('replay must not call test gate')), \
                patch.object(review_dispatch, '_verdict_post_dir',
                             lambda _store: review_dispatch._private_post_dir(self.post_dir)), \
                patch.object(review_dispatch, '_resolve_github_login',
                             return_value='reviewer-user'), \
                patch.object(review_dispatch, '_list_issue_comments', return_value=[]), \
                patch.object(review_dispatch, '_create_issue_comment',
                             return_value={'id': 99, 'user': {'login': 'reviewer-user'},
                                           'body': review_text}):
            result = review_dispatch.dispatch_review(
                store=store, task_id=TASK, executor_task=EXECUTOR,
                pr_number=PR, version=1)
        self.assertEqual(result['state'], 'COMPLETED')
        self.assertEqual(result['verdict'], 'PASS')

    def test_r3_explicit_agy_reviewer_route_works_when_gate_passes(self):
        store = _make_store(Path(self.temp.name) / 'agy_route')
        record = store.get(TASK)
        passed = _signed_receipt(record, result='PASS')
        store.compare_and_update(
            TASK, expected={'record_sha256': record['record_sha256']},
            remote_test_receipts=[passed])
        files = [{'filename': 'tools/llmtool/llmtool/review_dispatch.py', 'status': 'modified'}]
        review_text = (
            '<!-- activity: type=review_verdict actor=AGY target=PM status=PASS -->\n'
            f'Verdict: PASS | Version: v1 | HEAD: {HEAD}\n'
            f'LLMTOOL-REVIEW-BINDING v1 task={TASK} run={RUN} '
            f'contract={record["task_binding"]["contract_digest"]} head={HEAD}\n'
            'FORMAL SECURITY/FUNCTIONAL/QA ACCEPT'
        )
        result, create_mock, _, bind_mock = self._run_dispatch(
            store, github_get=_github_get_for(files), reviewer='agy-reviewer',
            agy_runner=lambda **_: {
                'thread_id': 'b1a52cb7-9a55-4525-98f2-951ac2eacd4e',
                'review_text': review_text, 'verdict': 'PASS',
            })
        self.assertEqual(result['state'], 'COMPLETED')
        self.assertEqual(result['verdict'], 'PASS')
        self.assertEqual(create_mock.call_args.kwargs['reviewer_key'], 'agy-reviewer')
        bind_mock.assert_called_once()

    def test_r4_unreadable_pr_files_or_evidence_fails_closed_without_leaking_details(self):
        store = _make_store(Path(self.temp.name) / 'unreadable')
        record = store.get(TASK)
        passed = _signed_receipt(record, result='PASS')
        store.compare_and_update(
            TASK, expected={'record_sha256': record['record_sha256']},
            remote_test_receipts=[passed])

        def failing_files(path):
            if path.endswith('/files?per_page=100'):
                raise LLMToolError('unreadable-detail-marker /private/nonexistent-marker-path')
            return {'number': PR, 'head': {'sha': HEAD}, 'state': 'open',
                    'merged': False, 'changed_files': 1}

        exc = self._assert_refused(store, github_get=failing_files)
        for text in (str(exc), repr(exc)):
            self.assertNotIn('unreadable-detail-marker', text)
            self.assertNotIn('/private/nonexistent-marker-path', text)

        def truncated_files(path):
            if path.endswith('/files?per_page=100'):
                return None
            return {'number': PR, 'head': {'sha': HEAD}, 'state': 'open',
                    'merged': False, 'changed_files': 1}

        self._assert_refused(store, github_get=truncated_files)

        with patch.object(task_advance.test_profile, 'default_profile',
                          side_effect=RuntimeError('profile-detail-marker /private/profile-path')):
            exc = self._assert_refused(
                store,
                github_get=_github_get_for([
                    {'filename': 'tools/llmtool/llmtool/review_dispatch.py', 'status': 'modified'}
                ]))
        self.assertNotIn('profile-detail-marker', str(exc))
        self.assertNotIn('/private/profile-path', str(exc))


if __name__ == '__main__':
    unittest.main()
