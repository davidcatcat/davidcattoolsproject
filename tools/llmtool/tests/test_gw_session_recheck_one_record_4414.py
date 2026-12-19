"""#4414: gw-agent session sweep re-check asks TaskStore about one root only.

Real TaskStore in a temporary directory, with a project selected, so
``TaskStore.task_ids()`` reads every Task record to filter by project.
Record reads are counted at ``TaskStore._read_raw_at`` (as in
``tests/test_store_scan_one_pass_3353.py``); nothing is timed.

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
from llmtool.gw_agent_sessions import sweep
from llmtool.task_store import TaskStore, new_id
from llmtool.task_verification import AcceptanceCriterion, CriterionKind, TaskContract


PROJECT = 'recheck-project-a'
OTHER_PROJECT = 'recheck-project-b'
FIXED_NOW = 2_000_000.0
VALID_SESSION_ID = '0123456789abcdef0123456789abcdef'
VALID_SCOPE_DIGEST = 'a' * 64


def _record(session, *, task_id=None):
    task_id = task_id or new_id()
    run_id = new_id()
    request = 'Synthetic gw session recheck request'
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


class GwSessionRecheckOneRecordTests(unittest.TestCase):
    def _make_env(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        root = base / 'store' / 'task-store'
        root.mkdir(parents=True, mode=0o700)
        sessions_dir = root.parent / 'gw-agent-sessions'
        sessions_dir.mkdir(parents=True, mode=0o700)
        session = 'pm-' + new_id()
        selected = [PROJECT]

        env_patch = patch.dict(os.environ, {trust.PROJECT_ENV: PROJECT})
        env_patch.start()
        self.addCleanup(env_patch.stop)
        trust_patch = patch.object(
            TaskStore,
            '_selected_trust',
            staticmethod(lambda: _trust(selected[0])),
        )
        trust_patch.start()
        self.addCleanup(trust_patch.stop)

        store = TaskStore(root)
        return SimpleNamespace(
            root=root,
            sessions_dir=sessions_dir,
            session=session,
            selected=selected,
            store=store,
        )

    @staticmethod
    def _create_task(ctx, *, ended=False, project=PROJECT, task_id=None):
        previous = ctx.selected[0]
        ctx.selected[0] = project
        try:
            writer = TaskStore(ctx.root)
            created = writer.create(_record(ctx.session, task_id=task_id))
            tid = created['task_id']
            if ended:
                writer.abandon(
                    tid,
                    pm_session_id=ctx.session,
                    reason='synthetic-abandonment',
                )
            return tid
        finally:
            ctx.selected[0] = previous

    @staticmethod
    def _create_unreadable(ctx):
        tid = new_id()
        path = ctx.root / f'{tid}.json'
        path.write_text('{')
        os.chmod(path, 0o600)
        return tid

    @staticmethod
    def _create_home(ctx, executor_id, root_id, *, age_days=None):
        home = open_session_home(ctx.root, executor_id)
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

    @staticmethod
    def _count_raw_reads(fn):
        counts = collections.Counter()
        original = TaskStore._read_raw_at

        def counting(store_self, directory, task_id):
            counts[task_id] += 1
            return original(store_self, directory, task_id)

        with patch.object(TaskStore, '_read_raw_at', counting):
            result = fn()
        return result, dict(counts)

    def test_task_listed_agrees_with_task_ids(self):
        ctx = self._make_env()
        listed_id = self._create_task(ctx, ended=False, project=PROJECT)
        other_id = self._create_task(ctx, ended=False, project=OTHER_PROJECT)
        absent_id = new_id()
        unreadable_id = self._create_unreadable(ctx)

        listed_ids = set(ctx.store.task_ids())
        cases = (
            ('listed', listed_id, True, 1),
            ('absent', absent_id, False, 0),
            ('other_project', other_id, False, 1),
            ('unreadable', unreadable_id, True, 1),
            ('invalid', 'not-a-task-id', False, 0),
        )
        for label, tid, expected, expected_reads in cases:
            with self.subTest(case=label):
                self.assertEqual(tid in listed_ids, expected)
                got, counts = self._count_raw_reads(lambda: ctx.store.task_listed(tid))
                self.assertEqual(got, expected)
                self.assertEqual(sum(counts.values()), expected_reads)
                if expected_reads:
                    self.assertEqual(counts, {tid: 1})

        with patch.object(os, 'listdir', side_effect=OSError('unreadable')):
            with self.assertRaises(LLMToolError) as list_err:
                ctx.store.task_ids()
            with self.assertRaises(LLMToolError) as one_err:
                ctx.store.task_listed(listed_id)
        self.assertEqual(
            one_err.exception.task_store_error_code,
            list_err.exception.task_store_error_code,
        )

    def test_sweep_recheck_unlisted_roots_costs_at_most_one_read_and_no_whole_listing(self):
        ctx = self._make_env()
        open_tid = self._create_task(ctx, ended=False, project=PROJECT)
        ended_tid = self._create_task(ctx, ended=True, project=PROJECT)
        extra_1 = self._create_task(ctx, ended=False, project=PROJECT)
        extra_2 = self._create_task(ctx, ended=False, project=PROJECT)
        other_tid = self._create_task(ctx, ended=False, project=OTHER_PROJECT)
        absent_1 = new_id()
        absent_2 = new_id()

        home_open = self._create_home(ctx, 'task-exec-open-01', open_tid, age_days=30)
        home_ended = self._create_home(ctx, 'task-exec-ended-01', ended_tid)
        home_absent_1 = self._create_home(ctx, 'task-exec-absent-01', absent_1, age_days=8)
        home_absent_2 = self._create_home(ctx, 'task-exec-absent-02', absent_2, age_days=9)
        home_other = self._create_home(ctx, 'task-exec-other-01', other_tid, age_days=8)

        results, counts = self._count_raw_reads(
            lambda: sweep(ctx.store, now=FIXED_NOW, runner=_fake_runner)
        )
        outcomes = {item['executor_task_id']: item['outcome'] for item in results}
        self.assertEqual(
            outcomes,
            {
                'task-exec-open-01': 'SKIPPED_OPEN',
                'task-exec-ended-01': 'ENDED',
                'task-exec-absent-01': 'ORPHAN_REMOVED',
                'task-exec-absent-02': 'ORPHAN_REMOVED',
                'task-exec-other-01': 'ORPHAN_REMOVED',
            },
        )
        self.assertTrue(home_open.exists())
        self.assertFalse(home_ended.exists())
        self.assertFalse(home_absent_1.exists())
        self.assertFalse(home_absent_2.exists())
        self.assertFalse(home_other.exists())

        # Unrelated store records are read only once (for the initial shared listing).
        self.assertEqual(counts.get(extra_1), 1)
        self.assertEqual(counts.get(extra_2), 1)
        # Unlisted absent roots cost 0 raw reads; other-project root costs 1 in recheck (+1 initial).
        self.assertEqual(counts.get(absent_1, 0), 0)
        self.assertEqual(counts.get(absent_2, 0), 0)
        self.assertEqual(counts.get(other_tid), 2)

    def test_sweep_outcomes_match_main_for_all_root_kinds(self):
        def run_scenario(*, main_path):
            ctx = self._make_env()
            open_tid = self._create_task(ctx, ended=False, project=PROJECT)
            ended_tid = self._create_task(ctx, ended=True, project=PROJECT)
            other_tid = self._create_task(ctx, ended=False, project=OTHER_PROJECT)
            unreadable_tid = self._create_unreadable(ctx)

            self._create_home(ctx, 'task-exec-open-10', open_tid, age_days=20)
            self._create_home(ctx, 'task-exec-ended-10', ended_tid)
            self._create_home(ctx, 'task-exec-absent-exp-10', new_id(), age_days=8)
            self._create_home(ctx, 'task-exec-absent-rec-10', new_id(), age_days=1)
            self._create_home(ctx, 'task-exec-other-exp-10', other_tid, age_days=8)
            self._create_home(ctx, 'task-exec-unreadable-10', unreadable_tid, age_days=8)

            if main_path:
                with patch.object(gw_agent_sessions, 'scans_in_one_pass', return_value=False):
                    results = sweep(ctx.store, now=FIXED_NOW, runner=_fake_runner)
            else:
                results = sweep(ctx.store, now=FIXED_NOW, runner=_fake_runner)
            return {item['executor_task_id']: item['outcome'] for item in results}

        main_outcomes = run_scenario(main_path=True)
        new_outcomes = run_scenario(main_path=False)
        self.assertEqual(new_outcomes, main_outcomes)
        self.assertEqual(
            new_outcomes,
            {
                'task-exec-open-10': 'SKIPPED_OPEN',
                'task-exec-ended-10': 'ENDED',
                'task-exec-absent-exp-10': 'ORPHAN_REMOVED',
                'task-exec-absent-rec-10': 'SKIPPED_OPEN',
                'task-exec-other-exp-10': 'ORPHAN_REMOVED',
                'task-exec-unreadable-10': 'SKIPPED_OPEN',
            },
        )

    def test_recheck_error_treated_as_failed_listing_on_main(self):
        def run_with_recheck_failure(*, main_path):
            ctx = self._make_env()
            ended_tid = self._create_task(ctx, ended=True, project=PROJECT)
            self._create_home(ctx, 'task-exec-ended-20', ended_tid)
            self._create_home(ctx, 'task-exec-absent-exp-20', new_id(), age_days=8)

            if main_path:
                orig_task_ids = TaskStore.task_ids
                calls = 0

                def fail_second_list(store_self):
                    nonlocal calls
                    calls += 1
                    if calls == 1:
                        return orig_task_ids(store_self)
                    raise LLMToolError('TASK_STORE_UNAVAILABLE')

                with patch.object(TaskStore, 'task_ids', fail_second_list):
                    results = sweep(ctx.store, now=FIXED_NOW, runner=_fake_runner)
            else:
                with patch.object(
                    TaskStore,
                    'task_listed',
                    side_effect=LLMToolError('TASK_STORE_UNAVAILABLE'),
                ):
                    results = sweep(ctx.store, now=FIXED_NOW, runner=_fake_runner)
            return {item['executor_task_id']: item['outcome'] for item in results}

        main_outcomes = run_with_recheck_failure(main_path=True)
        new_outcomes = run_with_recheck_failure(main_path=False)
        self.assertEqual(new_outcomes, main_outcomes)
        self.assertEqual(
            new_outcomes,
            {
                'task-exec-ended-20': 'ENDED',
                'task-exec-absent-exp-20': 'SKIPPED_OPEN',
            },
        )


if __name__ == '__main__':
    unittest.main()
