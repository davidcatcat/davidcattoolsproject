"""Guided terminal setup tests (issue #3094).

Every answer is synthetic and every run uses a temporary home.  No network,
Git or process is started.
"""

import contextlib
import io
import json
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from llmtool import cli, doctor, setup_cli, setup_guided, setup_plan

READY = doctor.Readiness((), False, 'ready')


class FakeInput(io.StringIO):
    def __init__(self, lines, terminal=True):
        super().__init__('\n'.join(lines) + '\n')
        self._terminal = terminal

    def isatty(self):
        return self._terminal


class FakeOutput(io.StringIO):
    def __init__(self, terminal=True):
        super().__init__()
        self._terminal = terminal

    def isatty(self):
        return self._terminal


def snapshot(root):
    found = {}
    root = Path(root)
    if not root.exists():
        return found
    for path in sorted(root.rglob('*')):
        info = path.lstat()
        relative = str(path.relative_to(root))
        if stat.S_ISREG(info.st_mode):
            found[relative] = ('file', stat.S_IMODE(info.st_mode),
                               path.read_bytes())
        elif stat.S_ISDIR(info.st_mode):
            found[relative] = ('dir', stat.S_IMODE(info.st_mode))
        else:
            found[relative] = ('other', info.st_mode)
    return found


class SetupGuidedTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.home = self.base / 'home'
        self.home.mkdir(mode=0o755)
        self.env = {'PATH': str(self.base / 'bin')}

    def run_guided(self, lines, *, home=None, stdout=None, stdin=None,
                   readiness=READY):
        if home is None:
            home = self.home
        if stdin is None:
            stdin = FakeInput(lines)
        if stdout is None:
            stdout = FakeOutput()
        stderr = FakeOutput()
        with patch.object(doctor, 'readiness', return_value=readiness), \
                patch('subprocess.Popen') as popen:
            code = setup_guided.run_guided_setup(
                env=self.env, home=home, stdin=stdin, stdout=stdout,
                stderr=stderr)
        popen.assert_not_called()
        return code, stdout.getvalue(), stderr.getvalue()

    def test_default_answers_and_yes_match_plan_and_apply_forms(self):
        document = setup_guided.build_input_document(
            setup_guided.DEFAULT_ANSWERS)
        raw = json.dumps(document, sort_keys=True).encode('utf-8')
        with patch.object(doctor, 'readiness', return_value=READY):
            expected_plan = setup_plan.build_setup_plan(
                home=str(self.home), environ=self.env, user_config=raw)
        expected_report = setup_cli._roles_report(
            env=self.env, home=str(self.home))
        code, out, err = self.run_guided(['', '', '', 'yes'])
        self.assertEqual(code, 0, err)
        self.assertEqual(err, '')
        self.assertIn(
            setup_cli._format_text(expected_plan, expected_report), out)
        self.assertIn('step=data_directories state=planned', out)
        self.assertIn('step=data_directories result=applied', out)
        guided_files = snapshot(self.home)

        other_home = self.base / 'other-home'
        other_home.mkdir(mode=0o755)
        user_file = self.base / 'user-config.json'
        user_file.write_bytes(raw)

        with patch.object(doctor, 'readiness', return_value=READY):
            plan = setup_plan.build_setup_plan(
                home=str(other_home), environ=self.env,
                user_config=user_file.read_bytes())
        apply_args = cli.parser_for_cli().parse_args([
            'setup', '--apply', '--plan-digest', plan.digest,
            '--user-config', str(user_file)])
        with patch.object(doctor, 'readiness', return_value=READY), \
                patch('subprocess.Popen'), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            apply_code = setup_cli.run_setup(
                apply_args, env=self.env, home=other_home)
        self.assertEqual(apply_code, 0)
        self.assertEqual(guided_files, snapshot(other_home))

    def test_anything_other_than_yes_writes_nothing(self):
        for answer in ('no', '', 'y'):
            with self.subTest(answer=answer):
                home = self.base / ('decline-' + (answer or 'blank'))
                home.mkdir(mode=0o755)
                code, _out, _err = self.run_guided(
                    ['', '', '', answer], home=home)
                self.assertEqual(code, 1)
                self.assertEqual(list(home.iterdir()), [])

    def test_non_terminal_refuses_fixed_code_naming_plan_and_apply(self):
        for stdin, stdout in (
            (FakeInput([''], terminal=False), FakeOutput()),
            (FakeInput(['']), FakeOutput(terminal=False)),
        ):
            with self.subTest(stdin=stdin.isatty(),
                              stdout=stdout.isatty()):
                code, _out, err = self.run_guided(
                    [], stdin=stdin, stdout=stdout)
                self.assertEqual(code, 1)
                self.assertIn(setup_guided.SETUP_GUIDED_TTY_REQUIRED, err)
                self.assertIn('--plan', err)
                self.assertIn('--apply', err)
                self.assertEqual(list(self.home.iterdir()), [])

    def test_setup_run_non_terminal_refuses_fixed_code_and_writes_nothing(self):
        args = cli.parser_for_cli().parse_args(['setup', 'run'])
        stdout = io.StringIO()
        stderr = io.StringIO()
        with patch('sys.stdin', io.StringIO('')), \
                patch('sys.stdout', stdout), \
                patch('sys.stderr', stderr):
            code = setup_cli.run_setup(
                args, env=self.env, home=self.home)
        self.assertEqual(code, 1)
        self.assertIn(setup_guided.SETUP_GUIDED_TTY_REQUIRED, stderr.getvalue())
        self.assertIn('--plan', stderr.getvalue())
        self.assertIn('--apply', stderr.getvalue())
        self.assertEqual(list(self.home.iterdir()), [])

    def test_setup_run_routes_to_guided_on_fake_terminal(self):
        stdin = FakeInput(['', '', '', 'yes'])
        stdout = FakeOutput()
        stderr = FakeOutput()
        args = cli.parser_for_cli().parse_args(['setup', 'run'])
        with patch.object(doctor, 'readiness', return_value=READY), \
                patch('sys.stdin', stdin), patch('sys.stdout', stdout), \
                patch('sys.stderr', stderr):
            code = setup_cli.run_setup(
                args, env=self.env, home=self.home)
        self.assertEqual(code, 0, stderr.getvalue())
        config_dir = self.home / '.config' / 'llmtool'
        self.assertTrue((config_dir / 'worker-dispatch.json').is_file())

    def test_refused_answer_shows_code_and_reasks_within_bound(self):
        code, out, err = self.run_guided(
            ['', 'three', '', '', 'yes'])
        self.assertEqual(code, 0, err)
        self.assertIn('USER_CONFIG_PLAN_INPUT_INVALID', err)
        self.assertGreaterEqual(out.count(setup_guided.AI_MODE_PROMPT), 2)
        config_dir = self.home / '.config' / 'llmtool'
        single = json.loads(
            (config_dir / 'single-ai-mode.json').read_text(encoding='utf-8'))
        self.assertEqual(single, {'single_ai_mode': False})

        other_home = self.base / 'bound-home'
        other_home.mkdir(mode=0o755)
        lines = ['', *(['three'] * setup_guided.MAX_ATTEMPTS)]
        code2, _out2, err2 = self.run_guided(lines, home=other_home)
        self.assertEqual(code2, 1)
        self.assertIn(
            setup_guided.SETUP_GUIDED_ATTEMPTS_EXHAUSTED, err2)
        self.assertEqual(list(other_home.iterdir()), [])

    def test_local_tests_need_explicit_risk_confirmation(self):
        code, out, err = self.run_guided(
            ['', 'one', 'local', 'no', 'yes', 'yes'])
        self.assertEqual(code, 0, err)
        self.assertIn('DEPLOYMENT_LOCAL_ACK_REQUIRED', err)
        self.assertGreaterEqual(
            out.count(setup_guided.LOCAL_RISK_PROMPT), 2)
        config_dir = self.home / '.config' / 'llmtool'
        deployment = json.loads(
            (config_dir / 'deployment.json').read_text(encoding='utf-8'))
        self.assertEqual(deployment['tests'], {
            'exact_head': ['local'],
            'local_risk_acknowledged': True,
        })
        single = json.loads(
            (config_dir / 'single-ai-mode.json').read_text(encoding='utf-8'))
        self.assertEqual(single, {'single_ai_mode': True})

    def test_remote_host_answer_writes_places_and_deployment(self):
        code, _out, err = self.run_guided(
            ['', '', 'remote', 'build.example', 'yes'])
        self.assertEqual(code, 0, err)
        config_dir = self.home / '.config' / 'llmtool'
        deployment = json.loads(
            (config_dir / 'deployment.json').read_text(encoding='utf-8'))
        self.assertEqual(deployment['tests'], {
            'exact_head': ['exact-head']})
        places = json.loads(
            (config_dir / 'places.json').read_text(encoding='utf-8'))
        self.assertEqual(places['places'][0]['host'], 'build.example')

    def test_questions_and_written_files_hold_plain_answers_only(self):
        code, out, err = self.run_guided(['', '', '', 'yes'])
        self.assertEqual(code, 0, err)
        for label in (setup_guided.REPOSITORY_PROMPT,
                      setup_guided.AI_MODE_PROMPT,
                      setup_guided.TESTS_LOCATION_PROMPT,
                      setup_guided.CONFIRM_PROMPT):
            self.assertIn(label, out)
        config_dir = self.home / '.config' / 'llmtool'
        for path in config_dir.iterdir():
            if path.suffix == '.json':
                json.loads(path.read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
