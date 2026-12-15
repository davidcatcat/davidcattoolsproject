"""Local AGY, home LLM and Codex delegates use the real place checks."""

from dataclasses import replace
import unittest
from unittest.mock import patch

from llmtool import codex_direct_developer as codex
from llmtool import place_run, task_completion, task_submission_cli as cli
from llmtool.developer_routes import base
import test_retry_start_agy_3495_b2r as agy
import test_retry_start_gw_3495_b2c as gw
import test_task_codex_delegate as direct


class LocalDelegateTests(unittest.TestCase):
    def fixture(self, case):
        fixture = case()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        return fixture

    def observe(self, refuse):
        run = place_run.run
        records = []

        def observed(request, executor):
            if refuse:
                request = replace(request, bounds=dict(request.bounds, wall_seconds=0))
            record = run(request, executor)
            records.append((request, record))
            return record

        watcher = patch.object(place_run, 'run', side_effect=observed)
        watcher.start()
        self.addCleanup(watcher.stop)
        return records

    def check(self, records, name, calls, developer, refuse, error, **bounds):
        (request, record), = records
        self.assertEqual((request.route, request.role), (name, name + '-developer'))
        self.assertEqual(record['executor'], place_run.EXECUTOR_LOCAL)
        self.assertEqual(list(request.write_paths), developer['write_paths'])
        if refuse:
            self.assertFalse(calls)
            self.assertEqual(record['launch_state'], place_run.NOT_LAUNCHED)
            error = place_run.PLACE_RUN_BOUND_INVALID
        else:
            self.assertEqual(len(calls), 1)
            self.assertEqual(record['bounds'], dict(wall_seconds=600, **bounds))
        self.assertFalse(record['ok'])
        self.assertEqual(record['code'], error)
        prefix = 'DEVELOPER_' if name == 'gw-agent' else ''
        self.assertEqual(developer['error_code'], prefix + error)

    def agy_run(self, refuse):
        case = self.fixture(agy.AgyRetryStartTests)
        task = case.store.add(agy.task_record())
        runner = agy.AgyRunner(error='AGY_CONFIG_INVALID')
        records = self.observe(refuse)
        self.assertEqual(cli.run_task_agy_delegate(
            case.agy_args(task['task_id']), store=case.store, route_runner=runner), 1)
        self.check(records, 'agy', runner.calls, case.store.get(task['task_id'])['developer'],
                   refuse, runner.error, prompt_bytes=1 << 16, changed_bytes=1 << 20,
                   changed_entries=base.DEFAULT_MAX_TASK_PATHS,
                   stdout_bytes=base.MAX_STDOUT_BYTES, stderr_bytes=base.MAX_STDERR_BYTES)

    def test_agy_bounds_and_error(self):
        self.agy_run(False)

    def test_agy_refused_before_start(self):
        self.agy_run(True)

    def gw_run(self, refuse):
        case = self.fixture(gw.RealStoreTests)
        task = case.add_task()
        runner = gw.HomeRunner(error='GW_AGENT_CONFIG_INVALID')
        records = self.observe(refuse)
        self.assertEqual(cli.run_task_gw_agent_delegate(
            case.gw_args(task['task_id']), store=case.store, route_runner=runner), 1)
        self.check(records, 'gw-agent', runner.calls, case.store.get(task['task_id'])['developer'],
                   refuse, runner.error, prompt_bytes=48 * 1024, changed_bytes=64 * 1024,
                   changed_entries=base.DEFAULT_MAX_TASK_PATHS,
                   stdout_bytes=base.MAX_STDOUT_BYTES, stderr_bytes=base.MAX_STDERR_BYTES)

    def test_gw_bounds_and_error(self):
        self.gw_run(False)

    def test_gw_refused_before_start(self):
        self.gw_run(True)

    def codex_run(self, refuse):
        direct.setUpModule()
        self.addCleanup(direct.tearDownModule)
        case = self.fixture(direct.CodexDelegateTests)
        task = case._task()
        records = self.observe(refuse)
        runners = []
        error = codex.DirectCodexError('CODEX_D6_BINDING_CHANGED')
        status, saved, _ = case._dispatch(
            task, codex_error=error,
            dispatch_observer=lambda bootstrap, runner, callback: runners.append(runner))
        self.assertEqual(status, 1)
        self.check(records, 'codex', runners[0].call_args_list, saved['developer'],
                   refuse, error.direct_codex_code,
                   prompt_bytes=codex.MAX_PROMPT_BYTES, stderr_bytes=codex.MAX_STDERR_BYTES,
                   changed_entries=cli.DEVELOPER_TASK_MAX_PATHS,
                   changed_bytes=task_completion._GIT_LIMIT)

    def test_codex_bounds_without_stdout_cap_and_error(self):
        self.codex_run(False)

    def test_codex_refused_before_start(self):
        self.codex_run(True)
