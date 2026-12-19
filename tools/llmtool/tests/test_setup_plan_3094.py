"""The read-only setup plan (issue #3094)."""

import functools
import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from llmtool import (doctor, project_observers, project_register_plan,
                     setup_data_dirs, setup_plan, user_config_plan)
from llmtool.trust import TrustError

MARKER = 'input-value-marker'
ORIGIN = 'https://github.com/example/project.git'
READY = doctor.Readiness((), False, 'ready')


def user_config_input():
    return json.dumps({
        'schema_version': 1,
        'repository': {'slug': 'example/project', 'dispatch_issue': 1,
                       'dispatch_evidence_pr': 2},
        'policy': {
            'evidence_ref': 'https://github.com/example/project/issues/1#issuecomment-5',
            'decided_at': '2026-12-01'},
        'developer_routes': {'agy': {'default_model': 'gemini-3-pro',
                                     'default_effort': 'high'}},
    }).encode('utf-8')


class SetupPlanTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.home = self.base / 'home'
        self.home.mkdir(mode=0o755)
        self.env = {'PATH': str(self.base / 'bin')}

    def build(self, readiness=READY, **inputs):
        """Build with a fixed readiness result; its own tests cover the real one."""
        with patch.object(doctor, 'readiness', return_value=readiness):
            return setup_plan.build_setup_plan(home=self.home, environ=self.env, **inputs)

    def registration(self, key='alpha', **changes):
        """A registration input that passes every check needing no program."""
        roots = {'canonical_root': self.base / 'repo',
                 'workspace_root': self.base / 'work',
                 'tasks_root': self.base / 'work/tasks'}
        for path in roots.values():
            path.mkdir(parents=True, exist_ok=True)
            path.chmod(0o755)
        (roots['canonical_root'] / '.git').mkdir(exist_ok=True)
        config = {name: str(path) for name, path in roots.items()}
        config.update({
            'repository': {'slug': 'example/project', 'allowed_origins': [ORIGIN]},
            'target_branch': 'main',
            'github_identity': {'login': 'synthetic-user', 'user_id': 1},
            'permissions': {name: False for name in (
                'worktree_write', 'branch_push', 'pull_request_write',
                'issue_write', 'merge')},
            'ci_trust': None,
            'checks': [],
            'tools': {'git': None, 'gh_path': None, 'lsof': None},
        })
        config.update(changes)
        path = self.base / 'register.json'
        path.write_text(json.dumps(config), encoding='utf-8')
        path.chmod(0o600)
        return setup_plan.Registration(key, str(path))

    def fake_readers(self, calls, **overrides):
        """Reader functions that answer as a matching repository would."""
        root = str(self.base / 'repo')
        outputs = {('rev-parse', '--show-toplevel'): root + '\n',
                   ('rev-parse', '--path-format=absolute', '--git-common-dir'):
                       root + '/.git\n',
                   ('rev-parse', '--absolute-git-dir'): root + '/.git\n'}

        def record(name, value):
            calls.append(name)
            return value

        readers = {
            'git': lambda *args: record('git', outputs[args]),
            'origin_urls': lambda: record('origin_urls', ([ORIGIN], [ORIGIN])),
            'repository': lambda slug: record('repository', {
                'host': 'github.com', 'repository_id': 7, 'slug': slug}),
            'github_user': lambda: record('github_user', {
                'login': 'synthetic-user', 'user_id': 1}),
        }
        readers.update(overrides)
        return readers

    def fake_observers(self, calls, **overrides):
        """Reader factories through the step's seam; each records its kwargs."""
        readers = self.fake_readers(calls, **overrides)

        def factory(name):
            def make(_project, **kwargs):
                calls.append(('make_' + name, kwargs))
                return readers[name]
            return make

        return SimpleNamespace(**{'make_%s_reader' % name: factory(name)
                                  for name in readers})

    def build_with_seam(self, observers, **inputs):
        """Build through the step's seam with fakes; no git or gh runs."""
        step = functools.partial(
            setup_plan._project_register_step, observers=observers,
            check_ref_format=Mock(return_value=True),
            verify_legacy_repository=Mock(side_effect=AssertionError('legacy')))
        with patch.object(setup_plan, '_project_register_step', step), \
                patch('subprocess.run') as run, patch('subprocess.Popen') as popen:
            plan = self.build(**inputs)
        run.assert_not_called()
        popen.assert_not_called()
        return plan

    def test_plans_in_fixed_order_and_writes_nothing(self):
        config_dir = self.home / '.config'
        raw = user_config_input()
        # The real readiness too: it must not create anything either.
        plan = setup_plan.build_setup_plan(home=self.home, environ=self.env, user_config=raw)
        self.assertFalse(config_dir.exists())
        self.assertEqual(list(self.home.iterdir()), [])
        self.assertEqual([(step.name, step.state) for step in plan.steps], [
            ('data_directories', 'planned'), ('user_config', 'planned'),
            ('project_register', 'not_requested')])
        self.assertEqual(plan.steps[0].digest, setup_data_dirs.plan_data_directories(
            home=str(self.home), environ=self.env).plan_digest)
        self.assertEqual(plan.steps[1].digest, user_config_plan.build_user_config_plan(
            raw, env=self.env, home=str(self.home)).plan_digest)

    def test_a_refused_step_hides_no_other_and_is_not_appliable(self):
        plan = self.build(user_config=b'not json',
                          registration=setup_plan.Registration('Bad Key', ''))
        self.assertEqual([step.refusal for step in plan.steps], [
            None, 'USER_CONFIG_PLAN_INPUT_NOT_JSON', 'PROJECT_KEY_INVALID'])
        self.assertFalse(plan.appliable)
        plan = self.build(user_config=user_config_input(),
                          registration=setup_plan.Registration('Bad Key', ''))
        self.assertEqual([step.state for step in plan.steps], [
            'planned', 'planned', 'refused'])
        self.assertFalse(plan.appliable)

    def test_only_a_failing_required_component_is_not_appliable(self):
        required = doctor._component('config', 'CONFIG_INVALID', 'FAIL')
        optional = doctor._component('project_registry', 'PROJECT_REGISTRY_MISSING', 'FAIL')
        for component, appliable in ((required, False), (optional, True)):
            with self.subTest(component=component['name']):
                plan = self.build(doctor.Readiness((component,), False, 'not-ready'),
                                  user_config=user_config_input())
                self.assertEqual(plan.appliable, appliable)

    def test_planned_user_config_covers_only_its_own_components(self):
        def not_ready(*names):
            return doctor.Readiness(tuple(
                doctor._component(name, 'SYNTHETIC_FAIL', 'FAIL') for name in names),
                False, 'not-ready')

        own = ('developer_routes', 'dispatch_policy')
        for readiness, user_config, appliable in (
                (not_ready(*own), user_config_input(), True),
                (not_ready('agent_clis', *own), user_config_input(), False),
                (not_ready(*own), None, False),
                (not_ready(*own), b'not json', False)):
            with self.subTest(failures=readiness.required_failures,
                              user_config=user_config is not None):
                plan = self.build(readiness, user_config=user_config)
                self.assertEqual(plan.readiness, readiness)
                self.assertEqual(plan.appliable, appliable)

    def test_combined_digest_changes_with_each_step_only(self):
        inputs = {'user_config': b'{}',
                  'registration': setup_plan.Registration('alpha', 'unused')}

        def digest(first, second, third='d', readiness=READY, **override):
            # An upper-case value is a refusal code, any other value a plan digest.
            def result(value, error_type):
                if value.isupper():
                    return Mock(side_effect=error_type(value))
                return Mock(return_value=SimpleNamespace(plan_digest=value))

            def data_dirs_result(value):
                if value.isupper():
                    return Mock(side_effect=setup_data_dirs.DataDirsError(value))
                return Mock(return_value=SimpleNamespace(plan_digest=value, refusal=None))

            with patch.object(setup_data_dirs, 'plan_data_directories',
                              data_dirs_result(third)), \
                    patch.object(user_config_plan, 'build_user_config_plan',
                                 result(first, user_config_plan.UserConfigPlanError)), \
                    patch.object(project_register_plan, 'build_register_plan',
                                 result(second, TrustError)):
                return self.build(readiness, **dict(inputs, **override)).digest

        base = digest('a', 'b', 'd')
        not_ready = doctor.Readiness(
            (doctor._component('config', 'CONFIG_INVALID', 'FAIL'),), False, 'not-ready')
        self.assertEqual(digest('a', 'b', 'd', not_ready), base)
        variants = {
            'data_directories': [digest('a', 'b', 'e'), digest('a', 'b', 'CODE_A'),
                                 digest('a', 'b', 'CODE_B')],
            'user_config': [digest('c', 'b', 'd'), digest('CODE_A', 'b', 'd'),
                            digest('CODE_B', 'b', 'd'),
                            digest('a', 'b', 'd', user_config=None)],
            'project_register': [digest('a', 'c', 'd'), digest('a', 'CODE_A', 'd'),
                                 digest('a', 'CODE_B', 'd'),
                                 digest('a', 'b', 'd', registration=None)],
        }
        self.assertEqual(set(variants), set(setup_plan.STEPS))
        for step, digests in variants.items():
            with self.subTest(step=step):
                self.assertEqual(len({base, *digests}), len(digests) + 1)
        self.assertNotEqual(digest('a', 'b', 'd'), digest('b', 'a', 'd'))

    def test_a_refusal_carries_no_input_or_file_value(self):
        config_dir = self.home / '.config/llmtool'
        config_dir.mkdir(parents=True)
        (config_dir / 'worker-dispatch.json').write_text(
            json.dumps({MARKER: MARKER}), encoding='utf-8')
        plan = self.build(user_config=user_config_input(),
                          registration=self.registration(**{MARKER: MARKER}))
        self.assertEqual([step.refusal for step in plan.steps],
                         [None, 'WORKER_POLICY_INVALID', 'PLAN_CONFIG_INVALID'])
        self.assertNotIn(MARKER, repr(plan.steps))

    def test_no_registration_makes_no_reader(self):
        calls = []
        plan = self.build_with_seam(self.fake_observers(calls),
                                    user_config=user_config_input())
        self.assertEqual(plan.steps[2].state, setup_plan.NOT_REQUESTED)
        self.assertEqual(calls, [])

    def test_registration_keeps_its_own_code_before_any_reader(self):
        for key, changes in (('Bad Key', {}), ('alpha', {'unknown': 1}),
                             ('alpha', {'target_branch': 5})):
            with self.subTest(key=key, changes=changes):
                registration = self.registration(key, **changes)
                reader = Mock(return_value=True)
                with self.assertRaises(Exception) as raised:
                    project_register_plan.build_register_plan(
                        registration.key, registration.config_path, home=str(self.home),
                        check_ref_format=reader)
                reader.assert_not_called()
                calls = []
                step = self.build_with_seam(self.fake_observers(calls),
                                            registration=registration).steps[2]
                self.assertEqual(step.refusal, raised.exception.code)
                self.assertEqual(calls, [])

    def test_registration_with_succeeding_readers_is_planned_and_bound(self):
        calls = []
        registration = self.registration()
        plan = self.build_with_seam(self.fake_observers(calls),
                                    registration=registration)
        step = plan.steps[2]
        self.assertEqual(step.state, setup_plan.PLANNED)
        self.assertIn('github_user', calls)
        direct = project_register_plan.build_register_plan(
            registration.key, registration.config_path, home=str(self.home),
            readers=self.fake_observers([]), check_ref_format=Mock(return_value=True))
        self.assertEqual(step.digest, direct.plan_digest)
        self.assertEqual(step.plan, direct)
        payload = [{'name': item.name, 'digest': item.digest, 'refusal': item.refusal}
                   for item in plan.steps]
        self.assertEqual(payload[2], {'name': 'project_register',
                                      'digest': direct.plan_digest, 'refusal': None})
        self.assertEqual(plan.digest, hashlib.sha256(json.dumps(
            payload, sort_keys=True, separators=(',', ':')).encode('ascii')).hexdigest())

    def test_a_refusing_reader_keeps_its_code(self):
        def refuse(*_args):
            raise TrustError('TRUST_REPOSITORY_INVALID')

        for overrides, code in (
                ({'git': refuse}, 'TRUST_REPOSITORY_INVALID'),
                ({'github_user': lambda: {'login': 'other-user', 'user_id': 2}},
                 'PROJECT_GITHUB_IDENTITY_MISMATCH')):
            with self.subTest(code=code):
                step = self.build_with_seam(
                    self.fake_observers([], **overrides),
                    registration=self.registration()).steps[2]
                self.assertEqual(step.refusal, code)
                self.assertIsNone(step.plan)

    def test_github_readers_receive_the_setup_home_and_environment(self):
        # build_setup_plan's own environment reaches the default observers,
        # whose factories are replaced, so no program starts.
        calls = []
        fakes = self.fake_observers(calls)
        with patch.multiple(project_observers, **vars(fakes)):
            plan = self.build_with_seam(None, registration=self.registration())
        self.assertEqual(plan.steps[2].state, setup_plan.PLANNED)
        made = {name: kwargs for name, kwargs in
                (call for call in calls if type(call) is tuple)}
        scoped = {'base_env': self.env, 'home': str(self.home)}
        self.assertEqual(made, {'make_git': {}, 'make_origin_urls': {},
                                'make_repository': scoped, 'make_github_user': scoped})

    def test_planned_data_directories_creating_diagnostics_covers_store_failure(self):
        own = ('developer_routes', 'dispatch_policy')
        readiness = doctor.Readiness(tuple(
            doctor._component(name, 'SYNTHETIC_FAIL', 'FAIL')
            for name in ('diagnostics_store', *own)), False, 'not-ready')
        plan = self.build(readiness, user_config=user_config_input())
        entries = {entry.name: entry for entry in plan.steps[0].plan.entries}
        self.assertEqual(entries['diagnostics'].status, setup_data_dirs.CREATE)
        self.assertEqual(plan.readiness, readiness)
        self.assertTrue(plan.appliable)

        extra = doctor.Readiness(readiness.components + (
            doctor._component('agent_clis', 'SYNTHETIC_FAIL', 'FAIL'),),
            False, 'not-ready')
        self.assertFalse(self.build(extra, user_config=user_config_input()).appliable)

        entries['diagnostics'].path.mkdir(mode=0o700, parents=True)
        self.assertFalse(self.build(readiness, user_config=user_config_input()).appliable)

    def test_unplanned_or_refused_data_directories_do_not_cover_store_failure(self):
        readiness = doctor.Readiness((
            doctor._component('diagnostics_store', 'SYNTHETIC_FAIL', 'FAIL'),),
            False, 'not-ready')
        plan = self.build(readiness, user_config=user_config_input())
        not_planned = setup_plan.SetupPlan((
            setup_plan.SetupStep(setup_plan.DATA_DIRECTORIES_STEP),
            *plan.steps[1:]), readiness, plan.digest)
        self.assertFalse(not_planned.appliable)

        with patch.object(setup_data_dirs, 'plan_data_directories',
                          side_effect=setup_data_dirs.DataDirsError('DATA_DIR_UNAVAILABLE')):
            refused = self.build(readiness, user_config=user_config_input())
        self.assertEqual(refused.steps[0].state, setup_plan.REFUSED)
        self.assertFalse(refused.appliable)


if __name__ == '__main__':
    unittest.main()
