"""Issue #4025: run the end-of-Task worktree cleanup again on demand.

The tests are hermetic.  The D6 registry, Task records, fact finder, save and
verify pair and lifecycle removal are injected, so no real D6, Git worktree,
process or network is used.  No password-, API-key-, token- or other
credential-shaped string is used.
"""

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

_LLMTOOL_ROOT = Path(__file__).resolve().parent.parent
if str(_LLMTOOL_ROOT) not in sys.path:
    sys.path.insert(0, str(_LLMTOOL_ROOT))

from llmtool import task_end_worktrees as tew
from llmtool import task_worktree_second_look as look


MERGE_EVENT = {'source': 'GITHUB', 'marker_type': 'merge',
               'marker_status': 'MERGED'}


class Store:
    """A bounded store double: records by ID and one tasks root."""

    def __init__(self, root, records):
        self.root = root
        self.records = {record['task_id']: record for record in records}

    def task_ids(self):
        return list(self.records)

    def get(self, task_id):
        return dict(self.records[task_id])


class Environment:
    """The cleanup's injected world, with only the facts the tests need."""

    def __init__(self, store, common_dir):
        self.store = store
        self.common_dir = common_dir
        self.present = []
        self.removed = []
        self.saved = []
        self.removals = 0

    def registry_record(self, name):
        return {'schema_version': 1, 'task_id': name,
                'root_realpath': '/tasks/' + name}

    def task_records(self):
        return list(self.store.records.values())

    def facts(self, name, _root, ended_task_id, records):
        return {
            'all_tasks_ended': tew._all_tasks_ended(name, records, ended_task_id),
            'process_in_use': False,
            'keep_as_evidence': tew._is_evidence(records, name),
            'unique_commits': False,
            'unsaved_changes': False,
        }

    def save_changes(self, name, _root):
        self.saved.append(name)
        return tew.SavedWorktree('/private/saves/' + name + '.patch', '0' * 64, 10)

    def verify_saved(self, _name, _saved):
        return True

    def remove(self, names, _discard, *_squash):
        self.removals += 1
        for name in names:
            self.removed.append(name)
            if name in self.present:
                self.present.remove(name)
        return {name: {'result': 'REMOVED'} for name in names}

    def environment(self):
        return tew.EndEnvironment(self.registry_record, self.task_records,
                                  self.facts, self.save_changes,
                                  self.verify_saved, self.remove)


def _record(task_id, worktree, *, continues=None, stopped=False, merged=False):
    record = {'task_id': task_id,
              'completion': {'executor_task_id': worktree}}
    if continues is not None:
        record['continues'] = continues
    if stopped:
        record['lineage'] = {'state': 'STOPPED'}
    if merged:
        record['completion_events'] = [dict(MERGE_EVENT)]
    return record


class SecondLookTests(unittest.TestCase):
    def _case(self, records):
        top = tempfile.TemporaryDirectory()
        self.addCleanup(top.cleanup)
        base = Path(os.path.realpath(top.name))
        common_dir = str(base / 'repo' / '.git')
        for record in records:
            record['completion']['evidence'] = {'common_dir': common_dir}
        store = Store(base / 'tasks', records)
        env = Environment(store, common_dir)
        return store, env

    def _run(self, store, env, **kwargs):
        with patch.object(tew, 'default_environment',
                          return_value=env.environment()):
            return look.second_look(store, **kwargs)

    def test_an_earlier_link_of_a_stopped_line_lists_then_removes(self):
        store, env = self._case([
            _record('task-early', 'wt-dev'),
            _record('task-late', 'wt-late', continues='task-early', stopped=True),
        ])
        env.present[:] = ['wt-dev']

        planned = self._run(store, env, task_id='task-early')
        self.assertIsNone(planned.get('code'))
        self.assertEqual(planned['would_delete'], ['wt-dev'])
        self.assertEqual(planned['deleted'], [])
        self.assertEqual(env.removed, [])
        self.assertEqual(env.present, ['wt-dev'])

        done = self._run(store, env, task_id='task-early', execute=True)
        self.assertIsNone(done.get('code'))
        self.assertEqual(done['deleted'], ['wt-dev'])
        self.assertEqual(done['would_delete'] if 'would_delete' in done else [], [])
        self.assertEqual(env.removed, ['wt-dev'])
        self.assertEqual(env.present, [])

    def test_a_merged_earlier_task_uses_its_own_merge_evidence(self):
        head = 'a' * 40
        squash = 'b' * 40
        earlier = _record('task-early', 'wt-dev', merged=True)
        earlier['merge_attempt'] = {'state': 'MERGED', 'pr': 7, 'head_sha': head}
        earlier['completion_events'] = [dict(
            MERGE_EVENT, issue_number=7, source_sha=squash, merge_sha=squash)]
        store, env = self._case([
            earlier,
            _record('task-late', 'wt-late', continues='task-early', stopped=True),
        ])
        env.present[:] = ['wt-dev']
        # The worktree holds commits only this Task's merge record publishes.
        env.facts = lambda name, root, ended_task_id, records: {
            'all_tasks_ended': tew._all_tasks_ended(name, records, ended_task_id),
            'process_in_use': False,
            'keep_as_evidence': tew._is_evidence(records, name),
            'unique_commits': tew._recorded_squash(ended_task_id, records) is None,
            'unsaved_changes': False,
        }

        result = self._run(store, env, task_id='task-early', execute=True)
        self.assertIsNone(result.get('code'))
        self.assertEqual(result['deleted'], ['wt-dev'])
        self.assertEqual(result['kept'], [])
        self.assertEqual(env.removed, ['wt-dev'])
        self.assertEqual(env.present, [])

    def test_an_open_last_link_keeps_the_worktree_with_its_reason(self):
        store, env = self._case([
            _record('task-early', 'wt-dev', stopped=True),
            _record('task-late', 'wt-late', continues='task-early'),
        ])
        env.present[:] = ['wt-dev']

        result = self._run(store, env, task_id='task-early', execute=True)
        self.assertEqual(result['would_delete'] if 'would_delete' in result else [], [])
        self.assertEqual(result['deleted'], [])
        self.assertEqual(result['kept'], [{'kind': 'developer', 'name': 'wt-dev',
                                           'reason': tew.REASON_TASK_UNFINISHED}])
        self.assertEqual(env.removed, [])
        self.assertEqual(env.present, ['wt-dev'])

    def test_an_open_correction_using_the_worktree_keeps_it(self):
        store, env = self._case([
            _record('task-root', 'wt-dev', merged=True),
            _record('correction', 'wt-dev', continues='task-root'),
        ])
        env.present[:] = ['wt-dev']

        result = self._run(store, env, task_id='task-root', execute=True)
        self.assertEqual(result['deleted'], [])
        self.assertEqual(result['kept'], [{'kind': 'developer', 'name': 'wt-dev',
                                           'reason': tew.REASON_TASK_UNFINISHED}])
        self.assertEqual(env.removed, [])
        self.assertEqual(env.present, ['wt-dev'])

    def test_an_open_correction_in_another_worktree_keeps_the_earlier_one(self):
        store, env = self._case([
            _record('task-root', 'wt-dev', merged=True),
            _record('correction', 'wt-other', continues='task-root'),
        ])
        env.present[:] = ['wt-dev', 'wt-other']

        result = self._run(store, env, task_id='task-root', execute=True)
        self.assertEqual(result['deleted'], [])
        self.assertEqual(result['kept'], [{'kind': 'developer', 'name': 'wt-dev',
                                           'reason': tew.REASON_TASK_UNFINISHED}])
        self.assertEqual(env.removed, [])
        self.assertEqual(env.present, ['wt-dev', 'wt-other'])

    def test_an_open_task_is_refused_with_a_fixed_code(self):
        store, env = self._case([_record('task-open', 'wt-dev')])
        env.present[:] = ['wt-dev']

        result = self._run(store, env, task_id='task-open')
        self.assertEqual(result['code'], look.TASK_NOT_ENDED)
        self.assertEqual(result['deleted'], [])
        self.assertEqual(result['kept'], [])
        self.assertEqual(env.removed, [])
        self.assertEqual(env.present, ['wt-dev'])

    def test_a_dry_run_saves_nothing(self):
        store, env = self._case([_record('task-stopped', 'wt-dev', stopped=True)])
        env.present[:] = ['wt-dev']
        env.facts = lambda name, root, ended_task_id, records: {
            'all_tasks_ended': True, 'process_in_use': False,
            'keep_as_evidence': False, 'unique_commits': False,
            'unsaved_changes': True}

        result = self._run(store, env, task_id='task-stopped')
        self.assertEqual(result['would_delete'], ['wt-dev'])
        self.assertEqual(env.saved, [])
        self.assertEqual(env.removed, [])
        self.assertEqual(env.removals, 0)

    def test_an_unjudged_task_is_kept_with_a_fixed_reason(self):
        store, env = self._case([
            _record('task-stopped', 'wt-dev', stopped=True)])
        del store.records['task-stopped']['completion']['evidence']
        env.present[:] = ['wt-dev']

        result = self._run(store, env, task_id='task-stopped', execute=True)
        self.assertIsNone(result.get('code'))
        self.assertEqual(result['deleted'], [])
        self.assertEqual(result['kept'], [
            {'kind': 'developer', 'name': 'wt-dev',
             'reason': look.WORKTREE_CLEANUP_UNJUDGED}])
        self.assertEqual(env.removed, [])
        self.assertEqual(env.present, ['wt-dev'])

    def test_the_sweep_reports_an_unjudged_task_as_kept(self):
        store, env = self._case([
            _record('task-stopped', 'wt-a', stopped=True),
            _record('task-merged', 'wt-b', merged=True),
        ])
        del store.records['task-stopped']['completion']['evidence']
        env.present[:] = ['wt-a', 'wt-b']

        result = self._run(store, env, every_ended=True, execute=True)
        entries = {entry['task_id']: entry for entry in result['tasks']}
        self.assertEqual(entries['task-stopped']['deleted'], [])
        self.assertEqual(entries['task-stopped']['kept'], [
            {'kind': 'developer', 'name': 'wt-a',
             'reason': look.WORKTREE_CLEANUP_UNJUDGED}])
        self.assertEqual(entries['task-merged']['deleted'], ['wt-b'])
        self.assertEqual(env.removed, ['wt-b'])

    def test_the_sweep_goes_over_every_ended_task(self):
        store, env = self._case([
            _record('task-a', 'wt-a', stopped=True),
            _record('task-b', 'wt-b', merged=True),
            _record('task-open', 'wt-open'),
        ])
        env.present[:] = ['wt-a', 'wt-b', 'wt-open']

        result = self._run(store, env, every_ended=True, execute=True)
        self.assertEqual([entry['task_id'] for entry in result['tasks']],
                         ['task-a', 'task-b'])
        self.assertEqual(sorted(env.removed), ['wt-a', 'wt-b'])
        self.assertEqual(env.present, ['wt-open'])

    def test_one_task_failure_does_not_stop_the_sweep(self):
        store, _env = self._case([
            _record('task-a', 'wt-a', stopped=True),
            _record('task-b', 'wt-b', stopped=True),
        ])

        def cleanup(record, _store, **_kwargs):
            if record['task_id'] == 'task-a':
                raise RuntimeError('synthetic cleanup failure')
            return {'deleted': ['wt-b'], 'kept': [], 'naming_incomplete': False}

        result = look.second_look(store, every_ended=True, execute=True,
                                  cleanup=cleanup)
        self.assertEqual(result['tasks'], [
            {'task_id': 'task-a', 'code': look.WORKTREE_CLEANUP_FAILED},
            {'task_id': 'task-b', 'deleted': ['wt-b'], 'kept': [],
             'naming_incomplete': False},
        ])
        self.assertEqual(result['code'], look.WORKTREE_CLEANUP_FAILED)


if __name__ == '__main__':
    unittest.main()
