"""Task completion, Reviewer selection and verdict reading adopt HF-1a (#3678 HF-1b).

These tests carry no credential-shaped text; every model name is a plain
public model label and every identifier is synthetic. The handoff is checked
by the real HF-1a verification; only its D6 registry read and audit binding
lookups are replaced, as in tests/test_reviewer_families_3678.py.
"""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llmtool import (direct_reassignment, review_dispatch, review_result,
                     task_completion, task_store, worker_dispatch)
from llmtool.errors import LLMToolError

TASK, RUN, CONTRACT = 'a' * 32, 'b' * 32, 'd' * 64
HEAD = 'c' * 40
ASSIGNMENT = 'e' * 32
OLD_ASSIGNMENT = 'f' * 32
EXECUTOR_TASK = 'd6task-3678b'
SESSION = 'sess-3678b'
COMMON_DIR = '/synthetic/common-3678b'
ROOT_DIR = '/synthetic/root-3678b'
BRANCH = 'feature-3678b'
REPAIR = 'repair-3678b'


class _FakeStore:
    def __init__(self, tasks):
        self.tasks = tasks

    def get(self, task_id):
        if task_id not in self.tasks:
            raise KeyError(task_id)
        return self.tasks[task_id]


class _HandoffFixture(unittest.TestCase):
    """A root Task written by an opencode ('other') Developer.

    With a verified handoff, an AGY successor running a GPT model ('codex')
    also wrote the reviewed head, so the HF-1a set is {'other', 'codex'}.
    On main the root-only reading would allow codex-reviewer.
    """

    def setUp(self):
        registration = SimpleNamespace(
            task_id=EXECUTOR_TASK, root=ROOT_DIR, common_dir=COMMON_DIR,
            branch=BRANCH, trusted_agent_id='agy-developer',
            session_ref='handoff-' + ASSIGNMENT, native_session_id=SESSION)
        patches = (
            mock.patch.object(
                worker_dispatch, 'worker_key_for',
                lambda profile: direct_reassignment.AGENTS.get(profile, 'other-agent')),
            mock.patch.object(
                worker_dispatch, '_assignment_audit_binding',
                lambda task, developer: 'bind-3678b'),
            mock.patch.object(
                worker_dispatch, '_matches_assignment_binding',
                lambda entry, binding: entry.get('binding') == binding),
            mock.patch.object(
                direct_reassignment.task_completion, 'read_d6_registration',
                lambda task_id, common_dir, **_kwargs: registration),
        )
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def _repair(model='gpt-6.1-sol', status='DONE'):
        developer = {
            'provider_profile': 'agy',
            'assignment_id': ASSIGNMENT,
            'source_sha': HEAD,
            'state': 'DEVELOPER_RESPONDED',
            'dispatch_boundary': 'STARTING',
            'direct_handoffs': [{'old_assignment': OLD_ASSIGNMENT,
                                 'new_assignment': ASSIGNMENT}],
            'execution': {'status': status, 'process_exit_code': 0,
                          'cleanup_status': 'CONFIRMED',
                          'native_session_id': SESSION},
        }
        if model is not None:
            developer['model'] = model
        return {
            'task_id': REPAIR,
            'developer': developer,
            'completion': {
                'executor_task_id': EXECUTOR_TASK,
                'evidence': {
                    'root': ROOT_DIR, 'common_dir': COMMON_DIR, 'branch': BRANCH,
                    'executor_identity': 'agy-developer',
                    'executor_session_ref': 'handoff-' + ASSIGNMENT,
                    'executor_native_session_id': SESSION,
                    'executor_native_session': 'native-3678b',
                },
            },
            'dispatch_audit': [
                {'worker_key': 'agy-developer', 'decision': 'ALLOWED',
                 'action': 'REASSIGN', 'binding': 'bind-3678b'},
                {'worker_key': 'agy-developer', 'decision': 'ALLOWED',
                 'action': 'DISPATCH', 'binding': 'bind-3678b'},
            ],
        }

    @staticmethod
    def _root(with_claim=True):
        task = {
            'task_id': TASK,
            'run_id': RUN,
            'task_binding': {'contract_digest': CONTRACT},
            'developer': {'provider_profile': 'opencode'},
            'completion': {
                'executor_task_id': EXECUTOR_TASK,
                'evidence': {'root': ROOT_DIR, 'common_dir': COMMON_DIR,
                             'branch': BRANCH},
            },
        }
        if with_claim:
            task['review_repair_claims'] = [{
                'repair_task_id': REPAIR, 'executor_task': EXECUTOR_TASK,
                'state': 'DISPATCHED', 'head_sha': HEAD, 'pr': 3678,
            }]
        return task

    def _store(self, repair):
        return _FakeStore({REPAIR: repair})

    def _default_store(self, store):
        """Route the default TaskStore() the modules open to the fake store."""
        return mock.patch.object(task_store, 'TaskStore', lambda *_a, **_k: store)


class TaskCompletionFamilyTests(_HandoffFixture):
    def test_verified_handoff_refuses_successor_family_and_accepts_a_third(self):
        root, store = self._root(), self._store(self._repair())
        self.assertFalse(task_completion._review_task_family_compatible(
            root, 'codex-reviewer', store))
        self.assertTrue(task_completion._review_task_family_compatible(
            root, 'claude-reviewer', store))
        self.assertTrue(task_completion._review_task_family_compatible(
            root, 'agy-reviewer', store))
        # Without a passed store the completion path opens the default store.
        with self._default_store(store):
            self.assertFalse(task_completion._review_task_family_compatible(
                root, 'codex-reviewer'))
            self.assertTrue(task_completion._review_task_family_compatible(
                root, 'claude-reviewer'))

    def test_claude_successor_refuses_claude_and_agy_reviewers(self):
        root = self._root()
        store = self._store(self._repair(model='claude-sonnet-5-5-medium'))
        self.assertFalse(task_completion._review_task_family_compatible(
            root, 'claude-reviewer', store))
        self.assertFalse(task_completion._review_task_family_compatible(
            root, 'agy-reviewer', store))
        self.assertTrue(task_completion._review_task_family_compatible(
            root, 'codex-reviewer', store))

    def test_unestablished_successor_family_refuses_every_reviewer(self):
        root, store = self._root(), self._store(self._repair(model=None))
        for reviewer in ('claude-reviewer', 'codex-reviewer', 'agy-reviewer'):
            with self.subTest(reviewer=reviewer):
                self.assertFalse(task_completion._review_task_family_compatible(
                    root, reviewer, store))

    def test_unverified_handoff_changes_nothing(self):
        root, store = self._root(), self._store(self._repair(status='FAILED'))
        for reviewer in ('claude-reviewer', 'codex-reviewer', 'agy-reviewer'):
            with self.subTest(reviewer=reviewer):
                self.assertEqual(
                    task_completion._review_task_family_compatible(root, reviewer, store),
                    task_completion._review_family_compatible(root['developer'], reviewer))

    def test_no_handoff_matches_root_reading_and_opens_no_store(self):
        developers = (
            {'provider_profile': 'claude'}, {'provider_profile': 'codex'},
            {'provider_profile': 'opencode'}, {'provider_profile': 'agy'},
            {'provider_profile': 'agy', 'model': 'gpt-6.1-sol'}, None)

        def no_store(*_args, **_kwargs):
            raise AssertionError('a Task with no handoff opened the Task store')

        with mock.patch.object(task_store, 'TaskStore', no_store):
            for developer in developers:
                for reviewer in ('claude-reviewer', 'codex-reviewer', 'agy-reviewer'):
                    with self.subTest(developer=repr(developer), reviewer=reviewer):
                        task = {'task_id': TASK, 'developer': developer}
                        self.assertEqual(
                            task_completion._review_task_family_compatible(task, reviewer),
                            task_completion._review_family_compatible(developer, reviewer))
            self.assertFalse(task_completion._review_task_family_compatible(
                None, 'codex-reviewer'))


class ReviewDispatchFamilyTests(_HandoffFixture):
    def _select(self, task, store, requested=None):
        with self._default_store(store), \
                mock.patch.object(review_dispatch.worker_dispatch, 'evaluate',
                                  return_value=SimpleNamespace(allowed=True)), \
                mock.patch.object(review_dispatch.repair_policy,
                                  'formal_reviewer_by_author_route',
                                  return_value={'opencode': 'codex-reviewer'}), \
                mock.patch.object(review_dispatch, '_formal_reviewer_order',
                                  return_value=None):
            return review_dispatch._select_reviewer(task, requested)

    def test_verified_handoff_refuses_successor_family_and_accepts_a_third(self):
        store = self._store(self._repair())
        with self.assertRaises(LLMToolError) as raised:
            self._select(self._root(), store, 'codex-reviewer')
        self.assertEqual(raised.exception.review_dispatch_code, 'REVIEWER_SAME_FAMILY')
        self.assertEqual(self._select(self._root(), store, 'claude-reviewer'),
                         'claude-reviewer')
        # The implicit order and the route mapping never pick codex-reviewer.
        self.assertEqual(self._select(self._root(), store), 'claude-reviewer')

    def test_unestablished_successor_family_is_refused(self):
        store = self._store(self._repair(model=None))
        for requested in (None, 'claude-reviewer', 'codex-reviewer'):
            with self.subTest(requested=requested):
                with self.assertRaises(LLMToolError) as raised:
                    self._select(self._root(), store, requested)
                self.assertEqual(raised.exception.review_dispatch_code,
                                 'REVIEWER_FAMILY_UNSUPPORTED')

    def test_unverified_handoff_changes_nothing(self):
        store = self._store(self._repair(status='FAILED'))
        for task in (self._root(), self._root(with_claim=False)):
            with self.subTest(claims='review_repair_claims' in task):
                self.assertEqual(self._select(task, store, 'codex-reviewer'),
                                 'codex-reviewer')
                self.assertEqual(self._select(task, store), 'codex-reviewer')


def _verdict(actor):
    lines = [
        f'<!-- activity: type=review_verdict actor={actor} target=PM status=PASS -->',
        f'Verdict: PASS | Version: v1 | HEAD: {HEAD}',
        'FORMAL SECURITY/FUNCTIONAL/QA ACCEPT',
        f'LLMTOOL-REVIEW-BINDING v1 task={TASK} run={RUN} contract={CONTRACT} head={HEAD}',
    ]
    stamp = '2026-12-06T01:00:00Z'
    return {'id': 7, 'body': '\n'.join(lines) + '\n', 'created_at': stamp,
            'updated_at': stamp, 'user': {'login': 'shared-agent'}}


class ReviewResultFamilyTests(_HandoffFixture):
    # Not named _outcome: unittest.TestCase.run sets self._outcome to its own
    # result object, which would shadow a helper method of that name.
    def _verdict_outcome(self, task, store, actor):
        with self._default_store(store):
            verdict = review_result._comment_verdict(
                _verdict(actor), head=HEAD, version=1, task=task)
        return None if verdict is None else verdict[2]

    def test_verified_handoff_refuses_successor_family_and_accepts_a_third(self):
        store = self._store(self._repair())
        self.assertIsNone(self._verdict_outcome(self._root(), store, 'Codex'))
        self.assertEqual(self._verdict_outcome(self._root(), store, 'Claude'), 'REVIEW_PASS')
        self.assertEqual(self._verdict_outcome(self._root(), store, 'AGY'), 'REVIEW_PASS')

    def test_unestablished_successor_family_refuses_structured_pass(self):
        store = self._store(self._repair(model=None))
        for actor in ('Codex', 'AGY'):
            with self.subTest(actor=actor):
                self.assertIsNone(self._verdict_outcome(self._root(), store, actor))
        # A Claude marker is not a bound PASS when no family set is known.
        self.assertEqual(self._verdict_outcome(self._root(), store, 'Claude'), 'REVIEW_FAIL')

    def test_unverified_handoff_changes_nothing(self):
        store = self._store(self._repair(status='FAILED'))
        for task in (self._root(), self._root(with_claim=False)):
            with self.subTest(claims='review_repair_claims' in task):
                self.assertEqual(self._verdict_outcome(task, store, 'Codex'), 'REVIEW_PASS')
                self.assertEqual(self._verdict_outcome(task, store, 'Claude'), 'REVIEW_PASS')

    def test_claude_successor_drops_claude_marker_and_keeps_codex_pass(self):
        # An AGY successor running a Claude model wrote the head: a Claude
        # marker is ignored as for a Claude-family root, and Codex still passes.
        store = self._store(self._repair(model='claude-sonnet-5-5-medium'))
        self.assertIsNone(self._verdict_outcome(self._root(), store, 'Claude'))
        self.assertIsNone(self._verdict_outcome(self._root(), store, 'AGY'))
        self.assertEqual(self._verdict_outcome(self._root(), store, 'Codex'), 'REVIEW_PASS')


if __name__ == '__main__':
    unittest.main()
