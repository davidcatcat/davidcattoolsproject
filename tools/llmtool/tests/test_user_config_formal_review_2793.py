"""Optional formal_review field of the user-config plan and its question (#2793).

Every fixture value is synthetic; no test uses a credential-shaped string.
Temporary directories only; no network or process is started.  The answer of a
written file always comes from ``formal_review_setting`` itself.
"""

import io
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
import unittest
from unittest import mock

from llmtool import doctor, formal_review_setting, setup_guided
from llmtool import user_config_apply as uca
from llmtool import user_config_plan as ucp

READY = doctor.Readiness((), False, 'ready')
#: Each value of the field and the reader's answer to "is a review needed?".
ANSWERS = {'required': True, 'not_required': False}


def encode(value=None):
    document = {
        'schema_version': 1,
        'repository': {'slug': 'example/synthetic', 'dispatch_issue': 7,
                       'dispatch_evidence_pr': 8},
        'policy': {'evidence_ref': 'https://github.com/example/synthetic/issues/7',
                   'decided_at': '2026-01-01'},
        'developer_routes': {'agy': {'default_model': 'gemini-synthetic-model',
                                     'default_effort': 'low'}},
    }
    if value is not None:
        document['formal_review'] = value
    return json.dumps(document, sort_keys=True).encode('utf-8')


class Terminal(io.StringIO):
    def isatty(self):
        return True


class FormalReviewCase(unittest.TestCase):
    def setUp(self):
        self.home = self.folder()
        self.config_dir = self.home / '.config' / 'llmtool'
        self.path = self.config_dir / 'formal-review.json'

    def folder(self):
        temp = tempfile.mkdtemp(prefix='llmtool-user-config-formal-review-')
        self.addCleanup(shutil.rmtree, temp, True)
        return Path(temp).resolve()

    def review_needed(self):
        """The reader's own answer, from its own path in the temporary home."""
        with mock.patch.dict(os.environ, {'HOME': str(self.home)}):
            os.environ.pop('XDG_CONFIG_HOME', None)
            os.environ.pop('XDG_STATE_HOME', None)
            return formal_review_setting.required()

    def write_setting(self, raw):
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.config_dir.chmod(0o700)
        self.path.write_bytes(raw)
        self.path.chmod(0o600)

    def file_state(self):
        info = self.path.stat()
        return info.st_ino, info.st_mtime_ns, self.path.read_bytes()


class FormalReviewPlanTest(FormalReviewCase):
    def plan(self, value=None, env=None):
        return ucp.build_user_config_plan(
            encode(value), env=env or {}, home=str(self.home))

    def apply(self, value, digest, env=None):
        return uca.apply_user_config_plan(
            encode(value), digest, env=env or {}, home=str(self.home))

    def test_each_value_goes_from_the_input_to_the_answer_of_the_reader(self):
        self.assertIs(self.review_needed(), True)
        # The second value replaces the file that the first one made.
        for value, action, done in (('not_required', 'create', 'created'),
                                    ('required', 'update', 'updated')):
            with self.subTest(value=value):
                plan = self.plan(value)
                self.assertEqual(tuple(item.name for item in plan.files),
                                 ucp.PLANNED_FILES + ('formal-review.json',))
                self.assertEqual(plan.files[-1].action, action)
                self.assertIn('file=formal-review.json', plan.text)
                result = self.apply(value, plan.plan_digest)
                self.assertEqual(result.files[-1].action, done)
                self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
                self.assertIs(self.review_needed(), ANSWERS[value])

    def test_second_run_with_the_same_value_keeps_the_file(self):
        self.apply('not_required', self.plan('not_required').plan_digest)
        before = self.file_state()
        plan = self.plan('not_required')
        self.assertEqual(plan.files[-1].action, 'keep')
        result = self.apply('not_required', plan.plan_digest)
        self.assertEqual(result.files[-1].action, 'kept')
        self.assertEqual(self.file_state(), before)

    def test_without_the_field_plan_and_digest_are_as_before(self):
        absent = self.plan()
        self.write_setting(b'{"formal_review": "not_required"}')
        before = self.file_state()
        present = self.plan()
        for plan in (absent, present):
            self.assertEqual(tuple(item.name for item in plan.files),
                             ucp.PLANNED_FILES)
            self.assertNotIn('formal-review', plan.text)
        self.assertEqual(present.plan_digest, absent.plan_digest)
        self.apply(None, present.plan_digest)
        self.assertEqual(self.file_state(), before)

    def test_a_changed_file_makes_the_confirmed_digest_stale(self):
        digest = self.plan('required').plan_digest
        self.write_setting(b'{"formal_review": "not_required"}')
        before = self.file_state()
        with self.assertRaises(uca.UserConfigApplyError) as caught:
            self.apply('required', digest)
        self.assertEqual(caught.exception.code,
                         uca.USER_CONFIG_APPLY_DIGEST_MISMATCH)
        self.assertEqual(self.file_state(), before)

    def test_wrong_value_is_refused(self):
        raw = json.loads(encode())
        for value in ('NOT_REQUIRED', 'not_required ', '', True, False, None, 0,
                      ['required'], {'formal_review': 'required'}):
            with self.subTest(value=value):
                with self.assertRaises(ucp.UserConfigPlanError) as caught:
                    ucp.build_user_config_plan(
                        json.dumps(dict(raw, formal_review=value)).encode('utf-8'),
                        env={}, home=str(self.home))
                self.assertEqual(caught.exception.code,
                                 ucp.USER_CONFIG_PLAN_INPUT_INVALID)

    def test_other_settings_folder_is_refused_and_nothing_is_written(self):
        outside = self.folder()
        env = {'XDG_CONFIG_HOME': str(outside)}
        for call in (lambda: self.plan('required', env=env),
                     lambda: self.apply('required', '0' * 64, env=env)):
            with self.assertRaises(ucp.UserConfigPlanError) as caught:
                call()
            self.assertEqual(caught.exception.code,
                             'USER_CONFIG_PLAN_FORMAL_REVIEW_DIR_MISMATCH')
        self.assertEqual(list(self.home.iterdir()), [])
        self.assertEqual(list(outside.iterdir()), [])


class FormalReviewQuestionTest(FormalReviewCase):
    def guided(self, *answers):
        """Run the form with Enter for the four questions before this one."""
        out, err = Terminal(), io.StringIO()
        with mock.patch.object(doctor, 'readiness', return_value=READY):
            code = setup_guided.run_guided_setup(
                env={}, home=self.home, stdout=out, stderr=err,
                stdin=Terminal('\n'.join(('',) * 4 + answers) + '\n'))
        return code, out.getvalue(), err.getvalue()

    def test_enter_is_required_and_no_is_not_required(self):
        code, out, err = self.guided('', 'yes')
        self.assertEqual((code, err), (0, ''))
        self.assertEqual(out.count(setup_guided.FORMAL_REVIEW_PROMPT), 1)
        self.assertIn(setup_guided.FORMAL_REVIEW_NOTE, out)
        self.assertNotIn('Your settings now say', out)
        self.assertEqual(json.loads(self.path.read_bytes()),
                         {'formal_review': 'required'})
        self.assertIs(self.review_needed(), True)

        code, out, err = self.guided('no', 'yes')
        self.assertEqual((code, err), (0, ''))
        self.assertIn(
            setup_guided.FORMAL_REVIEW_PRESENT_NOTE.format('required'), out)
        self.assertIs(self.review_needed(), False)

        # A later run shows the present value; Enter alone means required.
        code, out, err = self.guided('', 'yes')
        self.assertEqual((code, err), (0, ''))
        self.assertIn(
            setup_guided.FORMAL_REVIEW_PRESENT_NOTE.format('not required'), out)
        self.assertIs(self.review_needed(), True)

    def test_another_answer_is_refused_by_the_plan_and_asked_again(self):
        code, out, err = self.guided('perhaps', 'no', 'yes')
        self.assertEqual(
            (code, err), (0, 'llmtool: USER_CONFIG_PLAN_INPUT_INVALID\n'))
        self.assertEqual(out.count(setup_guided.FORMAL_REVIEW_PROMPT), 2)
        self.assertIs(self.review_needed(), False)

    def test_not_asked_and_not_planned_when_nothing_can_be_applied(self):
        (self.home / '.config').mkdir()
        (self.home / '.config').chmod(0o775)
        code, out, err = self.guided('yes')
        self.assertEqual(code, 1)
        self.assertIn('SETUP_CLI_PLAN_NOT_APPLIABLE', err)
        self.assertNotIn(setup_guided.FORMAL_REVIEW_PROMPT, out)
        self.assertNotIn('formal-review.json', out)


if __name__ == '__main__':
    unittest.main()
