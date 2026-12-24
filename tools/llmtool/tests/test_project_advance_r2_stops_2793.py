"""#2793 R2 stops: publication titles and pending project reviews.

The functions under test are the real ones in task_advance. A project Git
refusal is raised as the real ProjectGitError from the protected runner; a
pending review is read from the real claim shapes. No test uses the network,
credentials, or a real user home.
"""

import copy
import json
import unittest
from unittest import mock

from llmtool import (project_git_runner, project_publish, single_ai_mode,
                     task_advance)
from llmtool.merge_gate_decision import FormalPass

TASK_ID = 'a' * 32
RUN_ID = 'b' * 32
EXECUTOR = 'c' * 32
HEAD = 'd' * 40
CONTRACT = 'e' * 64
PR = 17


class _Store:
    """A Task store double that fails on any claim write."""

    def __init__(self, record):
        self.record = record
        self.writes = []

    def get(self, task_id):
        if task_id != self.record.get('task_id'):
            raise AssertionError('unexpected Task read')
        return self.record

    def compare_and_update(self, *args, **kwargs):
        self.writes.append((args, kwargs))
        raise AssertionError('a pending review changes no claim')


def _task(summary):
    return {
        'task_id': TASK_ID,
        'response': json.dumps({'summary': summary}),
        'pm_assignment': {
            'goal': 'Short goal',
            'acceptance': ['The title is readable'],
        },
    }


class _Project:
    def __init__(self):
        self.key = 'sample-project'
        self.slug = 'example/sample'
        self.permitted = {'pull_request_write': True}


class PublicationTitleTests(unittest.TestCase):
    def title(self, summary):
        title, _ = task_advance._publication_text(_task(summary), EXECUTOR, 'task')
        return title

    def test_cut_at_a_space_has_no_outer_white_space(self):
        title = self.title(('w' * 119) + ' tail')
        self.assertEqual(title, 'w' * 119)
        self.assertTrue(project_publish._title(title))

    def test_cut_inside_a_word_is_unchanged(self):
        title = self.title('w' * 130)
        self.assertEqual(title, 'w' * 120)
        self.assertTrue(project_publish._title(title))

    def test_short_summary_is_unchanged(self):
        title = self.title('  Short   summary  ')
        self.assertEqual(title, 'Short summary')
        self.assertTrue(project_publish._title(title))

    def test_whitespace_summary_uses_a_non_empty_old_title(self):
        title = self.title('   \t\n  ')
        self.assertEqual(title, f'llmtool Task {TASK_ID}')
        self.assertTrue(project_publish._title(title))


class ProjectGitRefusalTests(unittest.TestCase):
    def test_commit_refused_by_project_layer_carries_only_its_code(self):
        def runner(_root, _args):
            raise project_git_runner.ProjectGitError(
                'PROJECT_GIT_SETTING_REFUSED', scope='local', key='core.hookspath',
                refused=(('local', 'core.hookspath'),))

        with self.assertRaises(task_advance._PublishRefusal) as caught:
            task_advance._publish_command(
                runner, '/synthetic/project', ['commit', '-m', 'Title', '-m', 'Task'])

        refusal = caught.exception
        self.assertEqual(refusal.code, 'PUBLISH_COMMAND_FAILED')
        self.assertEqual(refusal.details,
                         {'project_git_code': 'PROJECT_GIT_SETTING_REFUSED'})
        self.assertIsNone(refusal.message)
        result = task_advance._publish_refusal_result(None, TASK_ID, refusal)
        self.assertEqual(result, {
            'task_id': TASK_ID,
            'codes': ['PUBLISH_COMMAND_FAILED'],
            'project_git_code': 'PROJECT_GIT_SETTING_REFUSED',
        })
        for leaked in ('scope', 'key', 'core.hookspath', 'local', 'commit', 'synthetic'):
            self.assertNotIn(leaked, repr(result))


class PendingProjectReviewTests(unittest.TestCase):
    def claim(self, state='UNKNOWN', version=1, **extra):
        claim = {
            'executor_task': EXECUTOR,
            'pr': PR,
            'head_sha': HEAD,
            'version': version,
            'state': state,
            'reviewer_task': 'reviewer-fixture',
        }
        claim.update(extra)
        return claim

    def record(self, claims):
        return {
            'task_id': TASK_ID,
            'run_id': RUN_ID,
            'project_id': 'sample-project',
            'task_binding': {'contract_digest': CONTRACT},
            'developer': {'provider_profile': 'claude'},
            'published_pr': {'pr': PR, 'head_sha': HEAD},
            'completion': {'executor_task_id': EXECUTOR},
            'review_dispatch_claim': claims,
        }

    def review(self, record, *, plan, store=None):
        project = _Project()
        store = _Store(record) if store is None else store

        def fail(*_args, **_kwargs):
            raise AssertionError('a pending review starts nothing')

        step = task_advance._advance_project_review(
            project, record, store, plan, fail, fail)
        return step, store

    def assert_pending(self, record, plan=False):
        before = copy.deepcopy(record)
        step, store = self.review(record, plan=plan)
        self.assertEqual(step[1], None)
        answer = step[0]
        self.assertEqual(answer['step'], 'REFUSED')
        self.assertEqual(answer['codes'], ['PROJECT_REVIEW_PENDING'])
        self.assertIsInstance(answer.get('message'), str)
        self.assertEqual(store.writes, [])
        self.assertEqual(record, before)
        return answer

    def assert_pending_both(self, record, plan=False):
        answer = self.assert_pending(record, plan=plan)
        command = (f'llmtool task review-dispatch {TASK_ID} --executor-task {EXECUTOR} '
                   f'--pr {PR} --version 2')
        self.assertIn('wait while the review program still runs', answer['message'])
        self.assertNotIn('surely no longer runs', answer['message'])
        self.assertIn(command, answer['message'])
        return answer

    def test_live_review_states_wait_and_name_the_command_in_both_forms(self):
        live = (
            ('CLAIMED', {}),
            ('DISPATCHED', {}),
            ('UNKNOWN', {'native_session_id': 'session-fixture'}),
            ('UNKNOWN', {'bind_failure_reason': 'REVIEWER_SESSION_BIND_FAILED'}),
        )
        for state, extra in live:
            with self.subTest(state=state, extra=extra):
                record = self.record([self.claim(state, **extra)])
                real = self.assert_pending_both(record, plan=False)
                planned = self.assert_pending_both(record, plan=True)
                self.assertEqual(planned, real)

    def test_ended_unfinished_review_wait_advice_and_exact_next_command(self):
        cases = (
            ('UNKNOWN without session key', self.claim('UNKNOWN')),
            ('UNKNOWN with null session', self.claim('UNKNOWN', native_session_id=None)),
            ('UNKNOWN with failure reason',
             self.claim('UNKNOWN', failure_reason='OUTPUT_UNREADABLE')),
        )
        for label, claim in cases:
            with self.subTest(label):
                record = self.record([claim])
                real = self.assert_pending_both(record, plan=False)
                planned = self.assert_pending_both(record, plan=True)
                self.assertEqual(planned, real)

    def test_next_formal_version_counts_every_claim_on_the_pull_request(self):
        record = self.record([
            self.claim('UNKNOWN', version=2),
            self.claim('COMPLETED', version=5, head_sha='f' * 40),
        ])
        record['review_dispatch_claim'][1]['review_result'] = {'verdict': 'FAIL'}
        answer = self.assert_pending(record, plan=False)
        self.assertIn('--version 6', answer['message'])

    def test_no_free_formal_version_gives_no_command(self):
        record = self.record([self.claim('UNKNOWN', version=90)])
        real = self.assert_pending(record, plan=False)
        planned = self.assert_pending(record, plan=True)
        self.assertEqual(planned, real)
        self.assertNotIn('llmtool task review-dispatch', real['message'])
        self.assertNotIn('--executor-task', real['message'])
        self.assertNotIn('--version', real['message'])
        self.assertNotIn('review-dispatch', real['message'])
        self.assertNotIn('llmtool task', real['message'])
        self.assertIn('wait while the review program still runs', real['message'])
        self.assertIn('No formal review version is free', real['message'])
        self.assertIn('no further review of this pull request can be started',
                      real['message'])
        self.assertIn('new Task', real['message'])

    def test_finished_newer_version_after_unfinished_older_one_goes_on(self):
        text = (
            f'<!-- activity: type=review_verdict actor=Codex target=PM status=PASS -->\n'
            f'Verdict: PASS | Version: v2 | HEAD: {HEAD}\n'
            'FORMAL SECURITY/FUNCTIONAL/QA ACCEPT\n'
            f'LLMTOOL-REVIEW-BINDING v1 task={TASK_ID} run={RUN_ID} '
            f'contract={CONTRACT} head={HEAD}'
        )
        completed = self.claim(
            'COMPLETED', version=2, updated_at='2026-12-24T00:00:00Z',
            review_result={
                'task_id': TASK_ID,
                'run_id': RUN_ID,
                'contract_digest': CONTRACT,
                'head': HEAD,
                'verdict': 'PASS',
                'review_text': text,
            })
        record = self.record([self.claim('CLAIMED', version=1), completed])
        with mock.patch.object(single_ai_mode, 'enabled', return_value=False), \
                mock.patch.object(task_advance, '_verified_posted_verdict_id',
                                  return_value=7):
            step, store = self.review(record, plan=False)
        self.assertEqual(step, (None, FormalPass(passed=True, head=HEAD)))
        self.assertEqual(store.writes, [])


if __name__ == '__main__':
    unittest.main()
