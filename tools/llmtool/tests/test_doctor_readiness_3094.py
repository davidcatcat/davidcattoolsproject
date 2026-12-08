"""Tests for doctor.doctor_readiness: a complete result for a supplied home (#3094).

The function must return the same report `doctor --json` prints, for a given
home, environment and project directory, without changing the process
environment or working directory.
"""

import json
import os
import tempfile
import threading
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from llmtool import doctor

CODEX_CONFIG = 'providers:\n  default:\n    type: codex-cli\n'
# Checks that read process-level facts only (interpreter, install layout,
# developer routes, dispatch policy, gh child) are stubbed, so each test pins
# just the home- and environment-dependent parts.
STUBBED_CHECKS = {
    '_check_runtime': ('runtime', 'RUNTIME_OK', 'PASS'),
    '_check_platform': ('platform', 'PLATFORM_TARGETED', 'PASS'),
    '_check_install_mode': ('install_mode', 'INSTALL_MODE_SOURCE', 'PASS'),
    '_check_gh': ('gh', 'GH_CLI_MISSING', 'SKIPPED'),
    '_check_agent_clis': ('agent_clis', 'AGENT_CLIS_ALL_AVAILABLE', 'PASS'),
    '_check_developer_routes': ('developer_routes', 'DEVELOPER_ROUTES_OK', 'PASS'),
    '_check_dispatch_policy': ('dispatch_policy', 'DISPATCH_POLICY_OK', 'PASS'),
}


def by_name(report):
    return {item['name']: item for item in report['components']}


class DoctorReadinessFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.project = self.base / 'project'
        self.project.mkdir()
        self.process_home = self.make_home('process-home', CODEX_CONFIG)
        self.home_a = self.make_home('home-a', CODEX_CONFIG)
        self.home_b = self.make_home('home-b', CODEX_CONFIG)
        # Executables are only looked up by name, never run.
        self.bin = self.base / 'bin'
        self.bin.mkdir()
        for name in ('codex', 'git'):
            path = self.bin / name
            path.write_bytes(b'')
            path.chmod(0o755)
        self.empty_bin = self.base / 'empty-bin'
        self.empty_bin.mkdir()
        self.env_a = {'LLMTOOL_HOME': str(self.base / 'state-a'), 'PATH': str(self.bin)}
        self.env_b = {'LLMTOOL_HOME': str(self.base / 'state-b'), 'PATH': str(self.bin)}
        # The process environment is deliberately unusable: reading it instead
        # of the supplied mapping would fail config, the store and the lookup.
        self.process_env = {
            'LLMTOOL_HOME': 'relative-process-store',
            'LLMTOOL_PROVIDER': 'process-only-profile',
            'PATH': str(self.empty_bin),
        }

    def make_home(self, name, config_text):
        home = self.base / name
        config_dir = home / '.config' / 'llmtool'
        config_dir.mkdir(parents=True)
        home.chmod(0o755)
        (home / '.config').chmod(0o755)
        config_dir.chmod(0o700)
        (config_dir / 'config.yaml').write_text(config_text, encoding='utf-8')
        return home

    @staticmethod
    def add_project_dir_entry(home):
        """A projects/ entry without registry.json makes the registry MISSING."""
        projects = home / '.config' / 'llmtool' / 'projects'
        projects.mkdir(exist_ok=True)
        projects.chmod(0o700)
        project = projects / 'alpha'
        project.mkdir(exist_ok=True)
        project.chmod(0o700)
        trust = project / 'trust.json'
        trust.write_bytes(b'{}')
        trust.chmod(0o600)

    def process_context(self, stack, *, home=None, environ=None):
        """Pin the process home, cwd and environment; stub process-only checks."""
        home = self.process_home if home is None else home
        environ = self.process_env if environ is None else environ
        stack.enter_context(patch('llmtool.doctor.Path.home', return_value=home))
        stack.enter_context(patch('llmtool.config.Path.cwd', return_value=self.project))
        stack.enter_context(patch.dict(os.environ, environ, clear=True))
        for name, (component, code, status) in STUBBED_CHECKS.items():
            stack.enter_context(patch.object(
                doctor, name, return_value=doctor._component(component, code, status)))

    def readiness(self, home, environ):
        return doctor.doctor_readiness(home=home, environ=environ, cwd=self.project)


class DoctorReadinessTests(DoctorReadinessFixture):
    def test_supplied_home_and_environment_give_a_ready_result(self):
        with ExitStack() as stack:
            self.process_context(stack)
            report = self.readiness(self.home_a, self.env_a)
        self.assertEqual(report['overall'], 'ready')
        self.assertFalse(report['degraded'])
        self.assertEqual(len(report['components']), 10)
        self.assertNotIn('config', by_name(report))
        self.assertNotIn('diagnostics_store', by_name(report))
        self.assertEqual(by_name(report)['project_registry']['code'], 'PROJECT_REGISTRY_ABSENT')

    def test_project_registry_reflects_the_supplied_home_not_the_process_home(self):
        # Process home has a projects/ entry (would be MISSING); home B has none.
        self.add_project_dir_entry(self.process_home)
        self.add_project_dir_entry(self.home_a)
        with ExitStack() as stack:
            self.process_context(stack)
            report_a = self.readiness(self.home_a, self.env_a)
            report_b = self.readiness(self.home_b, self.env_b)
        self.assertEqual(by_name(report_b)['project_registry']['code'], 'PROJECT_REGISTRY_ABSENT')
        self.assertEqual(by_name(report_b)['project_registry']['status'], 'SKIPPED')
        self.assertEqual(report_b['overall'], 'ready')
        registry_a = by_name(report_a)['project_registry']
        self.assertEqual((registry_a['code'], registry_a['status']),
                         ('PROJECT_REGISTRY_MISSING', 'FAIL'))
        self.assertEqual(report_a['overall'], 'not-ready')

    def test_failing_config_in_supplied_home_is_a_required_fail_and_not_ready(self):
        (self.home_a / '.config' / 'llmtool' / 'config.yaml').write_text(
            'providers: [\n', encoding='utf-8')
        with ExitStack() as stack:
            self.process_context(stack, environ={'PATH': str(self.bin),
                                                 'LLMTOOL_HOME': str(self.base / 'state-p')})
            report = self.readiness(self.home_a, self.env_a)
            process_report = doctor.doctor_readiness()
        self.assertEqual(by_name(report)['config'], {
            'name': 'config',
            'code': 'CONFIG_INVALID',
            'status': 'FAIL',
            'requiredness': 'required',
            'remediation': 'Fix the llmtool configuration file syntax and required fields.',
        })
        self.assertEqual(report['overall'], 'not-ready')
        self.assertEqual(report['summary']['fail'], 1)
        # The process home's valid config is unaffected by the supplied home.
        self.assertNotIn('config', by_name(process_report))
        self.assertEqual(process_report['overall'], 'ready')

    def test_failing_diagnostics_store_is_a_required_fail_and_not_ready(self):
        environ = dict(self.env_a, LLMTOOL_HOME='relative-store')
        with ExitStack() as stack:
            self.process_context(stack, environ={'PATH': str(self.bin),
                                                 'LLMTOOL_HOME': str(self.base / 'state-p')})
            report = self.readiness(self.home_a, environ)
            process_report = doctor.doctor_readiness()
        self.assertEqual(by_name(report)['diagnostics_store'], {
            'name': 'diagnostics_store',
            'code': 'STORE_UNSAFE',
            'status': 'FAIL',
            'requiredness': 'required',
            'remediation': 'Fix diagnostics store directory permissions or ownership.',
        })
        self.assertEqual(report['overall'], 'not-ready')
        self.assertNotIn('diagnostics_store', by_name(process_report))

    def test_failing_store_with_failing_config_reports_both(self):
        (self.home_a / '.config' / 'llmtool' / 'config.yaml').write_text(
            'providers: [\n', encoding='utf-8')
        environ = dict(self.env_a, LLMTOOL_HOME='relative-store')
        with ExitStack() as stack:
            self.process_context(stack)
            report = self.readiness(self.home_a, environ)
        components = by_name(report)
        self.assertEqual(components['config']['status'], 'FAIL')
        self.assertEqual(components['diagnostics_store']['status'], 'FAIL')
        self.assertEqual(report['overall'], 'not-ready')
        self.assertEqual(report['summary']['fail'], 2)

    def test_doctor_json_is_built_from_the_same_result(self):
        bad_config = 'providers: [\n'
        cases = (
            ('ready', CODEX_CONFIG, self.env_a),
            ('config-fail', bad_config, self.env_a),
            ('store-fail', CODEX_CONFIG, dict(self.env_a, LLMTOOL_HOME='relative-store')),
        )
        for label, config_text, environ in cases:
            (self.home_a / '.config' / 'llmtool' / 'config.yaml').write_text(
                config_text, encoding='utf-8')
            with self.subTest(case=label), ExitStack() as stack:
                # Process values equal the supplied values, so both must agree.
                self.process_context(stack, home=self.home_a, environ=environ)
                stack.enter_context(patch('llmtool.config.Path.home', return_value=self.home_a))
                text, degraded, overall, any_fail, store_error = doctor._doctor_json_report()
                direct = self.readiness(self.home_a, dict(environ))
                default = doctor.doctor_readiness()
            payload = json.loads(text)
            self.assertEqual(payload, direct)
            self.assertEqual(payload, default)
            self.assertEqual((degraded, overall), (direct['degraded'], direct['overall']))
            self.assertEqual(any_fail, direct['summary']['fail'] > 0)
            self.assertEqual(store_error, 'diagnostics_store' in by_name(direct))

    def test_executable_lookup_uses_only_the_supplied_path(self):
        with patch.dict(os.environ, {'PATH': str(self.bin)}, clear=True):
            missing = doctor._check_git({'PATH': str(self.empty_bin)})
            empty = doctor._check_git({'PATH': ''})
        with patch.dict(os.environ, {'PATH': str(self.empty_bin)}, clear=True):
            found = doctor._check_git({'PATH': str(self.bin)})
        self.assertEqual((missing['code'], missing['status']), ('GIT_MISSING', 'FAIL'))
        self.assertEqual((empty['code'], empty['status']), ('GIT_MISSING', 'FAIL'))
        self.assertEqual((found['code'], found['status']), ('GIT_AVAILABLE', 'PASS'))

    def test_concurrent_calls_are_isolated_and_change_no_process_state(self):
        # Home B's environment selects an undefined profile, so B's config
        # fails; home A's does not. Leaking either environment into the other
        # call (or the process environment into either) changes a result.
        self.add_project_dir_entry(self.home_b)
        env_b = dict(self.env_b, LLMTOOL_PROVIDER='undefined-profile')
        seen = []
        real_inspect = doctor.inspect_config

        def spy(**kwargs):
            seen.append((dict(os.environ), os.getcwd()))
            return real_inspect(**kwargs)

        rounds = 15
        results = {'a': [], 'b': []}
        errors = []
        barrier = threading.Barrier(2)

        def worker(key, home, environ):
            try:
                barrier.wait(timeout=30)
                for _ in range(rounds):
                    results[key].append(self.readiness(home, environ))
            except BaseException as exc:  # reported on the main thread
                errors.append(exc)

        with ExitStack() as stack:
            self.process_context(stack)
            stack.enter_context(patch.object(doctor, 'inspect_config', side_effect=spy))
            expected_a = self.readiness(self.home_a, self.env_a)
            expected_b = self.readiness(self.home_b, env_b)
            environ_before = dict(os.environ)
            cwd_before = os.getcwd()
            threads = [threading.Thread(target=worker, args=('a', self.home_a, self.env_a)),
                       threading.Thread(target=worker, args=('b', self.home_b, env_b))]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=120)
            self.assertFalse(any(thread.is_alive() for thread in threads))
            self.assertEqual(dict(os.environ), environ_before)
            self.assertEqual(os.getcwd(), cwd_before)
        self.assertEqual(errors, [])
        self.assertEqual(expected_a['overall'], 'ready')
        self.assertNotIn('config', by_name(expected_a))
        self.assertEqual(by_name(expected_b)['config']['status'], 'FAIL')
        self.assertEqual(by_name(expected_b)['project_registry']['code'],
                         'PROJECT_REGISTRY_MISSING')
        self.assertEqual(results['a'], [expected_a] * rounds)
        self.assertEqual(results['b'], [expected_b] * rounds)
        # Neither the environment nor the working directory changed mid-call.
        self.assertTrue(seen)
        self.assertTrue(all(item == (environ_before, cwd_before) for item in seen))
        # The supplied mappings themselves are not modified.
        self.assertEqual(env_b['LLMTOOL_PROVIDER'], 'undefined-profile')
        self.assertEqual(self.env_a, {'LLMTOOL_HOME': str(self.base / 'state-a'),
                                      'PATH': str(self.bin)})


if __name__ == '__main__':
    unittest.main()
