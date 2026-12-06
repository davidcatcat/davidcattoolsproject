"""PM session adoption through a chain of ended, fenced successors (#3590).

The same real TaskStore, session locks and temporary HOME as the #683 adoption
tests, an injected process lister, and no provider.
"""

import unittest
import uuid
from unittest.mock import patch

from llmtool import active_pm_inbox, pm_runtime
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStoreConflict

# The shared fixture is used through its module, so its tests are not collected again.
import test_pm_session_adoption as adoption

AT = adoption.AT
CLEAN_PS = adoption.CLEAN_PS
CLAUDE_STOPPED = adoption.CLAUDE_STOPPED


def setUpModule():
    adoption.setUpModule()


def tearDownModule():
    adoption.tearDownModule()


class FenceChainCase(adoption.AdoptionCase):
    def ended(self):
        """A successor whose transcript has gone quiet; the caller fences it."""
        return self.new_claude()

    def chain(self, old, successors, new):
        """Fence ``old`` through each successor to ``new``."""
        sessions = [old] + list(successors)
        targets = list(successors) + [new]
        for native, target in zip(sessions, targets):
            pm_runtime.write_session_fence(native, 'pm-' + target, AT, self.state)

    def lock_file(self, native):
        return self.state / ('pm-' + native + '.lock')

    def assert_chain_refused(self, code, old, new, task, successors, **options):
        """Refused with ``code``; the Task and every fence on the chain are unchanged."""
        fences = {native: self.fence(native) for native in successors}
        self.assert_refused(code, old, new, task, **options)
        self.assertEqual({native: self.fence(native) for native in successors}, fences)
        self.assertIsNone(self.fence(new))

    def assert_chain_moved(self, task, old, new, first_successor):
        """Moved as a direct adoption records it; the old fence still names its successor."""
        record = self.store.get(task['task_id'])
        self.assertEqual(record['pm_session_id'], 'pm-' + new)
        self.assertEqual(record['pm_provenance'], {
            **task['pm_provenance'], 'pm_runtime': 'claude-code',
            'pm_native_session_id': new})
        (audit,) = record['pm_session_adoptions']
        self.assertEqual({key: value for key, value in audit.items() if key != 'at'}, {
            'old_session_key': 'pm-' + old, 'new_session_key': 'pm-' + new,
            'old_runtime': 'claude-code', 'new_runtime': 'claude-code',
            'new_account': None, 'liveness': CLAUDE_STOPPED})
        # Acceptance: the old fence is left as it was, naming the first successor.
        self.assertEqual(self.fence(old)['new_session_key'], 'pm-' + first_successor)
        self.assertIsNone(self.fence(new))


class EndedChainTests(FenceChainCase):
    def test_a_two_link_ended_chain_is_adopted_and_the_old_fence_left_as_it_was(self):
        old, transcript, task = self.stopped_claude()
        middle = self.ended()
        new = self.new_claude()
        self.chain(old, [middle], new)
        old_fence, middle_fence = self.fence(old), self.fence(middle)

        self.assertEqual(self.adopt(old, new), {'moved': [task['task_id']], 'skipped': []})
        self.assert_chain_moved(task, old, new, middle)
        self.assertEqual(self.fence(old), old_fence)
        self.assertEqual(self.fence(middle), middle_fence)
        self.assertEqual(transcript.read_bytes(), b'{}\n')
        # Every lock taken for the move is released.
        for native in (old, middle):
            with pm_runtime.transfer_lock(native, self.state):
                pass

    def test_a_three_link_ended_chain_moves_every_open_task(self):
        old, _, first = self.stopped_claude()
        second = self.record_task(old)
        middle = self.ended()
        bound = self.bind()  # A bound successor needs no transcript of its own.
        new = self.new_claude()
        self.chain(old, [middle, bound], new)
        fences = {native: self.fence(native) for native in (old, middle, bound)}

        result = self.adopt(old, new)
        self.assertEqual(set(result['moved']), {first['task_id'], second['task_id']})
        self.assertEqual(result['skipped'], [])
        self.assert_chain_moved(first, old, new, middle)
        self.assert_chain_moved(second, old, new, middle)
        self.assertEqual({native: self.fence(native) for native in fences}, fences)

    def test_an_unbound_link_after_a_runtime_change_is_checked_under_its_predecessor(self):
        # Codex old session -> bound Claude successor -> unbound Claude successor.
        # The unbound link took the Tasks as Claude, so it is checked as Claude, not
        # under the old Task's Codex runtime (review F1 on #3637).
        old = self.bind('codex', 'codex-pm')
        self.codex_transcript(old)
        task = self.record_task(old, 'codex')
        bound = self.bind()
        unbound = self.ended()
        new = self.bind(account='claude-two')
        self.claude_transcript(new, self.second)
        self.chain(old, [bound, unbound], new)
        fences = {native: self.fence(native) for native in (old, bound, unbound)}

        self.assertEqual(self.adopt(old, new), {'moved': [task['task_id']], 'skipped': []})
        record = self.store.get(task['task_id'])
        self.assertEqual(record['pm_session_id'], 'pm-' + new)
        self.assertEqual(record['pm_provenance'], {
            **task['pm_provenance'], 'pm_runtime': 'claude-code',
            'pm_native_session_id': new})
        (audit,) = record['pm_session_adoptions']
        self.assertEqual({key: value for key, value in audit.items() if key != 'at'}, {
            'old_session_key': 'pm-' + old, 'new_session_key': 'pm-' + new,
            'old_runtime': 'codex', 'new_runtime': 'claude-code',
            'new_account': 'claude-two', 'liveness': adoption.CODEX_STOPPED})
        self.assertEqual({native: self.fence(native) for native in fences}, fences)
        self.assertIsNone(self.fence(new))

    def test_an_unbound_link_after_a_runtime_change_still_refuses_when_running(self):
        old = self.bind('codex', 'codex-pm')
        self.codex_transcript(old)
        task = self.record_task(old, 'codex')
        bound = self.bind()
        unbound = self.ended()
        new = self.bind(account='claude-two')
        self.claude_transcript(new, self.second)
        self.chain(old, [bound, unbound], new)
        running = CLEAN_PS + '77 claude --resume ' + unbound + '\n'
        self.assert_chain_refused('PM_SESSION_ADOPTION_SUCCESSOR_ACTIVE', old, new, task,
                                  [bound, unbound], process_lister=lambda: running)

    def test_a_chain_at_the_bound_is_adopted(self):
        old, _, task = self.stopped_claude()
        successors = [self.ended() for _ in range(active_pm_inbox._FENCE_CHAIN_LIMIT)]
        new = self.new_claude()
        self.chain(old, successors, new)
        self.assertEqual(self.adopt(old, new), {'moved': [task['task_id']], 'skipped': []})
        self.assert_chain_moved(task, old, new, successors[0])

    def test_a_conflicting_task_is_skipped_as_in_a_direct_adoption(self):
        old, _, first = self.stopped_claude()
        second = self.record_task(old)
        middle = self.ended()
        new = self.new_claude()
        self.chain(old, [middle], new)
        real_adopt = self.store.adopt_pm_session

        def conflict_on_second(task_id, **kwargs):
            if task_id == second['task_id']:
                raise TaskStoreConflict('changed meanwhile')
            return real_adopt(task_id, **kwargs)

        with patch.object(self.store, 'adopt_pm_session', side_effect=conflict_on_second):
            result = self.adopt(old, new)
        self.assertEqual(result, {'moved': [first['task_id']], 'skipped': [second['task_id']]})
        self.assert_chain_moved(first, old, new, middle)
        self.assertEqual(self.store.get(second['task_id'])['pm_session_id'], 'pm-' + old)

    def test_a_rerun_after_a_chain_adoption_finds_nothing_left(self):
        old, _, task = self.stopped_claude()
        middle = self.ended()
        new = self.new_claude()
        self.chain(old, [middle], new)
        self.adopt(old, new)
        settled = self.store.get(task['task_id'])
        self.assertEqual(self.adopt(old, new), {'moved': [], 'skipped': []})
        self.assertEqual(self.store.get(task['task_id']), settled)


class RefusedChainTests(FenceChainCase):
    def test_an_active_link_refuses(self):
        old, _, task = self.stopped_claude()
        middle, last = self.ended(), self.ended()
        new = self.new_claude()
        self.chain(old, [middle, last], new)
        running = CLEAN_PS + '77 claude --resume ' + last + '\n'
        self.assert_chain_refused('PM_SESSION_ADOPTION_SUCCESSOR_ACTIVE', old, new, task,
                                  [middle, last], process_lister=lambda: running)

    def test_a_held_successor_lock_refuses_as_active(self):
        old, _, task = self.stopped_claude()
        middle = self.ended()
        new = self.new_claude()
        self.chain(old, [middle], new)
        with pm_runtime.transfer_lock(middle, self.state):
            self.assert_chain_refused('PM_SESSION_ADOPTION_SUCCESSOR_ACTIVE', old, new, task,
                                      [middle])

    def test_a_recently_written_successor_transcript_refuses_as_active(self):
        old, _, task = self.stopped_claude()
        middle = str(uuid.uuid4())
        self.claude_transcript(middle, age=1)
        new = self.new_claude()
        self.chain(old, [middle], new)
        self.assert_chain_refused('PM_SESSION_ADOPTION_SUCCESSOR_ACTIVE', old, new, task,
                                  [middle])

    def test_an_unknown_liveness_link_refuses(self):
        old, _, task = self.stopped_claude()
        unseen = str(uuid.uuid4())  # No binding and no transcript: liveness is UNKNOWN.
        new = self.new_claude()
        self.chain(old, [unseen], new)
        self.assert_chain_refused('PM_SESSION_ADOPTION_SUCCESSOR_LIVENESS_UNKNOWN', old, new,
                                  task, [unseen])

    def test_a_successor_bound_to_another_directory_is_unknown(self):
        old, _, task = self.stopped_claude()
        other = self.home / 'other-repo'
        other.mkdir()
        elsewhere = self.bind(cwd=other)  # Its binding reads as BINDING_INVALID here.
        new = self.new_claude()
        self.chain(old, [elsewhere], new)
        self.assert_chain_refused('PM_SESSION_ADOPTION_SUCCESSOR_LIVENESS_UNKNOWN', old, new,
                                  task, [elsewhere])

    def test_an_unreadable_successor_binding_is_unknown(self):
        old, _, task = self.stopped_claude()
        middle = self.ended()
        pm_runtime._binding_path(self.state, middle).write_text('{', encoding='utf-8')
        new = self.new_claude()
        self.chain(old, [middle], new)
        self.assert_chain_refused('PM_SESSION_ADOPTION_SUCCESSOR_LIVENESS_UNKNOWN', old, new,
                                  task, [middle])

    def test_a_loop_refuses_before_any_write(self):
        old, _, task = self.stopped_claude()
        first, second = self.ended(), self.ended()
        new = self.new_claude()
        cases = {
            'back to the old session': (lambda: self.chain(old, [first], old), [first]),
            'between successors': (lambda: self.chain(old, [first, second], first),
                                   [first, second]),
        }
        for label, (build, successors) in cases.items():
            with self.subTest(label):
                build()
                self.assert_chain_refused('PM_SESSION_ADOPTION_FENCE_CHAIN_LOOP', old, new,
                                          task, successors)
                for native in successors:
                    self.assertFalse(self.lock_file(native).exists())

    def test_an_over_long_chain_refuses_before_any_write(self):
        old, _, task = self.stopped_claude()
        successors = [self.ended() for _ in range(active_pm_inbox._FENCE_CHAIN_LIMIT + 1)]
        new = self.new_claude()
        self.chain(old, successors, new)
        self.assert_chain_refused('PM_SESSION_ADOPTION_FENCE_CHAIN_TOO_LONG', old, new, task,
                                  successors)
        for native in successors:
            self.assertFalse(self.lock_file(native).exists())

    def test_a_chain_ending_at_an_unfenced_other_session_refuses(self):
        old, _, task = self.stopped_claude()
        middle, live = self.ended(), self.new_claude()
        pm_runtime.write_session_fence(old, 'pm-' + middle, AT, self.state)
        pm_runtime.write_session_fence(middle, 'pm-' + live, AT, self.state)
        self.assert_chain_refused('PM_SESSION_ADOPTION_FENCED_OTHER_TARGET', old,
                                  self.new_claude(), task, [middle])

    def test_an_unreadable_successor_fence_refuses(self):
        old, _, task = self.stopped_claude()
        middle = self.ended()
        pm_runtime.write_session_fence(old, 'pm-' + middle, AT, self.state)
        pm_runtime._fence_path(self.state, 'pm-' + middle).write_text('{', encoding='utf-8')
        self.assert_chain_refused('PM_SESSION_ADOPTION_FENCED_OTHER_TARGET', old,
                                  self.new_claude(), task, [middle])

    def test_a_fenced_requester_at_the_end_of_the_chain_refuses(self):
        old, _, task = self.stopped_claude()
        middle = self.ended()
        new = self.new_claude()
        self.chain(old, [middle], new)
        pm_runtime.write_session_fence(new, 'pm-' + str(uuid.uuid4()), AT, self.state)
        before = self.fence(new)
        with self.assertRaises(LLMToolError) as caught:
            self.adopt(old, new)
        self.assertEqual(caught.exception.task_store_error_code,
                         'PM_SESSION_ADOPTION_TARGET_FENCED')
        self.assertEqual(self.store.get(task['task_id'])['pm_session_id'], 'pm-' + old)
        self.assertEqual(self.fence(new), before)

    def test_an_active_old_session_still_refuses_on_a_chain(self):
        old, _, task = self.stopped_claude()
        middle = self.ended()
        new = self.new_claude()
        self.chain(old, [middle], new)
        running = CLEAN_PS + '77 claude --resume ' + old + '\n'
        self.assert_chain_refused('PM_SESSION_ADOPTION_OLD_PM_ACTIVE', old, new, task,
                                  [middle], process_lister=lambda: running)

    def test_an_invalid_new_session_still_refuses_on_a_chain(self):
        old, _, task = self.stopped_claude()
        middle = self.ended()
        new = str(uuid.uuid4())  # No transcript: not proven to exist.
        self.chain(old, [middle], new)
        self.assert_chain_refused('PM_SESSION_ADOPTION_NEW_SESSION_INVALID', old, new, task,
                                  [middle])


class DirectPathTests(FenceChainCase):
    def test_an_unfenced_old_session_is_fenced_to_the_new_session_as_on_main(self):
        old, _, task = self.stopped_claude()
        new = self.new_claude()
        self.assertEqual(self.adopt(old, new), {'moved': [task['task_id']], 'skipped': []})
        self.assert_moved(task, old, new)

    def test_a_fence_naming_the_requester_resumes_unchanged(self):
        old, _, task = self.stopped_claude()
        new = self.new_claude()
        pm_runtime.write_session_fence(old, 'pm-' + new, AT, self.state)
        fence = self.fence(old)
        self.assertEqual(self.adopt(old, new), {'moved': [task['task_id']], 'skipped': []})
        self.assert_moved(task, old, new)
        self.assertEqual(self.fence(old), fence)

    def test_a_fence_naming_an_unfenced_other_session_refuses_as_on_main(self):
        old, _, task = self.stopped_claude()
        other = self.new_claude()
        pm_runtime.write_session_fence(old, 'pm-' + other, AT, self.state)
        self.assert_chain_refused('PM_SESSION_ADOPTION_FENCED_OTHER_TARGET', old,
                                  self.new_claude(), task, [])
        self.assertIsNone(self.fence(other))


if __name__ == '__main__':
    unittest.main()
