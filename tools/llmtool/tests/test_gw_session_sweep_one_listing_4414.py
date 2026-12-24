"""#4414: gw-agent session sweep builds the Task id list once per sweep, plus
once per under-lock recheck when the shared list does not hold its root Task.

Real TaskStore in a temporary directory, with a project selected, so
``TaskStore.task_ids()`` reads Task records to filter by project: each record
once per store object while its file is unchanged (#5086).
Nothing is timed.

Synthetic data only; no password-, API-key-, token- or other
credential-shaped string is used.
"""

import collections
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

_LLMTOOL_ROOT = Path(__file__).resolve().parent.parent
if str(_LLMTOOL_ROOT) not in sys.path:
    sys.path.insert(0, str(_LLMTOOL_ROOT))

from llmtool import gw_agent_sessions, trust
from llmtool.developer_routes.gw_agent import open_session_home, write_session_binding
from llmtool.errors import LLMToolError
from llmtool.gw_agent_sessions import _classify_single_home, classify_homes, sweep
from llmtool.task_store import TaskStore, new_id
from llmtool.task_verification import AcceptanceCriterion, CriterionKind, TaskContract


PROJECT = 'sweep-listing-project-a'
FIXED_NOW = 2_000_000.0
VALID_SESSION_ID = '0123456789abcdef0123456789abcdef'
VALID_SCOPE_DIGEST = 'a' * 64


def _record(session, *, task_id=None):
    task_id = task_id or new_id()
    run_id = new_id()
    request = 'Synthetic gw session sweep request'
    request_sha = hashlib.sha256(request.encode()).hexdigest()
    contract = TaskContract(
        schema_version=1,
        task_id=task_id,
        contract_version=1,
        previous_digest=None,
        goal='PM intake request sha256:' + request_sha,
        authorized_scope=('pm-planning',),
        forbidden_scope=(),
        criteria=(
            AcceptanceCriterion(
                'pm_response',
                CriterionKind.ARTIFACT,
                'Record the PM reply or unavailable status.',
            ),
        ),
    )
    return {
        'schema_version': 1,
        'task_id': task_id,
        'run_id': run_id,
        'pm_session_id': session,
        'pm_provider_profile': 'pm',
        'pm_provider_type': 'codex-cli',
        'pm_model': 'gpt-6-luna',
        'backend_session_semantics': 'EPHEMERAL_SINGLE_CALL',
        'native_session_id': None,
        'state': 'PM_PENDING',
        'created_at': '2026-10-21T00:00:00Z',
        'updated_at': '2026-10-21T00:00:00Z',
        'task_contract': contract.to_dict(),
        'task_binding': contract.binding(run_id).to_dict(),
        'request': request,
        'request_sha256': request_sha,
        'response': None,
        'usage': None,
        'error_code': None,
        'record_sha256': None,
    }


def _trust(project_id):
    return SimpleNamespace(
        project_id=project_id,
        binding_sha256='1' * 64,
        sha256='2' * 64,
    )


def _fake_runner(cmd, env=None, stdin=None, timeout=None):
    return subprocess.CompletedProcess(cmd, returncode=0)


class GwSessionSweepOneListingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / 'store' / 'task-store'
        self.root.mkdir(parents=True, mode=0o700)
        self.sessions_dir = self.root.parent / 'gw-agent-sessions'
        self.sessions_dir.mkdir(parents=True, mode=0o700)
        self.session = 'pm-' + new_id()

        env = patch.dict(os.environ, {trust.PROJECT_ENV: PROJECT})
        env.start()
        self.addCleanup(env.stop)
        selected = patch.object(
            TaskStore,
            '_selected_trust',
            staticmethod(lambda: _trust(PROJECT)),
        )
        selected.start()
        self.addCleanup(selected.stop)
        self.store = TaskStore(self.root)

    def _create_task(self, *, ended=False, task_id=None):
        created = self.store.create(_record(self.session, task_id=task_id))
        tid = created['task_id']
        if ended:
            self.store.abandon(
                tid,
                pm_session_id=self.session,
                reason='synthetic-abandonment',
            )
        return tid

    def _create_home(self, executor_id, root_id=None, *, age_days=None):
        home = open_session_home(self.root, executor_id)
        if root_id is not None:
            write_session_binding(
                home,
                root_task_id=root_id,
                executor_task_id=executor_id,
                session_id=VALID_SESSION_ID,
                data_class='synthetic',
                scope_digest=VALID_SCOPE_DIGEST,
            )
        if age_days is not None:
            mtime = FIXED_NOW - age_days * 86400
            for child in home.iterdir():
                os.utime(child, (mtime, mtime))
            os.utime(home, (mtime, mtime))
        return home

    def test_sweep_builds_task_id_list_once_plus_each_unlisted_recheck(self):
        open_1 = self._create_task(ended=False)
        open_2 = self._create_task(ended=False)
        ended_1 = self._create_task(ended=True)
        ended_2 = self._create_task(ended=True)
        self._create_task(ended=False)  # Extra Task in store without a home.

        home_open_1 = self._create_home('task-exec-open-01', open_1, age_days=30)
        home_open_2 = self._create_home('task-exec-open-02', open_2, age_days=1)
        home_orphan_rec = self._create_home('task-exec-orphan-rec-01', new_id(), age_days=1)
        home_ended_1 = self._create_home('task-exec-ended-01', ended_1)
        home_ended_2 = self._create_home('task-exec-ended-02', ended_2)
        home_orphan_exp_1 = self._create_home('task-exec-orphan-exp-01', new_id(), age_days=8)
        home_orphan_exp_2 = self._create_home('task-exec-orphan-exp-02', new_id(), age_days=9)

        list_calls = 0
        raw_reads = collections.Counter()
        orig_task_ids = TaskStore.task_ids
        orig_read_raw = TaskStore._read_raw_at

        def counting_task_ids(store_self):
            nonlocal list_calls
            list_calls += 1
            return orig_task_ids(store_self)

        def counting_read_raw(store_self, directory, task_id):
            raw_reads[task_id] += 1
            return orig_read_raw(store_self, directory, task_id)

        with patch.object(TaskStore, 'task_ids', counting_task_ids), \
                patch.object(TaskStore, '_read_raw_at', counting_read_raw):
            results = sweep(self.store, now=FIXED_NOW, runner=_fake_runner)

        by_id = {item['executor_task_id']: item['outcome'] for item in results}
        self.assertEqual(by_id['task-exec-open-01'], 'SKIPPED_OPEN')
        self.assertEqual(by_id['task-exec-open-02'], 'SKIPPED_OPEN')
        self.assertEqual(by_id['task-exec-orphan-rec-01'], 'SKIPPED_OPEN')
        self.assertEqual(by_id['task-exec-ended-01'], 'ENDED')
        self.assertEqual(by_id['task-exec-ended-02'], 'ENDED')
        self.assertEqual(by_id['task-exec-orphan-exp-01'], 'ORPHAN_REMOVED')
        self.assertEqual(by_id['task-exec-orphan-exp-02'], 'ORPHAN_REMOVED')

        self.assertTrue(home_open_1.exists())
        self.assertTrue(home_open_2.exists())
        self.assertTrue(home_orphan_rec.exists())
        self.assertFalse(home_ended_1.exists())
        self.assertFalse(home_ended_2.exists())
        self.assertFalse(home_orphan_exp_1.exists())
        self.assertFalse(home_orphan_exp_2.exists())

        # 1 shared listing + 2 under-lock rechecks for the 2 unlisted ORPHAN_EXPIRED homes.
        self.assertEqual(list_calls, 3)
        # The first listing reads the 5 tasks and the other 2 read no unchanged
        # record again (#5086), plus get() reads: 1 per OPEN, 2 per ENDED.
        self.assertEqual(sum(raw_reads.values()), 5 + 2 + 4)

    def test_classify_and_sweep_decisions_match_main(self):
        open_tid = self._create_task(ended=False)
        ended_tid = self._create_task(ended=True)

        self._create_home('task-exec-open-10', open_tid, age_days=20)
        self._create_home('task-exec-orphan-rec-10', new_id(), age_days=2)
        self._create_home('task-exec-ended-10', ended_tid)
        self._create_home('task-exec-orphan-exp-10', new_id(), age_days=10)

        entries = sorted(self.sessions_dir.iterdir(), key=lambda p: p.name)
        main_classified = [
            {
                'executor_task_id': entry.name,
                'state': _classify_single_home(entry, self.store, FIXED_NOW, check_lock=True),
            }
            for entry in entries
        ]
        self.assertEqual(classify_homes(self.store, now=FIXED_NOW), main_classified)
        self.assertEqual(
            {item['executor_task_id']: item['state'] for item in main_classified},
            {
                'task-exec-open-10': 'OPEN',
                'task-exec-orphan-rec-10': 'ORPHAN_RECENT',
                'task-exec-ended-10': 'ENDED',
                'task-exec-orphan-exp-10': 'ORPHAN_EXPIRED',
            },
        )

        outcomes = {
            item['executor_task_id']: item['outcome']
            for item in sweep(self.store, now=FIXED_NOW, runner=_fake_runner)
        }
        self.assertEqual(
            outcomes,
            {
                'task-exec-open-10': 'SKIPPED_OPEN',
                'task-exec-orphan-rec-10': 'SKIPPED_OPEN',
                'task-exec-ended-10': 'ENDED',
                'task-exec-orphan-exp-10': 'ORPHAN_REMOVED',
            },
        )

    def test_listing_failure_removes_no_home_that_main_keeps(self):
        open_tid = self._create_task(ended=False)
        ended_tid = self._create_task(ended=True)

        home_open_old = self._create_home('task-exec-open-old-20', open_tid, age_days=30)
        home_orphan_rec = self._create_home('task-exec-orphan-rec-20', new_id(), age_days=1)
        home_ended = self._create_home('task-exec-ended-20', ended_tid)
        home_orphan_exp = self._create_home('task-exec-orphan-exp-20', new_id(), age_days=8)

        def failing_task_ids(_store_self):
            raise LLMToolError('TASK_STORE_UNAVAILABLE')

        with patch.object(TaskStore, 'task_ids', failing_task_ids):
            entries = sorted(self.sessions_dir.iterdir(), key=lambda p: p.name)
            main_classified = [
                {
                    'executor_task_id': entry.name,
                    'state': _classify_single_home(entry, self.store, FIXED_NOW, check_lock=True),
                }
                for entry in entries
            ]
            self.assertEqual(classify_homes(self.store, now=FIXED_NOW), main_classified)
            self.assertEqual(
                {item['executor_task_id']: item['state'] for item in main_classified},
                {
                    'task-exec-open-old-20': 'OPEN',
                    'task-exec-orphan-rec-20': 'OPEN',
                    'task-exec-ended-20': 'ENDED',
                    'task-exec-orphan-exp-20': 'OPEN',
                },
            )

            results = sweep(self.store, now=FIXED_NOW, runner=_fake_runner)

        outcomes = {item['executor_task_id']: item['outcome'] for item in results}
        self.assertEqual(
            outcomes,
            {
                'task-exec-open-old-20': 'SKIPPED_OPEN',
                'task-exec-orphan-rec-20': 'SKIPPED_OPEN',
                'task-exec-ended-20': 'ENDED',
                'task-exec-orphan-exp-20': 'SKIPPED_OPEN',
            },
        )
        self.assertTrue(home_open_old.exists())
        self.assertTrue(home_orphan_rec.exists())
        self.assertFalse(home_ended.exists())
        self.assertTrue(home_orphan_exp.exists())

    def test_root_task_recorded_after_listing_is_seen_by_second_look_and_kept(self):
        open_tid = self._create_task(ended=False)
        ended_tid = self._create_task(ended=True)
        late_root_id = new_id()

        self._create_home('task-exec-open-30', open_tid)
        home_ended = self._create_home('task-exec-ended-30', ended_tid)
        home_late = self._create_home('task-exec-late-30', late_root_id, age_days=8)

        list_calls = 0
        orig_task_ids = TaskStore.task_ids

        def listing_then_concurrent_create(store_self):
            nonlocal list_calls
            list_calls += 1
            ids = orig_task_ids(store_self)
            if list_calls == 1:
                self._create_task(ended=False, task_id=late_root_id)
            return ids

        with patch.object(TaskStore, 'task_ids', listing_then_concurrent_create):
            results = sweep(self.store, now=FIXED_NOW, runner=_fake_runner)

        outcomes = {item['executor_task_id']: item['outcome'] for item in results}
        self.assertEqual(outcomes['task-exec-open-30'], 'SKIPPED_OPEN')
        self.assertEqual(outcomes['task-exec-ended-30'], 'ENDED')
        self.assertEqual(outcomes['task-exec-late-30'], 'SKIPPED_OPEN')
        self.assertEqual(list_calls, 2)
        self.assertFalse(home_ended.exists())
        self.assertTrue(home_late.exists())


if __name__ == '__main__':
    unittest.main()
