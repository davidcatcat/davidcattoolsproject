"""#2793: the worktree of a merged project Task is removed at the Task's end.

GitHub sends no merge event for a Task of a user's project. The second part of
its merge record is the PROJECT_MERGED entry that the merge step itself stores
in ``publish_operations``. The temporary Git repository, the merge event and
the lifecycle script's stand-in, which decides with the script's own
publication rule, are those of the #3989 tests. The entry is written by the
real merge step with a simulated GitHub answer.
"""

import json
import os
from types import SimpleNamespace
import unittest
from unittest import mock

import test_task_end_squash_evidence_3989 as fixture
from llmtool import project_merge_decision, project_publish, task_advance, trust
from llmtool import task_end_worktrees as tew

KEY = 'alpha'
SLUG = 'example/alpha'
OTHER_SLUG = 'example/beta'
STAMP = '2026-12-23T00:00:00Z'
BINDING = {'project_id': KEY, 'trust_binding_sha256': '1' * 64,
           'trust_sha256': '2' * 64}


class ProjectSquashEvidenceTests(unittest.TestCase):
    _event = fixture.SquashEvidenceTests._event
    _script = fixture.SquashEvidenceTests._script
    _end = fixture.SquashEvidenceTests._end
    _assert_kept_without_the_script = (
        fixture.SquashEvidenceTests._assert_kept_without_the_script)
    _assert_evidence_was_handed_over = (
        fixture.SquashEvidenceTests._assert_evidence_was_handed_over)

    def setUp(self):
        fixture.SquashEvidenceTests.setUp(self)
        environment = mock.patch.dict(os.environ, {trust.PROJECT_ENV: KEY})
        environment.start()
        self.addCleanup(environment.stop)
        self._register(project_id=KEY, llmtool_environment='NONE_PROJECT_WORKTREE')
        self.merged = self._merge_step_record()
        self.entry = self.merged['publish_operations'][0]

    def _register(self, **fields):
        path = self.repo / '.git' / tew.REGISTRY_DIR_NAME / (fixture.NAME + '.json')
        path.write_text(json.dumps(dict(
            fields, schema_version=1, task_id=fixture.NAME,
            root_realpath=str(self.root))), encoding='utf-8')

    def _merge_step_record(self):
        """The record of a project Task after the real merge step."""
        record = dict(
            BINDING, task_id=fixture.TASK, record_sha256='3' * 64,
            completion={'executor_task_id': fixture.NAME},
            published_pr={'pr': fixture.PR, 'head_sha': self.pr_head,
                          'recorded_at': STAMP})
        project = SimpleNamespace(
            key=KEY, slug=SLUG, trust_digest='2' * 64, declared_checks=task_advance._declared_checks({'checks': []}),
            ci_trust=None, target_branch='main', permissions={})
        store = SimpleNamespace(compare_and_update=(
            lambda task_id, *, expected, **changes: record.update(changes)))
        # The project's registered settings are readable and name no security file.
        settings = SimpleNamespace(
            project_id=KEY, canonical_root=str(self.repo),
            repository={'slug': SLUG}, security_files=())
        with mock.patch.object(trust, 'load_trust', return_value=settings), \
                mock.patch.object(
                    project_merge_decision, 'decide_project_task_merge',
                    return_value=SimpleNamespace(formal_review_required=False, allowed=True)), \
                mock.patch.object(task_advance, '_d6_snapshot', return_value={
                    'root': str(self.root), 'common_dir': str(self.repo / '.git'),
                    'branch': fixture.BRANCH}), \
                mock.patch.object(task_advance, '_project_target'), \
                mock.patch.object(
                    task_advance._ProjectReview, 'get', side_effect=lambda path: (
                        [{'filename': 'notes.txt'}] if '/files?' in path else
                        {'number': fixture.PR, 'head': {'sha': self.pr_head}})), \
                mock.patch.object(task_advance, '_load_project', return_value=project), \
                mock.patch.object(
                    project_publish, 'read_merged_pull_request',
                    return_value=None), \
                mock.patch.object(
                    project_publish, 'merge_project_pull_request',
                    return_value=SimpleNamespace(
                        number=fixture.PR, head=self.pr_head, commit=self.squash)):
            result = task_advance._advance_project_merge(
                project, dict(record), store, lambda: None, False, None, None, None)
        self.assertEqual((result['step'], result['codes']), ('PROJECT_MERGED', []))
        return record

    def _record(self, **overrides):
        record = dict(self.merged, **overrides)
        return {key: value for key, value in record.items() if value is not None}

    def _entries(self, *changes):
        """``publish_operations`` with one changed copy of the entry per change."""
        return {'publish_operations': [dict(self.entry, **item) for item in changes]}

    def _dispute(self, slug):
        return [{'evidence_ref': 'https://github.com/' + slug +
                                 '/pull/529#issuecomment-1'}]

    def _assert_removed(self, record):
        outcome = self._end(record)
        self.assertEqual((outcome.result, outcome.reason), (tew.DELETED, None))
        self._assert_evidence_was_handed_over()
        self.assertFalse(self.root.exists())

    def test_the_worktree_is_removed_after_a_project_merge(self):
        self.assertNotIn('completion_events', self.merged)
        self._assert_removed(self._record())

    def test_agreeing_repeated_and_unrelated_entries_do_not_hinder_it(self):
        refused = {'outcome': 'PR_HEAD_MISMATCH', 'repository': None, 'pr': None,
                   'observed_head': None}
        self._assert_removed(self._record(
            review_disputes=self._dispute(SLUG), **self._entries(refused, {}, {})))

    def test_a_missing_malformed_or_contradicting_part_keeps_it(self):
        attempt = self.merged['merge_attempt']
        published = self.merged['published_pr']
        other = fixture.OTHER_SHA
        cases = {
            'no entry': {'publish_operations': None},
            'entries are no list': {'publish_operations': {'0': self.entry}},
            'entry is no object': {'publish_operations': [self.entry, 'merged']},
            'entry lacks a field': {'publish_operations': [
                {key: value for key, value in self.entry.items() if key != 'branch'}]},
            'entry has another outcome': self._entries({'outcome': 'PR_CREATED'}),
            'entry of another Task': self._entries({'task_id': 'task-other'}),
            'entry for another PR': self._entries({'pr': fixture.OTHER_PR}),
            'entry PR is no number': self._entries({'pr': str(fixture.PR)}),
            'entry at another head': self._entries({'expected_head': other}),
            'entry without squash commit': self._entries({'observed_head': None}),
            'malformed squash commit': self._entries(
                {'observed_head': self.squash + '\n'}),
            'entry without repository': self._entries({'repository': None}),
            'malformed repository': self._entries({'repository': 'alpha'}),
            'two repositories': self._entries({}, {'repository': OTHER_SLUG}),
            'another entry names another repository': self._entries(
                {}, {'outcome': 'PR_CREATED', 'repository': OTHER_SLUG}),
            'a dispute names another repository': {
                'review_disputes': self._dispute(OTHER_SLUG)},
            'malformed dispute': {'review_disputes': [{}]},
            'two squash commits': self._entries({}, {'observed_head': other}),
            'a second entry for another PR': self._entries({}, {'pr': fixture.OTHER_PR}),
            'merge event with another squash commit': {
                'completion_events': [self._event(squash=other)]},
            'malformed events': {'completion_events': {}},
            'no merge attempt': {'merge_attempt': None, 'completion_events': [
                self._event()]},
            'merge attempt unknown': {
                'merge_attempt': dict(attempt, state='UNKNOWN'),
                'completion_events': [self._event()]},
            'merge attempt for another PR': {
                'merge_attempt': dict(attempt, pr=fixture.OTHER_PR), 'published_pr': None},
            'merge attempt at another head': {
                'merge_attempt': dict(attempt, head_sha=other), 'published_pr': None},
            'published PR is another': {
                'published_pr': dict(published, pr=fixture.OTHER_PR)},
            'published PR is at another head': {
                'published_pr': dict(published, head_sha=other)},
            'incomplete project binding': {'trust_sha256': None},
            'malformed project key': {'project_id': 'Alpha!'},
        }
        for label, overrides in cases.items():
            with self.subTest(case=label):
                self._assert_kept_without_the_script(self._record(**overrides))

    def test_what_a_developer_reports_or_leaves_behind_is_no_evidence(self):
        (self.root / 'claim.json').write_text(json.dumps(self.merged), encoding='utf-8')
        self._assert_kept_without_the_script(self._record(
            publish_operations=None,
            developer={'reported': {'summary': 'merged as ' + self.squash},
                       'publish_operations': [self.entry]}))

    def test_an_entry_never_counts_for_a_task_of_llmtool_itself(self):
        os.environ.pop(trust.PROJECT_ENV)
        self._register()
        own = self._record(**dict.fromkeys(BINDING))
        self._assert_kept_without_the_script(own)
        # The merge event alone decides, even beside a contradicting entry.
        self._assert_removed(dict(
            own, completion_events=[self._event()],
            **self._entries({'observed_head': fixture.OTHER_SHA})))

    def test_it_is_kept_until_the_main_branch_is_fetched(self):
        main = 'refs/remotes/origin/main'
        fixture._git(self.repo, 'update-ref', main, self.base_sha)
        outcome = self._end(self._record())
        self.assertEqual((outcome.result, outcome.reason),
                         (tew.KEPT, 'D6_RETIRE_UNPUBLISHED'))
        self._assert_evidence_was_handed_over()
        self.assertTrue(self.root.is_dir())

        self.commands.clear()
        fixture._git(self.repo, 'update-ref', main, self.squash)
        self._assert_removed(self._record())


if __name__ == '__main__':
    unittest.main()
