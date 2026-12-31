"""#2793: the security question at the merge of a user's own project.

Made-up projects, the real merge step and the real reading of the Task's
security claims. GitHub is a stand-in below ``project_publish_gh``, so every
read goes through the project's own access; the reader of llmtool's own
repository fails the test. No network and no credential-shaped string.
"""

import json
from types import SimpleNamespace
import unittest
from unittest import mock

from llmtool import (formal_review_setting, own_repository_trust, project_check_store as checks,
                     project_publish, review_result, sensitive_paths, task_advance,
                     task_completion, trust)

import test_project_publish_advance_2793 as base

PR, RUN, CONTRACT = 17, 'c' * 32, 'd' * 64
REQUIRED = 'SECURITY_REVIEW_REQUIRED'
UNKNOWN = 'SECURITY_REVIEW_REQUIRED_UNKNOWN'
# A path of llmtool's own list that is no rule file.
LISTED = 'tools/llmtool/sensitive-paths.json'
RULE_CHANGES = {
    'change': {'filename': 'AGENTS.md', 'status': 'modified'},
    'removal': {'filename': 'CLAUDE.md', 'status': 'removed'},
    'renaming away': {'filename': 'notes.txt', 'status': 'renamed',
                      'previous_filename': '.claude/skills/build/SKILL.md'},
    'renaming to': {'filename': '.claude/skills/build/SKILL.md', 'status': 'renamed',
                    'previous_filename': 'notes.txt'},
}


class _Gate(base._Base):
    """The merge of one made-up project; test_project_security_files_5194 uses it too."""

    def setUp(self):
        super().setUp()
        self.project.permissions = dict(self.project.permissions, merge=True)
        self.enterContext(self.stand_ins())
        self.own = SimpleNamespace(canonical_root=str(self.fx.base / 'llmtool-own'),
                                   repository={'slug': base.OWN_SLUG})
        self.files, self.calls, self.states = [{'filename': 'notes.txt'}], [], []

        def patch(owner, name, **kwargs):
            return self.enterContext(mock.patch.object(owner, name, **kwargs))

        self.review = patch(formal_review_setting, 'required', return_value=False)
        self.settings = SimpleNamespace(
            project_id=base.KEY, canonical_root=str(self.fx.repo),
            repository={'slug': base.SLUG})
        self.load = patch(trust, 'load_trust', return_value=self.settings)
        patch(own_repository_trust, 'load_own_repository_trust', side_effect=lambda: self.own)
        patch(project_publish, 'project_publish_gh', side_effect=self.github)
        patch(task_completion, '_github_get', side_effect=self.fail_if_called('_github_get'))
        self.new_task()
        keys = (base.KEY, base.TASK_ID, self.fx.start, self.project.trust_digest)
        checks.claim_project_check_record(*keys, ['unit'])
        checks.save_project_check_outcome(*keys, 'unit', checks.OUTCOME_PASS)
        checks.save_project_check_decision(*keys, checks.DECISION_PASSED)

    def new_task(self):
        self.record = self.task()
        self.record.update(record_sha256='b' * 64, run_id=RUN,
                           task_binding={'contract_digest': CONTRACT},
                           published_pr={'pr': PR, 'head_sha': self.fx.start})
        self.record['developer']['provider_profile'] = 'claude'
        self.store_double = self.store(self.record)
        self.store_double.compare_and_update = self.update
        self.calls.clear()
        self.states.clear()

    def update(self, _task_id, *, expected, **changes):
        for field, value in expected.items():
            self.assertEqual(self.record.get(field), value)
        self.states.append(changes['merge_attempt']['state'])
        self.record.update(changes)

    def github(self, _root, args, **_kwargs):
        path, method = args[1], args[3]
        self.calls.append((path, method))
        self.assertTrue(path.startswith(f'repos/{base.SLUG}/pulls/{PR}'))
        repo = {'full_name': base.SLUG}
        if method == 'PUT':
            answer = {'merged': True, 'sha': self.fx.main_head}
        elif '/files?' in path:
            answer = self.files
        else:
            answer = {'number': PR, 'state': 'open', 'merged': False,
                      'head': {'repo': repo, 'ref': 'task', 'sha': self.fx.start},
                      'base': {'repo': repo, 'ref': 'main'}}
        return SimpleNamespace(returncode=0, stdout=json.dumps(answer).encode())

    def security_review(self, word='PASS', head=None):
        """A completed security review by another AI than the author."""
        head = head or self.fx.start
        passed = word == 'PASS'
        text = '\n'.join([
            '<!-- activity: type=security_review_verdict actor=Codex target=PM '
            f'status={"PASS" if passed else "FIX"} -->',
            f'Verdict: {word} | Version: v91 | HEAD: {head}',
            *(['SECURITY ACCEPT'] if passed else []),
            f'LLMTOOL-SECURITY-REVIEW-BINDING v1 task={base.TASK_ID} run={RUN} '
            f'contract={CONTRACT} head={head}',
            *([] if passed else ['Finding: F1 [High] AGENTS.md placeholder finding'])])
        self.record['review_dispatch_claim'] = [dict(
            executor_task=base.EXECUTOR, pr=PR, head_sha=head, state='COMPLETED', version=91,
            review_kind='security', updated_at='2026-12-23T00:00:00Z',
            review_result=dict(task_id=base.TASK_ID, run_id=RUN, contract_digest=CONTRACT,
                               head=head, verdict=word, review_text=text))]

    def plan(self):
        return task_advance.plan_advance(task_id=base.TASK_ID, store=self.store_double)

    def step(self):
        result = task_advance.advance(task_id=base.TASK_ID, store=self.store_double,
                                      github_get=self.fail_if_called('github_get'))
        self.assert_nothing_unprotected()
        return result

    def assert_merges(self):
        planned = self.plan()
        self.assertEqual((planned['step'], planned['codes']), ('PROJECT_MERGED', []))
        self.assertEqual(self.states, [])
        result = self.step()
        self.assertEqual((result['step'], result['codes']), ('PROJECT_MERGED', []))
        self.assertEqual(self.states, ['CLAIMED', 'MERGED'])

    def assert_refused(self, code):
        """Plan and real step refuse alike; nothing is claimed or merged."""
        planned, result = self.plan(), self.step()
        self.assertEqual((planned['step'], planned['codes']), ('REFUSED', [code]))
        self.assertEqual((result['step'], result['codes']), ('REFUSED', [code]))
        self.assertEqual(planned.get('message'), result.get('message'))
        self.assertEqual(self.states, [])
        self.assertNotIn('merge_attempt', self.record)
        self.assertEqual({method for _path, method in self.calls}, {'GET'})
        return result


class ProjectSecurityGateTests(_Gate):
    def test_an_ordinary_change_merges_also_without_the_list(self):
        self.files = [{'filename': LISTED}, {'filename': 'docs/AGENTS.md'}]
        for name in ('list present', 'list missing'):
            with self.subTest(name), mock.patch.object(
                    sensitive_paths, '_list_path',
                    return_value=(self.fx.base / 'absent.json' if name == 'list missing'
                                  else sensitive_paths._list_path())):
                self.new_task()
                self.assert_merges()

    def test_a_rule_file_needs_a_pass_at_the_merged_commit(self):
        for name, entry in RULE_CHANGES.items():
            with self.subTest(name):
                self.files = [{'filename': 'notes.txt'}, entry]
                self.new_task()
                message = self.assert_refused(REQUIRED)['message']
                self.assertIn('a rule file is changed', message)
                self.assertIn('or this review was asked for earlier', message)
                self.assertIn("a file that the project's settings name", message)
                self.assertIn('with a version from 91 on', message)
                self.assertIn(
                    f'llmtool task review-dispatch {base.TASK_ID} --executor-task '
                    f'{base.EXECUTOR} --pr {PR} --version 91.', message)
                self.assertIn(f'llmtool task advance {base.TASK_ID} again', message)
                self.security_review('FAIL')
                self.assertEqual((self.plan()['step'], self.states), ('REPAIR_REVIEW', []))
                self.security_review(head=self.fx.main_head)
                self.assert_refused(REQUIRED)
                self.security_review()
                self.assert_merges()

    def test_an_earlier_security_claim_still_asks_for_the_review(self):
        self.security_review(head=self.fx.main_head)
        self.assert_refused(REQUIRED)

    def test_an_unreadable_list_of_changed_files_is_refused(self):
        for files in (None, {}, [{}], ['notes.txt'],
                      [{'filename': 'notes.txt', 'previous_filename': None}]):
            with self.subTest(files=files):
                self.files = files
                self.assert_refused(UNKNOWN)

    def test_a_task_of_llmtool_itself_is_judged_by_the_list(self):
        def required(record):
            return review_result.security_required(
                record, PR, self.fx.start, github_get=task_advance._ProjectReview(
                    self.project, self.record, PR, self.fx.start).get)

        own_task = {key: value for key, value in self.record.items() if key != 'project_id'}
        for path, listed in ((LISTED, True), ('notes.txt', False)):
            with self.subTest(path=path):
                self.files = [{'filename': path}]
                self.assertIs(required(own_task), listed)
        with mock.patch.object(sensitive_paths, '_list_path',
                               return_value=self.fx.base / 'absent.json'):
            self.assertIs(required(own_task), True)
            self.assertIs(required(self.record), False)
        # Also when its repository is registered as a project, and when the
        # answer whose project this is cannot be had.
        self.files = [{'filename': LISTED}]
        self.own.repository['slug'] = base.SLUG
        self.assert_refused(REQUIRED)
        with mock.patch.object(own_repository_trust, 'load_own_repository_trust',
                               side_effect=OSError):
            self.assert_refused(REQUIRED)


if __name__ == '__main__':
    unittest.main()
