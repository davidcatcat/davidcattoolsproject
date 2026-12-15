"""#4026 narrow: repair-run, refusal-evidence and named-list closure decisions.

These tests use synthetic Task records only: hex Task IDs, state names and
small evidence dictionaries. The refusal code below is a labelled synthetic
code (no credential-shaped text). No real Task, worktree or store is touched;
the CLI test injects its own store and mocks the worktree cleanup.
"""

import copy
import io
import json
import os
import unittest
from types import SimpleNamespace
from unittest import mock

from llmtool import dead_run_closure as closure
from llmtool import dead_run_closure_cli as cmd
from llmtool import start_failure
from llmtool import task_end_worktrees
from llmtool import task_submission_cli

PM = 'pm-dead-run-narrow-4026'


def _task_id(char):
    return char * 32


def _developer(**changes):
    value = {'state': 'DEVELOPER_UNAVAILABLE', 'artifact': None,
             'artifact_sha256': None}
    value.update(changes)
    return value


def _record(task_id, **changes):
    value = {'task_id': task_id, 'pm_session_id': PM,
             'record_sha256': ('%064x' % int(task_id[0], 16)),
             'developer': _developer()}
    value.update(changes)
    return value


def _packet(original):
    """A canonical repair packet naming ``original`` (the stored format)."""
    return start_failure.canonical({
        'task': original,
        'pr': 4094,
        'executor_task': 'synthetic-executor',
        'failed_head': '8' * 40,
        'version': 1,
        'verdict_comment_id': 0,
        'findings_count': 0,
        'reviewer_text_excerpt_untrusted_data': 'synthetic excerpt',
    })


def _reason(result, task_id):
    for item in result['left_out']:
        if item['task_id'] == task_id:
            return item['reason']
    return None


class DeadRunClosureNarrowTests(unittest.TestCase):
    def test_a_dead_repair_run_waits_for_the_task_it_repairs(self):
        original = _task_id('a')
        repairer = _task_id('b')
        before = closure.dead_run_closure(
            [_record(original),
             _record(repairer, repair_packet=_packet(original))], PM)
        self.assertEqual(before['safe_to_end'], [])
        self.assertEqual(_reason(before, repairer),
                         closure.REPAIRED_TASK_NOT_ENDED)
        after = closure.dead_run_closure(
            [_record(original, lineage={'state': 'CLOSED'}),
             _record(repairer, repair_packet=_packet(original))], PM)
        self.assertEqual(after['safe_to_end'], [repairer])
        self.assertIsNone(_reason(after, repairer))

    def test_a_run_whose_refusal_the_cleanup_keeps_is_left_out(self):
        # Labelled synthetic refusal code: no credential-shaped string.
        refused = _task_id('c')
        result = closure.dead_run_closure(
            [_record(refused, refusal_code='SYNTHETIC_SENSITIVE')], PM)
        self.assertEqual(result['safe_to_end'], [])
        self.assertEqual(_reason(result, refused), closure.REFUSAL_EVIDENCE)
        # The cleanup's own test decides, so a second copy would miss this.
        with mock.patch.object(task_end_worktrees, '_refusal_sensitive',
                               return_value=True) as cleanup_test:
            patched = closure.dead_run_closure([_record(_task_id('d'))], PM)
        self.assertEqual(cleanup_test.call_count, 1)
        self.assertEqual(patched['safe_to_end'], [])
        self.assertEqual(_reason(patched, _task_id('d')),
                         closure.REFUSAL_EVIDENCE)


class _Store:
    def __init__(self, records):
        self.records = {item['task_id']: copy.deepcopy(item) for item in records}
        self.abandoned = []
        self.root = None

    def task_ids(self):
        return sorted(self.records)

    def get(self, task_id):
        return copy.deepcopy(self.records[task_id])

    def abandon(self, task_id, *, pm_session_id, reason,
                expected_record_sha256=None):
        current = self.records[task_id]
        if current.get('abandonment') is not None:
            return copy.deepcopy(current)
        current['abandonment'] = {'reason': reason,
                                  'pm_session_id': pm_session_id}
        self.abandoned.append(task_id)
        return copy.deepcopy(current)


def _args(execute=False, tasks=None):
    args = SimpleNamespace(pm_session=PM, execute=execute)
    if tasks is not None:
        args.tasks = tasks
    return args


def _run(store, execute=False, tasks=None):
    out = io.StringIO()
    with mock.patch.dict(os.environ, {'CLAUDE_CODE_SESSION_ID': PM, 'CODEX_THREAD_ID': ''}):
        code = cmd.run_task_dead_run_closure(
            _args(execute, tasks), store=store, stdout=out)
    return code, json.loads(out.getvalue())


class DeadRunClosureCliNarrowTests(unittest.TestCase):
    def test_a_named_list_ends_only_the_listed_tasks_the_decision_names(self):
        safe = _task_id('a')
        unlisted = _task_id('b')
        running = _task_id('c')
        store = _Store([_record(safe), _record(unlisted),
                        _record(running, developer=_developer(
                            state='DEVELOPER_DISPATCHING'))])
        with mock.patch.object(task_submission_cli, '_with_task_worktrees',
                               side_effect=lambda ended, _r, _s: ended), \
                mock.patch('llmtool.gw_agent_sessions.sweep_quietly'):
            code, result = _run(store, execute=True, tasks=[safe, running])
        self.assertEqual(code, 0)
        self.assertEqual(store.abandoned, [safe])
        self.assertEqual(result['ended_count'], 1)
        self.assertEqual(
            result['named_left_out'],
            [{'task_id': running, 'reason': 'RUN_NOT_FINISHED'}])
        self.assertIsNone(store.records[running].get('abandonment'))
        self.assertIsNone(store.records[unlisted].get('abandonment'))

    def test_a_named_list_ends_nothing_without_execute(self):
        safe = _task_id('a')
        other = _task_id('b')
        store = _Store([_record(safe), _record(other)])
        before = copy.deepcopy(store.records)
        code, result = _run(store, tasks=[other])
        self.assertEqual(code, 0)
        self.assertFalse(result['execute'])
        self.assertEqual(result['would_end'], [other])
        self.assertEqual(store.abandoned, [])
        self.assertEqual(store.records, before)

    def test_without_a_list_the_plan_ends_nothing_and_lists_the_safe_tasks(self):
        safe = _task_id('a')
        store = _Store([_record(safe)])
        before = copy.deepcopy(store.records)
        code, result = _run(store)
        self.assertEqual(code, 0)
        self.assertFalse(result['execute'])
        self.assertEqual(result['would_end'], [safe])
        self.assertEqual(result['would_end_count'], 1)
        self.assertEqual(store.abandoned, [])
        self.assertEqual(store.records, before)


if __name__ == '__main__':
    unittest.main()
