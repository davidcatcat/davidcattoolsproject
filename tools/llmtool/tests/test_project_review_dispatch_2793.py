"""Project PR reads and verdict posts through the registered GitHub runner."""

import json
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest import mock

from llmtool import project_publish, review_dispatch as review, task_advance, task_completion, trust
from llmtool.errors import LLMToolError
from llmtool.task_completion_part2 import PROJECT_NO_ENVIRONMENT


class ProjectReviewTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(mock.patch.dict(os.environ, {trust.PROJECT_ENV: 'sample'}))
        self.project = task_advance.ProjectMode(
            'sample', 'example/sample', ['https://github.com/example/sample.git'],
            str(root), 'main', {'pull_request_write': True, 'issue_write': False},
            trust_digest='a' * 64)
        self.head = 'b' * 40
        self.task_id = 'c' * 32
        run, contract = 'd' * 32, 'e' * 64
        self.text = ('<!-- activity: type=review_verdict actor=Claude target=PM status=PASS -->\n'
                     f'Verdict: PASS | Version: v1 | HEAD: {self.head}\n'
                     'FORMAL SECURITY/FUNCTIONAL/QA ACCEPT\n'
                     f'LLMTOOL-REVIEW-BINDING v1 task={self.task_id} run={run} '
                     f'contract={contract} head={self.head}')
        self.task = dict(
            task_id=self.task_id, run_id=run, project_id='sample', record_sha256='f' * 64,
            developer=dict(provider_profile='codex'), task_binding=dict(contract_digest=contract),
            published_pr=dict(pr=17, head_sha=self.head),
            pm_assignment=dict(schema_version=1, route='codex', risk='LOW',
                               goal='Update the report', acceptance=['Report is updated']),
            completion=dict(executor_task_id='dev', evidence=dict(common_dir=str(root / '.git'))))
        self.store = SimpleNamespace(root=root / 'tasks', get=lambda _: dict(self.task),
                                     compare_and_update=self.update)
        self.comments = []
        self.calls = []

        def registration(name, common_dir, **kwargs):
            return SimpleNamespace(
                root=str(root / name), common_dir=common_dir, branch='task',
                trusted_agent_id='codex' if name == 'dev' else 'claude-reviewer',
                project_id='sample', llmtool_environment=PROJECT_NO_ENVIRONMENT,
                result_sha=self.head)

        def patch(obj, name, **kwargs):
            return self.enterContext(mock.patch.object(obj, name, **kwargs))

        patch(trust, 'load_trust', return_value=SimpleNamespace(
            project_id='sample', canonical_root=str(root), sha256=self.project.trust_digest))
        patch(task_advance, '_load_project', return_value=self.project)
        patch(task_completion, 'read_d6_registration', side_effect=registration)
        patch(task_completion, 'validate_task_binding')
        self.helper = patch(task_completion, 'collect_git_snapshot', side_effect=AssertionError)
        self.own = patch(task_completion, '_github_get', side_effect=AssertionError)
        self.protected = patch(project_publish, 'read_worktree_status',
                               return_value=project_publish.WorktreeStatus('task', self.head, True))
        self.runner = patch(project_publish, 'project_publish_gh', side_effect=self.github)
        patch(review, '_select_reviewer', return_value='claude-reviewer')
        patch(review, '_refuse_unless_project_allows')
        patch(review, '_policy', return_value=SimpleNamespace(allowed=True))
        patch(review.worker_availability, 'fresh_quota_fail', return_value=False)
        patch(review, '_resolve_github_login', return_value='reviewer')
        patch(review, '_resolve_reviewer_role',
              return_value=dict(config_dir=str(root), source='roles'))
        patch(review, '_review_model', return_value='fixture')
        patch(review, '_review_rules', return_value=('Rules\n', 'a' * 64))
        patch(review, '_security_diff_section', return_value='diff')

    def update(self, task_id, *, expected, **changes):
        self.assertEqual(task_id, self.task_id)
        for key, value in expected.items():
            self.assertEqual(self.task.get(key), value)
        self.task.update(changes)

    def github(self, root, args, *, payload=None):
        self.calls.append(args)
        path, method = args[1], args[3]
        if method == 'POST':
            self.assertEqual(args[4:], ['--input', '-'])
            self.assertEqual(json.loads(payload), {'body': self.text})
            answer = dict(id=7, body=self.text, user=dict(login='reviewer'))
            self.comments.append(answer)
        elif '/comments?' in path:
            answer = self.comments
        elif '/files?' in path:
            answer = [dict(filename='report.txt')]
        else:
            answer = dict(number=17, head=dict(sha=self.head), base=dict(sha='a' * 40))
        return SimpleNamespace(returncode=0, stdout=json.dumps(answer).encode())

    def dispatch(self, number=17):
        return review.dispatch_review(
            store=self.store, task_id=self.task_id, executor_task='dev', pr_number=number,
            create_d6=mock.Mock(), bind_session=mock.Mock(),
            claude_runner=mock.Mock(return_value=dict(
                thread_id='review-session', verdict='PASS', review_text=self.text)))

    def test_dispatch_and_replay_use_only_the_recorded_project_pull(self):
        self.assertEqual(self.dispatch()['verdict_post']['state'], 'POSTED')
        self.assertEqual(self.dispatch()['verdict_post']['state'], 'ALREADY_POSTED')
        prefix = 'repos/example/sample/'
        self.assertEqual({args[1] for args in self.calls}, {
            prefix + 'pulls/17', prefix + 'pulls/17/files?per_page=100',
            prefix + 'issues/17/comments?per_page=100', prefix + 'issues/17/comments'})
        self.assertEqual([args for args in self.calls if args[3] != 'GET'], [
            ['api', prefix + 'issues/17/comments', '--method', 'POST', '--input', '-']])
        self.assertTrue(any(Path(call.args[0].root).name == 'dev'
                            for call in self.protected.call_args_list))
        self.helper.assert_not_called()
        self.own.assert_not_called()

    def test_wrong_pull_and_issue_only_permission_refuse_before_write(self):
        with self.assertRaises(LLMToolError) as caught:
            self.dispatch(18)
        self.assertEqual(caught.exception.review_dispatch_code, 'PROJECT_REVIEW_PR_MISMATCH')
        self.project.permissions.update(pull_request_write=False, issue_write=True)
        with self.assertRaises(LLMToolError) as caught:
            self.dispatch()
        self.assertEqual(caught.exception.review_dispatch_code, 'PROJECT_PERMISSION_DENIED')
        self.assertEqual(self.calls, [])
        self.assertNotIn('review_dispatch_claim', self.task)

    def test_permission_revoked_while_reviewing_prevents_post(self):
        def revoke_on_list(root, args, **kwargs):
            if '/comments?' in args[1]:
                self.project.permissions.update(pull_request_write=False, issue_write=True)
            return self.github(root, args, **kwargs)

        self.runner.side_effect = revoke_on_list
        with self.assertRaises(LLMToolError) as caught:
            self.dispatch()
        self.assertEqual(caught.exception.review_dispatch_code, 'PROJECT_PERMISSION_DENIED')
        self.assertTrue(self.calls)
        self.assertTrue(all(args[3] == 'GET' for args in self.calls))

    def test_protected_executor_snapshot_must_be_clean_at_published_head(self):
        for head, clean, code in (
                (self.head, False, 'REVIEW_PROMPT_EXECUTOR_DIRTY'),
                ('a' * 40, True, 'REVIEW_PROMPT_EXECUTOR_HEAD_MISMATCH')):
            with self.subTest(code=code):
                self.protected.return_value = project_publish.WorktreeStatus('task', head, clean)
                with self.assertRaises(LLMToolError) as caught:
                    self.dispatch()
                self.assertEqual(caught.exception.review_dispatch_code, code)
                self.assertEqual(self.calls, [])
                self.assertNotIn('review_dispatch_claim', self.task)
        self.helper.assert_not_called()
