"""#4290 foreign-session closure, with isolated account and Task fixtures."""

import argparse
import copy
import io
import json
import os
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from llmtool import dead_run_closure_cli as command
from llmtool import idle_route_reminder, pm_session_liveness, task_store, task_submission_cli
import test_dead_run_closure_cli_4026 as closure
import test_pm_session_liveness as sessions


class ForeignClosureTests(sessions.LivenessCase):
    def setUp(self):
        super().setUp()
        self.native = str(uuid.uuid4())
        self.key = 'pm-' + self.native
        self.first_task, self.second_task = uuid.uuid4().hex, uuid.uuid4().hex
        provenance = {'native_session_id_status': 'LOCAL_SESSION_FILE_OBSERVED',
                      'pm_native_session_id': self.native, 'pm_runtime': 'claude-code',
                      'pm_cwd': str(self.cwd)}
        self.store = closure._Store([
            closure._record(task, self.key, pm_provenance=provenance)
            for task in (self.first_task, self.second_task)])
        env = patch.dict(os.environ, dict(self.environ, CLAUDE_CODE_SESSION_ID=closure.PM),
                         clear=True)
        env.start()
        self.addCleanup(env.stop)
        processes = patch.object(pm_session_liveness, '_list_processes',
                                 return_value=sessions.CLEAN_PS)
        self.ps = processes.start()
        self.addCleanup(processes.stop)
        parser = argparse.ArgumentParser()
        command.add_dead_run_closure_parser(parser.add_subparsers())
        self.parser = parser

    def _invoke(self, *options):
        args = self.parser.parse_args([command.COMMAND, '--pm-session', self.key, *options])
        out = io.StringIO()
        with patch.object(task_submission_cli, '_with_task_worktrees',
                          side_effect=lambda ended, _record, _store: ended), \
                patch('llmtool.gw_agent_sessions.sweep_quietly'):
            code = command.run_task_dead_run_closure(args, store=self.store, stdout=out)
        return code, json.loads(out.getvalue())

    def _refused(self):
        before = copy.deepcopy(self.store.records)
        for options in ((), ('--execute', '--task', self.first_task)):
            with self.subTest(options=options):
                self.assertEqual(self._invoke(*options),
                                 (1, {'code': 'DEAD_RUN_CLOSURE_SESSION_NOT_GONE'}))
                self.assertEqual(self.store.records, before)
                self.assertEqual(self.store.abandoned, [])

    def test_plan_and_explicit_execution_use_the_foreign_key(self):
        code, plan = self._invoke()
        self.assertEqual(code, 0)
        self.assertCountEqual(plan['would_end'], [self.first_task, self.second_task])
        self.assertEqual(self._invoke('--execute'),
                         (1, {'code': 'DEAD_RUN_CLOSURE_TASKS_REQUIRED'}))
        self.assertEqual(self.store.abandoned, [])
        code, result = self._invoke('--execute', '--task', self.first_task)
        self.assertEqual(code, 0)
        self.assertEqual(self.store.abandoned, [self.first_task])
        self.assertEqual(result['ended'][0]['abandonment']['pm_session_id'], self.key)

    def test_legacy_key_without_native_session(self):
        self.key = 'pm-' + uuid.uuid4().hex
        for record in self.store.records.values():
            record['pm_session_id'] = self.key
            del record['pm_provenance']
        self.assertEqual(self._invoke('--execute', '--task', self.first_task)[0], 0)
        self.assertEqual(self.store.abandoned, [self.first_task])

    def test_native_key_without_observation(self):
        del self.store.records[self.first_task]['pm_provenance']['native_session_id_status']
        self._refused()

    def test_transcript_in_another_account_and_project(self):
        project = self.second / 'projects' / 'other'
        project.mkdir(parents=True)
        (project / (self.native + '.jsonl')).touch()
        self._refused()

    def test_codex_transcript(self):
        date = self.codex_dir / 'sessions' / '2026'
        date.mkdir(parents=True)
        (date / ('rollout-' + self.native + '.jsonl')).touch()
        self._refused()

    def test_binding_even_if_unreadable(self):
        root = self.home / '.local/state/llmtool/pm-runtime'
        root.mkdir(parents=True, exist_ok=True)
        (root / (self.native + '.binding.json')).touch()
        self._refused()

    def test_live_registry_entry(self):
        registry = self.first / 'sessions'
        registry.mkdir()
        (registry / 'entry.json').write_text(json.dumps(
            {'sessionId': self.native, 'pid': os.getpid()}), encoding='utf-8')
        self._refused()

    def test_process(self):
        pid = max(os.getpid(), os.getppid()) + 1
        self.ps.return_value = f'{pid} claude --resume {self.native}\n'
        self._refused()

    def test_failed_probe(self):
        self.ps.side_effect = OSError()
        self._refused()

    def test_target_cannot_supply_missing_caller(self):
        del os.environ['CLAUDE_CODE_SESSION_ID']
        self.assertEqual(self._invoke('--execute', '--task', self.first_task),
                         (1, {'code': 'PM_CALLER_SESSION_MISSING'}))
        self.assertEqual(self.store.abandoned, [])


NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)
TIMEOUT = 600


class OldLocalRunTests(ForeignClosureTests):
    """A named, old, outcome-unknown run on this machine whose worktree is gone."""

    # The inherited tests run in their own class.
    for _name in [name for name in vars(ForeignClosureTests) if name.startswith('test_')]:
        locals()[_name] = None
    del _name

    def setUp(self):
        super().setUp()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.worktree = base / 'tasks' / 'wt-old-run'
        self.worktree.parent.mkdir()
        common_dir = base / 'repo' / '.git'
        self.registry = common_dir / 'llmtool-worktrees' / 'wt-old-run.json'
        self.registry.parent.mkdir(parents=True)
        self._register('REMOVED')
        clock = patch.object(idle_route_reminder, '_now', return_value=NOW)
        clock.start()
        self.addCleanup(clock.stop)
        self.developer = {
            'state': 'DEVELOPER_OUTCOME_UNKNOWN', 'artifact': None,
            'artifact_sha256': None, 'execution': {'cleanup_status': 'UNKNOWN'},
            'run_place': {'where': 'MAC'}, 'timeout_seconds': TIMEOUT,
            'executor_task_id': 'wt-old-run',
            'direct_result_callback': {
                'executor_task_id': 'wt-old-run',
                'evidence': {'common_dir': str(common_dir)}}}
        self._created(2 * TIMEOUT + 1)
        # One stored object, so a test's change to it reaches the store.
        self.store.records[self.first_task]['developer'] = self.developer

    def _created(self, seconds_ago):
        self.developer['created_at'] = (
            NOW - timedelta(seconds=seconds_ago)).strftime('%Y-%m-%dT%H:%M:%SZ')

    def _register(self, state):
        self.registry.write_text(json.dumps({
            'schema_version': 1, 'task_id': 'wt-old-run', 'state': state,
            'root_realpath': str(self.worktree)}), encoding='utf-8')
        self.registry.chmod(0o600)

    def _left_out(self, named=None):
        named = self.first_task if named is None else named
        before = copy.deepcopy(self.store.records)
        for options in ((), ('--execute',)):
            with self.subTest(options=options):
                code, result = self._invoke('--task', named, *options)
                self.assertEqual(code, 0)
                self.assertNotIn(self.first_task, result['safe_to_end'])
                self.assertIn({'task_id': self.first_task, 'reason': 'RUN_OUTCOME_UNKNOWN'},
                              result['left_out'])
                if named == self.first_task:
                    self.assertEqual(self.store.records, before)
                    self.assertEqual(self.store.abandoned, [])

    def test_it_is_planned_and_then_ended_with_its_outcome_unchanged(self):
        before = copy.deepcopy(self.store.records)
        code, plan = self._invoke('--task', self.first_task)
        self.assertEqual((code, plan['would_end']), (0, [self.first_task]))
        self.assertEqual(self.store.records, before)
        code, result = self._invoke('--execute', '--task', self.first_task)
        self.assertEqual((code, result['ended_count']), (0, 1))
        self.assertEqual(self.store.abandoned, [self.first_task])
        after = copy.deepcopy(self.store.records)
        self.assertEqual(after[self.first_task].pop('abandonment')['pm_session_id'], self.key)
        self.assertEqual(after, before)

    def test_a_conversation_not_shown_gone_is_refused(self):
        self.ps.side_effect = OSError()
        self._refused()

    def test_the_callers_own_conversation_is_left_out(self):
        os.environ['CLAUDE_CODE_SESSION_ID'] = self.native
        self._left_out()

    def test_a_remote_run_is_left_out(self):
        self.developer['run_place'] = {'where': 'HOST', 'position': 1}
        self._left_out()

    def test_a_run_within_its_age_limit_is_left_out(self):
        self._created(2 * TIMEOUT)
        self._left_out()

    def test_a_record_without_timeout_and_place_is_ended_after_the_longest_wait(self):
        self.developer['provider_profile'] = 'codex'
        del self.developer['timeout_seconds'], self.developer['run_place']
        longest = 2 * task_store._developer_timeout_max_seconds()
        self._created(longest)
        self._left_out()
        self._created(longest + 1)
        code, result = self._invoke('--execute', '--task', self.first_task)
        self.assertEqual((code, result['ended_count']), (0, 1))
        self.assertEqual(self.store.abandoned, [self.first_task])

    def test_an_unreadable_time_is_left_out(self):
        self.developer['created_at'] = 'not a time'
        self._left_out()

    def test_a_worktree_not_recorded_as_removed_is_left_out(self):
        self._register('ACTIVE')
        self._left_out()

    def test_a_worktree_folder_still_there_is_left_out(self):
        self.worktree.mkdir()
        self._left_out()

    def test_a_task_not_named_is_left_out(self):
        self._left_out(named=self.second_task)
        self.assertEqual(self.store.abandoned, [self.second_task])
