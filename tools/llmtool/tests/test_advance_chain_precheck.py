"""#1019: task advance applies completion's repair chain check before dispatch.

A repair that recorded no result but moved the Task head used to be refused
only at completion, after EC2 runs and reviews. PUBLISH must also never commit
the uncommitted diff of a latest repair with no recorded result. These tests run
the real advance step, the real chain builder and real Git ancestry reads. The
D6 registration, D6 snapshot, trusted main read, GitHub reads and every dispatch
are injected. The Task store double has no write method, except where a publish
test injects a mock for the PR binding. All values are synthetic.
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


CHAIN_INVALID = 'DEVELOPER_ARTIFACT_CHAIN_INVALID'
ROOT_ID = 'f' * 32
BLOCKED_ID = 'a' * 32
REPAIR_ID = 'b' * 32
CONTINUATION_ID = 'c' * 32
EXECUTOR = 'executor-task'
BRANCH = 'feat/executor'
PR = 7


class _Store:
    """The TaskStore reads this advance path makes; nothing here can write."""

    def __init__(self, *records):
        self.records = {record['task_id']: copy.deepcopy(record) for record in records}

    def get(self, task_id):
        if task_id not in self.records:
            raise LLMToolError('task not found')
        return copy.deepcopy(self.records[task_id])

    def completion_d6_task_ids(self, executor_task_id):
        return sorted(task_id for task_id, record in self.records.items()
                      if type(record.get('completion')) is dict and
                      record['completion'].get('executor_task_id') == executor_task_id)


class AdvanceChainPrecheckTests(unittest.TestCase):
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

        self._patch(task_completion, 'read_d6_registration',
                    side_effect=lambda *args, **kwargs: self._registration())
        self._patch(task_completion, 'collect_git_snapshot',
                    side_effect=lambda *args, **kwargs: SimpleNamespace(
                        head=self.head, clean=self.clean, common_dir=self.common,
                        branch=BRANCH))
        self.main_read = self._patch(task_completion, 'read_authenticated_main_sha',
                                     return_value=self.source_sha)
        self.remote_test = self._patch(task_advance, '_run_remote_test', return_value={})
        self.publish = self._patch(task_advance, '_publish_task',
                                   side_effect=lambda *args, **kwargs: {
                                       'pr': PR, 'head': self.head})
        self.review = Mock(return_value=None)
        self.repair = Mock(return_value=None)

    # -- fixtures ---------------------------------------------------------

    def _patch(self, target, name, **kwargs):
        patcher = patch.object(target, name, **kwargs)
        mocked = patcher.start()
        self.addCleanup(patcher.stop)
        return mocked

    def _git(self, *args):
        return subprocess.check_output(['/usr/bin/git', *args], cwd=self.root,
                                       stderr=subprocess.DEVNULL, text=True).strip()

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
            state='ACTIVE', trusted_agent_id='executor-agent')

    def _artifact(self, start, end):
        return subprocess.check_output(['/usr/bin/git', 'diff', '--binary', start, end],
                                       cwd=self.root, text=True)

    def _responded(self, start, end):
        artifact = self._artifact(start, end)
        return {'provider_profile': 'codex', 'state': 'DEVELOPER_RESPONDED',
                'source_sha': start, 'write_paths': [self.path],
                'read_paths': [self.path], 'artifact': artifact,
                'artifact_sha256': hashlib.sha256(artifact.encode('utf-8')).hexdigest()}

    @staticmethod
    def _blocked(start):
        return {'provider_profile': 'codex', 'state': 'DEVELOPER_OUTCOME_UNKNOWN',
                'error_code': 'CODEX_BLOCKED', 'source_sha': start}

    @staticmethod
    def _repair_record(task_id, developer):
        return {'task_id': task_id, 'developer': developer,
                'completion': {'executor_task_id': EXECUTOR}}

    @staticmethod
    def _claim(attempt, start, repair_id):
        return {'pr': PR, 'family': 'pr-7', 'attempt': attempt, 'state': 'DISPATCHED',
                'head_sha': start, 'repair_task_id': repair_id}

    def _root_record(self, claims=None):
        record = {
            'task_id': ROOT_ID, 'run_id': 'd' * 32,
            'task_binding': {'task_id': ROOT_ID, 'run_id': 'd' * 32,
                             'contract_digest': 'e' * 64},
            'developer': self._responded(self.source_sha, self.original_head),
            'completion': {'executor_task_id': EXECUTOR,
                           'evidence': {'common_dir': self.common}},
        }
        if claims is not None:
            record['review_repair_claims'] = claims
        return record

    def _advance(self, store, **options):
        record = store.records[ROOT_ID]
        record['published_pr'] = {'pr': PR, 'head_sha': self.head}
        before = copy.deepcopy(store.records)

        def github_get(path):
            if path == f'pulls/{PR}':
                return {'number': PR, 'state': 'open', 'merged': False,
                        'head': {'sha': self.head}}
            return None

        result = task_advance.advance(
            task_id=ROOT_ID, store=store, github_get=github_get,
            dispatch_review_call=self.review, repair_review_call=self.repair,
            publish_git_runner=Mock(), publish_gh_runner=Mock(),
            merge_gh_runner=Mock(), **options)
        self.assertEqual(store.records, before)
        return result

    def _blocked_with_commit(self, *, recorded):
        """A blocked repair claimed at the original head left one commit."""
        self.head = self._commit('# commit of a blocked repair\n')
        if recorded:
            self.recorded = self.head
        return _Store(
            self._root_record([self._claim(1, self.original_head, BLOCKED_ID)]),
            self._repair_record(BLOCKED_ID, self._blocked(self.original_head)))

    def _assert_nothing_dispatched(self):
        self.remote_test.assert_not_called()
        self.publish.assert_not_called()
        self.review.assert_not_called()
        self.repair.assert_not_called()

    def _assert_refused(self, result, code=CHAIN_INVALID):
        self.assertEqual((result['step'], result['next'], result['codes']),
                         ('REFUSED', 'REFUSED', [code]))
        self.assertEqual(result['acked'], [])
        self._assert_nothing_dispatched()

    def _assert_remote_test_step(self, result):
        self.assertEqual((result['step'], result['codes']), ('RUN_REMOTE_TEST', []))
        self.remote_test.assert_called_once()
        self.publish.assert_not_called()

    # -- a blocked repair that left a commit ------------------------------

    def test_blocked_repair_with_recorded_commit_refuses_first_call(self):
        store = self._blocked_with_commit(recorded=True)
        self._assert_refused(self._advance(store))

    def test_blocked_repair_with_unrecorded_commit_refuses_before_publish(self):
        store = self._blocked_with_commit(recorded=False)
        self._assert_refused(self._advance(store))

    def test_empty_diff_repair_with_unrecorded_commit_refuses_before_publish(self):
        store = self._blocked_with_commit(recorded=False)
        store.records[BLOCKED_ID]['developer'] = {
            'provider_profile': 'codex', 'state': 'DEVELOPER_RESPONDED',
            'source_sha': self.original_head, 'artifact_format': 'unified_diff',
            'artifact': ''}
        self._assert_refused(self._advance(store))

    def test_blocked_pm_continuation_with_commit_refuses(self):
        self.head = self.recorded = self._commit('# commit of a blocked continuation\n')
        continuation = self._repair_record(CONTINUATION_ID,
                                           self._blocked(self.original_head))
        continuation['continues'] = ROOT_ID
        store = _Store(self._root_record(), continuation)
        self._assert_refused(self._advance(store))

    def test_unreadable_trusted_main_refuses_with_the_completion_code(self):
        store = self._blocked_with_commit(recorded=True)
        error = LLMToolError('synthetic main read failure')
        error.completion_code = 'MAIN_REF_PIN_INVALID'
        self.main_read.side_effect = error
        self._assert_refused(self._advance(store), 'MAIN_REF_PIN_INVALID')

    def test_merge_path_dispatches_no_repair_for_an_invalid_chain(self):
        store = self._blocked_with_commit(recorded=True)
        self._patch(task_advance, '_merge_once', return_value={
            'step': 'MERGE_REFUSED', 'codes': ['MERGE_CHECKS_NOT_GREEN']})
        self._patch(task_advance, '_newest_check_run', return_value={
            'id': 1, 'name': 'synthetic-check', 'conclusion': 'failure'})
        route = self._patch(task_advance, '_route_ci_failure')
        result = self._advance(store, merge=True)
        self.assertEqual((result['step'], result['codes']),
                         ('MERGE_REFUSED', ['MERGE_CHECKS_NOT_GREEN', CHAIN_INVALID]))
        route.assert_not_called()
        self._assert_nothing_dispatched()

    # -- healthy chains proceed unchanged ---------------------------------

    def test_blocked_repair_without_commit_is_skipped(self):
        store = _Store(
            self._root_record([self._claim(1, self.original_head, BLOCKED_ID)]),
            self._repair_record(BLOCKED_ID, self._blocked(self.original_head)))
        self._assert_remote_test_step(self._advance(store))
        self.main_read.assert_not_called()

    def test_blocked_repair_without_commit_before_a_later_repair_is_skipped(self):
        self.head = self.recorded = self._commit('# review repair\n')
        store = _Store(
            self._root_record([self._claim(1, self.original_head, BLOCKED_ID),
                               self._claim(2, self.original_head, REPAIR_ID)]),
            self._repair_record(BLOCKED_ID, self._blocked(self.original_head)),
            self._repair_record(REPAIR_ID,
                                self._responded(self.original_head, self.head)))
        self._assert_remote_test_step(self._advance(store))
        # The earlier claim made the full chain check run, and it passed.
        self.main_read.assert_called_once()

    # -- a recovered (claimed) repair -------------------------------------

    def test_recovered_claim_is_not_judged_as_moving_the_head(self):
        self.head = self.recorded = self._commit('# later head\n')
        claim = dict(self._claim(1, self.original_head, BLOCKED_ID), state='CLAIMED')
        store = _Store(self._root_record([claim]),
                       self._repair_record(BLOCKED_ID, None))
        self._assert_remote_test_step(self._advance(store))
        self.main_read.assert_not_called()

    def test_recovered_claim_after_a_normal_chain_passes_the_full_check(self):
        self.head = self.recorded = self._commit('# review repair\n')
        recovered = dict(self._claim(1, self.head, CONTINUATION_ID),
                         family='pr-7-ec2', state='CLAIMED')
        store = _Store(
            self._root_record([self._claim(1, self.original_head, BLOCKED_ID),
                               self._claim(2, self.original_head, REPAIR_ID),
                               recovered]),
            self._repair_record(BLOCKED_ID, self._blocked(self.original_head)),
            self._repair_record(REPAIR_ID,
                                self._responded(self.original_head, self.head)),
            self._repair_record(CONTINUATION_ID, None))
        self._assert_remote_test_step(self._advance(store))
        self.main_read.assert_called_once()

    def test_recovered_claim_does_not_hide_a_blocked_repair_commit(self):
        store = self._blocked_with_commit(recorded=True)
        recovered = dict(self._claim(1, self.head, CONTINUATION_ID),
                         family='pr-7-ec2', state='CLAIMED')
        store.records[ROOT_ID]['review_repair_claims'].append(recovered)
        store.records[CONTINUATION_ID] = self._repair_record(CONTINUATION_ID, None)
        self._assert_refused(self._advance(store))

    # -- a healthy chain with no moved head -------------------------------

    def test_normal_repair_chain_passes(self):
        self.head = self.recorded = self._commit('# review repair\n')
        store = _Store(
            self._root_record([self._claim(1, self.original_head, REPAIR_ID)]),
            self._repair_record(REPAIR_ID,
                                self._responded(self.original_head, self.head)))
        self._assert_remote_test_step(self._advance(store))
        self.main_read.assert_not_called()

    # -- an uncommitted diff in the D6 ------------------------------------

    def _assert_published(self, store):
        store.record_published_pr = Mock()
        result = self._advance(store)
        self.assertEqual((result['pr'], result['codes']), (PR, []))
        self.publish.assert_called_once()
        store.record_published_pr.assert_called_once_with(ROOT_ID, PR, self.head)
        self.remote_test.assert_not_called()
        self.review.assert_not_called()
        self.repair.assert_not_called()

    def test_dirty_d6_of_a_latest_repair_without_result_is_not_published(self):
        self.clean = False
        start = self.original_head
        developers = {
            'blocked': self._blocked(start),
            'running': {'provider_profile': 'codex', 'state': 'DEVELOPER_DISPATCHING',
                        'source_sha': start},
            'never delegated': None,
            'empty diff': {'provider_profile': 'codex', 'state': 'DEVELOPER_RESPONDED',
                           'source_sha': start, 'artifact_format': 'unified_diff',
                           'artifact': ''},
        }
        for name, developer in developers.items():
            for state in ('DISPATCHED', 'UNKNOWN', 'CLAIMED', 'FAILED'):
                with self.subTest(developer=name, claim=state):
                    claim = dict(self._claim(1, start, BLOCKED_ID), state=state)
                    store = _Store(self._root_record([claim]),
                                   self._repair_record(BLOCKED_ID, developer))
                    self._assert_refused(self._advance(store))
        # The head did not move, so no chain read of main was needed.
        self.main_read.assert_not_called()

    def test_dirty_d6_after_an_earlier_responded_repair_is_not_published(self):
        self.head = self.recorded = self._commit('# review repair\n')
        self.clean = False
        store = _Store(
            self._root_record([self._claim(1, self.original_head, REPAIR_ID),
                               self._claim(2, self.head, BLOCKED_ID)]),
            self._repair_record(REPAIR_ID,
                                self._responded(self.original_head, self.head)),
            self._repair_record(BLOCKED_ID, self._blocked(self.head)))
        self._assert_refused(self._advance(store))

    def test_dirty_d6_of_a_blocked_pm_continuation_is_not_published(self):
        self.clean = False
        continuation = self._repair_record(CONTINUATION_ID,
                                           self._blocked(self.original_head))
        continuation['continues'] = ROOT_ID
        store = _Store(self._root_record(), continuation)
        self._assert_refused(self._advance(store))

    def test_dirty_d6_of_a_latest_responded_repair_is_published(self):
        self.clean = False
        store = _Store(
            self._root_record([self._claim(1, self.original_head, BLOCKED_ID),
                               self._claim(2, self.original_head, REPAIR_ID)]),
            self._repair_record(BLOCKED_ID, self._blocked(self.original_head)),
            # The responded repair's own diff is still uncommitted.
            self._repair_record(REPAIR_ID, dict(
                self._responded(self.source_sha, self.original_head),
                source_sha=self.original_head)))
        self._assert_published(store)

    def test_dirty_d6_without_a_repair_is_published(self):
        self.clean = False
        self._assert_published(_Store(self._root_record()))


if __name__ == '__main__':
    unittest.main()
