"""Doctor readiness for a supplied home and environment (issue #3094)."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from llmtool import developer_routes, doctor, worker_dispatch
from llmtool.diagnostics_settings import resolve_diagnostics_home
from llmtool.diagnostics_store import persistence_supported

REPOSITORY = {'slug': 'davidcatcat/davidcattoolsproject', 'dispatch_issue': 289,
              'dispatch_evidence_pr': 283}


class ReadinessTests(unittest.TestCase):
    def setUp(self):
        environment = patch.dict(os.environ, {})
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop('XDG_CONFIG_HOME', None)
        os.environ.pop('XDG_STATE_HOME', None)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.trace = self.base / 'trace'

    def make_home(self, name):
        config_dir = self.base / name / '.config/llmtool'
        config_dir.mkdir(parents=True)
        (self.base / name).chmod(0o755)
        (self.base / name / '.config').chmod(0o755)
        config_dir.chmod(0o700)
        (config_dir / 'config.yaml').write_text(
            'providers:\n  default:\n    type: codex-cli\n', encoding='utf-8')
        return self.base / name

    def make_env(self, name, programs=('git', 'gh', 'codex')):
        """An environment whose programs leave a trace if one is ever run."""
        directory = self.base / name
        directory.mkdir()
        for program in programs:
            path = directory / program
            path.write_text('#!/bin/sh\necho ran >> "' + str(self.trace) + '"\n',
                            encoding='utf-8')
            path.chmod(0o755)
        return {'PATH': str(directory)}

    @staticmethod
    def add_unregistered_project(home):
        path = home / '.config/llmtool/projects/alpha'
        path.mkdir(parents=True)
        path.parent.chmod(0o700)

    @staticmethod
    def make_identity_ready(home):
        path = home / '.config/llmtool/owner-anchors.json'
        path.write_text(json.dumps({
            'schema_version': 1,
            'github_logins': {'owner': 'example-owner', 'ai': 'example-ai-bot'},
            'gw_agent_policy': {'issue': 120},
        }), encoding='utf-8')
        path.chmod(0o600)
        gh_dir = home / '.config/gh-ai'
        gh_dir.mkdir(mode=0o700)
        gh_dir.chmod(0o700)

    @staticmethod
    def component(result, name):
        found = [item for item in result.components if item['name'] == name]
        return found[0] if found else None

    def test_registry_is_read_from_the_supplied_home(self):
        home, other = self.make_home('home'), self.make_home('other')
        self.add_unregistered_project(home)
        env = self.make_env('bin')
        with patch('llmtool.doctor.Path.home', return_value=other):
            self.assertEqual(self.component(
                doctor.readiness(home=home, environ=env), 'project_registry')['code'],
                'PROJECT_REGISTRY_MISSING')
            self.assertEqual(self.component(
                doctor.readiness(home=other, environ=env), 'project_registry')['code'],
                'PROJECT_REGISTRY_ABSENT')

    def test_github_identity_checks_supplied_home_and_absent_is_no_required_failure(self):
        ready_home = self.make_home('ready')
        absent_home = self.make_home('absent')
        other = self.make_home('other')
        self.make_identity_ready(ready_home)
        env = dict(self.make_env('bin'), HOME=str(absent_home))
        env.pop('XDG_CONFIG_HOME', None)
        env.pop('XDG_STATE_HOME', None)
        with patch('llmtool.doctor.Path.home', return_value=other):
            ready_result = doctor.readiness(home=ready_home, environ=env)
            absent_result = doctor.readiness(home=absent_home, environ=env)
        ready = self.component(ready_result, 'github_identity')
        self.assertEqual((ready['code'], ready['status']),
                         ('GITHUB_IDENTITY_OK', 'PASS'))
        self.assertEqual(ready['details'], {
            'owner_anchors': 'OK',
            'ai_gh_config_dir_state': 'PRESENT',
            'ai_gh_config_dir_code': 'OK',
        })
        absent = self.component(absent_result, 'github_identity')
        self.assertEqual((absent['code'], absent['status']),
                         ('OWNER_ANCHORS_MISSING', 'SKIPPED'))
        self.assertEqual(absent['requiredness'], 'optional')
        self.assertNotIn('github_identity', absent_result.required_failures)
        others = [item for item in absent_result.components
                  if item['name'] != 'github_identity']
        with patch.object(doctor, 'collect_doctor_components', return_value=others):
            baseline = doctor.readiness(home=absent_home, environ=env)
        self.assertEqual(absent_result.overall, baseline.overall)
        self.assertEqual(absent_result.required_failures, baseline.required_failures)

    def test_remote_checks_absent_is_optional_and_skipped(self):
        home, env = self.make_home('home'), self.make_env('bin')
        result = doctor.readiness(home=home, environ=env)
        component = self.component(result, 'remote_checks')
        self.assertIsNotNone(component)
        self.assertEqual((component['code'], component['status']),
                         ('REMOTE_CHECK_SETTING_NOT_SET', 'SKIPPED'))
        self.assertEqual(component['requiredness'], 'optional')
        self.assertEqual(component['details'], {'projects': []})
        self.assertNotIn('remote_checks', result.required_failures)
        others = [item for item in result.components
                  if item['name'] != 'remote_checks']
        with patch.object(doctor, 'collect_doctor_components', return_value=others):
            baseline = doctor.readiness(home=home, environ=env)
        self.assertEqual(result.overall, baseline.overall)
        self.assertEqual(result.required_failures, baseline.required_failures)

    def test_claude_developer_account_absent_is_optional_and_skipped(self):
        home, env = self.make_home('home'), self.make_env('bin')
        result = doctor.readiness(home=home, environ=env)
        component = self.component(result, 'claude_developer_account')
        self.assertIsNotNone(component)
        self.assertEqual((component['code'], component['status']),
                         ('CLAUDE_DEVELOPER_ACCOUNT_SKIPPED', 'SKIPPED'))
        self.assertEqual(component['requiredness'], 'optional')
        self.assertNotIn('claude_developer_account', result.required_failures)
        others = [item for item in result.components
                  if item['name'] != 'claude_developer_account']
        with patch.object(doctor, 'collect_doctor_components', return_value=others):
            baseline = doctor.readiness(home=home, environ=env)
        self.assertEqual(result.overall, baseline.overall)
        self.assertEqual(result.required_failures, baseline.required_failures)

    def test_github_identity_unexpected_error_does_not_stop_readiness(self):
        home = self.make_home('home')
        env = dict(self.make_env('bin'), HOME=str(home))
        env.pop('XDG_CONFIG_HOME', None)
        env.pop('XDG_STATE_HOME', None)
        with patch('llmtool.github_identity_readiness.github_identity_readiness',
                   side_effect=RuntimeError('synthetic failure')):
            result = doctor.readiness(home=home, environ=env)
        component = self.component(result, 'github_identity')
        self.assertEqual((component['code'], component['status']),
                         ('GITHUB_IDENTITY_CHECK_FAILED', 'FAIL'))
        self.assertNotIn('synthetic failure', json.dumps(component))

    def test_failing_config_is_not_ready(self):
        home, env = self.make_home('home'), self.make_env('bin')
        with patch.object(doctor, 'collect_doctor_components', return_value=[]):
            self.assertEqual(doctor.readiness(home=home, environ=env).overall, 'ready')
            (home / '.config/llmtool/config.yaml').write_text(
                'providers:\n  default: [malformed\n', encoding='utf-8')
            result = doctor.readiness(home=home, environ=env)
        self.assertEqual(result.overall, 'not-ready')
        self.assertEqual(result.required_failures, ('config',))

    @unittest.skipUnless(persistence_supported(), 'requires POSIX diagnostics backend')
    def test_failing_store_in_the_supplied_home_is_not_ready(self):
        # The environment names no state location, so the home supplies it.
        home, env = self.make_home('home'), self.make_env('bin')
        with patch.object(doctor, 'collect_doctor_components', return_value=[]):
            self.assertEqual(doctor.readiness(home=home, environ=env).overall, 'ready')
            store = resolve_diagnostics_home(environ={}, home=home)
            store.mkdir(parents=True)
            store.chmod(0o755)
            result = doctor.readiness(home=home, environ=env)
        self.assertEqual(result.overall, 'not-ready')
        self.assertEqual(result.required_failures, ('diagnostics_store',))
        self.assertEqual(self.component(result, 'diagnostics_store')['code'], 'STORE_UNSAFE')

    def test_json_report_is_the_readiness_of_the_process(self):
        result = doctor.Readiness(
            (doctor._component('git', 'GIT_MISSING', 'FAIL'),), False, 'not-ready')
        with patch.object(doctor, 'readiness', return_value=result) as called:
            text, degraded, overall, any_fail = doctor.doctor_json_output()
        called.assert_called_once_with()
        self.assertEqual(json.loads(text)['components'], list(result.components))
        self.assertEqual((degraded, overall, any_fail), (False, 'not-ready', True))

    def test_no_program_is_started_and_gh_sign_in_is_not_run(self):
        home, env = self.make_home('home'), self.make_env('bin')
        result = doctor.readiness(home=home, environ=env)
        self.assertFalse(self.trace.exists())
        gh = self.component(result, 'gh')
        self.assertEqual((gh['code'], gh['status']), ('GH_AUTH_NOT_RUN', 'NOT_RUN'))
        # The searched programs are the supplied ones.
        self.assertEqual(self.component(result, 'agent_clis')['details'], {
            'claude': False, 'codex': True, 'agy': False, 'opencode': False})
        with patch.object(doctor, 'collect_doctor_components', return_value=[gh]):
            self.assertEqual(doctor.readiness(home=home, environ=env).overall, 'ready')

    def test_concurrent_calls_are_independent_and_change_no_process_state(self):
        first, second = self.make_home('first'), self.make_home('second')
        self.add_unregistered_project(first)
        first_env = self.make_env('first-bin', ('codex',))
        second_env = self.make_env('second-bin', ('git', 'claude'))
        both_running = threading.Barrier(2)
        runtime = doctor._component('runtime', 'RUNTIME_OK', 'PASS')

        def wait():
            both_running.wait(60)
            return runtime

        environment, directory = dict(os.environ), os.getcwd()
        with patch.object(doctor, '_check_runtime', side_effect=wait), \
                ThreadPoolExecutor(2) as pool:
            jobs = [pool.submit(doctor.readiness, home=home, environ=env)
                    for home, env in ((first, first_env), (second, second_env))]
            results = [job.result() for job in jobs]
        self.assertEqual((dict(os.environ), os.getcwd()), (environment, directory))
        self.assertEqual(
            [(self.component(result, 'project_registry')['code'],
              self.component(result, 'git')['code'],
              self.component(result, 'agent_clis')['details']['codex'])
             for result in results],
            [('PROJECT_REGISTRY_MISSING', 'GIT_MISSING', True),
             ('PROJECT_REGISTRY_ABSENT', 'GIT_AVAILABLE', False)])

    def test_routes_and_dispatch_use_the_supplied_home(self):
        first, second = self.make_home('first'), self.make_home('second')
        for name in ('developer-routes.json', 'worker-dispatch.json'):
            (first / '.config/llmtool' / name).write_text('{}', encoding='utf-8')
        env = self.make_env('bin')
        environment = dict(os.environ)
        results = {}
        with patch.object(worker_dispatch, 'repository_config',
                          return_value=REPOSITORY) as repository:
            for home in (first, second):
                repository.reset_mock()
                results[home] = doctor.readiness(home=home, environ=env)
                repository.assert_called_with(str(home))
        self.assertEqual(dict(os.environ), environment)
        self.assertEqual(self.component(results[first], 'developer_routes')['code'],
                         'ROUTE_CONFIG_INVALID')
        self.assertEqual(self.component(results[second], 'developer_routes')['code'],
                         'DEVELOPER_ROUTES_OK')
        self.assertEqual(self.component(results[first], 'dispatch_policy')['code'],
                         'WORKER_POLICY_AMBIGUOUS')
        self.assertNotEqual(self.component(results[second], 'dispatch_policy')['code'],
                            'WORKER_POLICY_AMBIGUOUS')

    def test_gate_and_routes_match_a_process_with_that_home(self):
        first, second = self.make_home('first'), self.make_home('second')
        for name in ('developer-routes.json', 'worker-dispatch.json'):
            (first / '.config/llmtool' / name).write_text('{}', encoding='utf-8')
        env = self.make_env('bin')
        keys = sorted(worker_dispatch.WORKERS | worker_dispatch.DEBUG_WORKERS)
        for home in (first, second):
            with self.subTest(home=home.name), \
                    patch.object(worker_dispatch, 'repository_config',
                                 return_value=REPOSITORY):
                scoped = [worker_dispatch.evaluate_for(key, home=home, environ=env)
                          for key in keys]
                scoped_path = doctor._scoped_route_config_path(
                    doctor._Scope(str(home), env))
                # The values a process started with this home would hold.
                with patch.dict(os.environ, dict(env, HOME=str(home)), clear=True):
                    selected = worker_dispatch._policy_path()
                    with patch.object(worker_dispatch, '_POLICY_PATH', selected), \
                            patch.object(worker_dispatch, '_DEFAULT_POLICY_PATH', selected):
                        process = [worker_dispatch.evaluate(key) for key in keys]
                    process_path = developer_routes._default_route_config_path()
                self.assertEqual(scoped, process)
                self.assertEqual(scoped_path, process_path)

    def test_gate_matches_the_process_after_its_policy_file_is_removed(self):
        home, env = self.make_home('home'), self.make_env('bin')
        policy = home / '.config/llmtool/worker-dispatch.json'
        policy.write_text('{}', encoding='utf-8')
        keys = sorted(worker_dispatch.WORKERS | worker_dispatch.DEBUG_WORKERS)
        with patch.object(worker_dispatch, 'repository_config', return_value=REPOSITORY), \
                patch.dict(os.environ, dict(env, HOME=str(home)), clear=True):
            # The values a process started with this home would hold.
            with patch.multiple(
                    worker_dispatch, _POLICY_PATH=worker_dispatch._policy_path(),
                    _DEFAULT_POLICY_PATH=worker_dispatch._policy_path(),
                    _STARTUP_USER_POLICY_PATH=worker_dispatch._user_policy_path()):
                self.assertEqual(worker_dispatch._POLICY_PATH, policy)
                policy.unlink()
                process = [worker_dispatch.evaluate(key) for key in keys]
                scoped = [worker_dispatch.evaluate_for(key, home=home, environ=env)
                          for key in keys]
                component = doctor._check_dispatch_policy(doctor._Scope(str(home), env))
        self.assertEqual(scoped, process)
        self.assertEqual({item.reason_code for item in process}, {'WORKER_POLICY_MISSING'})
        self.assertEqual((component['code'], component['status']),
                         ('WORKER_POLICY_MISSING', 'FAIL'))


if __name__ == '__main__':
    unittest.main()
