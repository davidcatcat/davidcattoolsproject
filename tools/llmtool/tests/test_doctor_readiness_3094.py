"""Doctor readiness for a supplied home and environment (#3094 group 1)."""

import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from llmtool import doctor, worker_dispatch
from llmtool.config import RepositoryConfigError

_CONFIG = 'providers:\n  default:\n    type: codex-cli\n'
_REPOSITORY = {
    'slug': 'example/synthetic-project',
    'dispatch_issue': 7,
    'dispatch_evidence_pr': 8,
}


def _by_name(report):
    return {item['name']: item for item in report['components']}


def _store_location(home):
    """The platform store location under a home when no state env is set."""
    if sys.platform == 'darwin':
        return home / 'Library' / 'Application Support' / 'llmtool'
    if sys.platform.startswith('linux'):
        return home / '.local' / 'state' / 'llmtool'
    return None


class ReadinessTestBase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        # An empty PATH directory: no executable is found and gh is never run.
        self.bin = self.base / 'empty-bin'
        self.bin.mkdir()
        self.environ_before = dict(os.environ)
        self.cwd_before = os.getcwd()

    def tearDown(self):
        self.assertEqual(dict(os.environ), self.environ_before)
        self.assertEqual(os.getcwd(), self.cwd_before)

    def make_home(self, name, config=_CONFIG):
        home = self.base / name
        home.mkdir(mode=0o755)
        config_dir = home / '.config' / 'llmtool'
        config_dir.mkdir(parents=True)
        (home / '.config').chmod(0o755)
        config_dir.chmod(0o700)
        (config_dir / 'config.yaml').write_text(config, encoding='utf-8')
        return home

    def env_for(self, home, state=True):
        env = {'PATH': str(self.bin)}
        if state:
            # Absent store directory under the temporary base.
            env['LLMTOOL_HOME'] = str(self.base / (home.name + '-state'))
        return env

    def write_private(self, path, raw):
        path.write_bytes(raw)
        path.chmod(0o600)
        return path


class SuppliedHomeTests(ReadinessTestBase):
    def test_project_registry_reflects_supplied_home_not_process_home(self):
        home_a = self.make_home('home-a')
        home_b = self.make_home('home-b')
        registry = {'schema_version': 1, 'projects': {}, 'legacy_migration': None}
        self.write_private(home_b / '.config' / 'llmtool' / 'registry.json',
                           json.dumps(registry, sort_keys=True).encode('utf-8'))
        # The process home is A; the readiness of B must still show B's registry.
        with patch('llmtool.doctor.Path.home', return_value=home_a):
            report_a = doctor.doctor_readiness(home=home_a, environ=self.env_for(home_a))
            report_b = doctor.doctor_readiness(home=home_b, environ=self.env_for(home_b))
        self.assertEqual(_by_name(report_a)['project_registry']['code'],
                         'PROJECT_REGISTRY_ABSENT')
        self.assertEqual(_by_name(report_b)['project_registry']['code'],
                         'PROJECT_REGISTRY_OK')
        self.assertEqual(_by_name(report_b)['project_registry']['status'], 'PASS')

    def test_failing_required_config_makes_result_not_ready(self):
        home = self.make_home('home-bad-config',
                              config='providers:\n  default: [marker-value-x\n')
        report = doctor.doctor_readiness(home=home, environ=self.env_for(home))
        config = _by_name(report)['config']
        self.assertEqual((config['code'], config['status'], config['requiredness']),
                         ('CONFIG_INVALID', 'FAIL', 'required'))
        self.assertEqual(report['overall'], 'not-ready')
        self.assertNotIn('marker-value-x', json.dumps(report))

    def test_failing_diagnostics_store_makes_result_not_ready(self):
        home = self.make_home('home-bad-store')
        state = self.base / 'shared-state'
        state.mkdir(mode=0o755)
        state.chmod(0o755)  # not owner-only: the reader refuses it
        env = self.env_for(home, state=False)
        env['LLMTOOL_HOME'] = str(state)
        report = doctor.doctor_readiness(home=home, environ=env)
        store = _by_name(report)['diagnostics_store']
        self.assertEqual((store['code'], store['status'], store['requiredness']),
                         ('STORE_UNSAFE', 'FAIL', 'required'))
        self.assertEqual(report['overall'], 'not-ready')

    def test_store_uses_supplied_home_when_env_names_no_state_location(self):
        home_a = self.make_home('home-store-a')
        home_b = self.make_home('home-store-b')
        location = _store_location(home_a)
        if location is None:
            self.skipTest('no diagnostics store on this platform')
        location.mkdir(parents=True)
        for item in (location, *location.parents):
            if item == home_a:
                break
            item.chmod(0o755)  # the last one, not owner-only, is refused
        safe_state = self.base / 'process-state'
        # The process names a state location; the supplied environment does not.
        with patch.dict(os.environ, {'LLMTOOL_HOME': str(safe_state)}):
            report_a = doctor.doctor_readiness(
                home=home_a, environ=self.env_for(home_a, state=False))
            report_b = doctor.doctor_readiness(
                home=home_b, environ=self.env_for(home_b, state=False))
        store_a = _by_name(report_a).get('diagnostics_store')
        self.assertIsNotNone(store_a)
        self.assertEqual((store_a['code'], store_a['status']), ('STORE_UNSAFE', 'FAIL'))
        self.assertNotIn('diagnostics_store', _by_name(report_b))
        self.assertFalse(safe_state.exists())
        self.assertFalse(_store_location(home_b).exists())

    def test_developer_routes_use_supplied_home_and_environment(self):
        home_a = self.make_home('home-routes-a')
        home_b = self.make_home('home-routes-b')
        self.write_private(home_a / '.config' / 'llmtool' / 'developer-routes.json', b'{}')
        env_a = self.env_for(home_a)
        env_b = self.env_for(home_b)
        report_a = doctor.doctor_readiness(home=home_a, environ=env_a)
        report_b = doctor.doctor_readiness(home=home_b, environ=env_b)
        routes_a = _by_name(report_a)['developer_routes']
        routes_b = _by_name(report_b)['developer_routes']
        self.assertEqual(routes_a['status'], 'FAIL')
        self.assertNotEqual(routes_a, routes_b)
        # B's scoped result is what plain doctor reports when the process is B.
        with patch.dict(os.environ, {**env_b, 'HOME': str(home_b)}, clear=True), \
                patch('llmtool.doctor.Path.home', return_value=home_b):
            process_b = doctor._check_developer_routes()
        self.assertEqual(routes_b, process_b)

    def test_dispatch_policy_uses_supplied_home(self):
        home_a = self.make_home('home-dispatch-a')
        home_b = self.make_home('home-dispatch-b')
        seen = []

        def repository_for(home=None):
            seen.append(home)
            if home == home_b:
                return dict(_REPOSITORY)
            raise RepositoryConfigError('TRUST_MISSING')

        with patch('llmtool.worker_dispatch.repository_config', side_effect=repository_for):
            report_a = doctor.doctor_readiness(home=home_a, environ=self.env_for(home_a))
            report_b = doctor.doctor_readiness(home=home_b, environ=self.env_for(home_b))
        policy_a = _by_name(report_a)['dispatch_policy']
        policy_b = _by_name(report_b)['dispatch_policy']
        self.assertEqual((policy_a['code'], policy_a['status']),
                         ('WORKER_REPOSITORY_CONFIG_INVALID', 'FAIL'))
        self.assertNotEqual(policy_b['code'], 'WORKER_REPOSITORY_CONFIG_INVALID')
        self.assertTrue(seen)
        self.assertEqual(set(seen), {home_a, home_b})

    def test_doctor_uses_the_dispatch_gate_for_the_supplied_home(self):
        home = self.make_home('home-gate')
        env = self.env_for(home)
        calls = []

        def gate(key, owner_assignment_ref=None, task_id=None, *, home, environ):
            calls.append((key, home, dict(environ)))
            return worker_dispatch.PolicyDecision(key, False, 'OWNER_PAUSED', 'b' * 64)

        with patch('llmtool.worker_dispatch.evaluate_for_home', side_effect=gate), \
                patch('llmtool.worker_dispatch.evaluate',
                      side_effect=AssertionError('process gate used')):
            report = doctor.doctor_readiness(home=home, environ=env)
        policy = _by_name(report)['dispatch_policy']
        keys = sorted(worker_dispatch.WORKERS | worker_dispatch.DEBUG_WORKERS)
        self.assertEqual(policy['code'], 'DISPATCH_POLICY_OK')
        self.assertEqual(policy['details']['workers'], {key: 'OWNER_PAUSED' for key in keys})
        self.assertEqual([call[0] for call in calls], keys)
        for _key, given_home, given_env in calls:
            self.assertEqual(given_home, home)
            self.assertEqual(given_env, env)

    def test_no_program_on_the_supplied_path_is_executed(self):
        # Security finding F1 (v91): a gh on the supplied PATH is never run.
        home = self.make_home('home-gh')
        planted = self.base / 'planted-bin'
        planted.mkdir()
        marker = self.base / 'gh-ran'
        script = planted / 'gh'
        script.write_text('#!/bin/sh\n: > "' + str(marker) + '"\nexit 0\n',
                          encoding='utf-8')
        script.chmod(0o755)
        env = self.env_for(home)
        env['PATH'] = str(planted)
        with patch('llmtool.doctor.subprocess.run',
                   side_effect=AssertionError('program executed')), \
                patch('llmtool.doctor.subprocess.Popen',
                      side_effect=AssertionError('program executed')):
            report = doctor.doctor_readiness(home=home, environ=env)
        gh = _by_name(report)['gh']
        self.assertEqual((gh['code'], gh['status'], gh['requiredness']),
                         ('GH_AUTH_NOT_RUN', 'NOT_RUN', 'optional'))
        self.assertEqual(gh['details'], {'available': True, 'auth_checked': False})
        self.assertFalse(marker.exists())

    def test_unverified_gh_auth_keeps_the_supplied_result_not_ready(self):
        # Security finding F2 (v92): doctor --json would run gh auth status and
        # could report FAIL; the supplied-home result, which never runs gh,
        # must then not say ready. Every other component passes here.
        home = self.make_home('home-gh-auth')
        planted = self.base / 'gh-bin'
        planted.mkdir()
        script = planted / 'gh'
        script.write_text('#!/bin/sh\nexit 1\n', encoding='utf-8')
        script.chmod(0o755)

        def passing(name):
            return doctor._component(name, name.upper() + '_OK', 'PASS')

        def components(scope=None):
            others = [passing(name) for name in
                      ('runtime', 'platform', 'install_mode', 'git', 'agent_clis',
                       'developer_routes', 'dispatch_policy', 'project_registry')]
            return others + [doctor._check_gh(scope)]

        results = {}
        for label, path in (('gh-present', planted), ('gh-absent', self.bin)):
            env = self.env_for(home)
            env['PATH'] = str(path)
            with patch.object(doctor, 'collect_doctor_components', side_effect=components), \
                    patch.object(doctor, '_doctor_output', return_value=('', False, 'ready')), \
                    patch('llmtool.doctor.subprocess.run',
                          side_effect=AssertionError('program executed')):
                results[label] = doctor.doctor_readiness(home=home, environ=env)
        present = results['gh-present']
        self.assertEqual((_by_name(present)['gh']['code'], _by_name(present)['gh']['status']),
                         ('GH_AUTH_NOT_RUN', 'NOT_RUN'))
        self.assertEqual(present['overall'], 'not-ready')
        # Control: with gh absent (SKIPPED, as doctor --json reports it) and
        # everything else passing, the same result is ready.
        absent = results['gh-absent']
        self.assertEqual(_by_name(absent)['gh']['code'], 'GH_CLI_MISSING')
        self.assertEqual(absent['overall'], 'ready')

    def test_process_doctor_json_never_reports_unverified_gh_auth(self):
        # The F2 gate is for the supplied scope only: the process gh check
        # still runs gh auth status and reports its own outcome.
        class _Done:
            returncode = 1

        with patch('llmtool.doctor.shutil.which', return_value='/synthetic/bin/gh'), \
                patch('llmtool.doctor.subprocess.run', return_value=_Done()) as run:
            gh = doctor._check_gh()
        self.assertEqual((gh['code'], gh['status']), ('GH_AUTH_UNAUTHENTICATED', 'FAIL'))
        self.assertEqual(run.call_count, 1)

    def test_home_and_environ_are_given_together(self):
        home = self.make_home('home-args')
        with self.assertRaises(TypeError):
            doctor.doctor_readiness(home=home)
        with self.assertRaises(TypeError):
            doctor.doctor_readiness(environ={})
        with self.assertRaises(ValueError):
            doctor.doctor_readiness(home='relative/home', environ={})


class DispatchGateEntryTests(ReadinessTestBase):
    def test_process_entry_is_the_home_entry_with_process_values(self):
        seen = []

        def repository_for(*args, **kwargs):
            seen.append((args, kwargs))
            raise RepositoryConfigError('TRUST_MISSING')

        with patch('llmtool.worker_dispatch.repository_config', side_effect=repository_for):
            process = worker_dispatch.evaluate('agy')
            home = self.make_home('home-entry')
            scoped = worker_dispatch.evaluate_for_home('agy', home=home, environ={})
        self.assertEqual(process, scoped)
        self.assertEqual(process.reason_code, 'WORKER_REPOSITORY_CONFIG_INVALID')
        self.assertEqual(seen, [((), {}), ((home,), {})])

    def test_home_entry_refuses_half_given_scope(self):
        with self.assertRaises(TypeError):
            worker_dispatch.evaluate_for_home('agy', home=self.base, environ=None)
        with self.assertRaises(TypeError):
            worker_dispatch.evaluate_for_home('agy', home=None, environ={})

    def test_user_policy_location_comes_from_supplied_values(self):
        home = self.base / 'home-location'
        xdg = self.base / 'xdg'
        self.assertEqual(worker_dispatch._user_policy_path({}, home),
                         home / '.config' / 'llmtool' / 'worker-dispatch.json')
        self.assertEqual(
            worker_dispatch._user_policy_path({'XDG_CONFIG_HOME': str(xdg)}, home),
            xdg / 'worker-dispatch.json')
        self.assertIsNone(
            worker_dispatch._user_policy_path({'XDG_CONFIG_HOME': 'relative'}, home))

    def test_a_per_user_policy_of_the_supplied_home_is_selected(self):
        home = self.make_home('home-user-policy')
        policy = self.write_private(
            home / '.config' / 'llmtool' / 'worker-dispatch.json', b'{"x": 1}')
        selected = worker_dispatch._policy_path_for(
            worker_dispatch._user_policy_path({}, home))
        self.assertEqual(selected, Path(os.path.abspath(policy)))
        with patch('llmtool.worker_dispatch.repository_config',
                   return_value=dict(_REPOSITORY)):
            decision = worker_dispatch.evaluate_for_home('agy', home=home, environ={})
        # The invalid per-user file is read for this home (it is invalid in an
        # installed layout and differs from the checkout copy in a source one).
        self.assertFalse(decision.allowed)
        self.assertIn(decision.reason_code,
                      ('WORKER_POLICY_INVALID', 'WORKER_POLICY_AMBIGUOUS'))


class DoctorJsonUnchangedTests(ReadinessTestBase):
    def test_doctor_json_is_the_process_readiness_result(self):
        home = self.make_home('home-json')
        env = self.env_for(home)
        with patch.dict(os.environ, env, clear=True), \
                patch('llmtool.doctor.Path.home', return_value=home):
            text, degraded, overall, any_fail = doctor.doctor_json_output()
            report = doctor.doctor_readiness()
            scoped = doctor.doctor_readiness(home=home, environ=env)
        self.assertEqual(json.loads(text), report)
        self.assertEqual((degraded, overall), (report['degraded'], report['overall']))
        self.assertEqual(any_fail, report['summary']['fail'] > 0)
        # The process dispatch gate keeps its import-time policy selection, so
        # only that component may differ between the two forms.
        process_rest = [item for item in report['components']
                        if item['name'] != 'dispatch_policy']
        scoped_rest = [item for item in scoped['components']
                       if item['name'] != 'dispatch_policy']
        self.assertEqual(process_rest, scoped_rest)


class ConcurrencyTests(ReadinessTestBase):
    def test_concurrent_calls_do_not_see_each_other(self):
        home_a = self.make_home('home-con-a')
        home_b = self.make_home('home-con-b',
                                config='providers:\n  default: [broken\n')
        registry = {'schema_version': 1, 'projects': {}, 'legacy_migration': None}
        self.write_private(home_a / '.config' / 'llmtool' / 'registry.json',
                           json.dumps(registry, sort_keys=True).encode('utf-8'))
        env_a = self.env_for(home_a)
        env_b = self.env_for(home_b)
        expected_a = doctor.doctor_readiness(home=home_a, environ=env_a)
        expected_b = doctor.doctor_readiness(home=home_b, environ=env_b)
        self.assertNotEqual(expected_a, expected_b)

        barrier = threading.Barrier(2)
        results = {}
        errors = []

        def run(name, home, env):
            try:
                barrier.wait(timeout=30)
                for _ in range(3):
                    results.setdefault(name, []).append(
                        doctor.doctor_readiness(home=home, environ=env))
            except Exception as error:  # reported below
                errors.append(type(error).__name__)

        threads = [threading.Thread(target=run, args=('a', home_a, env_a)),
                   threading.Thread(target=run, args=('b', home_b, env_b))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(120)
        self.assertEqual(errors, [])
        self.assertEqual(results['a'], [expected_a] * 3)
        self.assertEqual(results['b'], [expected_b] * 3)
        # Nothing was written for either home.
        for home in (home_a, home_b):
            self.assertFalse((self.base / (home.name + '-state')).exists())


if __name__ == '__main__':
    unittest.main()
