"""#4150: a Claude Reviewer session whose only answer is the limit message is a quota stop.

Every session here is a recorded fake: a Claude Code transcript file written by
the test, a fake `claude -p` JSON result, or the bridge receipt the real bridge
code produced from such a transcript. No Reviewer process, network or GitHub
call happens. The limit messages are synthetic text shaped like the Claude
account's usage-limit refusal and carry no credential or account detail.
"""

from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from llmtool import review_dispatch, task_store, worker_availability, worker_dispatch
from llmtool.developer_routes import load_route_config
from llmtool.developer_routes.claude import ClaudeRoute
from test_claude_reviewer_synchronous_4203 import legacy_bridge_failure
from llmtool.errors import LLMToolError
import worker_policy_fixture


TASK = '7' * 32
RUN = '8' * 32
HEAD = 'c' * 40
EXECUTOR = 'executor-d6'
REVIEWER_TASK = 'reviewer-' + 'd' * 20
SESSION = '0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0'
PR = 45
CLAUDE_REVIEW_MODEL = load_route_config()['roles']['claude-reviewer']['allowed_models'][0]
_STUB_RULES_PREFIX = 'RULES stub for reviewer limit session tests\nRULES_END\n\n'
_STUB_RULES_SHA256 = hashlib.sha256(_STUB_RULES_PREFIX.encode('utf-8')).hexdigest()
LAUNCH_MS = int(datetime(2026, 12, 13, 10, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
ANSWER_AT = '2026-12-13T10:00:05.000Z'


def _future_reset():
    """A reset stamp the limit message states, inside the valid window from now."""
    value = (datetime.now(timezone.utc) + timedelta(hours=2)).replace(microsecond=0)
    return value.strftime('%Y-%m-%dT%H:%M:%SZ')


def _limit_text(reset_stamp):
    # Synthetic usage-limit message; no credential or real account detail.
    return f"You've hit your 5-hour limit. Your limit resets at {reset_stamp}."


def _install_worker_policy(testcase):
    worker_policy_fixture.install(testcase)
    repository = patch.object(
        worker_dispatch, 'repository_config',
        return_value={'slug': 'davidcatcat/davidcattoolsproject',
                      'dispatch_issue': 289, 'dispatch_evidence_pr': 283})
    repository.start()
    testcase.addCleanup(repository.stop)


def _make_store(root):
    contract = {
        'schema_version': 1, 'contract_version': 1, 'task_id': TASK,
        'goal': 'test a reviewer session that only answered the limit message',
        'authorized_scope': ['pm-planning'],
        'criteria': [{'criterion_id': 'pm_response', 'description': 'Record result.',
                      'kind': 'ARTIFACT'}],
        'forbidden_scope': [], 'previous_digest': None,
    }
    parsed = task_store.parse_task_contract(json.dumps(contract))
    stamp = '2026-12-13T00:00:00Z'
    request = b'test a reviewer session that only answered the limit message'
    record = {
        'schema_version': 2, 'task_id': TASK, 'run_id': RUN,
        'pm_session_id': 'pm-test', 'pm_provider_profile': 'test',
        'pm_provider_type': 'test', 'pm_model': None,
        'pm_route_binding': {'type': 'test', 'model': None, 'base_url': None},
        'backend_session_semantics': 'NOT_STARTED', 'native_session_id': None,
        'state': 'PM_PENDING', 'created_at': stamp, 'updated_at': stamp,
        'task_contract': contract, 'task_binding': vars(parsed.binding(RUN)),
        'request': request.decode('utf-8'),
        'request_sha256': hashlib.sha256(request).hexdigest(),
        'response': None, 'usage': None, 'error_code': None,
        'developer': {
            'assignment_id': 'e' * 32, 'selection_source': 'PM',
            'state': 'DEVELOPER_RESPONDED',
            'provider_profile': 'codex', 'provider_type': 'codex-cli',
            'model': 'gpt-6-luna',
            'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
            'session_id': 'dev-session', 'source_sha': HEAD,
            'source_sha_binding': 'D6_REGISTRY_OBSERVED',
            'read_paths': ['tools/llmtool'], 'write_paths': ['tools/llmtool'],
            'acceptance': ['Record a usage-limit session as a quota stop.'],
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


def _load_bridge():
    script = (Path(review_dispatch.__file__).resolve().parents[1] /
              'scripts' / 'claude_bg_dispatch.py')
    spec = importlib.util.spec_from_file_location('claude_bg_dispatch_4150', script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# #4150: short plain answers that name a quota or limit word but are not the
# limit message; each must be handled as on main.
_SHORT_QUOTA_WORD_ANSWERS = (
    ('short_verdict', 'PASS: the usage limit and quota reset are handled.'),
    ('short_partial', "I hit your 5-hour limit check in review; partial: quota path looks fine."),
)


def _user_entry():
    return {'type': 'user', 'timestamp': '2026-12-13T10:00:01.000Z',
            'message': {'role': 'user', 'content': 'prompt'}}


def _limit_entry(text):
    """The entry Claude Code writes itself for a provider limit refusal."""
    return {'type': 'assistant', 'timestamp': ANSWER_AT, 'isApiErrorMessage': True,
            'message': {'role': 'assistant', 'model': '<synthetic>',
                        'content': [{'type': 'text', 'text': text}]}}


def _model_answer_entry(text):
    return {'type': 'assistant', 'timestamp': ANSWER_AT,
            'message': {'role': 'assistant', 'model': CLAUDE_REVIEW_MODEL,
                        'content': [{'type': 'text', 'text': text}]}}


class BridgeLimitSessionTests(unittest.TestCase):
    """The real bridge reads the recorded session transcript after launch."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.bridge = _load_bridge()

    def _run_bridge(self, entries):
        transcript = Path(self.temp.name) / f'{SESSION}.jsonl'
        transcript.write_text(''.join(json.dumps(e) + '\n' for e in entries),
                              encoding='utf-8')
        launched = {'done': False}
        row = {'sessionId': SESSION, 'id': SESSION[:8], 'name': 'claude-reviewer',
               'status': None, 'state': 'done', 'startedAt': LAUNCH_MS + 1000}

        def fake_list_agents(_claude, include_done=False, env=None):
            return [dict(row)] if launched['done'] else []

        def fake_run(argv, **_kwargs):
            launched['done'] = True
            return 0, 'backgrounded\n', b''

        bridge = self.bridge
        registration = SimpleNamespace(root=self.temp.name, session_ref=None,
                                       task_id=REVIEWER_TASK)
        with patch.object(bridge, '_account_environment',
                          return_value=({'model': CLAUDE_REVIEW_MODEL}, {})), \
                patch.object(bridge, '_reviewer_model', return_value=CLAUDE_REVIEW_MODEL), \
                patch.object(bridge.worker_dispatch, 'evaluate',
                             return_value=SimpleNamespace(allowed=True, reason_code='')), \
                patch.object(bridge, '_registration', return_value=registration), \
                patch.object(bridge, 'list_agents', side_effect=fake_list_agents), \
                patch.object(bridge, '_run', side_effect=fake_run), \
                patch.object(bridge, '_now_ms', return_value=LAUNCH_MS), \
                patch.object(bridge.uuid, 'uuid4', return_value=SESSION), \
                patch.object(bridge, 'transcript_paths', return_value=[str(transcript)]), \
                patch.object(bridge, 'stop_session',
                             side_effect=AssertionError('a done session is not stopped')):
            return bridge.dispatch(
                claude='claude', target=None, role='claude-reviewer',
                task_id=REVIEWER_TASK, prompt='prompt', repo_root=self.temp.name,
                timeout=5, poll_interval=0.01, new_session=True)

    def test_limit_only_session_gives_quota_receipt_with_stated_reset(self):
        reset = _future_reset()
        receipt = self._run_bridge([_user_entry(), _limit_entry(_limit_text(reset))])
        self.assertEqual(receipt['result'], 'NOT_DELIVERED')
        self.assertEqual(receipt['reason'], 'QUOTA_OR_USAGE_LIMIT')
        self.assertEqual(receipt['actual_session_id'], SESSION)
        self.assertEqual(receipt['quota_reset_at'], reset)
        # The receipt carries no provider text.
        self.assertNotIn('5-hour', json.dumps(receipt))

    def test_limit_without_a_dated_reset_gives_no_reset_time(self):
        receipt = self._run_bridge(
            [_user_entry(), _limit_entry("You've hit your 5-hour limit. Resets 6pm.")])
        self.assertEqual(receipt['reason'], 'QUOTA_OR_USAGE_LIMIT')
        self.assertIsNone(receipt['quota_reset_at'])

    def test_session_with_a_verdict_or_another_error_is_as_on_main(self):
        cases = (
            ('verdict', _model_answer_entry(
                'FAIL: the quota check is missing a reset bound.')),
            ('other_error', _limit_entry('API Error: 500 Internal server error')),
        )
        cases += tuple((f'{name}_{form}', make(text))
                       for name, text in _SHORT_QUOTA_WORD_ANSWERS
                       for form, make in (('model', _model_answer_entry),
                                          ('cli_entry', _limit_entry)))
        for name, entry in cases:
            with self.subTest(case=name):
                receipt = self._run_bridge([_user_entry(), entry])
                self.assertEqual(receipt['result'], 'NOT_DELIVERED')
                self.assertEqual(receipt['reason'], 'SESSION_DONE')
                self.assertNotIn('quota_reset_at', receipt)


class FormalReviewLimitSessionTests(unittest.TestCase):
    """A formal review fed the bridge's receipt for a limit-only session."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        _install_worker_policy(self)
        self.executor = SimpleNamespace(root='/repo/executor', common_dir='/repo/.git')

    def _claude_role(self):
        return {'provider': 'claude', 'config_dir': '/private/reviewer-account',
                'model': CLAUDE_REVIEW_MODEL, 'effort': 'medium', 'source': 'roles'}

    def _receipt(self, reset_at):
        # The shape BridgeLimitSessionTests pins from a recorded transcript.
        return {'schema_version': 1, 'result': 'NOT_DELIVERED',
                'reason': 'QUOTA_OR_USAGE_LIMIT', 'actual_session_id': SESSION,
                'state': 'done', 'quota_reset_at': reset_at}

    def _dispatch(self, store, receipt, *, version=1, **kwargs):
        preflight = (store.get(TASK), self.executor, HEAD, 'd' * 40, 'claude-reviewer')
        proc = SimpleNamespace(returncode=1, stdout=json.dumps(receipt).encode('utf-8'),
                               stderr=b'')
        with legacy_bridge_failure(store), patch.object(review_dispatch, '_preflight', side_effect=[preflight, preflight]), \
                patch.object(review_dispatch.worker_dispatch, 'evaluate',
                             return_value=SimpleNamespace(allowed=True, reason_code='')), \
                patch.object(review_dispatch, '_resolve_github_login',
                             return_value='reviewer-user'), \
                patch.object(review_dispatch, '_review_rules',
                             return_value=(_STUB_RULES_PREFIX, _STUB_RULES_SHA256)), \
                patch.object(review_dispatch.role_config, 'resolve_role',
                             return_value=self._claude_role()), \
                patch.object(review_dispatch.subprocess, 'run', return_value=proc) as run:
            with self.assertRaises(LLMToolError) as raised:
                review_dispatch.dispatch_review(
                    store=store, task_id=TASK, executor_task=EXECUTOR, pr_number=PR,
                    version=version, github_get=_no_rule_files_github_get(),
                    bind_session=lambda **_: None, prompt_renderer=lambda *_: 'prompt',
                    **kwargs)
        return raised.exception, run

    def test_limit_session_is_a_quota_stop_held_until_the_stated_reset(self):
        store = _make_store(Path(self.temp.name) / 'stated')
        reset = _future_reset()
        exc, _ = self._dispatch(store, self._receipt(reset), create_d6=lambda **_: None)
        self.assertEqual(exc.review_dispatch_code, 'REVIEW_DISPATCH_OUTCOME_UNKNOWN')
        claim = store.get(TASK)['review_dispatch_claim'][0]
        self.assertEqual(claim['state'], 'UNKNOWN')
        self.assertEqual(claim['unknown_reason'], 'QUOTA_OR_USAGE_LIMIT')
        self.assertNotIn('failure_reason', claim)
        self.assertNotIn('quota_reset_at', claim)
        quota = store.get_worker_observations()['claude-reviewer']['quota']
        self.assertEqual(quota['status'], 'FAIL')
        self.assertEqual(quota['fresh_until'], reset)

        # The next dispatch to that Reviewer is refused before any run.
        created = []
        exc, run = self._dispatch(store, self._receipt(reset), version=2,
                                  create_d6=lambda **kw: created.append(kw))
        self.assertEqual(exc.review_dispatch_code, worker_availability.REFUSAL_CODE)
        self.assertEqual(created, [])
        run.assert_not_called()
        self.assertEqual(len(store.get(TASK)['review_dispatch_claim']), 1)

    def test_limit_session_without_a_reset_time_gets_the_default_hold(self):
        store = _make_store(Path(self.temp.name) / 'default')
        before = datetime.now(timezone.utc).replace(microsecond=0)
        self._dispatch(store, self._receipt(None), create_d6=lambda **_: None)
        after = datetime.now(timezone.utc).replace(microsecond=0)
        quota = store.get_worker_observations()['claude-reviewer']['quota']
        self.assertEqual(quota['status'], 'FAIL')
        held_until = datetime.strptime(quota['fresh_until'], '%Y-%m-%dT%H:%M:%SZ').replace(
            tzinfo=timezone.utc)
        self.assertLessEqual(before + worker_availability.FRESH_FOR, held_until)
        self.assertLessEqual(held_until, after + worker_availability.FRESH_FOR)
        self.assertTrue(worker_availability.fresh_quota_fail(store, 'claude-reviewer'))


class SecurityReviewLimitSessionTests(unittest.TestCase):
    """The Claude security review reads one recorded `claude -p` JSON result."""

    def _run_security(self, result_text, *, returncode, is_error):
        recorded = {'type': 'result', 'subtype': 'success', 'is_error': is_error,
                    'result': result_text, 'session_id': SESSION, 'num_turns': 1,
                    'usage': {'input_tokens': 0, 'output_tokens': 0}, 'modelUsage': {}}
        proc = SimpleNamespace(returncode=returncode,
                               stdout=(json.dumps(recorded) + '\n').encode('utf-8'),
                               stderr=b'')
        task = {'task_id': TASK, 'run_id': RUN,
                'task_binding': {'contract_digest': 'a' * 64}}
        with patch.object(review_dispatch.developer_routes, 'role_timeout', return_value=60), \
                patch.object(ClaudeRoute, 'build_env', return_value={}), \
                patch.object(review_dispatch.subprocess, 'run', return_value=proc):
            with self.assertRaises(LLMToolError) as raised:
                review_dispatch._dispatch_claude_security(
                    reviewer_root='/repo/reviewer', prompt='prompt', task=task, head=HEAD,
                    version=101, model=CLAUDE_REVIEW_MODEL, effort='medium',
                    config_dir='/private/reviewer-account')
        return raised.exception

    def test_limit_only_answer_is_a_quota_stop_with_the_stated_reset(self):
        reset = _future_reset()
        for name, returncode, is_error in (('error_exit', 1, True), ('clean_exit', 0, False)):
            with self.subTest(form=name):
                exc = self._run_security(_limit_text(reset), returncode=returncode,
                                         is_error=is_error)
                self.assertEqual(exc.review_dispatch_code, 'REVIEW_NOT_POSTED')
                self.assertEqual(
                    review_dispatch._unknown_claim_reason(exc, reviewer_started=True),
                    'QUOTA_OR_USAGE_LIMIT')
                self.assertEqual(review_dispatch._quota_reset_kwargs(exc),
                                 {'reset_at': reset})
                self.assertNotIn('5-hour', str(exc))

    def test_short_answer_naming_quota_words_is_not_a_limit_stop(self):
        for name, text in _SHORT_QUOTA_WORD_ANSWERS:
            with self.subTest(case=name):
                self.assertFalse(review_dispatch._limit_only_answer(text))
                exc = self._run_security(text, returncode=0, is_error=False)
                self.assertNotEqual(
                    review_dispatch._unknown_claim_reason(exc, reviewer_started=True),
                    'QUOTA_OR_USAGE_LIMIT')
                self.assertIsNone(getattr(exc, 'review_claim_reason', None))
                self.assertEqual(review_dispatch._quota_reset_kwargs(exc), {})

    def test_another_error_answer_is_as_on_main(self):
        exc = self._run_security('API Error: 500 Internal server error',
                                 returncode=1, is_error=True)
        self.assertEqual(exc.review_dispatch_code, 'REVIEW_NOT_POSTED')
        self.assertEqual(
            review_dispatch._unknown_claim_reason(exc, reviewer_started=True),
            'CAUSE_NOT_ESTABLISHED')
        self.assertEqual(review_dispatch._quota_reset_kwargs(exc), {})


if __name__ == '__main__':
    unittest.main()
