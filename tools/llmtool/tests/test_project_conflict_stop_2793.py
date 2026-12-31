"""#2793: a conflicting pull request of a user's own project stops with its own code.

The fixture project and the real ``task advance`` are those of the plain merge
tests. GitHub's answers are stand-ins below ``project_publish._gh_json``, as are
the merge decision for GitHub checks, the user's test host and the Reviewer. No
network and no credential-shaped string is used.
"""

import copy
from types import SimpleNamespace
import unittest
from unittest import mock

from llmtool import formal_review_setting, own_repository_trust, project_check_store as checks
from llmtool import project_merge_decision, project_publish, project_remote_checks
from llmtool import review_dispatch, review_repair, task_advance, trust

import test_project_publish_advance_2793 as base
from test_project_merge_decision_2793 import CI, GITHUB

CONFLICT = 'PROJECT_PULL_REQUEST_CONFLICT'
MISSING = 'REQUIRED_CHECK_MISSING'
LOCAL = {'name': 'unit', 'mode': 'local', 'command': ['make', 'test']}
REMOTE = {'name': 'device', 'mode': 'remote', 'command': ['make', 'device-test']}
READ = mock.call(['api', f'repos/{base.SLUG}/pulls/17', '--method', 'GET'])
MESSAGE = (
    "Pull request #17 conflicts with the project's target branch main. llmtool does not "
    'resolve a conflict. Make a new Task from the present target branch; after that this '
    'pull request can be closed.')


class ProjectConflictStopTests(base._Base):
    def setUp(self):
        super().setUp()
        self.project.permissions = dict(self.project.permissions, merge=True,
                                        pull_request_write=True)
        self.record = self.task()
        self.record.update(record_sha256='b' * 64,
                           published_pr={'pr': 17, 'head_sha': self.fx.start})
        self.store_double = self.store(self.record)
        self.store_double.compare_and_update = self.update
        self.states = []
        self.enterContext(self.stand_ins())
        # The project's registered settings are readable and name no security file.
        self.enterContext(mock.patch.object(trust, 'load_trust', return_value=SimpleNamespace(
            project_id=base.KEY, canonical_root=str(self.fx.repo),
            repository={'slug': base.SLUG}, security_files=())))
        self.enterContext(mock.patch.object(
            own_repository_trust, 'load_own_repository_trust', return_value=SimpleNamespace(
                canonical_root=str(self.fx.base / 'llmtool-own'),
                repository={'slug': base.OWN_SLUG})))

        def patch(owner, name, **kwargs):
            return self.enterContext(mock.patch.object(owner, name, **kwargs))

        self.review = patch(formal_review_setting, 'required', return_value=False)
        self.api = patch(project_publish, '_gh_json')
        patch(task_advance._ProjectReview, 'get', side_effect=lambda path: (
            [{'filename': 'notes.txt'}] if '/files?' in path else
            {'number': 17, 'head': {'sha': self.fx.start}}))
        # What a step would start; the decision stays the real one.
        self.decide = patch(project_merge_decision, 'decide_project_task_merge',
                            wraps=project_merge_decision.decide_project_task_merge)
        self.host = patch(project_remote_checks, 'run_project_remote_checks',
                          return_value=None)
        self.dispatch = patch(review_dispatch, 'dispatch_review',
                              return_value={'state': 'COMPLETED'})
        self.repair = patch(review_repair, 'repair_review')
        self.publish = patch(task_advance, '_publish_task')
        self.started = (self.decide, self.host, self.dispatch, self.repair, self.publish)

    def update(self, _task_id, *, expected, **changes):
        for field, value in expected.items():
            self.assertEqual(self.record.get(field), value)
        self.states.append(changes['merge_attempt']['state'])
        self.record.update(changes)

    def pull(self, sha=None, **changes):
        repo = {'full_name': base.SLUG}
        return 0, dict({'number': 17, 'state': 'open', 'merged': False,
                        'head': {'repo': repo, 'ref': 'task', 'sha': sha or self.fx.start},
                        'base': {'repo': repo, 'ref': 'main'}}, **changes)

    def declared(self, *declared, ci_trust=None):
        self.project.ci_trust = ci_trust
        self.project.declared_checks = task_advance._declared_checks(
            {'checks': list(declared), 'ci_trust': ci_trust})
        self.assertIsNotNone(self.project.declared_checks)

    def passed_local(self):
        self.declared(LOCAL)
        keys = (base.KEY, base.TASK_ID, self.fx.start, self.project.trust_digest)
        checks.claim_project_check_record(*keys, ['unit'])
        checks.save_project_check_outcome(*keys, 'unit', checks.OUTCOME_PASS)
        checks.save_project_check_decision(*keys, checks.DECISION_PASSED)

    def plan(self):
        return task_advance.plan_advance(task_id=base.TASK_ID, store=self.store_double)

    def step(self):
        result = task_advance.advance(task_id=base.TASK_ID, store=self.store_double,
                                      github_get=self.fail_if_called('github_get'))
        self.assert_nothing_unprotected()
        return result

    def assert_conflict(self):
        """Plan and real step stop alike after one read; nothing started or recorded."""
        before = copy.deepcopy(self.record)
        self.api.reset_mock(side_effect=True)
        self.api.return_value = self.pull(mergeable_state='dirty')
        for name, run in (('plan', self.plan), ('advance', self.step)):
            with self.subTest(form=name):
                self.api.reset_mock()
                result = run()
                self.assertEqual((result['step'], result['codes'], result['message']),
                                 ('REFUSED', [CONFLICT], MESSAGE))
                self.assertEqual(self.api.call_args_list, [READ])
        for started in self.started:
            started.assert_not_called()
        self.assertEqual((self.record, self.states), (before, []))

    def merge_answers(self, **changes):
        self.api.side_effect = [self.pull(**changes), self.pull(**changes),
                                (0, {'merged': True, 'sha': self.fx.main_head})]

    def test_github_checks_stop_and_then_ask_for_the_check(self):
        self.declared(GITHUB, ci_trust=CI)
        self.assert_conflict()
        self.decide.side_effect = lambda **_kwargs: mock.Mock(
            allowed=False, formal_review_required=False, code=MISSING)
        self.api.return_value = self.pull(mergeable_state='blocked')
        self.assertEqual(self.step()['codes'], [MISSING])

    def test_remote_checks_stop_before_the_host_is_asked(self):
        self.declared(REMOTE)
        self.assert_conflict()
        self.api.return_value = self.pull(mergeable_state='clean')
        self.step()
        self.host.assert_called_once()

    def test_local_checks_stop_and_merge_after_the_conflict_is_gone(self):
        self.passed_local()
        self.assert_conflict()
        self.merge_answers(mergeable_state='clean')
        self.assertEqual(self.step()['step'], 'PROJECT_MERGED')
        self.assertEqual(self.states, ['CLAIMED', 'MERGED'])

    def test_formal_review_is_not_started_until_the_conflict_is_gone(self):
        self.passed_local()
        self.review.return_value = True
        self.assert_conflict()
        self.api.return_value = self.pull(mergeable_state='clean')
        self.assertEqual(self.step()['step'], 'DISPATCH_REVIEW')
        self.dispatch.assert_called_once()

    def test_every_other_state_goes_on_to_the_merge(self):
        self.passed_local()
        for changes in ({}, *({'mergeable_state': state} for state in (
                None, 'unknown', 'behind', 'blocked', 'unstable'))):
            with self.subTest(changes=changes):
                self.states.clear()
                self.record.pop('merge_attempt', None)
                self.record.pop('publish_operations', None)
                self.api.side_effect = None
                self.api.return_value = self.pull(**changes)
                self.assertEqual((self.plan()['step'], self.states), ('PROJECT_MERGED', []))
                self.merge_answers(**changes)
                self.assertEqual(self.step()['step'], 'PROJECT_MERGED')
                self.assertEqual(self.states, ['CLAIMED', 'MERGED'])

    def test_another_commit_closed_or_merged_keeps_its_answer(self):
        self.passed_local()
        dirty = {'mergeable_state': 'dirty'}
        self.api.return_value = self.pull(self.fx.main_head, **dirty)
        self.assertEqual(self.step()['codes'], ['PROJECT_MERGE_HEAD_MOVED'])
        self.api.return_value = self.pull(state='closed', **dirty)
        self.assertEqual(self.step()['codes'], ['PROJECT_PULL_REQUEST_CLOSED'])
        self.api.return_value = self.pull(state='closed', merged=True,
                                          merge_commit_sha=self.fx.main_head, **dirty)
        self.assertEqual(self.step()['step'], 'PROJECT_MERGE_FOUND')


if __name__ == '__main__':
    unittest.main()
