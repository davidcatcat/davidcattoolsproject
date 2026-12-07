"""#3821: refuse security review dispatch at a head whose newest security claim is COMPLETED PASS."""

import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import review_classify, review_dispatch, task_store
from llmtool.errors import LLMToolError
from llmtool.task_verification import AcceptanceCriterion, CriterionKind, TaskContract

import review_trust_fixture


TASK = 'a' * 32
RUN = 'b' * 32
HEAD = 'c' * 40
NEW_HEAD = 'e' * 40
EXECUTOR = 'executor-d6'
PR = 3821
STAMP = '2026-12-08T00:00:00Z'


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


def _make_task_record(task_id=TASK):
    contract = TaskContract(
        schema_version=1,
        task_id=task_id,
        contract_version=1,
        previous_digest=None,
        goal='Security dispatch after pass test goal.',
        authorized_scope=('tools/llmtool',),
        forbidden_scope=(),
        criteria=(
            AcceptanceCriterion(
                'pm_response',
                CriterionKind.ARTIFACT,
                'Record bounded result.',
            ),
        ),
    )
    binding = contract.binding(RUN).to_dict()
    return {
        'schema_version': 2,
        'task_id': task_id,
        'run_id': RUN,
        'pm_session_id': 'pm-' + '1' * 32,
        'pm_provider_profile': 'pm',
        'pm_provider_type': 'codex-cli',
        'pm_model': 'gpt-6-luna',
        'pm_route_binding': {'type': 'codex-cli', 'model': 'gpt-6-luna', 'base_url': None},
        'backend_session_semantics': 'EPHEMERAL_SINGLE_CALL',
        'native_session_id': None,
        'state': 'PM_RESPONDED',
        'created_at': STAMP,
        'updated_at': STAMP,
        'task_contract': contract.to_dict(),
        'task_binding': binding,
        'request': 'Security dispatch after pass test.',
        'request_sha256': hashlib.sha256(b'Security dispatch after pass test.').hexdigest(),
        'response': 'Security dispatch after pass test PM response.',
        'usage': None,
        'error_code': None,
        'developer': {
            'assignment_id': 'f' * 32,
            'selection_source': 'PM',
            'state': 'DEVELOPER_RESPONDED',
            'provider_profile': 'claude',
            'provider_type': None,
            'model': None,
            'backend_session_semantics': 'NO_NATIVE_SESSION_ID_EXPOSED',
            'session_id': 'dev-session-1',
            'source_sha': HEAD,
            'source_sha_binding': 'D6_REGISTRY_OBSERVED',
            'read_paths': ['tools/llmtool'],
            'write_paths': ['tools/llmtool'],
            'acceptance': ['Refuse security dispatch after COMPLETED PASS at head.'],
            'context_sha256': '0' * 64,
            'egress_basis': 'Bounded task context',
            'input_bytes': 10,
            'max_tokens': None,
            'artifact_format': 'unified_diff',
            'artifact': None,
            'artifact_sha256': None,
            'usage': None,
            'error_code': None,
            'created_at': STAMP,
            'owner_assignment_ref': None,
            'claude_result': {
                'executor_task_id': EXECUTOR,
                'head_sha': HEAD,
                'recorded_at': STAMP,
            },
        },
        'pm_assignment': {
            'schema_version': 1,
            'route': 'claude',
            'risk': 'LOW',
            'goal': 'Security dispatch after pass test goal.',
            'acceptance': ['Refuse security dispatch after COMPLETED PASS at head.'],
        },
        'completion': {
            'state': 'WAITING_REVIEW',
            'executor_task_id': EXECUTOR,
            'reviewer_task_id': None,
            'evidence': {
                'task_id': task_id,
                'run_id': RUN,
                'contract_digest': binding['contract_digest'],
                'execution_mode': 'DIRECT_D6',
                'common_dir': '/repo/.git',
                'result': {
                    'task_id': task_id,
                    'run_id': RUN,
                    'source_sha': HEAD,
                    'result_head': HEAD,
                    'changed_paths': ['tools/llmtool/llmtool/review_dispatch.py'],
                    'diff_sha256': '1' * 64,
                },
                'tests': [{'status': 'PASS', 'source_sha': HEAD, 'exit_code': 0}],
                'review_pr_ci': {
                    'stage': 'EXECUTOR_RESULT',
                    'formal_review_state': 'NOT_STARTED',
                    'ci_state': 'NOT_STARTED',
                },
            },
            'missing_gates': [],
            'pm_dispatch': 'NOT_STARTED',
            'pm_response': None,
            'pm_recommendation': None,
            'pm_usage': None,
            'pm_error_code': None,
        },
    }


def _verdict_text(*, task_id=TASK, digest, verdict='PASS', version=91, head=HEAD):
    marker = 'PASS' if verdict == 'PASS' else 'FIX'
    displayed = 'PASS' if verdict == 'PASS' else 'FAIL'
    lines = [
        f'<!-- activity: type=security_review_verdict actor=Codex target=PM status={marker} -->',
        f'Verdict: {displayed} | Version: v{version} | HEAD: {head}',
    ]
    if verdict == 'PASS':
        lines.append('SECURITY ACCEPT')
    else:
        lines.append('Finding: F1 [High] tools/llmtool/llmtool/review_dispatch.py:10 missing check')
    lines.append(
        f'LLMTOOL-SECURITY-REVIEW-BINDING v1 task={task_id} run={RUN} '
        f'contract={digest} head={head}'
    )
    return '\n'.join(lines)


def _fake_github_get(*, pr_number=PR, head=HEAD):
    def _get(path):
        if path == f'pulls/{pr_number}':
            return {'number': pr_number, 'head': {'sha': head}, 'base': {'sha': 'd' * 40}}
        if path == f'pulls/{pr_number}/files?per_page=100':
            return [{'filename': 'AGENTS.md'}]
        raise AssertionError(f'unexpected github_get path: {path}')
    return _get


class SecurityDispatchAfterPassTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = task_store.TaskStore(Path(self.temp.name).resolve() / 'tasks')
        self.task = self.store.create(_make_task_record())
        self.digest = self.task['task_binding']['contract_digest']
        self.executor = SimpleNamespace(
            root='/repo/worktree', common_dir='/repo/.git',
            branch='task', result_sha=HEAD,
        )
        self.reviewer = SimpleNamespace(root='/repo/reviewer-d6')
        self.posts_dir = Path(self.temp.name).resolve() / 'posts'

    def _dispatch_security(self, *, version=91, verdict='PASS', head=HEAD,
                           side_effects=None):
        text = _verdict_text(
            task_id=TASK, digest=self.digest, verdict=verdict,
            version=version, head=head)
        preflight = (TASK, self.executor, head, 'd' * 40, 'codex-reviewer')
        gh_get = _fake_github_get(head=head)

        def _record(name, value=None):
            if side_effects is not None:
                side_effects.append(name)
            return value

        with patch.object(review_dispatch, '_preflight', side_effect=[preflight, preflight]), \
                patch.object(review_dispatch.worker_dispatch, 'evaluate',
                             return_value=SimpleNamespace(allowed=True, reason_code='ALLOWED')), \
                patch.object(review_dispatch, '_resolve_github_login',
                             return_value='reviewer-user'), \
                patch.object(review_dispatch, '_review_rules',
                             lambda _root: _record(
                                 'review_rules', ('RULES\nRULES_END\n\n', 'e' * 64))), \
                patch.object(review_dispatch, '_verdict_post_dir',
                             lambda _s: review_dispatch._private_post_dir(self.posts_dir)), \
                patch.object(review_dispatch.task_completion, 'read_d6_registration',
                             return_value=self.reviewer):
            return review_dispatch.dispatch_review(
                store=self.store,
                task_id=TASK,
                executor_task=EXECUTOR,
                pr_number=PR,
                version=version,
                kind='security',
                github_get=gh_get,
                create_d6=lambda **_kw: _record('create_d6'),
                bind_session=lambda **_kw: _record('bind_session'),
                prompt_renderer=lambda *_a: _record('prompt_renderer', 'security prompt'),
                codex_runner=lambda **_kw: _record('codex_runner', {
                    'thread_id': '0123456789abcdef',
                    'review_text': text,
                    'verdict': verdict,
                }),
            )

    def test_security_dispatch_refused_after_completed_pass_without_writes(self):
        first = self._dispatch_security(version=91, verdict='PASS')
        self.assertEqual(first['state'], 'COMPLETED')
        before_record = self.store.get(TASK)
        side_effects = []

        with self.assertRaises(LLMToolError) as caught:
            self._dispatch_security(
                version=92, verdict='PASS', side_effects=side_effects)

        self.assertEqual(
            caught.exception.review_dispatch_code,
            'SECURITY_REVIEW_ALREADY_PASSED',
        )
        self.assertIn('formal review', str(caught.exception).lower())
        self.assertEqual(side_effects, [])
        self.assertEqual(self.store.get(TASK), before_record)

    def test_security_dispatch_admitted_after_completed_fix_or_fail_and_at_fresh_head(self):
        for verdict in ('FIX', 'FAIL'):
            with self.subTest(prior_verdict=verdict):
                temp = tempfile.TemporaryDirectory()
                self.addCleanup(temp.cleanup)
                self.store = task_store.TaskStore(Path(temp.name).resolve() / 'tasks')
                self.task = self.store.create(_make_task_record())
                self.digest = self.task['task_binding']['contract_digest']

                # Head with no security claim is admitted.
                first = self._dispatch_security(version=91, verdict=verdict)
                self.assertEqual(first['state'], 'COMPLETED')
                self.assertEqual(first['verdict'], verdict)

                # Subsequent request after COMPLETED FIX/FAIL at the same head is admitted.
                second = self._dispatch_security(version=92, verdict='PASS')
                self.assertEqual(second['state'], 'COMPLETED')
                self.assertEqual(second['version'], 92)
                self.assertEqual(second['verdict'], 'PASS')

    def test_security_pass_at_another_head_does_not_refuse_new_head(self):
        first = self._dispatch_security(version=91, verdict='PASS', head=HEAD)
        self.assertEqual(first['state'], 'COMPLETED')

        second = self._dispatch_security(version=92, verdict='PASS', head=NEW_HEAD)
        self.assertEqual(second['state'], 'COMPLETED')
        self.assertEqual(second['version'], 92)
        claims = self.store.get(TASK)['review_dispatch_claim']
        self.assertEqual(len(claims), 2)
        self.assertEqual(claims[1]['head_sha'], NEW_HEAD)

    def test_newest_security_verdict_is_read_through_shared_classifier(self):
        self._dispatch_security(version=91, verdict='PASS')
        with patch.object(
            review_classify, 'classify_stored_verdict',
            wraps=review_classify.classify_stored_verdict,
        ) as stored_spy, patch.object(
            review_classify, 'classify_verdict_word',
            wraps=review_classify.classify_verdict_word,
        ) as word_spy:
            with self.assertRaises(LLMToolError) as caught:
                self._dispatch_security(version=92, verdict='PASS')
        self.assertEqual(
            caught.exception.review_dispatch_code,
            'SECURITY_REVIEW_ALREADY_PASSED',
        )
        self.assertGreaterEqual(stored_spy.call_count, 1)
        self.assertGreaterEqual(word_spy.call_count, 1)

        # If the classifier returns UNKNOWN for the newest claim, it is not treated as PASS.
        orig_classify_stored = review_classify.classify_stored_verdict

        def _unknown_for_v91(item):
            if type(item) is dict and item.get('version') == 91:
                return review_classify.UNKNOWN
            return orig_classify_stored(item)

        with patch.object(
            review_classify, 'classify_stored_verdict',
            side_effect=_unknown_for_v91,
        ):
            res = self._dispatch_security(version=92, verdict='PASS')
        self.assertEqual(res['state'], 'COMPLETED')
        self.assertEqual(res['version'], 92)
