"""Issue #3989: the advance that merges a PR also removes the Task's worktree.

Each test runs the real ``task_advance.advance(merge=True)``: the merge step,
the recording of the merge event and the end-of-Task cleanup in their own
order, over a real Task store and a temporary Git repository.  GitHub, the
review evidence, the process check and the lifecycle script's process are
stand-ins.  No network and no credential-shaped string is used.
"""

import contextlib
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

_TESTS = Path(__file__).resolve().parent
for _entry in (str(_TESTS.parent), str(_TESTS)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import test_task_end_squash_evidence_3989 as fixture
from llmtool import github_events, task_advance, task_submission_cli
from llmtool import task_end_worktrees as tew
from llmtool.task_store import TaskStore, new_id

NAME = fixture.NAME
BRANCH = fixture.BRANCH
PR = 17
PM = 'pm-merge-order-test'
_git = fixture._git


class _ReviewedStore:
    """The real Task store; only the PASS review evidence is held in memory."""

    def __init__(self, real, completion, head):
        self._real = real
        self._completion = completion
        self._head = head

    def get(self, task_id):
        record = self._real.get(task_id)
        reviewer = {'source': 'REVIEWER', 'source_sha': self._head,
                    'version': 1, 'outcome': 'REVIEW_PASS'}
        return dict(
            record, completion=self._completion, review_repair_claims=[],
            review_dispatch_claim=[
                {'pr': PR, 'head_sha': self._head, 'version': 1,
                 'state': 'COMPLETED', 'review_result': {'verdict': 'PASS'}}],
            completion_events=[reviewer] + record.get('completion_events', []))

    def __getattr__(self, name):
        return getattr(self._real, name)


class _Case:
    """One Task with an open PR whose head is the HEAD of its worktree."""

    def __init__(self, base, after_merge=None):
        # What GitHub answers for the PR once merged; None is the honest answer.
        self.after_merge = after_merge
        self.repo = base / 'repo'
        self.repo.mkdir()
        self.root = base / 'trees' / NAME
        self.root.parent.mkdir(mode=0o700)
        _git(self.repo, 'init', '-q')
        _git(self.repo, 'symbolic-ref', 'HEAD', 'refs/heads/main')
        self.main = fixture._commit(self.repo, 'base.txt', 'base')
        _git(self.repo, 'worktree', 'add', '-q', '-b', BRANCH, str(self.root),
             self.main)
        self.head = fixture._commit(self.root, 'work.txt', 'work')
        self.squash = None
        registry = self.repo / '.git' / tew.REGISTRY_DIR_NAME
        registry.mkdir(mode=0o700)
        entry = registry / (NAME + '.json')
        entry.write_text(json.dumps({
            'schema_version': 1, 'task_id': NAME,
            'root_realpath': str(self.root)}), encoding='utf-8')
        os.chmod(entry, 0o600)

        self.store = TaskStore(base / 'tasks')
        request = 'Bounded merge order test Task.'
        task = task_submission_cli._record(
            new_id(), new_id(), PM, 'pm-profile', request, state='PM_RESPONDED',
            provider_type='openai-compatible', model='pm-model',
            backend='NO_NATIVE_SESSION_ID_EXPOSED',
            request_sha=hashlib.sha256(request.encode()).hexdigest())
        task.update(pm_route_binding={'type': 'openai-compatible',
                                      'model': 'pm-model', 'base_url': None},
                    response='PM reply.')
        self.store.create(task)
        self.task_id = task['task_id']
        common_dir = str(self.repo / '.git')
        self.reviewed = _ReviewedStore(self.store, {
            'executor_task_id': NAME, 'state': 'PM_EVIDENCE_READY',
            'evidence': {'common_dir': common_dir, 'review_pr_ci': {},
                         'result': {'result_head': self.head}}}, self.head)
        self.d6 = {'root': str(self.root), 'task_id': NAME,
                   'common_dir': common_dir, 'result_head': self.head,
                   'recorded_result_head': self.head,
                   'registered_result_head': self.head, 'dirty': False}
        self.merges = 0
        self.reads_after_merge = 0

    def pull(self):
        if self.squash is None:
            return {'number': PR, 'head': {'sha': self.head}, 'state': 'open',
                    'merged': False, 'mergeable': True,
                    'mergeable_state': 'clean', 'labels': [{'name': 'mac-ci'}]}
        return {'number': PR, 'head': {'sha': self.head}, 'state': 'closed',
                'merged': True, 'mergeable': None,
                'merge_commit_sha': self.squash}

    def github_get(self, path):
        if path == f'pulls/{PR}':
            if self.squash is not None:
                self.reads_after_merge += 1
                if self.after_merge is not None:
                    return self.after_merge(self.pull())
            return self.pull()
        if path == 'branches/main':
            return {'commit': {'sha': self.main}}
        if path.startswith('compare/'):
            return {'status': 'ahead'}
        if path.startswith('commits/'):
            return {'total_count': 2, 'check_runs': [
                {'head_sha': self.head, 'name': name, 'status': 'completed',
                 'conclusion': 'success'}
                for name in ('check (Linux 3.14)', 'check (macOS 3.13)')]}
        if path.endswith('/files?per_page=100'):
            return [{'filename': 'tools/llmtool/llmtool/module.py'}]
        return []

    def gh(self, _root, args):
        if list(args[:2]) == ['pr', 'merge']:
            self.merges += 1
            self.squash = fixture._commit(self.repo, 'work.txt', 'work (squashed)')
            _git(self.repo, 'update-ref', 'refs/remotes/origin/main', self.squash)
        return SimpleNamespace(returncode=0, stdout='', stderr='')

    def script(self, command, **kwargs):
        """The lifecycle script's stand-in; every other command is real."""
        if '--retire-task-id' not in command:
            return fixture._REAL_RUN(command, **kwargs)
        evidence = fixture.lifecycle._parse_squash_evidence(
            [command[index + 1] for index, word in enumerate(command)
             if word == '--squash-evidence'])
        rule = fixture.lifecycle._publication(
            self.root, BRANCH, _git(self.root, 'rev-parse', 'HEAD'),
            evidence.get(NAME))
        if rule is None:
            answer = {'task_id': NAME, 'result': 'BLOCKED',
                      'reasons': ['D6_RETIRE_UNPUBLISHED']}
        else:
            _git(self.repo, 'worktree', 'remove', str(self.root))
            answer = {'task_id': NAME, 'result': 'REMOVED'}
        return SimpleNamespace(returncode=0, stdout=json.dumps(answer) + '\n',
                               stderr='')

    def advance(self, merge):
        with contextlib.ExitStack() as stack:
            for target, name, options in (
                    (task_advance, '_d6_snapshot', {'return_value': self.d6}),
                    (task_advance, '_review_outcomes', {'return_value': []}),
                    (task_advance, '_fast_forward_installed_checkout',
                     {'return_value': None}),
                    (tew, '_process_uses', {'return_value': False}),
                    (tew, 'locate_resource', {'return_value': fixture._SCRIPT}),
                    (tew.subprocess, 'run', {'side_effect': self.script})):
                stack.enter_context(patch.object(target, name, **options))
            return task_advance.advance(
                task_id=self.task_id, store=self.reviewed, pr_number=PR,
                merge=merge, github_get=self.github_get,
                merge_gh_runner=self.gh)

    def merge_events(self):
        return [event for event in
                self.store.get(self.task_id).get('completion_events', [])
                if event.get('marker_type') == 'merge']


class MergeOrderTests(unittest.TestCase):
    def _case(self, after_merge=None):
        top = tempfile.TemporaryDirectory()
        self.addCleanup(top.cleanup)
        return _Case(Path(os.path.realpath(top.name)), after_merge)

    def test_the_merging_advance_removes_the_worktree(self):
        case = self._case()
        self.assertEqual(case.merge_events(), [])
        result = case.advance(merge=True)
        self.assertEqual(result['step'], 'MERGED', result)
        self.assertEqual([event['merge_sha'] for event in case.merge_events()],
                         [case.squash])
        self.assertEqual(result['worktrees']['deleted'], [NAME], result)
        self.assertFalse(case.root.exists())
        self.assertEqual(case.merges, 1)

    def test_an_unreadable_squash_commit_keeps_the_worktree_and_the_merge(self):
        def fails(_pull):
            raise RuntimeError('synthetic read failure')

        answers = {
            'read fails': fails,
            'no squash commit': lambda pull: dict(pull, merge_commit_sha=None),
            'not reported merged': lambda pull: dict(pull, merged=False),
            'another head': lambda pull: dict(pull, head={'sha': 'a' * 40}),
        }
        for label, answer in answers.items():
            with self.subTest(case=label):
                case = self._case(answer)
                result = case.advance(merge=True)
                self.assertEqual((result['step'], result['codes']),
                                 ('MERGED', []))
                self.assertEqual(
                    [(item['name'], item['reason'])
                     for item in result['worktrees']['kept']],
                    [(NAME, tew.REASON_UNIQUE_COMMITS)])
                self.assertTrue(case.root.is_dir())
                self.assertEqual(case.merge_events(), [])
                self.assertEqual((case.merges, case.reads_after_merge), (1, 1))
                self.assertEqual(
                    case.store.get(case.task_id)['merge_attempt']['state'],
                    'MERGED')

    def test_a_later_advance_or_poll_records_no_second_merge_event(self):
        case = self._case()
        case.advance(merge=True)
        first = [event['event_id'] for event in case.merge_events()]
        self.assertEqual(len(first), 1)
        later = case.advance(merge=False)
        self.assertEqual(later['step'], 'CLOSED', later)
        polled = github_events.poll(case.reviewed, PM, [PR],
                                    github_get=case.github_get)
        self.assertEqual([event['event_id'] for event in polled['events']], first)
        self.assertEqual([event['event_id'] for event in case.merge_events()],
                         first)
        self.assertEqual(case.merges, 1)


if __name__ == '__main__':
    unittest.main()
