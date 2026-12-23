"""The optional formal_review field of the per-user configuration plan (#2793).

All fixture values are synthetic. No test starts a process or uses the
network. The home is passed as an argument; the process HOME is not changed.
"""

import json
from pathlib import Path
import shutil
import stat
import tempfile
import unittest
from unittest import mock

from llmtool import formal_review_setting
from llmtool import user_config_apply as uca
from llmtool import user_config_plan as ucp

ABSENT = object()
KEY = 'formal_review'


def encode(value=ABSENT):
    document = {
        'schema_version': 1,
        'repository': {'slug': 'example/synthetic', 'dispatch_issue': 7,
                       'dispatch_evidence_pr': 8},
        'policy': {
            'evidence_ref': 'https://github.com/example/synthetic/issues/7',
            'decided_at': '2026-01-01'},
        'developer_routes': {'agy': {
            'default_model': 'gemini-synthetic-model',
            'default_effort': 'low'}},
    }
    if value is not ABSENT:
        document[KEY] = value
    return json.dumps(document, sort_keys=True).encode('utf-8')


class FormalReviewConfigTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.mkdtemp(prefix='llmtool-user-config-formal-')
        self.addCleanup(shutil.rmtree, temp, True)
        self.base = Path(temp).resolve()
        self.home = self.base / 'home'
        self.home.mkdir(mode=0o755)
        self.path = formal_review_setting.setting_path(self.home)

    def build(self, value=ABSENT, env=None):
        return ucp.build_user_config_plan(
            encode(value), env=env or {}, home=str(self.home))

    def apply(self, value, digest, env=None):
        return uca.apply_user_config_plan(
            encode(value), digest, env=env or {}, home=str(self.home))

    def state(self):
        info = self.path.stat()
        return (info.st_ino, info.st_mtime_ns, info.st_ctime_ns,
                self.path.read_bytes())

    def refused(self, code, call, *args, **kwargs):
        with self.assertRaises(ucp.UserConfigPlanError) as caught:
            call(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)

    def test_both_values_reach_the_reader_and_a_second_run_keeps_them(self):
        self.assertIs(formal_review_setting.required(self.path), True)
        for value, action, needed in (('not_required', 'create', False),
                                      ('required', 'update', True)):
            with self.subTest(value=value):
                plan = self.build(value)
                self.assertEqual(
                    tuple(item.name for item in plan.files),
                    ucp.PLANNED_FILES + ('formal-review.json',))
                entry = plan.files[2]
                self.assertEqual(entry.action, action)
                self.assertIn('file=formal-review.json ', plan.text)
                self.assertEqual(self.path.exists(), action == 'update')

                result = self.apply(value, plan.plan_digest)

                self.assertEqual(result.files[2].action, action + 'd')
                self.assertEqual(self.path.read_bytes(), entry.planned_bytes)
                self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
                self.assertIs(formal_review_setting.required(self.path), needed)

                before = self.state()
                again = self.build(value)
                self.assertEqual(again.files[2].action, 'keep')
                result = self.apply(value, again.plan_digest)
                self.assertEqual(result.files[2].action, 'kept')
                self.assertEqual(self.state(), before)

    def test_absent_field_leaves_plan_digest_and_file_alone(self):
        without_file = self.build()
        self.path.parent.mkdir(parents=True)
        self.path.parent.chmod(0o700)
        self.path.write_bytes(b'{"formal_review": "not_required"}')
        self.path.chmod(0o600)
        before = self.state()

        plan = self.build()

        self.assertEqual(plan, without_file)
        self.assertEqual(tuple(item.name for item in plan.files),
                         ucp.PLANNED_FILES)
        # The digest is that of the two base files alone.
        self.assertEqual(plan.plan_digest, ucp._plan_digest(
            ucp.COMMAND, ucp.PLAN_FORMAT_VERSION, ucp._sha256(encode()),
            ucp._directory_identity(self.path.parent),
            [(item.name, None, item.planned_sha256) for item in plan.files]))
        result = self.apply(ABSENT, plan.plan_digest)
        self.assertEqual(tuple(item.name for item in result.files),
                         ucp.PLANNED_FILES)
        self.assertEqual(self.state(), before)

    def test_wrong_value_is_refused(self):
        for value in ('', 'off', 'NOT_REQUIRED', 'not_required ', True, None,
                      0, ['not_required'], {KEY: 'required'}):
            with self.subTest(value=value):
                self.refused(ucp.USER_CONFIG_PLAN_INPUT_INVALID,
                             self.build, value)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_bytes_the_reader_does_not_accept_give_no_plan(self):
        with mock.patch.object(ucp, '_planner_bytes',
                               side_effect=lambda document: json.dumps(
                                   dict(document, extra=1)).encode('utf-8')):
            self.refused(ucp.USER_CONFIG_PLAN_INPUT_INVALID,
                         ucp._plan_formal_review, self.path.parent,
                         'not_required')

    def test_other_settings_folder_refuses_and_writes_nothing(self):
        other = self.base / 'other'
        other.mkdir()
        env = {'XDG_CONFIG_HOME': str(other)}
        code = ucp.USER_CONFIG_PLAN_FORMAL_REVIEW_DIR_MISMATCH
        self.refused(code, self.build, 'not_required', env=env)
        self.refused(code, self.apply, 'not_required', '0' * 64, env=env)
        self.assertEqual(list(self.home.iterdir()), [])
        self.assertEqual(list(other.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
