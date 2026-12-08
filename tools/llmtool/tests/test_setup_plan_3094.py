"""Issue #3094 S-1: the plan-first setup orchestrator writes nothing."""

import json
import os
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from llmtool import setup_plan


class Refusal(Exception):
    """A stand-in operation refusal carrying one fixed code."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def plan_with_digest(digest):
    return SimpleNamespace(plan_digest=digest)


def component(name='runtime', status='PASS', requiredness='required',
              code='RUNTIME_OK'):
    return {'name': name, 'code': code, 'status': status,
            'requiredness': requiredness, 'remediation': ''}


def user_config_input():
    return json.dumps({
        'schema_version': 1,
        'repository': {'slug': 'example/repo', 'dispatch_issue': 1,
                       'dispatch_evidence_pr': 2},
        'policy': {
            'evidence_ref':
                'https://github.com/example/repo/issues/1#issuecomment-1',
            'decided_at': '2026-01-01T00:00:00Z'},
        'developer_routes': {'agy': {'default_model': 'example-model',
                                     'default_effort': 'low'}},
    }, sort_keys=True).encode('utf-8')


def fake_user_config(*, digest='a' * 64, error=None):
    def build(input_bytes, *, env, home):
        if error is not None:
            raise error
        return plan_with_digest(digest)
    return build


def fake_register(*, digest='b' * 64, error=None):
    def build(key, config_path, *, home, **options):
        if error is not None:
            raise error
        return plan_with_digest(digest)
    return build


class FixedOrderTests(unittest.TestCase):
    def _build(self, **overrides):
        values = dict(
            home='/nonexistent/setup-plan-home',
            env={},
            readiness=lambda: [component()],
            user_config=b'{}',
            project_register={'key': 'example', 'config_path': '/nonexistent/cfg'},
        )
        values.update(overrides)
        with patch.object(
                setup_plan.user_config_plan, 'build_user_config_plan',
                side_effect=fake_user_config()), patch.object(
                setup_plan.project_register_plan, 'build_register_plan',
                side_effect=fake_register()):
            return setup_plan.build_setup_plan(**values)

    def test_steps_always_use_the_fixed_order(self):
        plan = self._build()
        self.assertEqual([step.name for step in plan.steps],
                         list(setup_plan.STEP_ORDER))
        for step in plan.steps:
            with self.subTest(step=step.name):
                self.assertIs(type(step), setup_plan.SetupStep)
                self.assertEqual(step.status, setup_plan.STATUS_PLANNED)
                self.assertIsNotNone(step.plan)
                self.assertEqual(step.plan_digest, step.plan.plan_digest)
                self.assertIsNone(step.code)

    def test_every_operation_is_optional(self):
        plan = setup_plan.build_setup_plan(
            home='/nonexistent/setup-plan-home', env={})
        self.assertEqual([step.name for step in plan.steps],
                         list(setup_plan.STEP_ORDER))
        for step in plan.steps:
            with self.subTest(step=step.name):
                self.assertEqual(step.status, setup_plan.STATUS_NOT_REQUESTED)
                self.assertIsNone(step.plan)
                self.assertIsNone(step.plan_digest)
                self.assertIsNone(step.code)
        self.assertTrue(plan.appliable)

    def test_same_inputs_give_the_same_combined_digest(self):
        first = self._build()
        second = self._build()
        self.assertEqual(first.plan_digest, second.plan_digest)
        self.assertEqual(len(first.plan_digest), 64)

    def test_readiness_true_uses_the_doctor_components(self):
        with patch.object(
                setup_plan.doctor, 'collect_doctor_components',
                return_value=[component()]):
            plan = setup_plan.build_setup_plan(
                home=str(Path.home()), env=dict(os.environ), readiness=True)
        step = plan.steps[0]
        self.assertEqual(step.status, setup_plan.STATUS_PLANNED)
        self.assertEqual(step.plan.components, (component(),))


class RefusalTests(unittest.TestCase):
    def test_one_refused_step_does_not_hide_the_others(self):
        with patch.object(
                setup_plan.user_config_plan, 'build_user_config_plan',
                side_effect=fake_user_config(
                    error=setup_plan.user_config_plan.UserConfigPlanError(
                        'WORKER_POLICY_INVALID'))
        ), patch.object(
                setup_plan.project_register_plan, 'build_register_plan',
                side_effect=fake_register()):
            plan = setup_plan.build_setup_plan(
                home='/nonexistent/setup-plan-home', env={},
                readiness=lambda: [component()],
                user_config=b'{}',
                project_register={'key': 'example',
                                  'config_path': '/nonexistent/cfg'})

        self.assertEqual([step.name for step in plan.steps],
                         list(setup_plan.STEP_ORDER))
        readiness, user_config, project_register = plan.steps
        self.assertEqual(readiness.status, setup_plan.STATUS_PLANNED)
        self.assertEqual(user_config.status, setup_plan.STATUS_REFUSED)
        self.assertEqual(user_config.code, 'WORKER_POLICY_INVALID')
        self.assertIsNone(user_config.plan)
        self.assertEqual(project_register.status, setup_plan.STATUS_PLANNED)
        self.assertFalse(plan.appliable)

    def test_a_trust_literal_refusal_code_is_kept_unchanged(self):
        # ``llmtool.trust`` raises its fixed codes as plain literals, not as
        # declared constants.  The composer keeps them unchanged.
        for code in ('TRUST_ANCESTOR_INVALID', 'TRUST_HOME_INVALID'):
            with self.subTest(code=code), patch.object(
                    setup_plan.project_register_plan, 'build_register_plan',
                    side_effect=setup_plan.project_register_plan.TrustError(
                        code)):
                plan = setup_plan.build_setup_plan(
                    home='/nonexistent/setup-plan-home', env={},
                    project_register={'key': 'example',
                                      'config_path': '/nonexistent/cfg'})
            step = plan.steps[2]
            self.assertEqual(step.status, setup_plan.STATUS_REFUSED)
            self.assertEqual(step.code, code)
            self.assertIsNone(step.plan)
            self.assertFalse(plan.appliable)

    def test_a_real_registration_plan_keeps_its_input_refusal_code(self):
        # The real registration planner raises PROJECT_INPUT_REQUIRED from the
        # draft builder when a required config field is absent.  The composer
        # must report that code unchanged, not replace it with its own.
        root = tempfile.mkdtemp(prefix='setup-plan-3094-')
        self.addCleanup(shutil.rmtree, str(root), ignore_errors=True)
        config = Path(root) / 'register.json'
        config.write_bytes(b'{}')
        os.chmod(config, 0o600)
        plan = setup_plan.build_setup_plan(
            home=str(root), env={},
            project_register={'key': 'example',
                              'config_path': str(config)})
        step = plan.steps[2]
        self.assertEqual(step.status, setup_plan.STATUS_REFUSED)
        self.assertEqual(step.code, 'PROJECT_INPUT_REQUIRED')
        self.assertIsNone(step.plan)
        self.assertIsNone(step.plan_digest)
        self.assertFalse(plan.appliable)

    def test_a_delegated_registration_refusal_code_is_kept_unchanged(self):
        # Codes raised through the shared TrustError class by modules the
        # registration planner calls are part of its fixed refusal surface.
        for code in ('PROJECT_INPUT_REQUIRED', 'PROJECT_IDENTITY_STALE'):
            with self.subTest(code=code), patch.object(
                    setup_plan.project_register_plan, 'build_register_plan',
                    side_effect=setup_plan.project_register_plan.TrustError(
                        code)):
                plan = setup_plan.build_setup_plan(
                    home='/nonexistent/setup-plan-home', env={},
                    project_register={'key': 'example',
                                      'config_path': '/nonexistent/cfg'})
            step = plan.steps[2]
            self.assertEqual(step.status, setup_plan.STATUS_REFUSED)
            self.assertEqual(step.code, code)
            self.assertIsNone(step.plan)
            self.assertFalse(plan.appliable)

    def test_a_non_trust_register_code_is_still_replaced(self):
        sentinel = 'PRIVATE_VALUE'
        with patch.object(
                setup_plan.project_register_plan, 'build_register_plan',
                side_effect=setup_plan.project_register_plan.RegisterPlanError(
                    sentinel)):
            plan = setup_plan.build_setup_plan(
                home='/nonexistent/setup-plan-home', env={},
                project_register={'key': 'example',
                                  'config_path': '/nonexistent/cfg'})
        step = plan.steps[2]
        self.assertEqual(step.status, setup_plan.STATUS_REFUSED)
        self.assertEqual(step.code, setup_plan.SETUP_PLAN_FAILED)
        self.assertNotIn(sentinel, repr(plan))

    def test_a_refused_readiness_step_also_blocks(self):
        def source():
            raise Refusal('RUNTIME_FAILED')

        plan = setup_plan.build_setup_plan(
            home='/nonexistent/setup-plan-home', env={}, readiness=source)
        step = plan.steps[0]
        self.assertEqual(step.status, setup_plan.STATUS_REFUSED)
        self.assertEqual(step.code, setup_plan.SETUP_PLAN_FAILED)
        self.assertNotIn('RUNTIME_FAILED', repr(plan))
        self.assertFalse(plan.appliable)

    def test_an_identifier_shaped_readiness_code_is_not_trusted(self):
        sentinel = 'PRIVATE_VALUE'

        def source():
            raise Refusal(sentinel)

        plan = setup_plan.build_setup_plan(
            home='/nonexistent/setup-plan-home', env={}, readiness=source)
        step = plan.steps[0]
        self.assertEqual(step.status, setup_plan.STATUS_REFUSED)
        self.assertEqual(step.code, setup_plan.SETUP_PLAN_FAILED)
        self.assertNotIn(sentinel, repr(plan))

    def test_required_readiness_failure_blocks_but_optional_does_not(self):
        cases = (
            ('required', 'FAIL', 'not-ready', False),
            ('optional', 'FAIL', 'ready', True),
            ('required', 'PASS', 'ready', True),
            ('required', 'SKIPPED', 'ready', True),
        )
        for requiredness, status, overall, appliable in cases:
            with self.subTest(requiredness=requiredness, status=status):
                plan = setup_plan.build_setup_plan(
                    home='/nonexistent/setup-plan-home', env={},
                    readiness=[component(status=status,
                                         requiredness=requiredness)])
                step, _, _ = plan.steps
                self.assertEqual(step.status, setup_plan.STATUS_PLANNED)
                self.assertEqual(step.plan.overall, overall)
                self.assertEqual(plan.appliable, appliable)

    def test_a_refusal_never_carries_an_input_value(self):
        sentinel = 'input-value-sentinel'
        raw = json.dumps({
            'schema_version': 1,
            'repository': {'slug': 'example/repo', 'dispatch_issue': 1,
                           'dispatch_evidence_pr': 1},
            'policy': {'evidence_ref': 'https://example.invalid/evidence/1',
                       'decided_at': '2026-01-01T00:00:00Z'},
            'developer_routes': {'agy': {'default_model': 'example-model',
                                         'default_effort': 'low'}},
            'unexpected': sentinel,
        }).encode('utf-8')
        plan = setup_plan.build_setup_plan(
            home='/nonexistent/setup-plan-home', env={}, user_config=raw)
        step = plan.steps[1]
        self.assertEqual(step.status, setup_plan.STATUS_REFUSED)
        self.assertEqual(step.code,
                         setup_plan.user_config_plan.USER_CONFIG_PLAN_INPUT_INVALID)
        self.assertNotIn(sentinel, repr(plan))

    def test_an_unfixed_code_is_replaced_and_its_value_never_echoed(self):
        sentinel = 'PRIVATE_VALUE'
        with patch.object(
                setup_plan.user_config_plan, 'build_user_config_plan',
                side_effect=fake_user_config(
                    error=setup_plan.user_config_plan.UserConfigPlanError(
                        sentinel))):
            plan = setup_plan.build_setup_plan(
                home='/nonexistent/setup-plan-home', env={}, user_config=b'{}')
        step = plan.steps[1]
        self.assertEqual(step.status, setup_plan.STATUS_REFUSED)
        self.assertEqual(step.code, setup_plan.SETUP_PLAN_FAILED)
        self.assertNotIn(sentinel, repr(plan))


class ReadinessContextTests(unittest.TestCase):
    def _build(self, *, home, env, **overrides):
        values = dict(home=home, env=env, readiness=True)
        values.update(overrides)
        with patch.object(
                setup_plan.doctor, 'collect_doctor_components',
                return_value=[component()]) as collect:
            return setup_plan.build_setup_plan(**values), collect

    def test_automatic_readiness_uses_only_the_ambient_context(self):
        plan, collect = self._build(
            home=str(Path.home()), env=dict(os.environ))
        collect.assert_called_once_with()
        step = plan.steps[0]
        self.assertEqual(step.status, setup_plan.STATUS_PLANNED)
        self.assertEqual(step.plan.components, (component(),))

    def test_a_different_home_refuses_without_collecting(self):
        home = os.path.join(str(Path.home()), 'setup-plan-3094-other-home')
        plan, collect = self._build(home=home, env=dict(os.environ))
        collect.assert_not_called()
        step = plan.steps[0]
        self.assertEqual(step.status, setup_plan.STATUS_REFUSED)
        self.assertEqual(step.code, setup_plan.SETUP_PLAN_FAILED)
        self.assertIsNone(step.plan)
        self.assertFalse(plan.appliable)
        self.assertNotIn(home, repr(plan))

    def test_a_different_environment_path_refuses_without_collecting(self):
        env = dict(os.environ)
        env['PATH'] = os.path.join(str(Path.home()),
                                   'setup-plan-3094-bin')
        plan, collect = self._build(home=str(Path.home()), env=env)
        collect.assert_not_called()
        step = plan.steps[0]
        self.assertEqual(step.status, setup_plan.STATUS_REFUSED)
        self.assertEqual(step.code, setup_plan.SETUP_PLAN_FAILED)
        self.assertFalse(plan.appliable)
        self.assertNotIn(env['PATH'], repr(plan))

    def test_a_context_refusal_keeps_the_other_steps_and_blocks(self):
        home = os.path.join(str(Path.home()), 'setup-plan-3094-other-home')
        with patch.object(
                setup_plan.user_config_plan, 'build_user_config_plan',
                side_effect=fake_user_config()), patch.object(
                setup_plan.project_register_plan, 'build_register_plan',
                side_effect=fake_register()):
            refused = setup_plan.build_setup_plan(
                home=home, env=dict(os.environ), readiness=True,
                user_config=b'{}',
                project_register={'key': 'example',
                                  'config_path': '/nonexistent/cfg'})
            not_requested = setup_plan.build_setup_plan(
                home=home, env=dict(os.environ), readiness=False,
                user_config=b'{}',
                project_register={'key': 'example',
                                  'config_path': '/nonexistent/cfg'})
        readiness, user_config, project_register = refused.steps
        self.assertEqual(readiness.status, setup_plan.STATUS_REFUSED)
        self.assertEqual(readiness.code, setup_plan.SETUP_PLAN_FAILED)
        self.assertEqual(user_config.status, setup_plan.STATUS_PLANNED)
        self.assertEqual(project_register.status, setup_plan.STATUS_PLANNED)
        self.assertFalse(refused.appliable)
        self.assertNotEqual(refused.plan_digest, not_requested.plan_digest)

    def test_readiness_leaves_the_process_environment_unchanged(self):
        marker = 'SETUP_PLAN_3094_MARKER'
        keys = (marker, 'HOME', 'USERPROFILE', 'PATH')
        missing = object()
        before = {key: os.environ.get(key, missing) for key in keys}
        seen = {}

        def collect():
            seen.update(
                {key: os.environ.get(key, missing) for key in keys})
            return [component()]

        home = str(Path.home())
        with patch.object(
                setup_plan.doctor, 'collect_doctor_components',
                side_effect=collect):
            plan = setup_plan.build_setup_plan(
                home=home, env=dict(os.environ), readiness=True)
        self.assertEqual(seen, before)
        self.assertEqual(
            {key: os.environ.get(key, missing) for key in keys}, before)
        self.assertEqual(plan.steps[0].status, setup_plan.STATUS_PLANNED)

    def test_a_context_refusal_leaves_the_process_environment_unchanged(self):
        marker = 'SETUP_PLAN_3094_MARKER'
        keys = (marker, 'HOME', 'USERPROFILE', 'PATH')
        missing = object()
        before = {key: os.environ.get(key, missing) for key in keys}
        with patch.object(
                setup_plan.doctor, 'collect_doctor_components',
                return_value=[component()]) as collect:
            plan = setup_plan.build_setup_plan(
                home=os.path.join(str(Path.home()),
                                  'setup-plan-3094-other-home'),
                env=dict(os.environ), readiness=True)
        collect.assert_not_called()
        self.assertEqual(
            {key: os.environ.get(key, missing) for key in keys}, before)
        self.assertEqual(plan.steps[0].status, setup_plan.STATUS_REFUSED)


class CombinedDigestTests(unittest.TestCase):
    def _build(self, *, readiness=None, user_digest='a' * 64,
               user_error=None, project_digest='b' * 64, project_error=None):
        if readiness is None:
            readiness = [component()]
        with patch.object(
                setup_plan.user_config_plan, 'build_user_config_plan',
                side_effect=fake_user_config(digest=user_digest,
                                             error=user_error)), patch.object(
                setup_plan.project_register_plan, 'build_register_plan',
                side_effect=fake_register(digest=project_digest,
                                          error=project_error)):
            return setup_plan.build_setup_plan(
                home='/nonexistent/setup-plan-home', env={},
                readiness=readiness,
                user_config=b'{}',
                project_register={'key': 'example',
                                  'config_path': '/nonexistent/cfg'})

    def test_each_step_plan_changes_the_combined_digest(self):
        baseline = self._build()
        cases = {
            'readiness': self._build(readiness=[component(code='RUNTIME_OTHER')]),
            'user config': self._build(user_digest='c' * 64),
            'project register': self._build(project_digest='d' * 64),
        }
        for label, changed in cases.items():
            with self.subTest(step=label):
                self.assertNotEqual(baseline.plan_digest, changed.plan_digest)

    def test_each_step_refusal_code_changes_the_combined_digest(self):
        baseline = self._build()
        cases = {
            'user config': (
                setup_plan.user_config_plan.UserConfigPlanError(
                    'WORKER_POLICY_INVALID'),
                setup_plan.user_config_plan.UserConfigPlanError(
                    'WORKER_POLICY_CHANGED'),
                'user_error'),
            'project register': (
                setup_plan.project_register_plan.RegisterPlanError(
                    'PLAN_CONFIG_INVALID'),
                setup_plan.project_register_plan.RegisterPlanError(
                    'PROJECT_SELECTION_REQUIRED'),
                'project_error'),
            'project register trust literal': (
                setup_plan.project_register_plan.TrustError(
                    'TRUST_ANCESTOR_INVALID'),
                setup_plan.project_register_plan.TrustError(
                    'TRUST_HOME_INVALID'),
                'project_error'),
            'project register delegated': (
                setup_plan.project_register_plan.TrustError(
                    'PROJECT_INPUT_REQUIRED'),
                setup_plan.project_register_plan.TrustError(
                    'PROJECT_IDENTITY_STALE'),
                'project_error'),
        }
        for label, (code, other_code, keyword) in cases.items():
            changed = self._build(**{keyword: code})
            other = self._build(**{keyword: other_code})
            with self.subTest(step=label):
                self.assertNotEqual(baseline.plan_digest, changed.plan_digest)
                self.assertNotEqual(changed.plan_digest, other.plan_digest)

    def test_a_readiness_refusal_changes_the_combined_digest(self):
        baseline = self._build()

        def refuses():
            raise Refusal('RUNTIME_FAILED')

        refused = self._build(readiness=refuses)
        self.assertEqual(refused.steps[0].status, setup_plan.STATUS_REFUSED)
        self.assertEqual(refused.steps[0].code, setup_plan.SETUP_PLAN_FAILED)
        self.assertNotEqual(baseline.plan_digest, refused.plan_digest)

    def test_requesting_a_step_changes_the_combined_digest(self):
        requested = self._build()
        only_readiness = setup_plan.build_setup_plan(
            home='/nonexistent/setup-plan-home', env={},
            readiness=[component()])
        self.assertNotEqual(requested.plan_digest, only_readiness.plan_digest)


class NoWritesTests(unittest.TestCase):
    def test_user_config_plan_creates_no_directory(self):
        # Inject the operation's plan so this test isolates the composer's
        # no-write property from the operation's own input rules.
        root = Path(tempfile.mkdtemp(prefix='setup-plan-3094-'))
        self.addCleanup(shutil.rmtree, str(root), ignore_errors=True)
        env = {'XDG_CONFIG_HOME': str(root / 'xdg')}
        before = list(root.iterdir())
        with patch.object(
                setup_plan.user_config_plan, 'build_user_config_plan',
                side_effect=fake_user_config()):
            plan = setup_plan.build_setup_plan(
                home=str(root), env=env, user_config=user_config_input())
        self.assertEqual(list(root.iterdir()), before)
        self.assertFalse((root / 'xdg').exists())
        step = plan.steps[1]
        self.assertEqual(step.status, setup_plan.STATUS_PLANNED)
        self.assertEqual(step.plan_digest, step.plan.plan_digest)

    def test_real_user_config_plan_creates_no_directory(self):
        root = Path(tempfile.mkdtemp(prefix='setup-plan-3094-'))
        self.addCleanup(shutil.rmtree, str(root), ignore_errors=True)
        config_dir = root / 'xdg'
        env = {'XDG_CONFIG_HOME': str(config_dir)}
        self.assertFalse(config_dir.exists())
        plan = setup_plan.build_setup_plan(
            home=str(root), env=env, user_config=user_config_input())
        self.assertFalse(config_dir.exists())
        self.assertEqual(list(root.iterdir()), [])
        step = plan.steps[1]
        # The real operation decides for itself: the composer reports either
        # its own plan with its own digest or its own refusal code unchanged.
        # This test isolates the composer's no-write property, not the
        # operation's verdict; forcing ``planned`` was over-specified.
        if step.status == setup_plan.STATUS_PLANNED:
            self.assertEqual(step.plan_digest, step.plan.plan_digest)
            self.assertIsNone(step.code)
        else:
            self.assertEqual(step.status, setup_plan.STATUS_REFUSED)
            self.assertIn(step.code,
                          setup_plan.user_config_plan.PASSTHROUGH_CODES)
            self.assertIsNone(step.plan)
            self.assertIsNone(step.plan_digest)
            self.assertFalse(plan.appliable)


class NoApplyOrCommandTests(unittest.TestCase):
    def test_module_has_no_apply_command_or_prompt(self):
        source = Path(setup_plan.__file__).read_text(encoding='utf-8')
        for forbidden in ('argparse', 'add_parser', 'user_config_apply',
                          'project_register_commit', 'input('):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, source)

    def test_module_calls_the_existing_plan_functions(self):
        source = Path(setup_plan.__file__).read_text(encoding='utf-8')
        for called in ('user_config_plan.build_user_config_plan',
                       'project_register_plan.build_register_plan'):
            with self.subTest(called=called):
                self.assertIn(called, source)


if __name__ == '__main__':
    unittest.main()
