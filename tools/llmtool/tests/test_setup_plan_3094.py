"""Read-only setup plan composing the existing plan forms (#3094 group 2)."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import doctor, project_register_plan, setup_plan, user_config_plan
from llmtool.trust import TrustError

_MARKER = 'marker-value-q7'


def _report(*components, overall=None):
    items = [doctor._component(name, code, status) for name, code, status in components]
    if overall is None:
        overall = 'not-ready' if any(item['status'] == 'FAIL' for item in items) else 'ready'
    return {
        'schema_version': 1,
        'offline_only': True,
        'overall': overall,
        'degraded': False,
        'components': items,
        'summary': {},
    }


_READY = _report(('runtime', 'RUNTIME_OK', 'PASS'), ('git', 'GIT_AVAILABLE', 'PASS'))


def _input_document(**extra):
    document = {
        'schema_version': 1,
        'repository': {'slug': 'example/synthetic-project',
                       'dispatch_issue': 7, 'dispatch_evidence_pr': 8},
        'policy': {'evidence_ref': 'https://github.com/example/synthetic-project/issues/7',
                   'decided_at': '2026-12-01'},
        'developer_routes': {'agy': {'default_model': 'synthetic-model',
                                     'default_effort': 'low'}},
    }
    document.update(extra)
    return json.dumps(document).encode('utf-8')


class SetupPlanTestBase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.home = self.base / 'home'
        self.home.mkdir(mode=0o755)
        self.bin = self.base / 'empty-bin'
        self.bin.mkdir()
        self.env = {'PATH': str(self.bin), 'LLMTOOL_HOME': str(self.base / 'state')}
        self.environ_before = dict(os.environ)
        self.cwd_before = os.getcwd()

    def tearDown(self):
        self.assertEqual(dict(os.environ), self.environ_before)
        self.assertEqual(os.getcwd(), self.cwd_before)

    def plan(self, **kwargs):
        return setup_plan.build_setup_plan(home=self.home, env=self.env, **kwargs)

    def config_file(self, document):
        path = self.base / 'register-config.json'
        path.write_text(json.dumps(document), encoding='utf-8')
        path.chmod(0o600)
        return str(path)


class ShapeTests(SetupPlanTestBase):
    def test_nothing_requested_reports_every_step_in_fixed_order(self):
        plan = self.plan()
        self.assertEqual(tuple(step.name for step in plan.steps), setup_plan.STEP_ORDER)
        self.assertEqual(setup_plan.STEP_ORDER,
                         ('user_config', 'project_register', 'readiness'))
        for step in plan.steps:
            self.assertEqual(step.state, setup_plan.NOT_REQUESTED)
            self.assertIsNone(step.plan)
            self.assertIsNone(step.digest)
            self.assertIsNone(step.code)
        self.assertTrue(plan.appliable)
        self.assertRegex(plan.plan_digest, r'\A[0-9a-f]{64}\Z')

    def test_each_step_has_exactly_one_outcome(self):
        with patch.object(user_config_plan, 'build_user_config_plan',
                          return_value=SimpleNamespace(plan_digest='1' * 64)), \
                patch.object(doctor, 'doctor_readiness', return_value=_READY):
            plan = self.plan(user_config_input=b'{}',
                             project_register=setup_plan.ProjectRegisterRequest(None, 'x'),
                             readiness=True)
        user, register, readiness = plan.steps
        self.assertEqual((user.state, user.digest, user.code),
                         (setup_plan.PLANNED, '1' * 64, None))
        self.assertEqual((register.state, register.digest, register.code),
                         (setup_plan.REFUSED, None, 'PROJECT_SELECTION_REQUIRED'))
        self.assertIsNone(register.plan)
        self.assertEqual(readiness.state, setup_plan.PLANNED)
        self.assertIs(readiness.plan, _READY)
        self.assertEqual(readiness.digest, setup_plan.readiness_digest(_READY))
        self.assertIsNone(readiness.code)

    def test_home_and_env_are_passed_to_every_operation(self):
        calls = {}

        def user_config(input_bytes, *, env, home):
            calls['user_config'] = (input_bytes, env, home)
            return SimpleNamespace(plan_digest='1' * 64)

        def register(key, config_path, *, home, **kwargs):
            calls['project_register'] = (key, config_path, home)
            return SimpleNamespace(plan_digest='2' * 64)

        def readiness(*, home, environ):
            calls['readiness'] = (home, environ)
            return _READY

        with patch.object(user_config_plan, 'build_user_config_plan', side_effect=user_config), \
                patch.object(project_register_plan, 'build_register_plan', side_effect=register), \
                patch.object(doctor, 'doctor_readiness', side_effect=readiness):
            plan = self.plan(user_config_input=b'input',
                             project_register=setup_plan.ProjectRegisterRequest('alpha', '/c'),
                             readiness=True)
        self.assertTrue(plan.appliable)
        self.assertEqual(calls['user_config'], (b'input', self.env, str(self.home)))
        # Passed as a str, as the project register command passes it.
        self.assertEqual(calls['project_register'], ('alpha', '/c', str(self.home)))
        self.assertIs(type(calls['project_register'][2]), str)
        self.assertEqual(calls['readiness'], (self.home, self.env))

    def test_call_inputs_are_checked(self):
        for kwargs in ({'home': 'relative/home', 'env': {}},
                       {'home': self.home, 'env': ['PATH']},
                       {'home': self.home, 'env': {}, 'readiness': 'yes'}):
            with self.subTest(kwargs=sorted(kwargs)):
                with self.assertRaises(setup_plan.SetupPlanError) as caught:
                    setup_plan.build_setup_plan(**kwargs)
                self.assertEqual(caught.exception.code, setup_plan.SETUP_PLAN_INPUT_INVALID)


class RefusalTests(SetupPlanTestBase):
    def test_refused_steps_do_not_hide_others_and_keep_their_codes(self):
        with patch.object(doctor, 'doctor_readiness', return_value=_READY):
            plan = self.plan(
                user_config_input=b'not json',
                project_register=setup_plan.ProjectRegisterRequest('Not A Key!', 'x'),
                readiness=True)
        user, register, readiness = plan.steps
        self.assertEqual((user.state, user.code),
                         (setup_plan.REFUSED, 'USER_CONFIG_PLAN_INPUT_NOT_JSON'))
        self.assertEqual((register.state, register.code),
                         (setup_plan.REFUSED, 'PROJECT_KEY_INVALID'))
        self.assertEqual(readiness.state, setup_plan.PLANNED)
        self.assertFalse(plan.appliable)

    def test_no_input_or_file_value_appears_in_a_refusal(self):
        config_path = self.config_file({'marker_field': _MARKER})
        plan = self.plan(
            user_config_input=_input_document(extra_field=_MARKER),
            project_register=setup_plan.ProjectRegisterRequest('alpha', config_path))
        user, register, _readiness = plan.steps
        self.assertEqual((user.state, user.code),
                         (setup_plan.REFUSED, 'USER_CONFIG_PLAN_INPUT_INVALID'))
        self.assertEqual((register.state, register.code),
                         (setup_plan.REFUSED, 'PLAN_CONFIG_INVALID'))
        self.assertNotIn(_MARKER, repr(plan))
        self.assertNotIn(config_path, repr(plan))
        self.assertFalse(plan.appliable)

    def test_unknown_failures_become_the_fixed_step_code(self):
        failures = (RuntimeError(_MARKER), TrustError('NOT_A_REGISTER_CODE'))
        for failure in failures:
            with self.subTest(failure=type(failure).__name__), \
                    patch.object(project_register_plan, 'build_register_plan',
                                 side_effect=failure), \
                    patch.object(doctor, 'doctor_readiness', side_effect=failure):
                plan = self.plan(
                    project_register=setup_plan.ProjectRegisterRequest('alpha', 'x'),
                    readiness=True)
            register, readiness = plan.steps[1], plan.steps[2]
            self.assertEqual(register.code, setup_plan.SETUP_PLAN_STEP_FAILED)
            self.assertEqual(readiness.code, setup_plan.SETUP_PLAN_STEP_FAILED)
            self.assertNotIn(_MARKER, repr(plan))
            self.assertFalse(plan.appliable)

    def test_default_readers_are_never_used_for_a_supplied_scope(self):
        # Security finding F1 (v92): the default project_observers readers
        # select the process environment and credentials; with no readers in
        # the request, every reader maker refuses with a fixed code instead.
        from llmtool import project_observers

        makers = ('make_git_reader', 'make_origin_urls_reader',
                  'make_repository_reader', 'make_github_user_reader')
        for maker in makers:
            seen = {}

            def register(key, config_path, *, home, readers, **kwargs):
                seen['readers'] = readers
                getattr(readers, maker)({'tools': {'git': None}})
                return SimpleNamespace(plan_digest='2' * 64)

            guards = [patch.object(project_observers, name,
                                   side_effect=AssertionError('process reader used'))
                      for name in makers]
            with self.subTest(maker=maker), guards[0], guards[1], guards[2], guards[3], \
                    patch.object(project_register_plan, 'build_register_plan',
                                 side_effect=register):
                plan = self.plan(
                    project_register=setup_plan.ProjectRegisterRequest('alpha', 'x'))
            step = plan.steps[1]
            self.assertIsNot(seen['readers'], project_observers)
            self.assertEqual((step.state, step.code, step.plan, step.digest),
                             (setup_plan.REFUSED, setup_plan.SETUP_PLAN_READERS_UNSCOPED,
                              None, None))
            self.assertIn(setup_plan.SETUP_PLAN_READERS_UNSCOPED, setup_plan.OWN_CODES)
            self.assertFalse(plan.appliable)

    def test_supplied_readers_are_passed_on_unchanged(self):
        readers = SimpleNamespace(make_repository_reader=lambda project: None)
        seen = {}

        def register(key, config_path, *, home, readers, **kwargs):
            seen['readers'] = readers
            return SimpleNamespace(plan_digest='2' * 64)

        with patch.object(project_register_plan, 'build_register_plan',
                          side_effect=register):
            plan = self.plan(project_register=setup_plan.ProjectRegisterRequest(
                'alpha', 'x', readers=readers))
        self.assertIs(seen['readers'], readers)
        self.assertEqual(plan.steps[1].state, setup_plan.PLANNED)

    def test_default_ref_format_and_legacy_checks_are_never_used(self):
        # Security finding F1 (v93): the default ref-format check and legacy
        # repository check start Git with the process environment; with none
        # supplied, each is replaced by a refusing stand-in.
        def use_ref_format(key, config_path, *, check_ref_format, **kwargs):
            self.assertIsNot(check_ref_format,
                             project_register_plan._git_check_ref_format)
            # build_register_plan turns a declined branch into its own code.
            if check_ref_format('main', {'tools': {'git': None}}) is not True:
                raise TrustError('TRUST_SCHEMA_INVALID')
            return SimpleNamespace(plan_digest='2' * 64)

        def use_legacy(key, config_path, *, verify_legacy_repository, **kwargs):
            self.assertIsNot(verify_legacy_repository,
                             project_register_plan.trust.verify_repository)
            verify_legacy_repository(SimpleNamespace())
            return SimpleNamespace(plan_digest='2' * 64)

        for fake in (use_ref_format, use_legacy):
            with self.subTest(fake=fake.__name__), \
                    patch.object(project_register_plan, 'build_register_plan',
                                 side_effect=fake), \
                    patch('llmtool.project_register_plan.subprocess.run',
                          side_effect=AssertionError('program executed')), \
                    patch('llmtool.trust.subprocess.run',
                          side_effect=AssertionError('program executed')):
                plan = self.plan(
                    project_register=setup_plan.ProjectRegisterRequest('alpha', 'x'))
            step = plan.steps[1]
            self.assertEqual((step.state, step.code, step.plan, step.digest),
                             (setup_plan.REFUSED, setup_plan.SETUP_PLAN_READERS_UNSCOPED,
                              None, None))
            self.assertFalse(plan.appliable)

    def test_a_stand_in_consulted_by_a_completed_plan_still_refuses(self):
        def ignore_decline(key, config_path, *, check_ref_format, **kwargs):
            check_ref_format('main', {})
            return SimpleNamespace(plan_digest='2' * 64)

        with patch.object(project_register_plan, 'build_register_plan',
                          side_effect=ignore_decline):
            plan = self.plan(
                project_register=setup_plan.ProjectRegisterRequest('alpha', 'x'))
        self.assertEqual(plan.steps[1].code, setup_plan.SETUP_PLAN_READERS_UNSCOPED)
        self.assertFalse(plan.appliable)

    def test_supplied_ref_format_and_legacy_checks_are_passed_on_unchanged(self):
        def ref_format(branch, project):
            return True

        def verify_legacy(legacy):
            return None

        seen = {}

        def register(key, config_path, *, check_ref_format,
                     verify_legacy_repository, **kwargs):
            seen['checks'] = (check_ref_format, verify_legacy_repository)
            return SimpleNamespace(plan_digest='2' * 64)

        with patch.object(project_register_plan, 'build_register_plan',
                          side_effect=register):
            plan = self.plan(project_register=setup_plan.ProjectRegisterRequest(
                'alpha', 'x', check_ref_format=ref_format,
                verify_legacy_repository=verify_legacy))
        self.assertEqual(seen['checks'], (ref_format, verify_legacy))
        self.assertEqual(plan.steps[1].state, setup_plan.PLANNED)

    def test_checks_before_any_observation_keep_their_codes_without_readers(self):
        # The real plan function: the config refusal comes before any reader.
        plan = self.plan(project_register=setup_plan.ProjectRegisterRequest(
            'alpha', str(self.base / 'absent-config.json')))
        self.assertEqual(plan.steps[1].code, 'PLAN_CONFIG_INVALID')

    def test_a_request_of_the_wrong_type_is_refused_in_its_step(self):
        plan = self.plan(project_register={'key': 'alpha'})
        self.assertEqual(plan.steps[1].code, setup_plan.SETUP_PLAN_INPUT_INVALID)
        self.assertFalse(plan.appliable)


class AppliableTests(SetupPlanTestBase):
    def test_a_failing_required_readiness_component_blocks_apply(self):
        required_fail = _report(('runtime', 'RUNTIME_OK', 'PASS'),
                                ('config', 'CONFIG_INVALID', 'FAIL'))
        optional_fail = _report(('runtime', 'RUNTIME_OK', 'PASS'),
                                ('gh', 'GH_AUTH_UNAUTHENTICATED', 'FAIL'))
        with patch.object(doctor, 'doctor_readiness', return_value=required_fail):
            self.assertFalse(self.plan(readiness=True).appliable)
        # Security finding F1 (v94): an optional failure makes doctor's overall
        # result not-ready, and a not-ready result never yields an appliable plan.
        self.assertEqual(optional_fail['overall'], 'not-ready')
        with patch.object(doctor, 'doctor_readiness', return_value=optional_fail):
            self.assertFalse(self.plan(readiness=True).appliable)
        with patch.object(doctor, 'doctor_readiness', return_value=_READY):
            self.assertTrue(self.plan(readiness=True).appliable)

    def test_an_overall_not_ready_result_blocks_apply_without_required_failures(self):
        # Security finding F1 (v94): gh found but not auth-checked; no
        # required component fails, yet doctor says not-ready.
        unverified = _report(('runtime', 'RUNTIME_OK', 'PASS'),
                             ('git', 'GIT_AVAILABLE', 'PASS'),
                             ('gh', 'GH_AUTH_NOT_RUN', 'NOT_RUN'),
                             overall='not-ready')
        with patch.object(doctor, 'doctor_readiness', return_value=unverified):
            plan = self.plan(readiness=True)
        step = plan.steps[2]
        # The step keeps the report and its digest; only appliable changes.
        self.assertEqual(step.state, setup_plan.PLANNED)
        self.assertIs(step.plan, unverified)
        self.assertEqual(step.digest, setup_plan.readiness_digest(unverified))
        self.assertIsNone(step.code)
        self.assertFalse(plan.appliable)
        self.assertTrue(setup_plan.readiness_blocks(unverified))

    def test_a_missing_or_unknown_overall_blocks_apply(self):
        missing = dict(_READY)
        del missing['overall']
        cases = [('missing', missing)]
        for value in (None, 'READY', 'degraded', '', True, 1):
            cases.append((repr(value), dict(_READY, overall=value)))
        cases.append(('not-a-mapping', ['ready']))
        cases.append(('no-components', {'overall': 'ready'}))
        for label, report in cases:
            with self.subTest(case=label):
                self.assertTrue(setup_plan.readiness_blocks(report))
                with patch.object(doctor, 'doctor_readiness', return_value=report):
                    plan = self.plan(readiness=True)
                self.assertEqual(plan.steps[2].state, setup_plan.PLANNED)
                self.assertFalse(plan.appliable)

    def test_a_ready_result_and_unrequested_readiness_do_not_block(self):
        self.assertFalse(setup_plan.readiness_blocks(_READY))
        with patch.object(doctor, 'doctor_readiness', return_value=_READY):
            self.assertTrue(self.plan(readiness=True).appliable)
        with patch.object(doctor, 'doctor_readiness',
                          side_effect=AssertionError('readiness not requested')):
            plan = self.plan()
        self.assertEqual(plan.steps[2].state, setup_plan.NOT_REQUESTED)
        self.assertTrue(plan.appliable)

    def test_unverified_gh_auth_through_the_real_doctor_blocks_apply(self):
        # Security finding F1 (v94), end to end: the real doctor_readiness
        # and the real planner; only the lower-level observations are mocked.
        # gh is present on the supplied PATH, every other component passes.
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
            self.env = dict(self.env, PATH=str(path))
            with patch.object(doctor, 'collect_doctor_components', side_effect=components), \
                    patch.object(doctor, '_doctor_output', return_value=('', False, 'ready')), \
                    patch('llmtool.doctor.subprocess.run',
                          side_effect=AssertionError('program executed')), \
                    patch('llmtool.doctor.subprocess.Popen',
                          side_effect=AssertionError('program executed')):
                results[label] = self.plan(readiness=True)
        present = results['gh-present']
        step = present.steps[2]
        self.assertEqual(step.state, setup_plan.PLANNED)
        by_name = {item['name']: item for item in step.plan['components']}
        self.assertEqual((by_name['gh']['code'], by_name['gh']['status']),
                         ('GH_AUTH_NOT_RUN', 'NOT_RUN'))
        self.assertFalse(any(item['requiredness'] == 'required' and item['status'] == 'FAIL'
                             for item in step.plan['components']))
        self.assertEqual(step.plan['overall'], 'not-ready')
        self.assertEqual(step.digest, setup_plan.readiness_digest(step.plan))
        self.assertFalse(present.appliable)
        # Control: gh absent, everything else passing: ready and appliable.
        absent = results['gh-absent']
        self.assertEqual(absent.steps[2].plan['overall'], 'ready')
        self.assertTrue(absent.appliable)

    def test_real_readiness_for_the_supplied_home(self):
        # The empty PATH means git is missing, a required component.
        plan = self.plan(readiness=True)
        step = plan.steps[2]
        self.assertEqual(step.state, setup_plan.PLANNED)
        by_name = {item['name']: item for item in step.plan['components']}
        self.assertEqual(by_name['git']['status'], 'FAIL')
        self.assertFalse(plan.appliable)


class NoWriteTests(SetupPlanTestBase):
    def test_per_user_configuration_directory_stays_absent(self):
        config_dir = self.home / '.config' / 'llmtool'
        self.assertFalse(config_dir.exists())
        before = sorted(str(item) for item in self.base.rglob('*'))
        plan = self.plan(
            user_config_input=_input_document(),
            project_register=setup_plan.ProjectRegisterRequest(
                'alpha', str(self.base / 'absent-config.json')),
            readiness=True)
        self.assertFalse(config_dir.exists())
        self.assertFalse((self.home / '.config').exists())
        self.assertEqual(sorted(str(item) for item in self.base.rglob('*')), before)
        for step in plan.steps:
            self.assertIn(step.state, (setup_plan.PLANNED, setup_plan.REFUSED))

    def test_readiness_runs_no_program_from_the_supplied_path(self):
        # Security finding F1 (v91): a planted gh on the supplied PATH is not run.
        planted = self.base / 'planted-bin'
        planted.mkdir()
        marker = self.base / 'gh-ran'
        script = planted / 'gh'
        script.write_text('#!/bin/sh\n: > "' + str(marker) + '"\nexit 0\n',
                          encoding='utf-8')
        script.chmod(0o755)
        self.env = dict(self.env, PATH=str(planted))
        before = sorted(str(item) for item in self.base.rglob('*'))
        with patch('llmtool.doctor.subprocess.run',
                   side_effect=AssertionError('program executed')), \
                patch('llmtool.doctor.subprocess.Popen',
                      side_effect=AssertionError('program executed')):
            plan = self.plan(readiness=True)
        step = plan.steps[2]
        self.assertEqual(step.state, setup_plan.PLANNED)
        by_name = {item['name']: item for item in step.plan['components']}
        self.assertEqual((by_name['gh']['code'], by_name['gh']['status']),
                         ('GH_AUTH_NOT_RUN', 'NOT_RUN'))
        self.assertFalse(marker.exists())
        self.assertEqual(sorted(str(item) for item in self.base.rglob('*')), before)


    def test_registration_document_cannot_name_a_program_to_run(self):
        # Security finding F1 (v93): a valid registration document names a
        # planted program in tools.git.  With no ref-format check supplied,
        # the real planner reaches the ref-format point, the refusing
        # stand-in answers, no program runs and nothing is written.
        planted = self.base / 'planted-bin'
        planted.mkdir()
        planted.chmod(0o755)
        marker = self.base / 'git-ran'
        script = planted / 'git'
        script.write_text('#!/bin/sh\n: > "' + str(marker) + '"\nprintf "%s\\n" "$5"\n',
                          encoding='utf-8')
        script.chmod(0o755)
        # The trust roots rule: canonical and workspace roots do not overlap,
        # and the tasks root is a strict child of the workspace root.
        project = self.base / 'synthetic-project'
        root_paths = (
            ('canonical_root', project / 'canonical_root'),
            ('workspace_root', project / 'workspace_root'),
            ('tasks_root', project / 'workspace_root' / 'tasks'),
        )
        roots = {}
        for name, path in root_paths:
            path.mkdir(parents=True)
            path.chmod(0o755)
            roots[name] = str(path)
        config_path = self.config_file(dict(
            roots,
            repository={'slug': 'example/synthetic-project',
                        'allowed_origins': ['https://github.com/example/synthetic-project.git']},
            target_branch='main',
            github_identity={'login': 'synthetic-user', 'user_id': 1},
            permissions={'worktree_write': False, 'branch_push': False,
                         'pull_request_write': False, 'issue_write': False,
                         'merge': False},
            ci_trust=None,
            checks=[],
            tools={'git': str(script), 'gh_path': None, 'lsof': None},
        ))
        config_dir = self.home / '.config' / 'llmtool'
        before = sorted(str(item) for item in self.base.rglob('*'))
        plan = self.plan(project_register=setup_plan.ProjectRegisterRequest(
            'alpha', config_path))
        step = plan.steps[1]
        self.assertEqual((step.state, step.code, step.plan, step.digest),
                         (setup_plan.REFUSED, setup_plan.SETUP_PLAN_READERS_UNSCOPED,
                          None, None))
        self.assertFalse(plan.appliable)
        self.assertFalse(marker.exists())
        self.assertFalse(config_dir.exists())
        self.assertEqual(sorted(str(item) for item in self.base.rglob('*')), before)
        self.assertNotIn(str(script), repr(plan))


class DigestTests(SetupPlanTestBase):
    def _plan_with(self, user='1' * 64, register='2' * 64, report=_READY):
        with patch.object(user_config_plan, 'build_user_config_plan',
                          return_value=SimpleNamespace(plan_digest=user, text=_MARKER)), \
                patch.object(project_register_plan, 'build_register_plan',
                             side_effect=register if isinstance(register, Exception) else None,
                             return_value=SimpleNamespace(plan_digest=register)), \
                patch.object(doctor, 'doctor_readiness', return_value=report):
            return self.plan(user_config_input=b'input',
                             project_register=setup_plan.ProjectRegisterRequest('alpha', 'x'),
                             readiness=True)

    def test_same_steps_give_the_same_digest(self):
        self.assertEqual(self._plan_with().plan_digest, self._plan_with().plan_digest)

    def test_user_config_step_change_changes_the_digest(self):
        base = self._plan_with()
        changed = self._plan_with(user='3' * 64)
        self.assertNotEqual(base.steps[0].digest, changed.steps[0].digest)
        self.assertEqual(base.steps[1:], changed.steps[1:])
        self.assertNotEqual(base.plan_digest, changed.plan_digest)

    def test_project_register_step_change_changes_the_digest(self):
        base = self._plan_with()
        changed = self._plan_with(register='4' * 64)
        refused = self._plan_with(register=TrustError('PROJECT_KEY_INVALID'))
        refused_other = self._plan_with(register=TrustError('PROJECT_KEY_COLLISION'))
        digests = {base.plan_digest, changed.plan_digest, refused.plan_digest,
                   refused_other.plan_digest}
        self.assertEqual(len(digests), 4)
        self.assertEqual(refused.steps[1].code, 'PROJECT_KEY_INVALID')
        self.assertEqual(base.steps[0], changed.steps[0])
        self.assertEqual(base.steps[2], changed.steps[2])

    def test_readiness_step_change_changes_the_digest(self):
        other = _report(('runtime', 'RUNTIME_OK', 'PASS'), ('git', 'GIT_MISSING', 'FAIL'))
        base = self._plan_with()
        changed = self._plan_with(report=other)
        self.assertNotEqual(base.steps[2].digest, changed.steps[2].digest)
        self.assertEqual(base.steps[:2], changed.steps[:2])
        self.assertNotEqual(base.plan_digest, changed.plan_digest)

    def test_only_names_states_digests_and_codes_are_covered(self):
        base = self._plan_with()
        # Same step digest, different plan object: the combined digest is the same.
        with patch.object(user_config_plan, 'build_user_config_plan',
                          return_value=SimpleNamespace(plan_digest='1' * 64, text='other')), \
                patch.object(project_register_plan, 'build_register_plan',
                             return_value=SimpleNamespace(plan_digest='2' * 64)), \
                patch.object(doctor, 'doctor_readiness', return_value=_READY):
            same = self.plan(user_config_input=b'other input',
                             project_register=setup_plan.ProjectRegisterRequest('beta', 'y'),
                             readiness=True)
        self.assertEqual(base.plan_digest, same.plan_digest)
        self.assertEqual(base.plan_digest, setup_plan.combined_digest(base.steps))


if __name__ == '__main__':
    unittest.main()
