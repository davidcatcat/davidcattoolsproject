"""The optional single_ai_mode field of the per-user configuration plan.

All fixture values are synthetic. No test starts a process or uses the
network, and no credential-shaped value appears.
"""

import json
from pathlib import Path
import shutil
import stat
import tempfile
import unittest
from unittest import mock

from llmtool import repair_policy
from llmtool import user_config_apply as uca
from llmtool import user_config_plan as ucp

REPOSITORY = {'slug': 'example/synthetic', 'dispatch_issue': 7,
              'dispatch_evidence_pr': 8}
EVIDENCE = 'https://github.com/example/synthetic/issues/7'
DECIDED_AT = '2026-01-01'
AGY_MODEL = 'gemini-synthetic-model'
SETTING_KEY = 'single_ai_mode'


def plan_input(enabled=None):
    document = {
        'schema_version': 1,
        'repository': dict(REPOSITORY),
        'policy': {'evidence_ref': EVIDENCE, 'decided_at': DECIDED_AT},
        'developer_routes': {
            'agy': {'default_model': AGY_MODEL, 'default_effort': 'low'},
        },
    }
    if enabled is not None:
        document[SETTING_KEY] = enabled
    return document


def encode(document):
    return json.dumps(document, sort_keys=True).encode('utf-8')


class SingleAiModeConfigTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.mkdtemp(prefix='llmtool-user-config-single-ai-')
        self.addCleanup(shutil.rmtree, temp, True)
        self.home = Path(temp).resolve()
        self.config_dir = self.home / '.config' / 'llmtool'
        outside = tempfile.mkdtemp(prefix='llmtool-user-config-other-')
        self.addCleanup(shutil.rmtree, outside, True)
        self.outside = Path(outside).resolve()

    def make_config_dir(self):
        self.config_dir.mkdir(parents=True, exist_ok=True)
        (self.home / '.config').chmod(0o755)
        self.config_dir.chmod(0o700)

    def build(self, enabled=None, env=None):
        return ucp.build_user_config_plan(
            encode(plan_input(enabled)), env={} if env is None else env,
            home=str(self.home))

    def apply(self, enabled, digest, env=None):
        return uca.apply_user_config_plan(
            encode(plan_input(enabled)), digest,
            env={} if env is None else env, home=str(self.home))

    def enabled_for_home(self, policy):
        from llmtool import single_ai_mode
        with mock.patch.object(repair_policy, 'load_policy',
                               return_value=dict(policy)), \
                mock.patch.object(single_ai_mode.Path, 'home',
                                  return_value=self.home):
            return single_ai_mode.enabled()

    def test_true_plans_applies_and_enables_for_home(self):
        plan = self.build(True)
        self.assertEqual(
            tuple(item.name for item in plan.files),
            ucp.PLANNED_FILES + (ucp.SINGLE_AI_MODE_FILE,))
        setting = plan.files[2]
        self.assertEqual((setting.state, setting.action,
                          setting.current_sha256), ('absent', 'create', None))
        self.assertEqual(json.loads(setting.planned_bytes.decode('utf-8')),
                         {SETTING_KEY: True})
        self.assertIn('file=single-ai-mode.json state=absent action=create',
                      plan.text)

        result = self.apply(True, plan.plan_digest)

        self.assertEqual(tuple(item.name for item in result.files),
                         ucp.PLANNED_FILES + (ucp.SINGLE_AI_MODE_FILE,))
        self.assertEqual(tuple(item.action for item in result.files),
                         ('created', 'created', 'created'))
        path = self.config_dir / ucp.SINGLE_AI_MODE_FILE
        self.assertEqual(path.read_bytes(), setting.planned_bytes)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertIs(self.enabled_for_home({}), True)

    def test_false_file_holds_false_and_enabled_follows_policy(self):
        plan = self.build(False)
        setting = plan.files[2]
        self.assertEqual(json.loads(setting.planned_bytes.decode('utf-8')),
                         {SETTING_KEY: False})

        self.apply(False, plan.plan_digest)

        path = self.config_dir / ucp.SINGLE_AI_MODE_FILE
        self.assertEqual(path.read_bytes(), setting.planned_bytes)
        self.assertIs(self.enabled_for_home({SETTING_KEY: True}), True)
        self.assertIs(self.enabled_for_home({SETTING_KEY: False}), False)
        self.assertIs(self.enabled_for_home({}), False)

    def test_present_same_content_is_kept_and_other_content_is_replaced(self):
        self.make_config_dir()
        planned = self.build(True).files[2].planned_bytes
        path = self.config_dir / ucp.SINGLE_AI_MODE_FILE
        path.write_bytes(planned)
        path.chmod(0o600)
        before = (path.stat().st_mtime_ns, path.stat().st_ctime_ns,
                  path.read_bytes())

        kept_plan = self.build(True)
        setting = kept_plan.files[2]
        self.assertEqual((setting.state, setting.action),
                         ('present', 'keep'))
        self.assertEqual(setting.planned_bytes, planned)
        result = self.apply(True, kept_plan.plan_digest)
        self.assertEqual(result.files[2].action, 'kept')
        after = (path.stat().st_mtime_ns, path.stat().st_ctime_ns,
                 path.read_bytes())
        self.assertEqual(after, before)

        other = json.dumps({SETTING_KEY: True}).encode('ascii')
        path.write_bytes(other)
        path.chmod(0o600)
        replaced_plan = self.build(False)
        setting = replaced_plan.files[2]
        self.assertEqual((setting.state, setting.action),
                         ('present', 'update'))
        self.assertEqual(json.loads(setting.planned_bytes.decode('utf-8')),
                         {SETTING_KEY: False})
        result = self.apply(False, replaced_plan.plan_digest)
        self.assertEqual(result.files[2].action, 'updated')
        self.assertEqual(path.read_bytes(), setting.planned_bytes)

    def test_absent_field_keeps_main_plan_digest_and_never_touches_file(self):
        self.make_config_dir()
        setting = self.config_dir / ucp.SINGLE_AI_MODE_FILE
        setting.write_bytes(b'{"single_ai_mode": true}\n')
        setting.chmod(0o600)
        before = (setting.stat().st_mtime_ns, setting.stat().st_ctime_ns,
                  setting.read_bytes())

        plan = self.build()

        self.assertEqual(tuple(item.name for item in plan.files),
                         ucp.PLANNED_FILES)
        self.assertNotIn(ucp.SINGLE_AI_MODE_FILE, plan.text)
        result = self.apply(None, plan.plan_digest)
        self.assertEqual(tuple(item.name for item in result.files),
                         ucp.PLANNED_FILES)
        self.assertNotEqual(plan.plan_digest, self.build(True).plan_digest)
        after = (setting.stat().st_mtime_ns, setting.stat().st_ctime_ns,
                 setting.read_bytes())
        self.assertEqual(after, before)

    def test_other_xdg_directory_with_field_refuses_and_writes_nothing(self):
        env = {'XDG_CONFIG_HOME': str(self.outside)}
        with self.assertRaises(ucp.UserConfigPlanError) as caught:
            self.build(True, env=env)
        self.assertEqual(caught.exception.code,
                         ucp.USER_CONFIG_PLAN_SINGLE_AI_MODE_DIR_MISMATCH)
        self.assertFalse(self.config_dir.exists())
        self.assertEqual(list(self.outside.iterdir()), [])

        with self.assertRaises(ucp.UserConfigPlanError) as caught:
            self.apply(True, '0' * 64, env=env)
        self.assertEqual(caught.exception.code,
                         ucp.USER_CONFIG_PLAN_SINGLE_AI_MODE_DIR_MISMATCH)
        self.assertFalse(self.config_dir.exists())
        self.assertEqual(list(self.outside.iterdir()), [])

    def test_non_boolean_field_is_refused(self):
        for value in (1, 0, 'true', None, []):
            with self.subTest(value=value):
                document = plan_input()
                document[SETTING_KEY] = value
                with self.assertRaises(ucp.UserConfigPlanError) as caught:
                    ucp.build_user_config_plan(
                        encode(document), env={}, home=str(self.home))
                self.assertEqual(caught.exception.code,
                                 ucp.USER_CONFIG_PLAN_INPUT_INVALID)
                self.assertFalse(self.config_dir.exists())


if __name__ == '__main__':
    unittest.main()
