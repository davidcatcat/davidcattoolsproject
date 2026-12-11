"""Issue #3364: end-of-Task cleanup of Developer, Reviewer and AI Debug
worktrees.

The tests are synthetic and hermetic.  The D6 registry, Task records, facts,
save/verify pair and lifecycle removal are all injected, so no real D6,
Git worktree, provider or network is used.  Temporary paths appear only as
synthetic record values.  No password-, API-key-, token- or other
credential-shaped string is used.
"""

import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

_LLMTOOL_ROOT = Path(__file__).resolve().parent.parent
if str(_LLMTOOL_ROOT) not in sys.path:
    sys.path.insert(0, str(_LLMTOOL_ROOT))

from llmtool import task_end_worktrees as tew
from llmtool.start_failure import canonical
from llmtool.task_worktree_names import AI_DEBUG, DEVELOPER, REVIEWER


MERGE_EVENT = {'source': 'GITHUB', 'marker_type': 'merge',
               'marker_status': 'MERGED'}


def _repair_packet(original, *, executor='wt-dev', pr=529):
    """A canonical synthetic repair packet naming ``original``."""
    return canonical({
        'task': original,
        'pr': pr,
        'executor_task': executor,
        'failed_head': 'a' * 40,
        'version': 1,
        'verdict_comment_id': 1,
        'findings_count': 1,
        'reviewer_text_excerpt_untrusted_data': 'synthetic finding',
    })


def _record(*, task_id='task-root', completion='wt-dev',
            reviewers=('wt-review',), debugs=('wt-debug',), extra=None):
    record = {'task_id': task_id, 'completion_events': [dict(MERGE_EVENT)]}
    if completion is not None:
        record['completion'] = {'executor_task_id': completion}
    if reviewers is not None:
        record['review_dispatch_claim'] = [
            {'reviewer_task': name} for name in reviewers]
    if debugs is not None:
        record['high_debug'] = [{'d6': name} for name in debugs]
    if extra:
        record.update(extra)
    return record


def _registration(name, **overrides):
    record = {'schema_version': 1, 'task_id': name,
              'root_realpath': '/tasks/' + name}
    record.update(overrides)
    return record


def _facts(**overrides):
    values = {'all_tasks_ended': True, 'process_in_use': False,
              'keep_as_evidence': False, 'unique_commits': False,
              'unsaved_changes': False}
    values.update(overrides)
    return values


def _saved(name='wt-dev'):
    return tew.SavedWorktree('/private/saves/' + name + '.patch', '0' * 64, 10)


def _environment(*, registry=None, records=None, facts=None, save=None,
                 verify=None, remove=None):
    registry = registry or {}
    return SimpleNamespace(
        registry_record=lambda name: registry.get(name),
        task_records=lambda: list(records or []),
        facts=(facts if facts is not None
               else (lambda name, root, ended_id, items: _facts())),
        save_changes=(save if save is not None
                      else (lambda name, root: None)),
        verify_saved=(verify if verify is not None
                      else (lambda name, saved: False)),
        remove=(remove if remove is not None
                else (lambda names, discard: {
                    name: {'result': 'REMOVED'} for name in names})),
    )


def _registry(*names):
    return {name: _registration(name) for name in names}


class DeletionTests(unittest.TestCase):
    def test_ended_task_worktrees_are_deleted_through_the_lifecycle(self):
        calls = []

        def remove(names, discard):
            calls.append((list(names), discard))
            return {name: {'result': 'REMOVED'} for name in names}

        result = tew.end_task_worktrees(
            _record(), _environment(registry=_registry(
                'wt-dev', 'wt-review', 'wt-debug'), remove=remove))

        self.assertEqual(
            [(item.kind, item.name, item.result) for item in result.outcomes],
            [(DEVELOPER, 'wt-dev', tew.DELETED),
             (REVIEWER, 'wt-review', tew.DELETED),
             (AI_DEBUG, 'wt-debug', tew.DELETED)])
        self.assertEqual(calls, [(['wt-dev'], False),
                                 (['wt-review'], False),
                                 (['wt-debug'], False)])
        self.assertFalse(result.naming_incomplete)

    def test_unsaved_changes_are_saved_checked_then_deleted(self):
        events = []

        def save(name, root):
            events.append(('save', name))
            return _saved(name)

        def verify(name, saved):
            events.append(('verify', name))
            return True

        def remove(names, discard):
            events.append(('remove', names[0], discard))
            return {name: {'result': 'REMOVED'} for name in names}

        result = tew.end_task_worktrees(
            _record(reviewers=(), debugs=()),
            _environment(
                registry=_registry('wt-dev'),
                facts=lambda name, root, ended_id, items: _facts(
                    unsaved_changes=True),
                save=save, verify=verify, remove=remove))

        self.assertEqual(result.outcomes,
                         (tew.WorktreeOutcome(DEVELOPER, 'wt-dev', tew.DELETED),))
        self.assertEqual(events, [('save', 'wt-dev'), ('verify', 'wt-dev'),
                                  ('remove', 'wt-dev', True)])

    def test_clean_worktree_is_deleted_without_saving(self):
        events = []

        def save(name, root):
            events.append(('save', name))
            return _saved(name)

        result = tew.end_task_worktrees(
            _record(reviewers=(), debugs=()),
            _environment(registry=_registry('wt-dev'), save=save))

        self.assertEqual(result.outcomes[0].result, tew.DELETED)
        self.assertEqual(events, [])


class SaveFailureTests(unittest.TestCase):
    def _run(self, save, verify=None):
        return tew.end_task_worktrees(
            _record(reviewers=(), debugs=()),
            _environment(
                registry=_registry('wt-dev'),
                facts=lambda name, root, ended_id, items: _facts(
                    unsaved_changes=True),
                save=save, verify=verify))

    def test_save_failure_keeps_the_worktree(self):
        result = self._run(save=lambda name, root: None)
        self.assertEqual(result.outcomes[0].result, tew.KEPT)
        self.assertEqual(result.outcomes[0].reason, tew.REASON_SAVE_FAILED)

    def test_unverified_save_keeps_the_worktree(self):
        result = self._run(save=lambda name, root: _saved(name),
                           verify=lambda name, saved: False)
        self.assertEqual(result.outcomes[0].result, tew.KEPT)
        self.assertEqual(result.outcomes[0].reason, tew.REASON_SAVE_UNVERIFIED)


class KeepTests(unittest.TestCase):
    def _run(self, **facts):
        removed = []

        def remove(names, discard):
            removed.append(list(names))
            return {name: {'result': 'REMOVED'} for name in names}

        result = tew.end_task_worktrees(
            _record(reviewers=(), debugs=()),
            _environment(
                registry=_registry('wt-dev'), remove=remove,
                facts=lambda name, root, ended_id, items: _facts(**facts)))
        return result, removed

    def test_worktree_used_by_an_unfinished_task_is_kept(self):
        result, removed = self._run(all_tasks_ended=False)
        self.assertEqual((result.outcomes[0].result, result.outcomes[0].reason),
                         (tew.KEPT, tew.REASON_TASK_UNFINISHED))
        self.assertEqual(removed, [])

    def test_worktree_used_by_a_running_process_is_kept(self):
        result, removed = self._run(process_in_use=True)
        self.assertEqual((result.outcomes[0].result, result.outcomes[0].reason),
                         (tew.KEPT, tew.REASON_PROCESS_IN_USE))
        self.assertEqual(removed, [])

    def test_evidence_worktree_is_kept(self):
        result, removed = self._run(keep_as_evidence=True)
        self.assertEqual((result.outcomes[0].result, result.outcomes[0].reason),
                         (tew.KEPT, tew.REASON_EVIDENCE))
        self.assertEqual(removed, [])

    def test_worktree_with_unique_commits_is_kept(self):
        result, removed = self._run(unique_commits=True)
        self.assertEqual((result.outcomes[0].result, result.outcomes[0].reason),
                         (tew.KEPT, tew.REASON_UNIQUE_COMMITS))
        self.assertEqual(removed, [])


class UnknownFactTests(unittest.TestCase):
    def _run(self, facts):
        removed = []

        def remove(names, discard):
            removed.append(list(names))
            return {name: {'result': 'REMOVED'} for name in names}

        result = tew.end_task_worktrees(
            _record(reviewers=(), debugs=()),
            _environment(registry=_registry('wt-dev'), facts=facts,
                         remove=remove))
        return result, removed

    def test_an_unreadable_fact_keeps_the_worktree(self):
        cases = (
            (lambda name, root, ended_id, items: None,
             tew.REASON_FACT_UNKNOWN),
            (lambda name, root, ended_id, items: _facts(unique_commits=None),
             tew.REASON_FACT_UNKNOWN + ':unique_commits'),
            (lambda name, root, ended_id, items: _facts(
                all_tasks_ended=None, process_in_use=None),
             tew.REASON_FACT_UNKNOWN + ':all_tasks_ended'),
            (lambda name, root, ended_id, items: {key: True for key in ()},
             tew.REASON_FACT_UNKNOWN),
        )
        for facts, reason in cases:
            result, removed = self._run(facts)
            self.assertEqual(
                (result.outcomes[0].result, result.outcomes[0].reason),
                (tew.KEPT, reason))
            self.assertEqual(removed, [])

    def test_each_unreadable_fact_is_reported_by_its_name_in_the_end_result(self):
        for fact in tew.FACTS:
            with self.subTest(fact=fact):
                result, removed = self._run(
                    lambda name, root, ended_id, items, fact=fact:
                    _facts(**{fact: None}))
                self.assertEqual(
                    (result.outcomes[0].result, result.outcomes[0].reason),
                    (tew.KEPT, tew.REASON_FACT_UNKNOWN + ':' + fact))
                self.assertEqual(removed, [])

    def test_a_fact_finder_that_raises_keeps_the_worktree(self):
        def facts(name, root, ended_id, items):
            raise RuntimeError('synthetic fact failure')

        result, removed = self._run(facts)
        self.assertEqual((result.outcomes[0].result, result.outcomes[0].reason),
                         (tew.KEPT, tew.REASON_FACT_UNKNOWN))
        self.assertEqual(removed, [])


class RegistrationTests(unittest.TestCase):
    def _run(self, registry):
        removed = []

        def remove(names, discard):
            removed.append(list(names))
            return {name: {'result': 'REMOVED'} for name in names}

        result = tew.end_task_worktrees(
            _record(reviewers=(), debugs=()),
            _environment(registry=registry, remove=remove))
        return result, removed

    def test_unregistered_worktree_is_never_touched(self):
        result, removed = self._run({})
        self.assertEqual((result.outcomes[0].result, result.outcomes[0].reason),
                         (tew.KEPT, tew.REASON_NOT_REGISTERED))
        self.assertEqual(removed, [])

    def test_a_record_for_another_task_is_not_touched(self):
        for bad in (_registration('other-task'),
                    _registration('wt-dev', schema_version=2),
                    _registration('wt-dev', root_realpath='/tasks/other'),
                    _registration('wt-dev', root_realpath='relative/wt-dev')):
            result, removed = self._run({'wt-dev': bad})
            self.assertEqual(result.outcomes[0].result, tew.KEPT)
            self.assertEqual(result.outcomes[0].reason,
                             tew.REASON_NOT_REGISTERED)
            self.assertEqual(removed, [])


class EndedTasksTests(unittest.TestCase):
    def test_worktrees_of_an_unfinished_task_are_kept(self):
        record = _record(reviewers=(), debugs=())
        del record['completion_events']
        removed = []

        def remove(names, discard):
            removed.append(list(names))
            return {name: {'result': 'REMOVED'} for name in names}

        result = tew.end_task_worktrees(
            record, _environment(registry=_registry('wt-dev'), remove=remove))
        self.assertEqual((result.outcomes[0].result, result.outcomes[0].reason),
                         (tew.KEPT, tew.REASON_TASK_NOT_ENDED))
        self.assertEqual(removed, [])

    def test_a_repair_task_has_ended_with_the_merged_task_it_repairs(self):
        ended = _record(reviewers=(), debugs=())
        repair = {'task_id': 'repair-1',
                  'repair_packet': _repair_packet('task-root'),
                  'completion': {'executor_task_id': 'wt-dev'}}
        self.assertIs(tew._all_tasks_ended(
            'wt-dev', [ended, repair], 'task-root'), True)

    def test_a_merged_correction_ends_the_task_it_corrects(self):
        corrected = {'task_id': 'task-before',
                     'completion': {'executor_task_id': 'wt-dev'}}
        correction = _record(
            task_id='task-root', reviewers=(), debugs=(),
            extra={'continues': 'task-before'})
        self.assertIs(tew._all_tasks_ended(
            'wt-dev', [corrected, correction], 'task-root'), True)

    def test_an_open_correction_of_the_merged_task_keeps_the_worktree(self):
        ended = _record(reviewers=(), debugs=())
        correction = {'task_id': 'correction-1', 'continues': 'task-root',
                      'completion': {'executor_task_id': 'wt-dev'}}
        self.assertIs(tew._all_tasks_ended(
            'wt-dev', [ended, correction], 'task-root'), False)

    def test_an_open_repair_of_an_abandoned_task_keeps_the_worktree(self):
        abandoned = _record(reviewers=(), debugs=(),
                            extra={'abandonment': {'reason': 'synthetic'}})
        repair = {'task_id': 'repair-1',
                  'repair_packet': _repair_packet('task-root'),
                  'completion': {'executor_task_id': 'wt-dev'}}
        self.assertIs(tew._all_tasks_ended(
            'wt-dev', [abandoned, repair], 'task-root'), False)

    def test_an_open_correction_of_a_dropped_task_keeps_the_worktree(self):
        dropped = _record(reviewers=(), debugs=(),
                          extra={'lineage': {'state': 'DROPPED'}})
        del dropped['completion_events']
        correction = {'task_id': 'correction-1', 'continues': 'task-root',
                      'completion': {'executor_task_id': 'wt-dev'}}
        self.assertIs(tew._all_tasks_ended(
            'wt-dev', [dropped, correction], 'task-root'), False)

    def test_repairs_and_corrections_chain_through_one_another(self):
        corrected = {'task_id': 'task-first',
                     'completion': {'executor_task_id': 'wt-dev'}}
        middle = {'task_id': 'task-second', 'continues': 'task-first',
                  'completion': {'executor_task_id': 'wt-dev'}}
        ended = _record(task_id='task-root', reviewers=(), debugs=(),
                        extra={'continues': 'task-second'})
        repair = {'task_id': 'repair-1',
                  'repair_packet': _repair_packet('task-first'),
                  'completion': {'executor_task_id': 'wt-dev'}}
        self.assertIs(tew._all_tasks_ended(
            'wt-dev', [corrected, middle, ended, repair], 'task-root'), True)

    def test_a_task_dropped_in_its_lineage_is_ended(self):
        dropped = _record(reviewers=(), debugs=(),
                          extra={'lineage': {'state': 'DROPPED'}})
        del dropped['completion_events']
        self.assertIs(tew._all_tasks_ended(
            'wt-dev', [dropped], 'task-root'), True)

    def test_a_stopped_or_finally_failed_lineage_task_is_ended_but_not_merged(self):
        for state in ('STOPPED', 'FAILED_FINAL'):
            with self.subTest(state=state):
                ended = _record(reviewers=(), debugs=(),
                                extra={'lineage': {'state': state}})
                del ended['completion_events']
                self.assertIs(tew._all_tasks_ended(
                    'wt-dev', [ended], 'task-root'), True)
                repair = {'task_id': 'repair-1',
                          'repair_packet': _repair_packet('task-root'),
                          'completion': {'executor_task_id': 'wt-dev'}}
                self.assertIs(tew._all_tasks_ended(
                    'wt-dev', [ended, repair], 'task-root'), False)

    def test_a_stopped_task_keeps_a_worktree_another_open_task_uses(self):
        stopped = _record(reviewers=(), debugs=(),
                          extra={'lineage': {'state': 'STOPPED'}})
        del stopped['completion_events']
        other = {'task_id': 'open-1',
                 'completion': {'executor_task_id': 'wt-dev'}}
        self.assertIs(tew._all_tasks_ended(
            'wt-dev', [stopped, other], 'task-root'), False)

    def test_a_stopped_task_keeps_an_evidence_worktree(self):
        stopped = {'task_id': 'task-root',
                   'lineage': {'state': 'STOPPED'},
                   'developer': {'error_code': 'REVIEW_SENSITIVE'},
                   'completion': {'executor_task_id': 'wt-dev'}}
        self.assertIs(tew._is_evidence([stopped], 'wt-dev'), True)

    def test_another_open_task_keeps_the_worktree(self):
        ended = _record(reviewers=(), debugs=())
        other = {'task_id': 'open-1',
                 'completion': {'executor_task_id': 'wt-dev'}}
        self.assertIs(tew._all_tasks_ended(
            'wt-dev', [ended, other], 'task-root'), False)

    def test_no_task_record_means_the_answer_is_unknown(self):
        self.assertIsNone(tew._all_tasks_ended('wt-dev', [], 'task-root'))

    def test_a_sensitive_refusal_is_evidence(self):
        sensitive = {'task_id': 'blocked-1',
                     'developer': {'error_code': 'REVIEW_SENSITIVE'},
                     'completion': {'executor_task_id': 'wt-dev'}}
        plain = {'task_id': 'plain-1',
                 'developer': {'error_code': 'OTHER_REFUSAL'},
                 'completion': {'executor_task_id': 'wt-dev'}}
        self.assertIs(tew._is_evidence([sensitive], 'wt-dev'), True)
        self.assertIs(tew._is_evidence([plain], 'wt-dev'), False)

    def test_a_sensitive_error_cause_is_evidence(self):
        sensitive = {'task_id': 'blocked-2',
                     'developer': {'error_cause': 'TASK_STORE_ARTIFACT_SENSITIVE'},
                     'completion': {'executor_task_id': 'wt-dev'}}
        self.assertIs(tew._is_evidence([sensitive], 'wt-dev'), True)

    def test_a_result_persistence_rejection_is_evidence(self):
        rejected = {'task_id': 'blocked-3',
                    'developer': {
                        'error_code': 'DEVELOPER_RESULT_PERSISTENCE_REJECTED'},
                    'completion': {'executor_task_id': 'wt-dev'}}
        self.assertIs(tew._is_evidence([rejected], 'wt-dev'), True)


class UnreadableRecordTests(unittest.TestCase):
    def test_an_unreadable_task_record_keeps_the_worktree(self):
        class Store:
            def task_ids(self):
                return ['task-root', 'unreadable']

            def get(self, task_id):
                if task_id == 'unreadable':
                    raise RuntimeError('synthetic read failure')
                return _record(reviewers=(), debugs=())

        with patch.object(tew, '_common_dir', return_value=Path('/repo/.git')), \
                patch.object(tew, '_read_registry_record',
                             return_value=_registration('wt-dev')):
            environment = tew.default_environment(
                Path('/repo'), Path('/tasks'), store=Store())
            result = tew.end_task_worktrees(
                _record(reviewers=(), debugs=()), environment)

        self.assertEqual((result.outcomes[0].result, result.outcomes[0].reason),
                         (tew.KEPT, tew.REASON_FACT_UNKNOWN))


class SaveFileTests(unittest.TestCase):
    def test_new_files_are_written_to_a_private_file_and_verified(self):
        with tempfile.TemporaryDirectory() as top:
            top = Path(top)
            root = top / 'worktree'
            root.mkdir(mode=0o700)
            (root / 'new.txt').write_text('draft\n', encoding='utf-8')
            tasks = top / 'tasks'
            tasks.mkdir(mode=0o700)
            os.chmod(tasks, 0o700)

            def fake_git(cwd, *args, text=True):
                if args and args[0] == 'diff':
                    return b''
                if args and args[0] == 'ls-files':
                    return 'new.txt\0'
                return None

            with patch.object(tew, '_run_git', side_effect=fake_git):
                saved = tew._save_private('wt-dev', root, tasks)
                self.assertIsInstance(saved, tew.SavedWorktree)
                self.assertTrue(tew._verify_private(saved))

            payload = Path(saved.path).read_bytes()
            self.assertIn(b'--- file new.txt ---', payload)
            self.assertIn(b'draft', payload)
            self.assertEqual(
                stat.S_IMODE(os.stat(saved.path).st_mode), 0o600)
            self.assertEqual(
                stat.S_IMODE(os.stat(os.path.dirname(saved.path)).st_mode),
                0o700)


class NamingTests(unittest.TestCase):
    def test_malformed_record_names_no_guess_and_says_incomplete(self):
        record = {'task_id': 'task-root',
                  'completion_events': [dict(MERGE_EVENT)],
                  'completion': {'executor_task_id': ''},
                  'review_dispatch_claim': 'not-a-list'}
        result = tew.end_task_worktrees(
            record, _environment(registry=_registry('wt-dev')))
        self.assertEqual(result.outcomes, ())
        self.assertTrue(result.naming_incomplete)


class LifecycleInvocationTests(unittest.TestCase):
    def test_removal_uses_the_lifecycle_script_with_safe_flags(self):
        completed = SimpleNamespace(
            returncode=0,
            stdout='{"task_id": "wt-dev", "result": "REMOVED"}\n', stderr='')
        calls = []

        def run(command, **kwargs):
            calls.append(list(command))
            return completed

        with patch.object(tew, 'locate_resource',
                          return_value=Path('/scripts/' + tew.LIFECYCLE_SCRIPT)), \
                patch.object(tew.subprocess, 'run', side_effect=run):
            results = tew._lifecycle_remove(Path('/repo'), ['wt-dev'],
                                            discard=True)

        self.assertEqual(results['wt-dev']['result'], 'REMOVED')
        self.assertEqual(len(calls), 1)
        execute = calls[0]
        self.assertIn('--retire-task-id', execute)
        self.assertEqual(execute[execute.index('--retire-task-id') + 1],
                         'wt-dev')
        self.assertNotIn('--force', execute)
        self.assertNotIn('--force-remove', execute)
        self.assertIn('--execute-approved-retire', execute)
        self.assertIn('--discard-uncommitted', execute)
        self.assertNotIn('--retain-blocked-evidence', execute)

    def test_a_worktree_the_lifecycle_holds_back_is_kept_with_its_reason(self):
        def remove(names, discard):
            return {names[0]: {
                'result': 'RETAIN_BLOCKED',
                'reasons': ['D6_RETIRE_UNKNOWN_LOCAL_STATE']}}

        result = tew.end_task_worktrees(
            _record(reviewers=(), debugs=()),
            _environment(registry=_registry('wt-dev'), remove=remove))
        self.assertEqual((result.outcomes[0].result, result.outcomes[0].reason),
                         (tew.KEPT, 'D6_RETIRE_UNKNOWN_LOCAL_STATE'))


if __name__ == '__main__':
    unittest.main()
