"""#2793: in single-AI mode the same AI may do the security review of a user's own project.

Trust, dispatch policy, GitHub, Git and the Reviewer run are replaced by fixed
fakes. No subprocess, no network, no credential-shaped string.
"""

import json
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest import mock

from llmtool import (own_repository_trust, project_publish, review_dispatch as review,
                     review_result, same_family_verdict, single_ai_mode, task_advance,
                     task_completion, trust)
from llmtool.errors import LLMToolError
from llmtool.task_completion_part2 import PROJECT_NO_ENVIRONMENT

TASK, RUN, HEAD, CONTRACT = 'c' * 32, 'd' * 32, 'b' * 40, 'e' * 64
LABEL = 'LLMTOOL-SAME-FAMILY-REVIEW v1 author=claude reviewer=claude'
SAME = {'author': 'claude', 'reviewer': 'claude'}
CLAUDE, CODEX = 'claude-reviewer', 'codex-reviewer'
SAME_FAMILY = 'SECURITY_REVIEWER_SAME_FAMILY'


def verdict(word, label=LABEL):
    """A security verdict with the label, when given, right after its header."""
    passed = word == 'PASS'
    lines = ['<!-- activity: type=security_review_verdict actor=Claude target=PM '
             f'status={"PASS" if passed else "FIX"} -->',
             f'Verdict: {word} | Version: v91 | HEAD: {HEAD}']
    lines += ['SECURITY ACCEPT'] if passed else []
    lines.append(f'LLMTOOL-SECURITY-REVIEW-BINDING v1 task={TASK} run={RUN} '
                 f'contract={CONTRACT} head={HEAD}')
    lines += [label] if label else []
    lines += [] if passed else ['Finding: F1 [High] AGENTS.md rule placeholder finding']
    return '\n'.join(lines)


class Store:
    def __init__(self, task, root):
        self.task, self.root, self.events = task, root, []

    def get(self, _task_id):
        return dict(self.task)

    def compare_and_update(self, _task_id, *, expected, **changes):
        for key, value in expected.items():
            assert self.task.get(key) == value
        self.task.update(changes)

    def record_completion_event(self, _task_id, **event):
        self.events.append(event)
        return {'created': True}


class ProjectSameAiSecurityTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(mock.patch.dict(os.environ, {trust.PROJECT_ENV: 'sample'}))
        self.mode, self.allowed, self.unread = True, {CLAUDE}, set()
        self.own = SimpleNamespace(canonical_root=str(root / 'own'),
                                   repository={'slug': 'example/llmtool'})
        project = task_advance.ProjectMode(
            'sample', 'example/sample', ['https://github.com/example/sample.git'],
            str(root), 'main', {'pull_request_write': True}, trust_digest='a' * 64)
        self.task = dict(
            schema_version=2, task_id=TASK, run_id=RUN, pm_session_id='pm-session',
            project_id='sample', record_sha256='f' * 64,
            developer=dict(provider_profile='claude'),
            task_binding=dict(contract_digest=CONTRACT),
            published_pr=dict(pr=17, head_sha=HEAD),
            pm_assignment=dict(schema_version=1, route='claude', risk='LOW',
                               goal='Update the rules', acceptance=['Rules are updated']),
            completion=dict(executor_task_id='dev', evidence=dict(common_dir=str(root / '.git'))))
        self.store = Store(self.task, root / 'tasks')
        self.comments = []

        def registration(name, common_dir, **_kwargs):
            return SimpleNamespace(
                root=str(root / name), common_dir=common_dir, branch='task',
                trusted_agent_id='claude' if name == 'dev' else CLAUDE,
                project_id='sample', llmtool_environment=PROJECT_NO_ENVIRONMENT,
                result_sha=HEAD)

        def policy(_task, key):
            return SimpleNamespace(
                allowed=key in self.allowed,
                reason_code='WORKER_POLICY_CHANGED' if key in self.unread else 'OWNER_PAUSED')

        def patch(obj, name, **kwargs):
            return self.enterContext(mock.patch.object(obj, name, **kwargs))

        patch(single_ai_mode, 'enabled', side_effect=lambda: self.mode)
        patch(trust, 'load_trust', return_value=SimpleNamespace(
            project_id='sample', canonical_root=str(root), sha256='a' * 64,
            data_class='INTERNAL', allowed_providers=('claude', 'codex'),
            repository={'slug': 'example/sample'}))
        patch(own_repository_trust, 'load_own_repository_trust', side_effect=lambda: self.own)
        patch(task_advance, '_load_project', return_value=project)
        patch(task_completion, 'read_d6_registration', side_effect=registration)
        patch(task_completion, 'validate_task_binding')
        patch(project_publish, 'read_worktree_status',
              return_value=project_publish.WorktreeStatus('task', HEAD, True))
        patch(project_publish, 'project_publish_gh', side_effect=self.github)
        patch(review, '_refuse_unless_project_allows')
        patch(review, '_policy', side_effect=policy)
        patch(review.reviewer_setting, 'reviewers', return_value=None)
        patch(review.worker_availability, 'fresh_quota_fail', return_value=False)
        patch(review, '_resolve_github_login', return_value='reviewer')
        patch(review, '_resolve_reviewer_role',
              return_value=dict(config_dir=str(root), source='roles'))
        patch(review, '_review_model', return_value='fixture')
        patch(review, '_review_rules', return_value=('Rules\n', 'a' * 64))
        patch(review, '_security_diff_section', return_value='diff')

    def github(self, _root, args, *, payload=None):
        path = args[1]
        if args[3] == 'POST':
            answer = dict(id=7, body=json.loads(payload)['body'], user=dict(login='reviewer'))
            self.comments.append(answer)
        elif '/comments?' in path:
            answer = self.comments
        elif '/files?' in path:
            answer = [dict(filename='AGENTS.md')]
        else:
            answer = dict(number=17, head=dict(sha=HEAD), base=dict(sha='a' * 40))
        return SimpleNamespace(returncode=0, stdout=json.dumps(answer).encode())

    def dispatch(self, text, word):
        """One implicit security review; returns its result and the prompt given."""
        runner = mock.Mock(return_value=dict(
            thread_id='review-session', verdict=word, review_text=text))
        result = review.dispatch_review(
            store=self.store, task_id=TASK, executor_task='dev', pr_number=17, version=91,
            create_d6=mock.Mock(), bind_session=mock.Mock(), claude_runner=runner)
        return result, runner.call_args.kwargs['prompt']

    def counted(self, text):
        return review_result._security_verdict(
            text, head=HEAD, version=91, task=self.task, store=self.store)

    def assert_refused(self):
        """The choice refuses, the prompt has no label and a labelled verdict is not counted."""
        with self.assertRaises(LLMToolError) as caught:
            review._select_reviewer(self.task, CLAUDE, store=self.store, kind='security')
        self.assertEqual(caught.exception.review_dispatch_code, SAME_FAMILY)
        from llmtool import task_submission_cli
        self.assertEqual(
            task_submission_cli._review_prompt_label(self.task, self.store, 91, CLAUDE), ())
        for word in ('PASS', 'FAIL'):
            self.assertIsNone(self.counted(verdict(word)))

    def test_allowed_from_selection_to_a_counted_pass_and_fail(self):
        for word in ('PASS', 'FAIL'):
            with self.subTest(word=word):
                self.task.pop('review_dispatch_claim', None)
                self.comments.clear()
                result, prompt = self.dispatch(verdict(word), word)
                self.assertEqual(result['verdict_post']['state'], 'POSTED')
                header = verdict(word).split('\n')
                self.assertIn('\n'.join(header[:header.index(LABEL) + 1]), prompt)
                recorded = review_result.record_review_result(
                    store=self.store, task_id=TASK, executor_task='dev', pr_number=17,
                    version=91)
                self.assertEqual(recorded['state'], 'REVIEW_' + word)
                self.assertEqual(recorded[same_family_verdict.FIELD], SAME)
                self.assertEqual(self.store.events[-1]['review_kind'], 'security')
                self.assertIs(review._head_has_security_pass(
                    self.task, self.task['review_dispatch_claim'], 17, HEAD), word == 'PASS')

    def test_a_task_of_llmtool_itself_is_refused(self):
        del self.task['project_id']
        self.assert_refused()

    def test_a_project_with_the_repository_of_llmtool_is_refused(self):
        other_root, project_root = self.own.canonical_root, trust.load_trust().canonical_root
        for slug, root in (('Example/Sample', other_root), ('example/llmtool', project_root)):
            with self.subTest(slug=slug):
                self.own = SimpleNamespace(canonical_root=root, repository={'slug': slug})
                self.assert_refused()
        with self.subTest('unreadable'), mock.patch.object(
                own_repository_trust, 'load_own_repository_trust',
                side_effect=trust.TrustError('TRUST_MISSING')):
            self.assert_refused()

    def test_with_the_mode_off_it_is_refused(self):
        self.mode = False
        self.assert_refused()

    def test_with_another_allowed_ai_it_is_refused(self):
        self.allowed.add(CODEX)
        self.assert_refused()
        self.assertEqual(
            review._select_reviewer(self.task, store=self.store, kind='security'), CODEX)
        # A policy that was not read does not show that no other AI is allowed.
        self.allowed, self.unread = {CLAUDE}, {CODEX}
        self.assert_refused()

    def test_without_the_right_label_it_does_not_count(self):
        for word in ('PASS', 'FAIL'):
            for label in (None, LABEL.replace('author=claude', 'author=codex')):
                with self.subTest(word=word, label=label):
                    self.assertIsNotNone(self.counted(verdict(word)))
                    self.assertIsNone(self.counted(verdict(word, label)))
                    self.task.pop('review_dispatch_claim', None)
                    with self.assertRaises(LLMToolError) as caught:
                        self.dispatch(verdict(word, label), word)
                    self.assertEqual(caught.exception.review_failure_reason,
                                     'REVIEW_SAME_FAMILY_LABEL_MISSING')
                    self.assertNotIn('review_result', self.task['review_dispatch_claim'][-1])
        self.assertEqual(self.comments, [])

    def test_a_ruling_on_a_security_finding_still_needs_another_ai(self):
        with self.assertRaises(LLMToolError) as caught:
            review.dispatch_arbiter(
                store=self.store, task_id=TASK, executor_task='dev', pr_number=17,
                finding_id='F1', review_version=91, disputed_head=HEAD, reviewer_key=CLAUDE,
                finding_section='', dispute_text='', dispute_text_sha256='',
                review_kind='security')
        self.assertEqual(caught.exception.dispute_code, 'DISPUTE_ARBITER_UNAVAILABLE')
        self.assertNotIn('review_dispatch_claim', self.task)


if __name__ == '__main__':
    unittest.main()
