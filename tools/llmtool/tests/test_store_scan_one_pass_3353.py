"""#3353: one pass over the Task store for the lineage counts, the worktree
cleanup and the inbox.

Real TaskStore in a temporary directory, with a project selected, so the
store's listing of Task ids hides other projects' records. Record reads are
counted at ``TaskStore._read_raw_at`` (each call opens, reads and parses one
record file); nothing is timed. "Main" is the unchanged listing-then-get path,
reached by reporting the store as not eligible for the one-pass scan.

Synthetic data only; no password-, API-key-, token- or other
credential-shaped string is used.
"""

import collections
import hashlib
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

_LLMTOOL_ROOT = Path(__file__).resolve().parent.parent
if str(_LLMTOOL_ROOT) not in sys.path:
    sys.path.insert(0, str(_LLMTOOL_ROOT))

from llmtool import active_pm_inbox, lineage_counts, trust
from llmtool import task_end_worktrees as tew
from llmtool import task_store as task_store_module
from llmtool import task_submission_cli
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore, new_id
from llmtool.task_verification import AcceptanceCriterion, CriterionKind, TaskContract


PROJECT = 'scan-project-a'
OTHER_PROJECT = 'scan-project-b'


def _record(session):
    task_id, run_id = new_id(), new_id()
    request = 'Synthetic one-pass scan request'
    request_sha = hashlib.sha256(request.encode()).hexdigest()
    contract = TaskContract(
        schema_version=1, task_id=task_id, contract_version=1,
        previous_digest=None, goal='PM intake request sha256:' + request_sha,
        authorized_scope=('pm-planning',), forbidden_scope=(),
        criteria=(AcceptanceCriterion('pm_response', CriterionKind.ARTIFACT,
                                      'Record the PM reply or unavailable status.'),),
    )
    return {
        'schema_version': 1, 'task_id': task_id, 'run_id': run_id,
        'pm_session_id': session, 'pm_provider_profile': 'pm',
        'pm_provider_type': 'codex-cli', 'pm_model': 'gpt-6-luna',
        'backend_session_semantics': 'EPHEMERAL_SINGLE_CALL', 'native_session_id': None,
        'state': 'PM_PENDING', 'created_at': '2026-10-21T00:00:00Z',
        'updated_at': '2026-10-21T00:00:00Z', 'task_contract': contract.to_dict(),
        'task_binding': contract.binding(run_id).to_dict(), 'request': request,
        'request_sha256': request_sha, 'response': None, 'usage': None,
        'error_code': None, 'record_sha256': None,
    }


def _trust(project_id):
    return SimpleNamespace(project_id=project_id, binding_sha256='1' * 64,
                           sha256='2' * 64)


class OnePassScanTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / 'tasks'
        self.session = 'pm-' + new_id()
        env = patch.dict(os.environ, {trust.PROJECT_ENV: PROJECT})
        env.start()
        self.addCleanup(env.stop)
        self.selected = [PROJECT]
        selected = patch.object(TaskStore, '_selected_trust',
                                staticmethod(lambda: _trust(self.selected[0])))
        selected.start()
        self.addCleanup(selected.stop)
        self.store = TaskStore(self.root)
        self.mine = self.store.create(_record(self.session))['task_id']
        self.own = sorted([self.mine] + [
            self.store.create(_record('pm-' + new_id()))['task_id'] for _ in range(2)])
        self.selected[0] = OTHER_PROJECT
        self.other = TaskStore(self.root).create(_record(self.session))['task_id']
        self.selected[0] = PROJECT
        self.assertEqual(self.store.task_ids(), self.own)

    # -- the three callers, run on main's path or the one-pass path ---------

    @staticmethod
    def _main_path():
        """Report the store as not eligible: every caller takes main's code."""
        return _Patches(patch.object(task_store_module, 'scans_in_one_pass',
                                     return_value=False),
                        patch.object(active_pm_inbox, 'scans_in_one_pass',
                                     return_value=False))

    def _lineage(self):
        return lineage_counts.store_records(self.store)

    def _worktree(self):
        with patch.object(tew, '_common_dir', return_value=Path('/repo/.git')):
            environment = tew.default_environment(
                Path('/repo'), Path('/tasks'), store=self.store)
        try:
            return 'records', environment.task_records()
        except Exception as exc:
            return 'raised', type(exc), getattr(exc, 'task_store_error_code', None)

    def _inbox(self):
        with patch.object(active_pm_inbox, 'TaskStatusIndex',
                          side_effect=lambda store: SimpleNamespace(enabled=False)), \
                patch.object(task_submission_cli, '_active_pm_runtime',
                             return_value=True):
            return active_pm_inbox._session_records(self.store, self.session)

    def _callers(self):
        return {'lineage': self._lineage, 'worktree': self._worktree,
                'inbox': self._inbox}

    def _answers(self):
        return {name: call() for name, call in self._callers().items()}

    def _read_counts(self, call):
        counts = collections.Counter()
        original = TaskStore._read_raw_at

        def counting(store, directory, task_id):
            counts[task_id] += 1
            return original(store, directory, task_id)

        with patch.object(TaskStore, '_read_raw_at', counting):
            call()
        return dict(counts)

    # -- acceptance ---------------------------------------------------------

    def test_one_scan_of_each_caller_reads_each_record_once(self):
        every_file = self.own + [self.other]
        # setUp listed the store with this object, so the listing reads no
        # unchanged record again (#5086): only the get() of each own record.
        before = {task_id: 1 for task_id in self.own}
        after = {task_id: 1 for task_id in every_file}
        for name, call in self._callers().items():
            with self.subTest(caller=name):
                with self._main_path():
                    self.assertEqual(self._read_counts(call), before)
                self.assertEqual(self._read_counts(call), after)

    def test_one_pass_returns_what_listing_then_reading_returns(self):
        listed = [(task_id, self.store.get(task_id), None)
                  for task_id in self.store.task_ids()]
        scanned = self.store.scan_records()
        self.assertEqual(scanned, listed)
        self.assertEqual([entry[0] for entry in scanned], self.own)
        self.assertNotIn(self.other, [entry[0] for entry in scanned])
        with self._main_path():
            main = self._answers()
        self.assertEqual(self._answers(), main)
        self.assertEqual(sorted(main['lineage']), self.own)
        self.assertEqual([record['task_id'] for record in main['worktree'][1]], self.own)
        # The other project's Task names this PM session too; only ours is returned.
        self.assertEqual([record['task_id'] for record in main['inbox'][0]],
                         [self.mine])
        self.assertEqual(main['inbox'][1], 0)

    def test_in_doubt_answers_are_main_answers(self):
        def unreadable_record():
            path = self.root / (new_id() + '.json')
            path.write_text('{')
            os.chmod(path, 0o600)
            return path

        def vanished_record():
            listing = TaskStore._all_task_ids

            def with_gone(store):
                return sorted(listing(store) + [new_id()])
            return patch.object(TaskStore, '_all_task_ids', with_gone)

        cases = {'unreadable': (unreadable_record, None),
                 'changed under the scan': (None, vanished_record)}
        for name, (setup, during) in cases.items():
            with self.subTest(case=name):
                path = setup() if setup is not None else None
                with during() if during is not None else _Patches():
                    with self._main_path():
                        main = self._answers()
                    one_pass = self._answers()
                if path is not None:
                    path.unlink()
                self.assertEqual(one_pass, main)
                self.assertIsNone(main['lineage'])
                self.assertEqual(main['worktree'][0], 'raised')
                self.assertEqual(main['inbox'][1], 1)

        # Scan limit: the three visible records count, the hidden one does not.
        for limit, expect_none in ((2, True), (3, False)):
            with self.subTest(limit=limit), \
                    patch.object(lineage_counts, 'STORE_SCAN_MAX', limit):
                with self._main_path():
                    main = self._lineage()
                self.assertEqual(self._lineage(), main)
                self.assertEqual(main is None, expect_none)

    def test_stand_in_store_or_replaced_store_type_reads_as_main(self):
        # A caller that puts a stand-in in place of the store type (as the chat
        # TUI tests do) or hands over a store that is not a TaskStore gets "no"
        # without an error, and each caller lists then reads as on main.
        records = {task_id: self.store.get(task_id) for task_id in self.own}
        reads = collections.Counter()

        class StandIn:
            def task_ids(self):
                return list(records)

            def get(self, task_id):
                reads[task_id] += 1
                return records[task_id]

        stand_in = StandIn()
        self.assertFalse(task_store_module.scans_in_one_pass(stand_in))
        with patch('llmtool.task_store.TaskStore', return_value=stand_in):
            self.assertFalse(task_store_module.scans_in_one_pass(stand_in))
            self.assertFalse(task_store_module.scans_in_one_pass(self.store))
            with patch.object(active_pm_inbox, 'TaskStatusIndex',
                              side_effect=lambda store: SimpleNamespace(enabled=False)), \
                    patch.object(task_submission_cli, '_active_pm_runtime',
                                 return_value=True):
                inbox = active_pm_inbox._session_records(stand_in, self.session)
            lineage = lineage_counts.store_records(stand_in)
            with patch.object(tew, '_common_dir', return_value=Path('/repo/.git')):
                environment = tew.default_environment(
                    Path('/repo'), Path('/tasks'), store=stand_in)
            worktree = environment.task_records()
        self.assertEqual([record['task_id'] for record in inbox[0]], [self.mine])
        self.assertEqual(inbox[1], 0)
        self.assertEqual(lineage, records)
        self.assertEqual([record['task_id'] for record in worktree], self.own)
        self.assertEqual(dict(reads), {task_id: 3 for task_id in self.own})
        # With the real type back in place the real store scans in one pass again.
        self.assertTrue(task_store_module.scans_in_one_pass(self.store))


class _Patches:
    """Enter several patches as one context manager (none for no patches)."""

    def __init__(self, *patches):
        self._patches = patches

    def __enter__(self):
        for item in self._patches:
            item.start()
        return self

    def __exit__(self, *exc):
        for item in reversed(self._patches):
            item.stop()
        return False


if __name__ == '__main__':
    unittest.main()
