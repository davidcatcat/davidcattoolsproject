"""Lineage-wide writer-family tests for #3678 I4.

These tests carry no credential-shaped text; every model name is a plain
public model label and every identifier is synthetic.
"""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llmtool import review_dispatch, review_result, task_completion, task_store
from llmtool.errors import LLMToolError
from llmtool.reviewer_families import head_writer_families, reviewer_allowed_for_families

ROOT_ID = '1' * 32
ROOT_PREV_ID = '2' * 32
PREV_ID = '3' * 32
CURR_ID = '4' * 32
CHILD_ID = '5' * 32
FAIL_ID = '6' * 32
NO_CHANGE_ID = '7' * 32
RUN_ID = 'a' * 32
CONTRACT = 'b' * 64
SHA_0 = 'c' * 40
SHA_1 = 'd' * 40
SHA_2 = 'e' * 40
D6_TASK = 'd6task-lineage-3678'


class _FakeStore:
    def __init__(self, tasks=None):
        self.tasks = {} if tasks is None else dict(tasks)

    def get(self, task_id):
        if task_id not in self.tasks:
            raise KeyError(task_id)
        return self.tasks[task_id]


class _FailingStore(_FakeStore):
    def __init__(self, tasks, failed_task_id):
        super().__init__(tasks)
        self.failed_task_id = failed_task_id

    def get(self, task_id):
        if task_id == self.failed_task_id:
            raise LLMToolError('STORE_UNAVAILABLE')
        return super().get(task_id)


def _completed_task(task_id, developer, *, source_sha=SHA_0, result_head=SHA_1,
                    continues=None, lineage=None):
    dev = dict(developer)
    dev.setdefault('state', 'DEVELOPER_RESPONDED')
    task = {
        'task_id': task_id,
        'run_id': RUN_ID,
        'task_binding': {'contract_digest': CONTRACT},
        'developer': dev,
        'completion': {
            'executor_task_id': D6_TASK,
            'evidence': {
                'source_sha': source_sha,
                'result_head': result_head,
            },
        },
    }
    if continues is not None:
        task['continues'] = continues
    if lineage is not None:
        task['lineage'] = lineage
    return task


def _verdict(task_id, actor, head=SHA_2):
    lines = [
        f'<!-- activity: type=review_verdict actor={actor} target=PM status=PASS -->',
        f'Verdict: PASS | Version: v1 | HEAD: {head}',
        'FORMAL SECURITY/FUNCTIONAL/QA ACCEPT',
        f'LLMTOOL-REVIEW-BINDING v1 task={task_id} run={RUN_ID} contract={CONTRACT} head={head}',
    ]
    stamp = '2026-12-07T01:00:00Z'
    return {'id': 11, 'body': '\n'.join(lines) + '\n', 'created_at': stamp,
            'updated_at': stamp, 'user': {'login': 'shared-agent'}}


class LineageReviewerFamiliesTests(unittest.TestCase):
    def _select(self, task, store, requested=None):
        with mock.patch.object(task_store, 'TaskStore', lambda *_a, **_k: store), \
                mock.patch.object(review_dispatch.worker_dispatch, 'evaluate',
                                  return_value=SimpleNamespace(allowed=True)), \
                mock.patch.object(review_dispatch.repair_policy,
                                  'formal_reviewer_by_author_route',
                                  return_value={'agy': 'codex-reviewer'}), \
                mock.patch.object(review_dispatch, '_formal_reviewer_order',
                                  return_value=None):
            return review_dispatch._select_reviewer(task, requested)

    def _compatible(self, task, store, reviewer):
        with mock.patch.object(task_store, 'TaskStore', lambda *_a, **_k: store):
            return task_completion._review_task_family_compatible(task, reviewer)

    def _verdict_outcome(self, task, store, actor, head=SHA_2):
        with mock.patch.object(task_store, 'TaskStore', lambda *_a, **_k: store):
            verdict = review_result._comment_verdict(
                _verdict(task['task_id'], actor, head=head),
                head=head, version=1, task=task)
        return None if verdict is None else verdict[2]

    def test_continuation_from_claude_to_agy_excludes_claude_at_dispatch_and_completion(self):
        prev = _completed_task(PREV_ID, {'provider_profile': 'claude'})
        curr = _completed_task(
            CURR_ID,
            {'provider_profile': 'agy', 'model': 'gemini-2.5-pro'},
            source_sha=SHA_1,
            result_head=SHA_2,
            continues=PREV_ID,
        )
        store = _FakeStore({PREV_ID: prev, CURR_ID: curr})

        families = head_writer_families(curr, store)
        self.assertEqual(families, frozenset({'claude', 'other'}))

        for refused in ('claude-reviewer', 'agy-reviewer'):
            with self.subTest(refused=refused):
                with self.assertRaises(LLMToolError) as raised:
                    self._select(curr, store, refused)
                self.assertEqual(raised.exception.review_dispatch_code, 'REVIEWER_SAME_FAMILY')
                self.assertFalse(self._compatible(curr, store, refused))

        self.assertEqual(self._select(curr, store, 'codex-reviewer'), 'codex-reviewer')
        self.assertEqual(self._select(curr, store), 'codex-reviewer')
        self.assertTrue(self._compatible(curr, store, 'codex-reviewer'))

        self.assertIsNone(self._verdict_outcome(curr, store, 'Claude'))
        self.assertIsNone(self._verdict_outcome(curr, store, 'AGY'))
        self.assertEqual(self._verdict_outcome(curr, store, 'Codex'), 'REVIEW_PASS')

    def test_split_child_includes_root_chain_families(self):
        root_prev = _completed_task(ROOT_PREV_ID, {'provider_profile': 'claude'})
        root = _completed_task(
            ROOT_ID,
            {'provider_profile': 'opencode'},
            source_sha=SHA_1,
            result_head=SHA_2,
            continues=ROOT_PREV_ID,
            lineage={'kind': 'root', 'lineage_id': ROOT_ID, 'splits': [{'children': [CHILD_ID]}]},
        )
        child = _completed_task(
            CHILD_ID,
            {'provider_profile': 'agy', 'model': 'gpt-6.1-sol'},
            source_sha=SHA_2,
            result_head=SHA_2,
            lineage={'kind': 'child', 'lineage_id': ROOT_ID},
        )
        store = _FakeStore({ROOT_PREV_ID: root_prev, ROOT_ID: root, CHILD_ID: child})

        families = head_writer_families(child, store)
        self.assertEqual(families, frozenset({'claude', 'other', 'codex'}))
        for reviewer in ('claude-reviewer', 'agy-reviewer', 'codex-reviewer'):
            self.assertFalse(reviewer_allowed_for_families(families, reviewer))
            self.assertFalse(self._compatible(child, store, reviewer))

        # Two-family case: claude ROOT -> agy (gemini) split child allows only codex-reviewer.
        claude_root = _completed_task(
            ROOT_ID,
            {'provider_profile': 'claude'},
            lineage={'kind': 'root', 'lineage_id': ROOT_ID, 'splits': [{'children': [CHILD_ID]}]},
        )
        agy_child = _completed_task(
            CHILD_ID,
            {'provider_profile': 'agy', 'model': 'gemini-2.5-pro'},
            source_sha=SHA_1,
            result_head=SHA_2,
            lineage={'kind': 'child', 'lineage_id': ROOT_ID},
        )
        two_family_store = _FakeStore({ROOT_ID: claude_root, CHILD_ID: agy_child})
        self.assertEqual(head_writer_families(agy_child, two_family_store), frozenset({'claude', 'other'}))
        self.assertFalse(self._compatible(agy_child, two_family_store, 'claude-reviewer'))
        self.assertFalse(self._compatible(agy_child, two_family_store, 'agy-reviewer'))
        self.assertTrue(self._compatible(agy_child, two_family_store, 'codex-reviewer'))
        self.assertEqual(self._select(agy_child, two_family_store), 'codex-reviewer')

    def test_earlier_task_with_no_recorded_result_adds_no_family(self):
        start_fail = {
            'task_id': FAIL_ID,
            'developer': {'provider_profile': 'claude', 'state': 'BLOCKED'},
            'completion': None,
        }
        no_change = {
            'task_id': NO_CHANGE_ID,
            'continues': FAIL_ID,
            'developer': {'provider_profile': 'codex', 'state': 'BLOCKED'},
            'completion': {
                'executor_task_id': D6_TASK,
                'evidence': {'source_sha': SHA_0, 'result_head': SHA_0},
            },
        }
        curr = _completed_task(
            CURR_ID,
            {'provider_profile': 'agy', 'model': 'gemini-2.5-pro'},
            source_sha=SHA_0,
            result_head=SHA_1,
            continues=NO_CHANGE_ID,
        )
        store = _FakeStore({FAIL_ID: start_fail, NO_CHANGE_ID: no_change, CURR_ID: curr})

        self.assertEqual(head_writer_families(curr, store), frozenset({'other'}))
        self.assertTrue(self._compatible(curr, store, 'claude-reviewer'))
        self.assertTrue(self._compatible(curr, store, 'codex-reviewer'))
        self.assertEqual(self._select(curr, store, 'claude-reviewer'), 'claude-reviewer')
        self.assertEqual(self._select(curr, store, 'codex-reviewer'), 'codex-reviewer')

    def test_earlier_worktree_result_adds_family(self):
        prev = {
            'task_id': PREV_ID,
            'developer': {'provider_profile': 'claude', 'state': 'DEVELOPER_RESPONDED'},
            'completion': {
                'executor_task_id': D6_TASK,
                'evidence': {
                    'source_sha': SHA_0,
                    'result_head': None,
                    'result_mode': 'UNCOMMITTED_WORKTREE',
                },
            },
        }
        curr = _completed_task(
            CURR_ID,
            {'provider_profile': 'agy', 'model': 'gemini-2.5-pro'},
            continues=PREV_ID,
        )
        store = _FakeStore({PREV_ID: prev, CURR_ID: curr})
        self.assertEqual(head_writer_families(curr, store), frozenset({'claude', 'other'}))

    def test_unreadable_or_unestablished_lineage_task_makes_set_unknown_and_refuses(self):
        curr_cont = _completed_task(
            CURR_ID,
            {'provider_profile': 'agy', 'model': 'gemini-2.5-pro'},
            continues=PREV_ID,
        )
        unreadable_store = _FailingStore({CURR_ID: curr_cont}, PREV_ID)
        self.assertIsNone(head_writer_families(curr_cont, unreadable_store))
        for reviewer in ('claude-reviewer', 'codex-reviewer', 'agy-reviewer'):
            self.assertFalse(self._compatible(curr_cont, unreadable_store, reviewer))
            with self.assertRaises(LLMToolError) as raised:
                self._select(curr_cont, unreadable_store, reviewer)
            self.assertEqual(raised.exception.review_dispatch_code, 'REVIEWER_FAMILY_UNSUPPORTED')

        unestablished_prev = _completed_task(PREV_ID, {'provider_profile': 'agy'})
        unestablished_store = _FakeStore({PREV_ID: unestablished_prev, CURR_ID: curr_cont})
        self.assertIsNone(head_writer_families(curr_cont, unestablished_store))
        for reviewer in ('claude-reviewer', 'codex-reviewer', 'agy-reviewer'):
            self.assertFalse(self._compatible(curr_cont, unestablished_store, reviewer))

        child = _completed_task(
            CHILD_ID,
            {'provider_profile': 'agy', 'model': 'gemini-2.5-pro'},
            lineage={'kind': 'child', 'lineage_id': ROOT_ID},
        )
        unreadable_root_store = _FailingStore({CHILD_ID: child}, ROOT_ID)
        self.assertIsNone(head_writer_families(child, unreadable_root_store))
        self.assertFalse(self._compatible(child, unreadable_root_store, 'codex-reviewer'))

        unestablished_root = _completed_task(
            ROOT_ID,
            {'provider_profile': 'agy'},
            lineage={'kind': 'root', 'lineage_id': ROOT_ID, 'splits': [{'children': [CHILD_ID]}]},
        )
        unestablished_root_store = _FakeStore({ROOT_ID: unestablished_root, CHILD_ID: child})
        self.assertIsNone(head_writer_families(child, unestablished_root_store))
        self.assertFalse(self._compatible(child, unestablished_root_store, 'codex-reviewer'))


if __name__ == '__main__':
    unittest.main()
