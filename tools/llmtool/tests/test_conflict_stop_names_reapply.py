"""Pin the MERGE_PR_CONFLICT reapply message for non-digest conflicts."""

import contextlib
import copy
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from llmtool import formal_review_setting
from llmtool import merge_train_store
from llmtool import pr_conflict
from llmtool import task_advance
from llmtool import task_completion
from llmtool.errors import LLMToolError
from llmtool.task_store import external_action_refusal


TASK = '1' * 32
RUN = '2' * 32
HEAD = 'a' * 40
MAIN_SHA = 'e' * 40
PR_NUMBER = 17


def ready_record():
    claim = {'pr': PR_NUMBER, 'head_sha': HEAD, 'version': 1, 'state': 'COMPLETED',
             'review_result': {'verdict': 'PASS'}}
    event = {'event_id': '4' * 32, 'source': 'REVIEWER', 'source_sha': HEAD,
             'version': 1, 'outcome': 'REVIEW_PASS'}
    return {
        'task_id': TASK,
        'run_id': RUN,
        'record_sha256': 'f' * 64,
        'developer': {'state': 'DEVELOPER_RESPONDED'},
        'completion': {
            'executor_task_id': 'executor-1',
            'state': 'PM_EVIDENCE_READY',
            'evidence': {'result': {'result_head': HEAD},
                         'review_pr_ci': {'stage': 'READY'}},
        },
        'published_pr': {'pr': PR_NUMBER, 'head_sha': HEAD},
        'review_dispatch_claim': [claim],
        'review_repair_claims': [],
        'completion_events': [event],
        'remote_test_outcomes': [{
            'result': 'ADMISSION_DENIED', 'code': 'MODULE_NOT_ADMITTED',
            'executor_task': 'executor-1', 'sha': HEAD, 'modules': [],
        }],
    }


def d6():
    return {
        'root': '/repo/task',
        'common_dir': '/repo/.git',
        'branch': 'feat/task',
        'task_id': 'executor-1',
        'result_head': HEAD,
        'recorded_result_head': HEAD,
        'registered_result_head': HEAD,
        'dirty': False,
        'state': 'CLEAN',
    }


def github_get():
    pr = {
        'number': PR_NUMBER,
        'head': {'sha': HEAD, 'ref': 'feat/task'},
        'base': {'ref': 'main'},
        'state': 'open',
        'merged': False,
        'mergeable': True,
        'mergeable_state': 'dirty',
        'labels': [],
    }
    check = {
        'id': 1,
        'head_sha': HEAD,
        'name': 'check (Linux 3.14)',
        'status': 'completed',
        'conclusion': 'success',
    }

    def get(path):
        if path == f'pulls/{PR_NUMBER}':
            return copy.deepcopy(pr)
        if path == f'pulls/{PR_NUMBER}/files?per_page=100':
            return [{'filename': 'src/module.py'}]
        if path == f'commits/{HEAD}/check-runs?per_page=100':
            return {'total_count': 1, 'check_runs': [copy.deepcopy(check)]}
        if path == 'branches/main':
            return {'commit': {'sha': MAIN_SHA}}
        if path == f'compare/{MAIN_SHA}...{HEAD}':
            return {'status': 'diverged', 'behind_by': 1}
        if path.startswith('issues/'):
            return []
        return []

    return get


class Store:
    def __init__(self, record):
        self.record = copy.deepcopy(record)

    def task_ids(self):
        return [self.record['task_id']]

    def get(self, task_id):
        if task_id != self.record['task_id']:
            raise KeyError(task_id)
        return self.record

    def advance_lease(self, _task_id):
        return contextlib.nullcontext()

    def check_external_action(self, _task_id):
        code = external_action_refusal(self.record)
        if code is not None:
            error = RuntimeError(code)
            error.task_store_error_code = code
            raise error


class ConflictStopReapplyMessageTests(unittest.TestCase):
    def run_step(self, entry, *, merge=False, pr_number=PR_NUMBER, guidance=None,
                 d6_value=None):
        store = Store(ready_record())
        git_calls = []
        gh_calls = []

        def git_runner(_root, args):
            git_calls.append(list(args))
            return type('R', (), {'returncode': 0, 'stdout': b''})()

        def gh_runner(_root, args):
            gh_calls.append(list(args))
            return type('R', (), {'returncode': 0, 'stdout': b''})()

        with patch.object(task_advance, '_d6_snapshot',
                          return_value=d6() if d6_value is None else d6_value), \
                patch.object(task_advance, '_review_outcomes', return_value=[]), \
                patch.object(task_advance, '_guidance_candidate', return_value=guidance), \
                patch.object(merge_train_store, 'find_by_pr', return_value=None), \
                patch.object(formal_review_setting, 'required', return_value=True), \
                redirect_stdout(io.StringIO()):
            result = entry(
                task_id=TASK,
                store=store,
                pr_number=pr_number,
                merge=merge,
                github_get=github_get(),
                publish_git_runner=git_runner,
                publish_gh_runner=gh_runner,
                merge_gh_runner=gh_runner,
            )
        return result, git_calls, gh_calls

    def temp_root(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        return temp.name

    def classified(self, root, entry, *, merge=False, guidance=None, value=(
            ['conflict.py'], ['merged.py'], ['head_only.py'])):
        calls = []

        def classify(given_root, head, main):
            calls.append((given_root, head, main))
            return value

        with patch.object(task_completion, 'read_authenticated_main_sha',
                          return_value=MAIN_SHA), \
                patch.object(task_completion, '_commit_present', return_value=True), \
                patch.object(pr_conflict, 'classify', side_effect=classify):
            answer, git_calls, gh_calls = self.run_step(
                entry, merge=merge, guidance=guidance,
                d6_value=dict(d6(), root=root))
        return answer, git_calls, gh_calls, calls

    def assert_reapply_message(self, message):
        self.assertIsInstance(message, str)
        self.assertEqual(message, task_advance._conflict_reapply_message(TASK, PR_NUMBER))
        self.assertIn(f'PR #{PR_NUMBER}', message)
        self.assertIn(TASK, message)
        self.assertIn('other than the guidance digest file', message)
        self.assertIn('repair or a continuation on the same worktree cannot resolve', message)
        self.assertIn('reapply from current main in a new worktree', message)
        self.assertIn('superseded', message)

    def test_non_digest_conflict_stop_carries_reapply_message_in_advance_and_plan(self):
        real, real_git, real_gh = self.run_step(task_advance.advance)
        planned, plan_git, plan_gh = self.run_step(task_advance.plan_advance)

        for answer in (real, planned):
            self.assertEqual(answer['step'], 'STOPPED')
            self.assertEqual(answer['codes'], ['MERGE_PR_CONFLICT'])
            self.assertEqual(answer['next'], 'STOPPED')
            self.assert_reapply_message(answer.get('message'))
        self.assertIsNone(real['result'])
        self.assertEqual(real_git, [])
        self.assertEqual(real_gh, [])
        self.assertEqual(plan_git, [])
        self.assertEqual(plan_gh, [])

    def test_non_digest_conflict_merge_refusal_carries_reapply_message(self):
        real, real_git, real_gh = self.run_step(task_advance.advance, merge=True)
        planned, plan_git, plan_gh = self.run_step(task_advance.plan_advance, merge=True)

        for answer in (real, planned):
            self.assertEqual(answer['step'], 'MERGE_REFUSED')
            self.assertEqual(answer['codes'], ['MERGE_PR_CONFLICT'])
            self.assertEqual(answer['next'], 'MERGE_REFUSED')
            self.assert_reapply_message(answer.get('message'))
        self.assertIsNone(real['result'])
        self.assertEqual(real_git, [])
        self.assertEqual(real_gh, [])
        self.assertEqual(plan_git, [])
        self.assertEqual(plan_gh, [])

    def test_digest_only_conflict_keeps_exact_answer_on_main(self):
        expected_next = f'llmtool task advance {TASK} --pr {PR_NUMBER}'

        real_unpinned, _, _ = self.run_step(
            task_advance.advance, pr_number=None, guidance=MAIN_SHA)
        plan_unpinned, _, _ = self.run_step(
            task_advance.plan_advance, pr_number=None, guidance=MAIN_SHA)
        for answer in (real_unpinned, plan_unpinned):
            self.assertEqual(answer['step'], 'STOPPED')
            self.assertEqual(answer['codes'], ['MERGE_PR_CONFLICT'])
            self.assertEqual(answer['next'], expected_next)
            self.assertNotIn('message', answer)

        plan_resolve, _, _ = self.run_step(
            task_advance.plan_advance, pr_number=PR_NUMBER, guidance=MAIN_SHA)
        self.assertEqual(plan_resolve, {
            'task_id': TASK,
            'plan': True,
            'advisory': True,
            'step': 'RESOLVE_GUIDANCE',
            'codes': [],
        })

        real_merge, _, _ = self.run_step(
            task_advance.advance, merge=True, guidance=MAIN_SHA)
        plan_merge, _, _ = self.run_step(
            task_advance.plan_advance, merge=True, guidance=MAIN_SHA)
        for answer in (real_merge, plan_merge):
            self.assertEqual(answer['step'], 'MERGE_REFUSED')
            self.assertEqual(answer['codes'], ['MERGE_PR_CONFLICT'])
            self.assertEqual(answer['next'], expected_next)
            self.assertNotIn('message', answer)
            self.assertNotIn('conflict', answer)

    def test_conflict_stop_carries_file_field_in_advance_and_plan(self):
        root = self.temp_root()
        expected = {
            'conflicts': {'count': 1, 'paths': ['conflict.py']},
            'merged': {'count': 1, 'paths': ['merged.py']},
            'head_only': {'count': 1, 'paths': ['head_only.py']},
        }
        for entry in (task_advance.advance, task_advance.plan_advance):
            answer, git_calls, gh_calls, calls = self.classified(root, entry)
            self.assertEqual(answer['conflict'], expected)
            self.assertEqual(calls, [(root, HEAD, MAIN_SHA)])
            self.assertEqual(answer['step'], 'STOPPED')
            self.assertEqual(answer['codes'], ['MERGE_PR_CONFLICT'])
            self.assertEqual(answer['next'], 'STOPPED')
            if entry is task_advance.advance:
                self.assertIsNone(answer['result'])
            else:
                self.assertNotIn('result', answer)
            self.assert_reapply_message(answer.get('message'))
            self.assertEqual((git_calls, gh_calls), ([], []))

    def test_conflict_merge_refusal_carries_file_field_in_advance_and_plan(self):
        root = self.temp_root()
        expected = {
            'conflicts': {'count': 1, 'paths': ['conflict.py']},
            'merged': {'count': 1, 'paths': ['merged.py']},
            'head_only': {'count': 1, 'paths': ['head_only.py']},
        }
        for entry in (task_advance.advance, task_advance.plan_advance):
            answer, git_calls, gh_calls, calls = self.classified(
                root, entry, merge=True)
            self.assertEqual(answer['conflict'], expected)
            self.assertEqual(calls, [(root, HEAD, MAIN_SHA)])
            self.assertEqual(answer['step'], 'MERGE_REFUSED')
            self.assertEqual(answer['codes'], ['MERGE_PR_CONFLICT'])
            self.assertEqual(answer['next'], 'MERGE_REFUSED')
            if entry is task_advance.advance:
                self.assertIsNone(answer['result'])
            else:
                self.assertNotIn('result', answer)
            self.assert_reapply_message(answer.get('message'))
            self.assertEqual((git_calls, gh_calls), ([], []))

    def test_conflict_field_shows_at_most_limit_and_full_counts(self):
        root = self.temp_root()
        limit = task_advance._CONFLICT_PATHS_MAX
        conflicts = [f'conflicts/{index:02}.py' for index in range(limit + 2)]
        merged = [f'merged/{index:02}.py' for index in range(limit + 1)]
        head_only = [f'head-only/{index:02}.py' for index in range(limit + 3)]
        answer, _, _, _ = self.classified(
            root, task_advance.advance, merge=True,
            value=(conflicts, merged, head_only))
        self.assertEqual(answer['conflict'], {
            'conflicts': {'count': len(conflicts), 'paths': conflicts[:limit]},
            'merged': {'count': len(merged), 'paths': merged[:limit]},
            'head_only': {'count': len(head_only), 'paths': head_only[:limit]},
        })
        self.assertGreater(len(conflicts), len(answer['conflict']['conflicts']['paths']))

    def test_classify_refusal_omits_conflict_field_and_keeps_answer(self):
        root = self.temp_root()
        for entry in (task_advance.advance, task_advance.plan_advance):
            for merge in (False, True):
                with patch.object(task_completion, 'read_authenticated_main_sha',
                                  return_value=MAIN_SHA), \
                        patch.object(task_completion, '_commit_present',
                                     return_value=True), \
                        patch.object(pr_conflict, 'classify',
                                     side_effect=LLMToolError('refused')):
                    answer, git_calls, gh_calls = self.run_step(
                        entry, merge=merge, d6_value=dict(d6(), root=root))
                self.assertNotIn('conflict', answer)
                self.assert_reapply_message(answer.get('message'))
                self.assertEqual(answer['step'],
                                 'MERGE_REFUSED' if merge else 'STOPPED')
                self.assertEqual(answer['codes'], ['MERGE_PR_CONFLICT'])
                self.assertEqual(answer['next'],
                                 'MERGE_REFUSED' if merge else 'STOPPED')
                if entry is task_advance.advance:
                    self.assertIsNone(answer['result'])
                else:
                    self.assertNotIn('result', answer)
                self.assertEqual((git_calls, gh_calls), ([], []))

    def test_missing_main_commit_omits_conflict_field_without_fetch(self):
        root = self.temp_root()
        for entry in (task_advance.advance, task_advance.plan_advance):
            for merge in (False, True):
                with patch.object(task_completion, 'read_authenticated_main_sha',
                                  return_value=MAIN_SHA), \
                        patch.object(task_completion, '_commit_present',
                                     return_value=False), \
                        patch.object(pr_conflict, 'classify',
                                     side_effect=AssertionError('classify called')):
                    answer, git_calls, gh_calls = self.run_step(
                        entry, merge=merge, d6_value=dict(d6(), root=root))
                self.assertNotIn('conflict', answer)
                self.assert_reapply_message(answer.get('message'))
                self.assertEqual(answer['step'],
                                 'MERGE_REFUSED' if merge else 'STOPPED')
                self.assertEqual(answer['codes'], ['MERGE_PR_CONFLICT'])
                self.assertEqual((git_calls, gh_calls), ([], []))

    def test_missing_worktree_folder_reads_nothing(self):
        for entry in (task_advance.advance, task_advance.plan_advance):
            for merge in (False, True):
                with patch.object(task_completion, 'read_authenticated_main_sha',
                                  side_effect=AssertionError('main read')), \
                        patch.object(pr_conflict, 'classify',
                                     side_effect=AssertionError('classify called')):
                    answer, git_calls, gh_calls = self.run_step(entry, merge=merge)
                self.assertNotIn('conflict', answer)
                self.assert_reapply_message(answer.get('message'))
                self.assertEqual(answer['codes'], ['MERGE_PR_CONFLICT'])
                self.assertEqual((git_calls, gh_calls), ([], []))

    def test_digest_only_conflict_has_no_conflict_field(self):
        root = self.temp_root()
        for entry in (task_advance.advance, task_advance.plan_advance):
            with patch.object(task_completion, 'read_authenticated_main_sha',
                              side_effect=AssertionError('main read')), \
                    patch.object(pr_conflict, 'classify',
                                 side_effect=AssertionError('classify called')):
                stop, _, _ = self.run_step(
                    entry, pr_number=None, guidance=MAIN_SHA,
                    d6_value=dict(d6(), root=root))
                merge, _, _ = self.run_step(
                    entry, merge=True, guidance=MAIN_SHA,
                    d6_value=dict(d6(), root=root))
            self.assertNotIn('conflict', stop)
            self.assertNotIn('message', stop)
            self.assertEqual(stop['step'], 'STOPPED')
            self.assertNotIn('conflict', merge)
            self.assertNotIn('message', merge)
            self.assertEqual(merge['step'], 'MERGE_REFUSED')


if __name__ == '__main__':
    unittest.main()
