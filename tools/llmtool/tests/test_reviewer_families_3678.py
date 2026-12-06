"""Tests for llmtool.reviewer_families (#3678, package HF-1a).

These tests carry no credential-shaped text; every model name is a plain
public model label and every identifier is synthetic.
"""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llmtool import direct_reassignment, task_completion, worker_dispatch
from llmtool.errors import LLMToolError
from llmtool.reviewer_families import head_writer_families, reviewer_allowed_for_families

HEAD = 'c' * 40
ASSIGNMENT = 'a' * 32
OLD_ASSIGNMENT = 'b' * 32
EXECUTOR_TASK = 'd6task-3678'
SESSION = 'sess-3678'
COMMON_DIR = '/synthetic/common-3678'
ROOT_DIR = '/synthetic/root-3678'
BRANCH = 'feature-3678'


class _FakeStore:
    def __init__(self, tasks=None):
        self.tasks = {} if tasks is None else tasks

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


class HeadWriterFamiliesTests(unittest.TestCase):
    def setUp(self):
        self._registrations = {}
        self._patches = [
            mock.patch.object(
                worker_dispatch, 'worker_key_for',
                lambda profile: direct_reassignment.AGENTS.get(profile, 'other-agent'),
            ),
            mock.patch.object(
                worker_dispatch, '_assignment_audit_binding',
                lambda task, developer: 'bind-3678',
            ),
            mock.patch.object(
                worker_dispatch, '_matches_assignment_binding',
                lambda entry, binding: entry.get('binding') == binding,
            ),
            mock.patch.object(
                direct_reassignment.task_completion, 'read_d6_registration',
                self._read_registration,
            ),
        ]
        for patcher in self._patches:
            patcher.start()
        self.addCleanup(self._stop_patches)

    def _stop_patches(self):
        for patcher in reversed(self._patches):
            patcher.stop()

    def _read_registration(self, task_id, common_dir, **_kwargs):
        return self._registrations[(task_id, common_dir)]

    def _evidence(self, agent_id, assignment_id=ASSIGNMENT):
        return {
            'root': ROOT_DIR,
            'common_dir': COMMON_DIR,
            'branch': BRANCH,
            'executor_identity': agent_id,
            'executor_session_ref': 'handoff-' + assignment_id,
            'executor_native_session_id': SESSION,
            'executor_native_session': 'native-3678',
        }

    def _register(self, agent_id, assignment_id=ASSIGNMENT):
        self._registrations[(EXECUTOR_TASK, COMMON_DIR)] = SimpleNamespace(
            task_id=EXECUTOR_TASK,
            root=ROOT_DIR,
            common_dir=COMMON_DIR,
            branch=BRANCH,
            trusted_agent_id=agent_id,
            session_ref='handoff-' + assignment_id,
            native_session_id=SESSION,
        )

    def _repair_task(self, repair_id, profile, *, model=None, assignment_id=ASSIGNMENT):
        agent_id = direct_reassignment.AGENTS[profile]
        developer = {
            'provider_profile': profile,
            'assignment_id': assignment_id,
            'source_sha': HEAD,
            'state': 'DEVELOPER_RESPONDED',
            'dispatch_boundary': 'STARTING',
            'direct_handoffs': [{
                'old_assignment': OLD_ASSIGNMENT,
                'new_assignment': assignment_id,
            }],
            'execution': {
                'status': 'DONE',
                'process_exit_code': 0,
                'cleanup_status': 'CONFIRMED',
                'native_session_id': SESSION,
            },
        }
        if model is not None:
            developer['model'] = model
        return {
            'task_id': repair_id,
            'developer': developer,
            'completion': {
                'executor_task_id': EXECUTOR_TASK,
                'evidence': self._evidence(agent_id, assignment_id),
            },
            'dispatch_audit': [
                {'worker_key': agent_id, 'decision': 'ALLOWED',
                 'action': 'REASSIGN', 'binding': 'bind-3678'},
                {'worker_key': agent_id, 'decision': 'ALLOWED',
                 'action': 'DISPATCH', 'binding': 'bind-3678'},
            ],
        }

    def _claim(self, repair_id='repair-3678'):
        return {
            'repair_task_id': repair_id,
            'executor_task': EXECUTOR_TASK,
            'state': 'DISPATCHED',
            'head_sha': HEAD,
            'pr': 3678,
        }

    def _root(self, developer, claims=None):
        task = {
            'task_id': 'root-3678',
            'developer': developer,
            'completion': {
                'executor_task_id': EXECUTOR_TASK,
                'evidence': {
                    'root': ROOT_DIR,
                    'common_dir': COMMON_DIR,
                    'branch': BRANCH,
                },
            },
        }
        if claims is not None:
            task['review_repair_claims'] = claims
        return task

    def test_no_handoff_matches_existing_family_derivation_table(self):
        developers = (
            {'provider_profile': 'claude'},
            {'provider_profile': 'codex'},
            {'provider_profile': 'opencode'},
            {'provider_profile': 'gw-agent'},
            {'provider_profile': 'company-gw'},
            {'provider_profile': 'company-gw-agent'},
            {'provider_profile': 'claude', 'model': 'claude-opus-5-5'},
            {'provider_profile': 'claude', 'model': 'gpt-6.1-sol'},
            {'provider_profile': 'agy', 'model': 'claude-sonnet-5-5-medium'},
            {'provider_profile': 'agy', 'model': 'gpt-6.1-sol'},
            {'provider_profile': 'agy', 'model': 'gemini-2.5-pro'},
            {'provider_profile': 'opencode', 'model': 'qwen3-coder'},
            {'provider_profile': 'opencode', 'model': 'o4-mini'},
            {'provider_profile': 'opencode', 'model': 'example-model-b'},
            {'provider_profile': 'gw-agent', 'model': 'claude-opus-5-5'},
            {'provider_profile': 'agy'},
            {'provider_profile': 'agy', 'model': 'example-model-b'},
            {'provider_profile': 'claude', 'model': 'example-model-b'},
            {'provider_profile': 'unknown-route', 'model': 'claude-opus-5-5'},
            None,
            'claude',
        )
        store = _FakeStore()
        for developer in developers:
            with self.subTest(developer=repr(developer)):
                expected_single = task_completion._reviewer_author_family(developer)
                expected = None if expected_single is None else frozenset({expected_single})
                self.assertEqual(head_writer_families({'developer': developer}, store), expected)
                self.assertEqual(head_writer_families(self._root(developer), store), expected)

    def test_verified_handoff_adds_successor_family(self):
        self._register('opencode-developer')
        repair = self._repair_task('repair-1', 'opencode')
        root = self._root({'provider_profile': 'claude'}, claims=[self._claim('repair-1')])
        store = _FakeStore({'root-3678': root, 'repair-1': repair})
        self.assertEqual(head_writer_families(root, store), frozenset({'claude', 'other'}))

    def test_verified_agy_handoff_uses_successor_model_family(self):
        self._register('agy-developer')
        repair = self._repair_task('repair-1', 'agy', model='gpt-6.1-sol')
        root = self._root({'provider_profile': 'claude'}, claims=[self._claim('repair-1')])
        store = _FakeStore({'root-3678': root, 'repair-1': repair})
        self.assertEqual(head_writer_families(root, store), frozenset({'claude', 'codex'}))

    def test_multiple_verified_handoffs_include_all_successor_families(self):
        self._register('agy-developer')
        repair_1 = self._repair_task('repair-1', 'agy', model='gpt-6.1-sol')
        repair_2 = self._repair_task('repair-2', 'agy', model='gemini-2.5-pro')
        root = self._root(
            {'provider_profile': 'claude'},
            claims=[self._claim('repair-1'), self._claim('repair-2')],
        )
        store = _FakeStore({'root-3678': root, 'repair-1': repair_1, 'repair-2': repair_2})
        self.assertEqual(
            head_writer_families(root, store),
            frozenset({'claude', 'codex', 'other'}),
        )

    def test_unverified_handoffs_contribute_nothing_and_do_not_raise(self):
        self._register('opencode-developer')
        bad_status = self._repair_task('repair-bad-status', 'opencode')
        bad_status['developer']['execution']['status'] = 'FAILED'

        unresponded = self._repair_task('repair-pending', 'opencode')
        unresponded['developer']['state'] = 'DEVELOPER_PENDING'

        no_handoffs = self._repair_task('repair-no-handoffs', 'opencode')
        no_handoffs['developer']['direct_handoffs'] = []

        bad_handoff_shape = self._repair_task('repair-bad-shape', 'opencode')
        bad_handoff_shape['developer']['direct_handoffs'] = ['not-a-dict']

        missing_new_assignment = self._repair_task('repair-missing-new', 'opencode')
        missing_new_assignment['developer']['direct_handoffs'] = [{'old_assignment': OLD_ASSIGNMENT}]

        bad_head = self._repair_task('repair-bad-head', 'opencode')
        bad_head['developer']['source_sha'] = 'f' * 40

        bad_audit_entry = self._repair_task('repair-bad-audit-entry', 'opencode')
        bad_audit_entry['dispatch_audit'] = [
            bad_audit_entry['dispatch_audit'][0],
            'not-a-dict',
        ]

        bad_audit_type = self._repair_task('repair-bad-audit-type', 'opencode')
        bad_audit_type['dispatch_audit'] = 'not-a-list'

        missing_audit = self._repair_task('repair-missing-audit', 'opencode')
        del missing_audit['dispatch_audit']

        claims = [
            'not-a-dict',
            {'repair_task_id': 'repair-bad-status', 'executor_task': EXECUTOR_TASK,
             'state': 'CLAIMED', 'head_sha': HEAD},
            {'repair_task_id': 'repair-bad-status', 'executor_task': 'other-task',
             'state': 'DISPATCHED', 'head_sha': HEAD},
            self._claim('missing-repair'),
            self._claim('failing-repair'),
            self._claim('repair-bad-status'),
            self._claim('repair-pending'),
            self._claim('repair-no-handoffs'),
            self._claim('repair-bad-shape'),
            self._claim('repair-missing-new'),
            self._claim('repair-bad-head'),
            self._claim('repair-bad-audit-entry'),
            self._claim('repair-bad-audit-type'),
            self._claim('repair-missing-audit'),
        ]
        root = self._root({'provider_profile': 'claude'}, claims=claims)
        store = _FailingStore({
            'root-3678': root,
            'repair-bad-status': bad_status,
            'repair-pending': unresponded,
            'repair-no-handoffs': no_handoffs,
            'repair-bad-shape': bad_handoff_shape,
            'repair-missing-new': missing_new_assignment,
            'repair-bad-head': bad_head,
            'repair-bad-audit-entry': bad_audit_entry,
            'repair-bad-audit-type': bad_audit_type,
            'repair-missing-audit': missing_audit,
        }, 'failing-repair')
        self.assertEqual(head_writer_families(root, store), frozenset({'claude'}))

    def test_unestablished_writer_family_returns_none_never_empty_or_other(self):
        self._register('agy-developer')
        unknown_successor = self._repair_task('repair-unknown', 'agy', model=None)
        root_known = self._root({'provider_profile': 'claude'}, claims=[self._claim('repair-unknown')])
        store = _FakeStore({'root-3678': root_known, 'repair-unknown': unknown_successor})
        result = head_writer_families(root_known, store)
        self.assertIsNone(result)
        self.assertNotEqual(result, frozenset())
        self.assertNotEqual(result, frozenset({'other'}))

        known_successor = self._repair_task('repair-known', 'agy', model='gpt-6.1-sol')
        root_unknown = self._root({'provider_profile': 'agy'}, claims=[self._claim('repair-known')])
        store_unknown_root = _FakeStore({'root-3678': root_unknown, 'repair-known': known_successor})
        self.assertIsNone(head_writer_families(root_unknown, store_unknown_root))

    def test_unverified_unknown_successor_contributes_nothing(self):
        self._register('agy-developer')
        unverified_unknown = self._repair_task('repair-unverified', 'agy', model=None)
        unverified_unknown['developer']['execution']['status'] = 'FAILED'
        root = self._root({'provider_profile': 'claude'}, claims=[self._claim('repair-unverified')])
        store = _FakeStore({'root-3678': root, 'repair-unverified': unverified_unknown})
        self.assertEqual(head_writer_families(root, store), frozenset({'claude'}))


class ReviewerAllowedForFamiliesTests(unittest.TestCase):
    def test_single_family_allows_only_different_reviewer_families(self):
        self.assertFalse(reviewer_allowed_for_families(frozenset({'claude'}), 'claude-reviewer'))
        self.assertFalse(reviewer_allowed_for_families(frozenset({'claude'}), 'agy-reviewer'))
        self.assertTrue(reviewer_allowed_for_families(frozenset({'claude'}), 'codex-reviewer'))

        self.assertTrue(reviewer_allowed_for_families(frozenset({'codex'}), 'claude-reviewer'))
        self.assertTrue(reviewer_allowed_for_families(frozenset({'codex'}), 'agy-reviewer'))
        self.assertFalse(reviewer_allowed_for_families(frozenset({'codex'}), 'codex-reviewer'))

        self.assertTrue(reviewer_allowed_for_families(frozenset({'other'}), 'claude-reviewer'))
        self.assertTrue(reviewer_allowed_for_families(frozenset({'other'}), 'agy-reviewer'))
        self.assertTrue(reviewer_allowed_for_families(frozenset({'other'}), 'codex-reviewer'))

    def test_multi_family_requires_reviewer_outside_every_member(self):
        claude_and_other = frozenset({'claude', 'other'})
        self.assertFalse(reviewer_allowed_for_families(claude_and_other, 'claude-reviewer'))
        self.assertFalse(reviewer_allowed_for_families(claude_and_other, 'agy-reviewer'))
        self.assertTrue(reviewer_allowed_for_families(claude_and_other, 'codex-reviewer'))

        codex_and_other = frozenset({'codex', 'other'})
        self.assertTrue(reviewer_allowed_for_families(codex_and_other, 'claude-reviewer'))
        self.assertTrue(reviewer_allowed_for_families(codex_and_other, 'agy-reviewer'))
        self.assertFalse(reviewer_allowed_for_families(codex_and_other, 'codex-reviewer'))

        claude_and_codex = frozenset({'claude', 'codex'})
        self.assertFalse(reviewer_allowed_for_families(claude_and_codex, 'claude-reviewer'))
        self.assertFalse(reviewer_allowed_for_families(claude_and_codex, 'agy-reviewer'))
        self.assertFalse(reviewer_allowed_for_families(claude_and_codex, 'codex-reviewer'))

    def test_unestablished_empty_or_unknown_inputs_are_never_allowed(self):
        for families in (None, frozenset(), set(), ['claude'], 'claude', frozenset({None})):
            for reviewer in ('claude-reviewer', 'codex-reviewer', 'agy-reviewer'):
                with self.subTest(families=repr(families), reviewer=reviewer):
                    self.assertFalse(reviewer_allowed_for_families(families, reviewer))

        for reviewer in (None, '', 'unknown-reviewer', 'claude-developer'):
            with self.subTest(reviewer=repr(reviewer)):
                self.assertFalse(reviewer_allowed_for_families(frozenset({'other'}), reviewer))


if __name__ == '__main__':
    unittest.main()
