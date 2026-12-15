"""#4290 foreign-session closure, with isolated account and Task fixtures."""

import argparse
import copy
import io
import json
import os
import uuid
from unittest.mock import patch

from llmtool import dead_run_closure_cli as command
from llmtool import pm_session_liveness, task_submission_cli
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
