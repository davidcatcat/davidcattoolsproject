"""Issue #4077: a worktree removed before this cleanup is reported as gone.

The tests are hermetic: the D6 registry, Task records, facts and lifecycle
removal are all injected, so no real D6, Git worktree, process or network is
used.  A temporary directory only supplies an existing synthetic folder.  No
password-, API-key-, token- or other credential-shaped string is used.
"""

from pathlib import Path
import sys
import tempfile
import unittest

_LLMTOOL_ROOT = Path(__file__).resolve().parent.parent
if str(_LLMTOOL_ROOT) not in sys.path:
    sys.path.insert(0, str(_LLMTOOL_ROOT))

from llmtool import task_end_worktrees as tew
from llmtool.task_worktree_names import DEVELOPER


MERGE_EVENT = {'source': 'GITHUB', 'marker_type': 'merge',
               'marker_status': 'MERGED'}


def _record():
    return {'task_id': 'task-root', 'completion_events': [dict(MERGE_EVENT)],
            'completion': {'executor_task_id': 'wt-dev'}}


def _registration(name, root, state):
    return {'schema_version': 1, 'task_id': name,
            'root_realpath': str(root), 'state': state}


def _facts(**overrides):
    values = {'all_tasks_ended': True, 'process_in_use': False,
              'keep_as_evidence': False, 'unique_commits': False,
              'unsaved_changes': False}
    values.update(overrides)
    return values


class AlreadyGoneTests(unittest.TestCase):
    def _run(self, state, *, folder_exists):
        calls = []

        def facts(name, root, ended_id, items):
            calls.append(('facts', name))
            return _facts()

        def remove(names, discard):
            calls.append(('remove', tuple(names), discard))
            return {name: {'result': 'REMOVED'} for name in names}

        with tempfile.TemporaryDirectory() as top:
            root = Path(top) / 'wt-dev'
            if folder_exists:
                root.mkdir()
            environment = tew.EndEnvironment(
                registry_record=lambda name: _registration(name, root, state),
                task_records=lambda: [_record()],
                facts=facts,
                save_changes=lambda name, root: None,
                verify_saved=lambda name, saved: False,
                remove=remove)
            result = tew.end_task_worktrees(_record(), environment)
        return result, calls

    def _assert_already_gone(self, state):
        result, calls = self._run(state, folder_exists=False)
        outcome = tew.WorktreeOutcome(DEVELOPER, 'wt-dev', tew.ALREADY_GONE)
        self.assertEqual(result.outcomes, (outcome,))
        self.assertEqual(result.deleted(), (outcome,))
        self.assertEqual(result.kept(), ())
        self.assertIsNone(result.outcomes[0].reason)
        self.assertEqual(calls, [])

    def test_removed_record_without_a_folder_is_already_gone(self):
        self._assert_already_gone('REMOVED')

    def test_retired_from_outside_without_a_folder_is_already_gone(self):
        self._assert_already_gone('RETIRED_EXTERNALLY')

    def test_removed_record_with_a_folder_goes_as_on_main(self):
        result, calls = self._run('REMOVED', folder_exists=True)
        self.assertEqual(
            result.outcomes,
            (tew.WorktreeOutcome(DEVELOPER, 'wt-dev', tew.DELETED),))
        self.assertEqual(calls, [('facts', 'wt-dev'),
                                 ('remove', ('wt-dev',), False)])


if __name__ == '__main__':
    unittest.main()
