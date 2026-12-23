"""Optional formal_review field of the user-config plan and setup (#2793).

The answer is always taken from the reader itself,
``formal_review_setting.required``.  Every value is synthetic; temporary
directories only; no network or process is started.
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

FILE = 'formal-review.json'
REQUIRED = 'required'
NOT_REQUIRED = 'not_required'


def plan_input(**extra):
    return dict({
        'schema_version': 1,
        'repository': {'slug': 'example/synthetic', 'dispatch_issue': 7,
                       'dispatch_evidence_pr': 8},
        'policy': {'evidence_ref': 'https://github.com/example/synthetic/issues/7',
                   'decided_at': '2026-01-01'},
        'developer_routes': {'agy': {'default_model': 'gemini-synthetic-model',
                                     'default_effort': 'low'}},
    }, **extra)


def encode(document):
    return json.dumps(document, sort_keys=True).encode('utf-8')


class Terminal(io.StringIO):
    def isatty(self):
        return True


class FormalReviewTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.mkdtemp(prefix='llmtool-user-config-formal-')
        self.addCleanup(shutil.rmtree, temp, True)
        self.base = Path(temp).resolve()
        self.home = self.base / 'home'
        self.home.mkdir()
        self.config_dir = self.home / '.config' / 'llmtool'
        self.path = self.config_dir / FILE

    def plan(self, env=None, **extra):
        return ucp.build_user_config_plan(
            encode(plan_input(**extra)), env=env or {}, home=str(self.home))

    def apply(self, digest, env=None, **extra):
        return uca.apply_user_config_plan(
            encode(plan_input(**extra)), digest, env=env or {},
            home=str(self.home))

    def write_setting(self, raw):
        self.config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path.write_bytes(raw)
        self.path.chmod(0o600)

    def file_state(self):
        info = self.path.stat()
        return info.st_ino, info.st_mtime_ns, self.path.read_bytes()

    def reader_answer(self):
        """What the reader itself answers for the temporary home."""
        with mock.patch.dict(os.environ, {'HOME': str(self.home)}):
            os.environ.pop('XDG_CONFIG_HOME', None)
            os.environ.pop('XDG_STATE_HOME', None)
            return formal_review_setting.required()

    def test_both_values_reach_the_reader_and_a_second_run_keeps_the_file(self):
        actions = (('absent', 'create', 'created'), ('present', 'update', 'updated'))
        for (state, action, done), value, answer in zip(
                actions, (NOT_REQUIRED, REQUIRED), (False, True)):
            with self.subTest(value=value):
                plan = self.plan(formal_review=value)
                self.assertEqual(tuple(item.name for item in plan.files),
                                 ucp.PLANNED_FILES + (FILE,))
                self.assertIn('file={} state={} action={}'.format(
                    FILE, state, action), plan.text)
                result = self.apply(plan.plan_digest, formal_review=value)
                self.assertEqual(result.files[-1], uca.AppliedFile(FILE, done))
                self.assertEqual(json.loads(self.path.read_bytes()),
                                 {'formal_review': value})
                self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
                self.assertIs(self.reader_answer(), answer)

                before = self.file_state()
                again = self.plan(formal_review=value)
                self.assertEqual(again.files[-1].action, 'keep')
                result = self.apply(again.plan_digest, formal_review=value)
                self.assertEqual(result.files[-1].action, 'kept')
                self.assertEqual(self.file_state(), before)

    def test_new_file_stands_after_the_codex_developer_file(self):
        plan = self.plan(
            formal_review=REQUIRED,
            codex_developer={'model': 'gpt-synthetic', 'effort': 'low'})
        self.assertEqual([item.name for item in plan.files[-2:]],
                         [ucp.CODEX_FILE, FILE])

    def test_absent_field_leaves_plan_digest_and_file_as_before(self):
        without_file = self.plan()
        self.write_setting(b'{"formal_review": "not_required"}')
        before = self.file_state()
        plan = self.plan()
        self.assertEqual(plan.plan_digest, without_file.plan_digest)
        self.assertEqual(plan.text, without_file.text)
        self.assertEqual(tuple(item.name for item in plan.files),
                         ucp.PLANNED_FILES)
        self.apply(plan.plan_digest)
        self.assertEqual(self.file_state(), before)

        self.path.unlink()
        self.assertIs(self.reader_answer(), True)

    def test_wrong_value_is_refused(self):
        for value in ('', 'Required', 'NOT_REQUIRED', True, None, 1,
                      [REQUIRED], {'formal_review': REQUIRED}):
            with self.subTest(value=value):
                with self.assertRaises(ucp.UserConfigPlanError) as caught:
                    self.plan(formal_review=value)
                self.assertEqual(caught.exception.code,
                                 ucp.USER_CONFIG_PLAN_INPUT_INVALID)

    def test_other_settings_folder_is_refused_and_nothing_is_written(self):
        other = self.base / 'other'
        other.mkdir()
        env = {'XDG_CONFIG_HOME': str(other)}
        for call in (lambda: self.plan(env, formal_review=REQUIRED),
                     lambda: self.apply('0' * 64, env, formal_review=REQUIRED)):
            with self.assertRaises(ucp.UserConfigPlanError) as caught:
                call()
            self.assertEqual(caught.exception.code,
                             'USER_CONFIG_PLAN_FORMAL_REVIEW_DIR_MISMATCH')
        self.assertEqual(list(other.iterdir()), [])
        self.assertEqual(list(self.home.iterdir()), [])

    def run_guided(self, *answers):
        """Run the form; ``answers`` go to the formal review question."""
        lines = ['', '', '', '', *answers, 'yes']
        stdout, stderr = Terminal(), Terminal()
        with mock.patch.object(doctor, 'readiness',
                               return_value=doctor.Readiness((), False, 'ready')):
            code = setup_guided.run_guided_setup(
                env={}, home=self.home, stdin=Terminal('\n'.join(lines) + '\n'),
                stdout=stdout, stderr=stderr)
        self.assertEqual(code, 0, stderr.getvalue())
        return stdout.getvalue(), stderr.getvalue()

    def test_guided_form_asks_once_and_enter_means_required(self):
        prompt = setup_guided.FORMAL_REVIEW_PROMPT + ' [yes]: '
        present = setup_guided.FORMAL_REVIEW_PRESENT_NOTE
        out, _err = self.run_guided('')
        self.assertEqual(out.count(prompt), 1)
        self.assertNotIn(present.split('{}')[0], out)
        self.assertIn('does not change the automatic checks or a security '
                      'review that is needed', out)
        self.assertIs(self.reader_answer(), True)

        out, _err = self.run_guided('no')
        self.assertIn(present.format('required'), out)
        self.assertIs(self.reader_answer(), False)

        out, err = self.run_guided('maybe', '')
        self.assertIn(present.format('not required'), out)
        self.assertEqual(out.count(prompt), 2)
        self.assertEqual(err, 'llmtool: USER_CONFIG_PLAN_INPUT_INVALID\n')
        self.assertIs(self.reader_answer(), True)


if __name__ == '__main__':
    unittest.main()
