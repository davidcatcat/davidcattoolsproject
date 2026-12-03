"""#3422: _repair_chain_refusal returns MAIN_PIN_COMMIT_MISSING when main commit is missing.

Covers both real-advance callers (before Developer dispatch and in the merge path
before a Mac CI repair), fail-closed exception handling, healthy/broken chain
preservation, and unchanged plan-mode behaviour. All records are synthetic and
main-commit availability is injected.
"""

import copy
import hashlib
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from llmtool import task_advance, task_completion
from llmtool.errors import LLMToolError


ROOT_ID = 'f' * 32
BLOCKED_ID = 'a' * 32
REPAIR_ID = 'b' * 32
EXECUTOR = 'executor-task'
BRANCH = 'feat/executor'
PR = 7
MISSING_SHA = '0' * 40


class _Store:
    """Minimal read-only TaskStore double for chain precheck tests."""

    def __init__(self, *records):
        self.records = {record['task_id']: copy.deepcopy(record) for record in records}

    def get(self, task_id):
        if task_id not in self.records:
            raise LLMToolError('task not found')
        return copy.deepcopy(self.records[task_id])

    def completion_d6_task_ids(self, executor_task_id):
        return sorted(
            task_id for task_id, record in self.records.items()
            if type(record.get('completion')) is dict and
            record['completion'].get('executor_task_id') == executor_task_id
        )


class MainPinCommitMissingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / 'executor'
        self.root.mkdir(mode=0o700)
        self.common = str(self.root / '.git')
        self.path = 'allowed.py'
        self._git('init', '-b', BRANCH)
        self._git('config', 'user.name', 'Executor')
        self._git('config', 'user.email', 'executor@example.invalid')
        self._git('config', 'commit.gpgsign', 'false')
        self.source_sha = self._commit('# source\n')
        self.original_head = self._commit('# original change\n')
        self.head = self.recorded = self.original_head
        self.clean = True

        self._patch(
            task_completion, 'read_d6_registration',
            side_effect=lambda *args, **kwargs: self._registration(),
        )
        self._patch(
            task_completion, 'collect_git_snapshot',
            side_effect=lambda *args, **kwargs: SimpleNamespace(
                head=self.head, clean=self.clean, common_dir=self.common,
                branch=BRANCH,
            ),
        )
        self.main_read = self._patch(
            task_completion, 'read_authenticated_main_sha',
            return_value=self.source_sha,
        )
        self.ensure_main = self._patch(
            task_completion, 'ensure_main_commit',
            return_value=True,
        )
        self.remote_test = self._patch(task_advance, '_run_remote_test', return_value={})
        self.publish = self._patch(
            task_advance, '_publish_task',
            side_effect=lambda *args, **kwargs: {'pr': PR, 'head': self.head},
        )
        self.review = Mock(return_value=None)
        self.repair = Mock(return_value=None)

    def _patch(self, target, name, **kwargs):
        patcher = patch.object(target, name, **kwargs)
        mocked = patcher.start()
        self.addCleanup(patcher.stop)
        return mocked

    def _git(self, *args):
        return subprocess.check_output(
            ['/usr/bin/git', *args], cwd=self.root,
            stderr=subprocess.DEVNULL, text=True,
        ).strip()

    def _commit(self, text):
        target = self.root / self.path
        with target.open('a') as stream:
            stream.write(text)
        self._git('add', self.path)
        self._git('commit', '-m', 'change')
        return self._git('rev-parse', 'HEAD')

    def _registration(self):
        return SimpleNamespace(
            task_id=EXECUTOR, root=str(self.root), common_dir=self.common,
            branch=BRANCH, source_sha=self.source_sha, result_sha=self.recorded,
            state='ACTIVE', trusted_agent_id='executor-agent',
        )

    def _artifact(self, start, end):
        return subprocess.check_output(
            ['/usr/bin/git', 'diff', '--binary', start, end],
            cwd=self.root, text=True,
        )

    def _responded(self, start, end):
        artifact = self._artifact(start, end)
        return {
            'provider_profile': 'codex', 'state': 'DEVELOPER_RESPONDED',
            'source_sha': start, 'write_paths': [self.path],
            'read_paths': [self.path], 'artifact': artifact,
            'artifact_sha256': hashlib.sha256(artifact.encode('utf-8')).hexdigest(),
        }

    @staticmethod
    def _blocked(start):
        return {
            'provider_profile': 'codex', 'state': 'DEVELOPER_OUTCOME_UNKNOWN',
            'error_code': 'CODEX_BLOCKED', 'source_sha': start,
        }

    @staticmethod
    def _repair_record(task_id, developer):
        return {
            'task_id': task_id, 'developer': developer,
            'completion': {'executor_task_id': EXECUTOR},
        }

    @staticmethod
    def _claim(attempt, start, repair_id):
        return {
            'pr': PR, 'family': 'pr-7', 'attempt': attempt, 'state': 'DISPATCHED',
            'head_sha': start, 'repair_task_id': repair_id,
        }

    def _root_record(self, claims=None):
        record = {
            'task_id': ROOT_ID, 'run_id': 'd' * 32,
            'task_binding': {
                'task_id': ROOT_ID, 'run_id': 'd' * 32,
                'contract_digest': 'e' * 64,
            },
            'developer': self._responded(self.source_sha, self.original_head),
            'completion': {
                'executor_task_id': EXECUTOR,
                'evidence': {'common_dir': self.common},
            },
        }
        if claims is not None:
            record['review_repair_claims'] = claims
        return record

    def _blocked_with_commit(self):
        self.head = self.recorded = self._commit('# commit of a blocked repair\n')
        return _Store(
            self._root_record([self._claim(1, self.original_head, BLOCKED_ID)]),
            self._repair_record(BLOCKED_ID, self._blocked(self.original_head)),
        )

    def _github_get(self, path):
        if path == f'pulls/{PR}':
            return {
                'number': PR, 'state': 'open', 'merged': False,
                'head': {'sha': self.head},
            }
        return None

    def _advance(self, store, **options):
        store.records[ROOT_ID]['published_pr'] = {'pr': PR, 'head_sha': self.head}
        before = copy.deepcopy(store.records)
        result = task_advance.advance(
            task_id=ROOT_ID, store=store, github_get=self._github_get,
            dispatch_review_call=self.review, repair_review_call=self.repair,
            publish_git_runner=Mock(), publish_gh_runner=Mock(),
            merge_gh_runner=Mock(), **options,
        )
        self.assertEqual(store.records, before)
        return result

    def _assert_nothing_dispatched(self):
        self.remote_test.assert_not_called()
        self.publish.assert_not_called()
        self.review.assert_not_called()
        self.repair.assert_not_called()

    def test_real_advance_missing_main_commit_refuses_with_main_pin_commit_missing(self):
        store = self._blocked_with_commit()
        self.main_read.return_value = MISSING_SHA
        self.ensure_main.return_value = False

        result = self._advance(store)

        self.assertEqual(
            (result['step'], result['next'], result['codes'], result['acked']),
            ('REFUSED', 'REFUSED', ['MAIN_PIN_COMMIT_MISSING'], []),
        )
        self.ensure_main.assert_called_once_with(str(self.root), MISSING_SHA)
        self._assert_nothing_dispatched()

    def test_merge_path_missing_main_commit_refuses_mac_ci_repair(self):
        store = self._blocked_with_commit()
        self.main_read.return_value = MISSING_SHA
        self.ensure_main.return_value = False
        self._patch(
            task_advance, '_merge_once',
            return_value={'step': 'MERGE_REFUSED', 'codes': ['MERGE_CHECKS_NOT_GREEN']},
        )
        self._patch(
            task_advance, '_newest_check_run',
            return_value={'id': 1, 'name': 'synthetic-check', 'conclusion': 'failure'},
        )
        route = self._patch(task_advance, '_route_ci_failure')

        result = self._advance(store, merge=True)

        self.assertEqual(
            (result['step'], result['codes']),
            ('MERGE_REFUSED', ['MERGE_CHECKS_NOT_GREEN', 'MAIN_PIN_COMMIT_MISSING']),
        )
        self.ensure_main.assert_called_once_with(str(self.root), MISSING_SHA)
        route.assert_not_called()
        self._assert_nothing_dispatched()

    def test_present_main_commit_with_broken_chain_still_gives_chain_invalid(self):
        store = self._blocked_with_commit()
        self.ensure_main.return_value = True

        result = self._advance(store)

        self.assertEqual(
            (result['step'], result['next'], result['codes'], result['acked']),
            ('REFUSED', 'REFUSED', ['DEVELOPER_ARTIFACT_CHAIN_INVALID'], []),
        )
        self.ensure_main.assert_called_once_with(str(self.root), self.source_sha)
        self._assert_nothing_dispatched()

    def test_present_main_commit_with_clean_chain_still_passes(self):
        self.head = self.recorded = self._commit('# review repair\n')
        store = _Store(
            self._root_record([
                self._claim(1, self.original_head, BLOCKED_ID),
                self._claim(2, self.original_head, REPAIR_ID),
            ]),
            self._repair_record(BLOCKED_ID, self._blocked(self.original_head)),
            self._repair_record(REPAIR_ID, self._responded(self.original_head, self.head)),
        )
        self.ensure_main.return_value = True

        result = self._advance(store)

        self.assertEqual((result['step'], result['codes']), ('RUN_REMOTE_TEST', []))
        self.ensure_main.assert_called_once_with(str(self.root), self.source_sha)
        self.remote_test.assert_called_once()
        self.publish.assert_not_called()

    def test_exception_with_completion_code_returns_that_code(self):
        store = self._blocked_with_commit()
        error = LLMToolError('synthetic completion failure')
        error.completion_code = 'MAIN_REF_PIN_INVALID'
        self.ensure_main.side_effect = error

        result = self._advance(store)

        self.assertEqual(
            (result['step'], result['next'], result['codes'], result['acked']),
            ('REFUSED', 'REFUSED', ['MAIN_REF_PIN_INVALID'], []),
        )
        self._assert_nothing_dispatched()

    def test_unexpected_exception_returns_chain_invalid(self):
        store = self._blocked_with_commit()
        self.ensure_main.side_effect = RuntimeError('unexpected failure')

        result = self._advance(store)

        self.assertEqual(
            (result['step'], result['next'], result['codes'], result['acked']),
            ('REFUSED', 'REFUSED', ['DEVELOPER_ARTIFACT_CHAIN_INVALID'], []),
        )
        self._assert_nothing_dispatched()

    def test_plan_mode_missing_main_commit_returns_plan_requires_git_fetch(self):
        store = self._blocked_with_commit()
        store.records[ROOT_ID]['published_pr'] = {'pr': PR, 'head_sha': self.head}
        self.main_read.return_value = MISSING_SHA
        self.ensure_main.side_effect = AssertionError('plan mode must not call ensure_main_commit')

        def git_runner(root, args):
            return subprocess.run(
                ['/usr/bin/git', *args], cwd=root,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, check=False,
            )

        planned = task_advance.plan_advance(
            task_id=ROOT_ID, store=store, github_get=self._github_get,
            publish_git_runner=git_runner, publish_gh_runner=Mock(),
            merge_gh_runner=Mock(),
        )

        self.assertEqual(
            (planned['step'], planned['codes']),
            ('PLAN_UNKNOWN', ['PLAN_REQUIRES_GIT_FETCH']),
        )


if __name__ == '__main__':
    unittest.main()
