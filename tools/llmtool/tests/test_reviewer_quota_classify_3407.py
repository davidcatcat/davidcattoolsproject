"""#3407: pre-session Claude Reviewer quota/limit refusals classify as QUOTA_OR_USAGE_LIMIT."""

from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from llmtool import review_dispatch, task_store, worker_availability, worker_dispatch
from llmtool.developer_routes import load_route_config
from test_claude_reviewer_synchronous_4203 import formal_answer, legacy_bridge_failure
from llmtool.errors import LLMToolError
import worker_policy_fixture


TASK = '1' * 32
RUN = '2' * 32
HEAD = 'a' * 40
EXECUTOR = 'executor-d6'
REVIEWER = 'reviewer-' + 'b' * 20
SESSION = '01234567-89ab-cdef-0123-456789abcdef'
PR = 42
CLAUDE_REVIEW_MODEL = load_route_config()['roles']['claude-reviewer']['allowed_models'][0]
_STUB_RULES_PREFIX = 'RULES stub for reviewer quota tests\nRULES_END\n\n'
_STUB_RULES_SHA256 = hashlib.sha256(_STUB_RULES_PREFIX.encode('utf-8')).hexdigest()


def _install_worker_policy(testcase):
    worker_policy_fixture.install(testcase)
    repository = patch.object(
        worker_dispatch,
        'repository_config',
        return_value={
            'slug': 'davidcatcat/davidcattoolsproject',
            'dispatch_issue': 289,
            'dispatch_evidence_pr': 283,
        },
    )
    repository.start()
    testcase.addCleanup(repository.stop)


def _make_store(root):
    contract = {
        'schema_version': 1, 'contract_version': 1, 'task_id': TASK,
        'goal': 'test claude reviewer quota classification',
        'authorized_scope': ['pm-planning'],
        'criteria': [{'criterion_id': 'pm_response', 'description': 'Record result.',
                      'kind': 'ARTIFACT'}],
        'forbidden_scope': [], 'previous_digest': None,
    }
    parsed = task_store.parse_task_contract(json.dumps(contract))
    stamp = '2026-12-03T00:00:00Z'
    record = {
        'schema_version': 2, 'task_id': TASK, 'run_id': RUN,
        'pm_session_id': 'pm-test', 'pm_provider_profile': 'test',
        'pm_provider_type': 'test', 'pm_model': None,
        'pm_route_binding': {'type': 'test', 'model': None, 'base_url': None},
        'backend_session_semantics': 'NOT_STARTED', 'native_session_id': None,
        'state': 'PM_PENDING', 'created_at': stamp, 'updated_at': stamp,
        'task_contract': contract, 'task_binding': vars(parsed.binding(RUN)),
        'request': 'test claude reviewer quota classification',
        'request_sha256': hashlib.sha256(b'test claude reviewer quota classification').hexdigest(),
        'response': None, 'usage': None, 'error_code': None,
        'developer': {
            'assignment_id': 'e' * 32, 'selection_source': 'PM',
            'state': 'DEVELOPER_RESPONDED',
            'provider_profile': 'codex',
            'provider_type': 'codex-cli',
            'model': 'gpt-6-luna',
            'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
            'session_id': 'dev-session', 'source_sha': HEAD,
            'source_sha_binding': 'D6_REGISTRY_OBSERVED',
            'read_paths': ['tools/llmtool'], 'write_paths': ['tools/llmtool'],
            'acceptance': ['Classify pre-session claude-reviewer quota refusals.'],
            'context_sha256': 'f' * 64,
            'egress_basis': 'Bounded task context', 'input_bytes': 1,
            'max_tokens': None, 'artifact_format': 'unified_diff',
            'artifact': 'diff',
            'artifact_sha256': hashlib.sha256(b'diff').hexdigest(),
            'usage': None, 'error_code': None, 'created_at': stamp,
        },
        'pm_assignment': None, 'completion': None,
    }
    store = task_store.TaskStore(Path(root).resolve())
    store.create(record)
    return store


def _no_rule_files_github_get(*, pr_number=PR, head=HEAD):
    def _get(path):
        if path == f'pulls/{pr_number}':
            return {'number': pr_number, 'head': {'sha': head}, 'base': {'sha': 'd' * 40}}
        if path == f'pulls/{pr_number}/files?per_page=100':
            return [{'filename': 'README.md'}]
        raise AssertionError(f'unexpected github_get path: {path}')
    return _get


class ClaudeReviewerQuotaClassifyTests(unittest.TestCase):
    """#3407: pre-session Claude Reviewer quota refusals record QUOTA_OR_USAGE_LIMIT and FAIL."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        _install_worker_policy(self)
        self.executor = SimpleNamespace(root='/repo/executor', common_dir='/repo/.git')

    def _claude_role(self):
        return {
            'provider': 'claude',
            'config_dir': '/private/reviewer-account',
            'model': CLAUDE_REVIEW_MODEL,
            'effort': 'medium',
            'source': 'roles',
        }

    def _dispatch_claude_expecting_unknown(self, store, *, proc):
        preflight = (store.get(TASK), self.executor, HEAD, 'd' * 40, 'claude-reviewer')
        with legacy_bridge_failure(store), patch.object(review_dispatch, '_preflight', side_effect=[preflight, preflight]), \
                patch.object(review_dispatch.worker_dispatch, 'evaluate',
                             return_value=SimpleNamespace(allowed=True, reason_code='')), \
                patch.object(review_dispatch, '_resolve_github_login',
                             return_value='reviewer-user'), \
                patch.object(review_dispatch, '_review_rules',
                             return_value=(_STUB_RULES_PREFIX, _STUB_RULES_SHA256)), \
                patch.object(review_dispatch.role_config, 'resolve_role',
                             return_value=self._claude_role()), \
                patch.object(review_dispatch.subprocess, 'run', return_value=proc):
            with self.assertRaises(LLMToolError) as raised:
                review_dispatch.dispatch_review(
                    store=store, task_id=TASK, executor_task=EXECUTOR,
                    pr_number=PR, version=1, github_get=_no_rule_files_github_get(),
                    create_d6=lambda **_: None,
                    bind_session=lambda **_: None, prompt_renderer=lambda *_: 'prompt')
        return raised.exception, store.get(TASK)['review_dispatch_claim'][0]

    def test_claude_pre_session_quota_refusal_records_unknown_reason_and_quota_fail(self):
        cases = (
            ('non_json_usage_limit_stderr',
             b'not-json', b'usage limit reached for this fake account', 1, 'usage limit'),
            ('non_json_rate_limit_stdout',
             b'rate limit reached', b'', 1, 'rate limit'),
            ('launch_failed_spend_limit_stderr',
             json.dumps({'result': 'NOT_DELIVERED', 'reason': 'LAUNCH_FAILED'}).encode('utf-8'),
             b'spend limit reached', 1, 'spend limit'),
            ('session_not_started_no_id_usage_limit',
             json.dumps({'result': 'NOT_DELIVERED', 'reason': 'SESSION_NOT_STARTED'}).encode('utf-8'),
             b'usage limit reached', 1, 'usage limit'),
        )
        for name, stdout_bytes, stderr_bytes, rc, leaked_phrase in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as sub_dir:
                store = _make_store(Path(sub_dir) / 'store')
                proc = SimpleNamespace(returncode=rc, stdout=stdout_bytes, stderr=stderr_bytes)
                exc, claim = self._dispatch_claude_expecting_unknown(store, proc=proc)
                self.assertEqual(exc.review_dispatch_code, 'REVIEW_DISPATCH_OUTCOME_UNKNOWN')
                self.assertEqual(claim['state'], 'UNKNOWN')
                self.assertEqual(claim['unknown_reason'], 'QUOTA_OR_USAGE_LIMIT')
                self.assertNotIn('failure_reason', claim)
                self.assertIsNone(claim['native_session_id'])
                self.assertNotIn(leaked_phrase, json.dumps(claim))
                observations = store.get_worker_observations()
                self.assertEqual(observations['claude-reviewer']['quota']['status'], 'FAIL')
                self.assertNotIn(leaked_phrase, json.dumps(observations))
                self.assertTrue(worker_availability.fresh_quota_fail(store, 'claude-reviewer'))
                self.assertEqual(
                    worker_availability.quota_refusal(store, 'claude-reviewer'),
                    worker_availability.REFUSAL_CODE,
                )

    def test_claude_non_quota_launch_failures_keep_current_reasons_and_no_quota_fail(self):
        cases = (
            ('owner_paused_even_with_stderr',
             json.dumps({'result': 'REJECTED', 'reason': 'OWNER_PAUSED'}).encode('utf-8'),
             b'usage limit reached', 1, 'unknown_reason', 'REVIEWER_NOT_STARTED', None),
            ('launch_failed_connection_reset',
             json.dumps({'result': 'NOT_DELIVERED', 'reason': 'LAUNCH_FAILED'}).encode('utf-8'),
             b'connection reset', 1, 'unknown_reason', 'CAUSE_NOT_ESTABLISHED', None),
            ('session_not_started_no_quota',
             json.dumps({'result': 'NOT_DELIVERED', 'reason': 'SESSION_NOT_STARTED'}).encode('utf-8'),
             b'connection reset', 1, 'failure_reason', 'SESSION_NOT_STARTED', None),
            ('session_not_started_with_session_and_quota',
             json.dumps({
                 'result': 'NOT_DELIVERED',
                 'reason': 'SESSION_NOT_STARTED',
                 'actual_session_id': SESSION,
             }).encode('utf-8'),
             b'usage limit reached', 1, 'failure_reason', 'SESSION_NOT_STARTED', SESSION),
            ('non_json_unexpected_failure',
             b'not-json', b'unexpected failure', 1, 'unknown_reason', 'CAUSE_NOT_ESTABLISHED', None),
        )
        for name, stdout_bytes, stderr_bytes, rc, field, expected_val, expected_sid in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as sub_dir:
                store = _make_store(Path(sub_dir) / 'store')
                proc = SimpleNamespace(returncode=rc, stdout=stdout_bytes, stderr=stderr_bytes)
                _, claim = self._dispatch_claude_expecting_unknown(store, proc=proc)
                self.assertEqual(claim['state'], 'UNKNOWN')
                self.assertEqual(claim[field], expected_val)
                self.assertEqual(claim['native_session_id'], expected_sid)
                self.assertFalse(worker_availability.fresh_quota_fail(store, 'claude-reviewer'))

    def test_observe_reviewer_writes_only_for_eligible_reviewer_quota(self):
        store = _make_store(Path(self.temp.name) / 'observe_store')
        self.assertIsNone(worker_availability.observe_reviewer(
            store, 'agy-reviewer', task_id=TASK, reviewer_task=REVIEWER,
            reason='QUOTA_OR_USAGE_LIMIT'))
        self.assertIsNone(worker_availability.observe_reviewer(
            store, 'codex-developer', task_id=TASK, reviewer_task=REVIEWER,
            reason='QUOTA_OR_USAGE_LIMIT'))
        self.assertIsNone(worker_availability.observe_reviewer(
            store, 'claude-reviewer', task_id=TASK, reviewer_task=REVIEWER,
            reason='CAUSE_NOT_ESTABLISHED'))
        self.assertIsNone(worker_availability.observe_reviewer(
            store, 'codex-reviewer', task_id=TASK, reviewer_task=REVIEWER,
            reason='CAUSE_NOT_ESTABLISHED'))
        observations = store.get_worker_observations()
        self.assertEqual(observations['claude-reviewer']['quota']['status'], 'UNKNOWN')
        self.assertEqual(observations['codex-reviewer']['quota']['status'], 'UNKNOWN')
        # agy-reviewer is not a worker-availability key; nothing is kept for it.
        self.assertNotIn('agy-reviewer', observations)
        for worker in ('claude-reviewer', 'codex-reviewer'):
            self.assertEqual(
                worker_availability.observe_reviewer(
                    store, worker, task_id=TASK, reviewer_task=REVIEWER,
                    reason='QUOTA_OR_USAGE_LIMIT'),
                worker_availability.QUOTA_EXHAUSTED,
            )
            self.assertTrue(worker_availability.fresh_quota_fail(store, worker))


class ClaudeReviewerBridgeAndBlockTests(unittest.TestCase):
    """#3407 F1/F2: real bridge quota classification and 30-minute dispatch block."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        _install_worker_policy(self)
        self.executor = SimpleNamespace(root='/repo/executor', common_dir='/repo/.git')
        self.reviewer_dir = Path(self.temp.name) / 'reviewer-account'
        self.reviewer_dir.mkdir()
        self.d6_root = Path(self.temp.name) / 'reviewer-d6'
        self.d6_root.mkdir()
        self.bin_dir = Path(self.temp.name) / 'bin'
        self.bin_dir.mkdir()

    def _claude_role(self):
        return {
            'provider': 'claude',
            'config_dir': str(self.reviewer_dir),
            'model': CLAUDE_REVIEW_MODEL,
            'effort': 'medium',
            'source': 'roles',
        }

    def _load_bridge(self):
        script = Path(review_dispatch.__file__).resolve().parents[1] / 'scripts' / 'claude_bg_dispatch.py'
        spec = importlib.util.spec_from_file_location('claude_bg_dispatch_3407', script)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def _write_claude_stub(self, *, bg_stdout='', bg_stderr='', bg_exit=1):
        stub = self.bin_dir / 'claude'
        stub.write_text(
            '#!/usr/bin/env python3\n'
            'import sys\n'
            'argv = sys.argv[1:]\n'
            'if argv[:2] == ["agents", "--json"]:\n'
            '    print("[]")\n'
            '    sys.exit(0)\n'
            'if "--bg" in argv:\n'
            f'    sys.stdout.write({bg_stdout!r})\n'
            f'    sys.stderr.write({bg_stderr!r})\n'
            f'    sys.exit({bg_exit!r})\n'
            'sys.exit(9)\n',
            encoding='utf-8',
        )
        stub.chmod(0o700)
        return stub

    def _run_through_real_bridge(self, store, *, bg_stdout='', bg_stderr='', bg_exit=1):
        bridge = self._load_bridge()
        self._write_claude_stub(bg_stdout=bg_stdout, bg_stderr=bg_stderr, bg_exit=bg_exit)
        preflight = (store.get(TASK), self.executor, HEAD, 'd' * 40, 'claude-reviewer')
        bridge_outputs = []
        reg = SimpleNamespace(
            root=str(self.d6_root),
            session_ref=None,
            trusted_agent_id='claude-reviewer',
            native_session_id=None,
            result_sha=HEAD,
            common_dir='/repo/.git',
        )

        real_run = review_dispatch.subprocess.run

        def load_auth_task(tid):
            record = dict(store.get(tid))
            if record.get('completion') is None:
                record['completion'] = {
                    'executor_task_id': EXECUTOR,
                    'evidence': {'common_dir': '/repo/.git'},
                }
            return record

        def invoke_bridge(args, **kwargs):
            if len(args) < 3 or args[1] != '-B' or Path(args[2]).name != 'claude_bg_dispatch.py':
                return real_run(args, **kwargs)
            out, err = StringIO(), StringIO()
            # Drop [python, -B, script.py] and pass CLI args to the real bridge _main;
            # inside the bridge, subprocess.run executes the real stubbed `claude` binary.
            with patch.object(bridge.role_config, 'resolve_role', return_value=self._claude_role()), \
                    patch.object(bridge, '_registration', return_value=reg), \
                    patch.object(bridge, 'TaskStore', return_value=SimpleNamespace(get=load_auth_task)), \
                    patch.object(bridge.worker_dispatch, 'evaluate',
                                 return_value=SimpleNamespace(allowed=True, reason_code='')), \
                    redirect_stdout(out), redirect_stderr(err):
                rc = bridge._main(args[3:])
            bridge_outputs.append((rc, out.getvalue(), err.getvalue()))
            return SimpleNamespace(
                returncode=rc,
                stdout=out.getvalue().encode('utf-8'),
                stderr=err.getvalue().encode('utf-8'),
            )

        path_val = str(self.bin_dir) + os.pathsep + os.environ.get('PATH', '')
        with legacy_bridge_failure(store), patch.dict(os.environ, {'PATH': path_val}), \
                patch.object(review_dispatch, '_preflight', side_effect=[preflight, preflight]), \
                patch.object(review_dispatch.worker_dispatch, 'evaluate',
                             return_value=SimpleNamespace(allowed=True, reason_code='')), \
                patch.object(review_dispatch, '_resolve_github_login',
                             return_value='reviewer-user'), \
                patch.object(review_dispatch, '_review_rules',
                             return_value=(_STUB_RULES_PREFIX, _STUB_RULES_SHA256)), \
                patch.object(review_dispatch.role_config, 'resolve_role',
                             return_value=self._claude_role()), \
                patch.object(review_dispatch.subprocess, 'run', side_effect=invoke_bridge):
            with self.assertRaises(LLMToolError) as raised:
                review_dispatch.dispatch_review(
                    store=store, task_id=TASK, executor_task=EXECUTOR,
                    pr_number=PR, version=1, github_get=_no_rule_files_github_get(),
                    create_d6=lambda **_: None,
                    bind_session=lambda **_: None, prompt_renderer=lambda *_: 'prompt')
        return raised.exception, store.get(TASK)['review_dispatch_claim'][0], bridge_outputs[0]

    def test_real_bridge_quota_refusal_classifies_and_records_fail(self):
        cases = (
            ('stderr_usage_limit', '', 'usage limit reached for this fake account\n', 'usage limit'),
            ('stdout_rate_limit', 'rate limit reached\n', '', 'rate limit'),
        )
        for name, bg_stdout, bg_stderr, leaked_phrase in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as sub_dir:
                store = _make_store(Path(sub_dir) / 'store')
                exc, claim, (rc, bridge_out, bridge_err) = self._run_through_real_bridge(
                    store, bg_stdout=bg_stdout, bg_stderr=bg_stderr, bg_exit=1)
                self.assertEqual(rc, 1)
                bridge_receipt = json.loads(bridge_out)
                self.assertEqual(bridge_receipt['result'], 'NOT_DELIVERED')
                self.assertEqual(bridge_receipt['reason'], 'QUOTA_OR_USAGE_LIMIT')
                self.assertNotIn(leaked_phrase, bridge_out)
                self.assertNotIn(leaked_phrase, bridge_err)
                self.assertEqual(exc.review_dispatch_code, 'REVIEW_DISPATCH_OUTCOME_UNKNOWN')
                self.assertEqual(claim['state'], 'UNKNOWN')
                self.assertEqual(claim['unknown_reason'], 'QUOTA_OR_USAGE_LIMIT')
                self.assertNotIn(leaked_phrase, json.dumps(claim))
                observations = store.get_worker_observations()
                self.assertEqual(observations['claude-reviewer']['quota']['status'], 'FAIL')
                self.assertNotIn(leaked_phrase, json.dumps(observations))
                self.assertTrue(worker_availability.fresh_quota_fail(store, 'claude-reviewer'))

    def test_real_bridge_non_quota_launch_failure_keeps_launch_failed(self):
        store = _make_store(Path(self.temp.name) / 'non_quota_bridge')
        exc, claim, (rc, bridge_out, _bridge_err) = self._run_through_real_bridge(
            store, bg_stdout='backgrounded\n', bg_stderr='connection reset\n', bg_exit=1)
        self.assertEqual(rc, 1)
        bridge_receipt = json.loads(bridge_out)
        self.assertEqual(bridge_receipt['result'], 'NOT_DELIVERED')
        self.assertEqual(bridge_receipt['reason'], 'LAUNCH_FAILED')
        self.assertEqual(exc.review_dispatch_code, 'REVIEW_DISPATCH_OUTCOME_UNKNOWN')
        self.assertEqual(claim['unknown_reason'], 'CAUSE_NOT_ESTABLISHED')
        self.assertFalse(worker_availability.fresh_quota_fail(store, 'claude-reviewer'))

    def test_fresh_quota_fail_blocks_new_claim_and_launch_until_expired(self):
        store = _make_store(Path(self.temp.name) / 'block_store')
        worker_availability.observe_reviewer(
            store, 'claude-reviewer', task_id=TASK, reviewer_task=REVIEWER,
            reason='QUOTA_OR_USAGE_LIMIT')
        self.assertTrue(worker_availability.fresh_quota_fail(store, 'claude-reviewer'))
        preflight = (store.get(TASK), self.executor, HEAD, 'd' * 40, 'claude-reviewer')
        created, launched = [], []
        with patch.object(review_dispatch, '_preflight', return_value=preflight), \
                patch.object(review_dispatch.worker_dispatch, 'evaluate',
                             return_value=SimpleNamespace(allowed=True, reason_code='')):
            with self.assertRaises(LLMToolError) as raised:
                review_dispatch.dispatch_review(
                    store=store, task_id=TASK, executor_task=EXECUTOR,
                    pr_number=PR, version=2,
                    create_d6=lambda **kw: created.append(kw),
                    claude_runner=lambda **kw: launched.append(kw) or formal_answer(session=SESSION, **kw),
                    bind_session=lambda **_: None,
                    prompt_renderer=lambda *_: 'prompt')
        self.assertEqual(raised.exception.review_dispatch_code, worker_availability.REFUSAL_CODE)
        self.assertEqual(created, [])
        self.assertEqual(launched, [])
        self.assertNotIn('review_dispatch_claim', store.get(TASK))

        # Also verify _select_reviewer itself refuses while blocked and allows once expired.
        task = store.get(TASK)
        with patch.object(review_dispatch.worker_dispatch, 'evaluate',
                          return_value=SimpleNamespace(allowed=True, reason_code='')), \
                patch.object(review_dispatch.repair_policy, 'formal_reviewer_by_author_route',
                             return_value={}), \
                patch.object(review_dispatch.repair_policy, 'formal_reviewer_order',
                             return_value=['claude-reviewer', 'codex-reviewer']):
            with self.assertRaises(LLMToolError) as sel_raised:
                review_dispatch._select_reviewer(task, store=store)
            self.assertEqual(sel_raised.exception.review_dispatch_code,
                             worker_availability.REFUSAL_CODE)
            # Codex and AGY reviewer paths are unchanged.
            self.assertEqual(
                review_dispatch._select_reviewer(task, 'agy-reviewer', store=store),
                'agy-reviewer')
            agy_task = dict(
                task,
                developer=dict(task['developer'], provider_profile='agy', model='gemini-2.5-pro'),
            )
            self.assertEqual(
                review_dispatch._select_reviewer(agy_task, 'codex-reviewer', store=store),
                'codex-reviewer')
            self.assertEqual(
                review_dispatch._select_reviewer(agy_task, store=store),
                'codex-reviewer')

        # Expire the 30-minute block and verify dispatch proceeds as before.
        expired_at = datetime.now(timezone.utc) - timedelta(minutes=31)
        worker_availability.observe_reviewer(
            store, 'claude-reviewer', task_id=TASK, reviewer_task=REVIEWER,
            reason='QUOTA_OR_USAGE_LIMIT', now=expired_at)
        self.assertFalse(worker_availability.fresh_quota_fail(store, 'claude-reviewer'))
        with patch.object(review_dispatch, '_security_diff_section', return_value='diff'), \
                patch.object(review_dispatch.task_completion, 'read_d6_registration',
                             return_value=SimpleNamespace(root='/repo/reviewer')), \
                patch.object(review_dispatch, '_preflight', side_effect=[preflight, preflight]), \
                patch.object(review_dispatch.worker_dispatch, 'evaluate',
                             return_value=SimpleNamespace(allowed=True, reason_code='')), \
                patch.object(review_dispatch, '_resolve_github_login',
                             return_value='reviewer-user'), \
                patch.object(review_dispatch, '_review_rules',
                             return_value=(_STUB_RULES_PREFIX, _STUB_RULES_SHA256)), \
                patch.object(review_dispatch.role_config, 'resolve_role',
                             return_value=self._claude_role()):
            dispatched = review_dispatch.dispatch_review(
                store=store, task_id=TASK, executor_task=EXECUTOR,
                pr_number=PR, version=2, github_get=_no_rule_files_github_get(),
                create_d6=lambda **kw: created.append(kw),
                claude_runner=lambda **kw: launched.append(kw) or formal_answer(session=SESSION, **kw),
                bind_session=lambda **_: None,
                prompt_renderer=lambda *_: 'prompt')
        self.assertEqual(dispatched['state'], 'COMPLETED')
        self.assertEqual(dispatched['version'], 2)
        self.assertEqual(len(created), 1)
        self.assertEqual(len(launched), 1)


if __name__ == '__main__':
    unittest.main()
