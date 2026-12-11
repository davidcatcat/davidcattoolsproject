"""Issue #3989: end-of-Task cleanup hands the lifecycle script squash evidence.

Each test builds a temporary Git repository with one Task worktree whose
commit no other ref holds, and a squash commit on ``origin/main``.  The Task
record is synthetic and the check for running processes is replaced.  The
lifecycle script is not started: its process is replaced by a stand-in that
parses the same arguments and decides with the script's own publication rule.
No network and no credential-shaped string is used.
"""

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

_LLMTOOL_ROOT = Path(__file__).resolve().parent.parent
if str(_LLMTOOL_ROOT) not in sys.path:
    sys.path.insert(0, str(_LLMTOOL_ROOT))

from llmtool import github_events
from llmtool import task_end_worktrees as tew

_SCRIPT = _LLMTOOL_ROOT / 'scripts' / tew.LIFECYCLE_SCRIPT
_SPEC = importlib.util.spec_from_file_location('d6_lifecycle_3989', _SCRIPT)
lifecycle = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(lifecycle)

TASK = 'task-root'
NAME = 'wt-dev'
BRANCH = 'feat/wt-dev'
PR = 529
OTHER_PR = 530
OTHER_SHA = 'a' * 40
_REAL_RUN = subprocess.run


def _git(cwd, *args):
    env = {'PATH': '/usr/bin:/bin', 'HOME': str(cwd), 'LC_ALL': 'C',
           'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull}
    return _REAL_RUN(
        ['/usr/bin/git', '-c', 'user.name=Test',
         '-c', 'user.email=test@example.invalid',
         '-c', 'commit.gpgsign=false', *args],
        cwd=str(cwd), env=env, stdin=subprocess.DEVNULL, check=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True).stdout.strip()


def _commit(cwd, filename, text):
    (Path(cwd) / filename).write_text(text, encoding='utf-8')
    _git(cwd, 'add', filename)
    _git(cwd, 'commit', '-q', '-m', text)
    return _git(cwd, 'rev-parse', 'HEAD')


class SquashEvidenceTests(unittest.TestCase):
    def setUp(self):
        top = tempfile.TemporaryDirectory()
        self.addCleanup(top.cleanup)
        base = Path(os.path.realpath(top.name))
        self.repo = base / 'repo'
        self.repo.mkdir()
        self.tasks = base / 'tasks'
        self.tasks.mkdir(mode=0o700)
        self.root = self.tasks / NAME
        _git(self.repo, 'init', '-q')
        _git(self.repo, 'symbolic-ref', 'HEAD', 'refs/heads/main')
        self.base_sha = _commit(self.repo, 'base.txt', 'base')
        _git(self.repo, 'worktree', 'add', '-q', '-b', BRANCH, str(self.root),
             self.base_sha)
        self.pr_head = _commit(self.root, 'work.txt', 'work')
        self.squash = _commit(self.repo, 'work.txt', 'work (squashed)')
        _git(self.repo, 'update-ref', 'refs/remotes/origin/main', self.squash)

        registry = self.repo / '.git' / tew.REGISTRY_DIR_NAME
        registry.mkdir(mode=0o700)
        entry = registry / (NAME + '.json')
        entry.write_text(json.dumps({
            'schema_version': 1, 'task_id': NAME,
            'root_realpath': str(self.root)}), encoding='utf-8')
        os.chmod(entry, 0o600)
        self.commands = []

    def _event(self, *, pr=PR, squash=None, **overrides):
        """A merge event made by ``github_events`` itself, then overridden.

        Only the store is a stand-in; it joins the fields as the Task store
        does.
        """
        squash = self.squash if squash is None else squash

        def record_completion_event(task_id, *, github_metadata, **fields):
            return {'event': dict(fields, task_id=task_id, **github_metadata)}

        task = {'task_id': TASK, 'run_id': '1' * 32}
        store = SimpleNamespace(
            get=lambda task_id: task,
            record_completion_event=record_completion_event)
        event_id = hashlib.sha256(
            f'GITHUB\0merge\0{pr}\0{squash}'.encode()).hexdigest()[:32]
        event = github_events._record(
            store, task, f'github-session-{pr}', event_id, pr, None,
            'merge', 'MERGED', squash)
        event.update(overrides)
        return event

    def _attempt(self, **overrides):
        attempt = {'pr': PR, 'head_sha': self.pr_head, 'state': 'MERGED',
                   'claimed_at': '2026-12-11T00:00:00Z'}
        attempt.update(overrides)
        return attempt

    def _record(self, **overrides):
        record = {'task_id': TASK, 'completion': {'executor_task_id': NAME},
                  'completion_events': [self._event()],
                  'merge_attempt': self._attempt()}
        record.update(overrides)
        return {key: value for key, value in record.items() if value is not None}

    def _script(self, command, **kwargs):
        """The lifecycle script's stand-in; every other command is real."""
        if '--retire-task-id' not in command:
            return _REAL_RUN(command, **kwargs)
        self.commands.append(list(command))
        evidence = lifecycle._parse_squash_evidence(
            [command[index + 1] for index, word in enumerate(command)
             if word == '--squash-evidence'])
        rule = lifecycle._publication(
            self.root, BRANCH, _git(self.root, 'rev-parse', 'HEAD'),
            evidence.get(NAME))
        if rule is None:
            answer = {'task_id': NAME, 'result': 'BLOCKED',
                      'reasons': ['D6_RETIRE_UNPUBLISHED']}
        else:
            _git(self.repo, 'worktree', 'remove', str(self.root))
            answer = {'task_id': NAME, 'result': 'REMOVED',
                      'publication': rule}
        return SimpleNamespace(returncode=0, stdout=json.dumps(answer) + '\n',
                               stderr='')

    def _end(self, record):
        store = SimpleNamespace(task_ids=lambda: [TASK],
                                get=lambda task_id: record)
        with patch.object(tew, '_process_uses', return_value=False), \
                patch.object(tew, 'locate_resource', return_value=_SCRIPT), \
                patch.object(tew.subprocess, 'run', side_effect=self._script):
            environment = tew.default_environment(
                self.repo, self.tasks, store=store)
            result = tew.end_task_worktrees(record, environment)
        self.assertEqual(len(result.outcomes), 1)
        return result.outcomes[0]

    def _assert_kept_without_the_script(self, record):
        outcome = self._end(record)
        self.assertEqual((outcome.result, outcome.reason),
                         (tew.KEPT, tew.REASON_UNIQUE_COMMITS))
        self.assertEqual(self.commands, [])
        self.assertTrue(self.root.is_dir())

    def _assert_evidence_was_handed_over(self):
        self.assertEqual(len(self.commands), 1)
        command = self.commands[0]
        self.assertEqual(command[command.index('--squash-evidence') + 1],
                         NAME + '=' + self.pr_head + ':' + self.squash)

    def test_a_worktree_at_the_recorded_pr_head_is_removed(self):
        outcome = self._end(self._record())
        self.assertEqual(outcome.result, tew.DELETED)
        self._assert_evidence_was_handed_over()
        self.assertFalse(self.root.exists())

    def test_a_head_other_than_the_recorded_one_is_kept_despite_forged_state(self):
        for label, parent in (('one-more', self.pr_head),
                              ('another', self.base_sha)):
            with self.subTest(head=label):
                _git(self.root, 'reset', '-q', '--hard', parent)
                # Everything a Developer can write says this HEAD was merged:
                # a committed file and message, a tag, and the reported result.
                (self.root / 'claim.json').write_text(json.dumps(
                    {'merge_attempt': self._attempt(), 'round': label}),
                    encoding='utf-8')
                _git(self.root, 'add', 'claim.json')
                _git(self.root, 'commit', '-q', '-m',
                     'merged as ' + self.squash + ' from ' + self.pr_head)
                head = _git(self.root, 'rev-parse', 'HEAD')
                _git(self.root, 'tag', 'merged-' + label)
                self._assert_kept_without_the_script(self._record(
                    developer={'claude_result': {'head_sha': head},
                               'reported': {'summary': 'merged ' + head}}))

    def test_a_missing_incomplete_or_malformed_merge_record_keeps_it(self):
        cases = {
            'no merge attempt': {'merge_attempt': None},
            'merge only claimed': {'merge_attempt': self._attempt(state='CLAIMED')},
            'malformed head': {'merge_attempt': self._attempt(
                head_sha=self.pr_head[:12])},
            'no merge event': {'completion_events': None},
            'no squash commit': {'completion_events': [
                self._event(merge_sha=None)]},
            'malformed squash commit': {'completion_events': [
                self._event(squash=self.squash + '\n')]},
            'event that contradicts itself': {'completion_events': [
                self._event(source_sha=OTHER_SHA)]},
            'event for another PR': {'completion_events': [
                self._event(pr=OTHER_PR)]},
            'published PR is another': {'published_pr': {
                'pr': OTHER_PR, 'head_sha': self.pr_head,
                'recorded_at': '2026-12-11T00:00:00Z'}},
            'published PR is at another head': {'published_pr': {
                'pr': PR, 'head_sha': OTHER_SHA,
                'recorded_at': '2026-12-11T00:00:00Z'}},
            'two squash commits': {'completion_events': [
                self._event(), self._event(squash=OTHER_SHA)]},
            'work merged by another Task': {
                'merge_attempt': None, 'completion_events': None,
                'merged_into': {'task_id': '1' * 32, 'pr': PR}},
            'abandoned': {'abandonment': {'reason': 'synthetic'}},
        }
        for label, overrides in cases.items():
            with self.subTest(case=label):
                self._assert_kept_without_the_script(self._record(**overrides))

    def test_a_refusal_by_the_script_keeps_it_with_the_scripts_reason(self):
        _git(self.repo, 'update-ref', 'refs/remotes/origin/main', self.base_sha)
        outcome = self._end(self._record())
        self.assertEqual((outcome.result, outcome.reason),
                         (tew.KEPT, 'D6_RETIRE_UNPUBLISHED'))
        self._assert_evidence_was_handed_over()
        self.assertTrue(self.root.is_dir())


if __name__ == '__main__':
    unittest.main()
