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

from llmtool import (
    cli, doctor, setup_cli, setup_guided, setup_plan, user_config_claude_plan)

READY = doctor.Readiness((), False, 'ready')

ROUTES = {
    'agy': {'default_model': 'gemini-synthetic', 'default_effort': 'low'},
    'claude': {'default_model': 'claude-synthetic', 'default_effort': 'max'},
    'opencode': {'default_model': 'synthetic/opencode-model',
                 'default_effort': 'medium'},
}
ROLES = {
    'codex-reviewer': 'gpt-synthetic-reviewer',
    'claude-reviewer': 'claude-synthetic-reviewer',
    'agy-reviewer': 'claude-synthetic-agy-reviewer',
    'codex-debug': 'gpt-synthetic-debug',
    'claude-debug': 'claude-synthetic-debug',
}
CHOOSE_ALL = ['', '', 'yes', *ROUTES['agy'].values(),
              'yes', *ROUTES['claude'].values(),
              'yes', *ROUTES['opencode'].values(), *ROLES.values(), '', '', '']
CLAUDE_ACCOUNT_INDEX = CHOOSE_ALL.index(ROLES['claude-debug']) + 1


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
        code, out, err = self.run_guided(['', '', '', '', '', 'yes'])
        self.assertEqual(code, 0, err)
        self.assertEqual(err, '')
        self.assertNotIn(setup_guided.ROUTE_MODEL_PROMPT.format('agy'), out)
        self.assertIn(
            setup_cli._format_text(expected_plan, expected_report), out)
        self.assertIn('step=data_directories state=planned', out)
        self.assertIn('step=data_directories result=applied', out)
        self.assert_files_equal_apply_form(raw)

    def assert_files_equal_apply_form(self, raw):
        """The guided files equal those ``setup --apply`` writes for ``raw``."""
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
                    ['', '', '', '', '', answer], home=home)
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
        stdin = FakeInput(['', '', '', '', '', 'yes'])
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
            ['', 'three', '', '', '', '', 'yes'])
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
            ['', 'one', '', 'local', 'no', 'yes', '', 'yes'])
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
            ['', '', '', 'remote', 'build.example', '', 'yes'])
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
        code, out, err = self.run_guided(['', '', '', '', '', 'yes'])
        self.assertEqual(code, 0, err)
        for label in (setup_guided.REPOSITORY_PROMPT,
                      setup_guided.AI_MODE_PROMPT,
                      setup_guided.ROUTES_NOTE,
                      setup_guided.CHOOSE_ROUTES_PROMPT,
                      setup_guided.TESTS_LOCATION_PROMPT,
                      setup_guided.FORMAL_REVIEW_NOTE,
                      setup_guided.FORMAL_REVIEW_PROMPT,
                      setup_guided.CONFIRM_PROMPT):
            self.assertIn(label, out)
        config_dir = self.home / '.config' / 'llmtool'
        for path in config_dir.iterdir():
            if path.suffix == '.json':
                json.loads(path.read_text(encoding='utf-8'))

    def write_own_routes(self):
        """Write a valid routes file with own values; return its path."""
        config_dir = self.home / '.config' / 'llmtool'
        config_dir.mkdir(mode=0o700, parents=True)
        fixed = {'state_dirs': {'policy': 'private-temp-only'}}
        roles = {role: {'default_model': model}
                 for role, model in ROLES.items()}
        # The older role form that names its default only in allowed_models.
        roles['claude-debug'] = {'allowed_models': [ROLES['claude-debug']]}
        path = config_dir / 'developer-routes.json'
        path.write_text(json.dumps({
            'schema_version': 1,
            'routes': {
                'agy': dict(ROUTES['agy'], executable='agy',
                            denied_dirs=['.gemini'], **fixed),
                'claude': dict(ROUTES['claude'], executable='claude',
                               denied_dirs=['.claude'], **fixed),
            },
            'roles': roles,
        }), encoding='utf-8')
        path.chmod(0o600)
        return path

    def test_second_run_with_default_answers_keeps_own_routes_and_roles(self):
        path = self.write_own_routes()
        before = path.read_bytes()
        choose_defaults = ['', '', 'yes', *([''] * 14), 'yes']
        for lines in (['', '', '', '', '', 'yes'], choose_defaults):
            with self.subTest(answers=len(lines)):
                code, out, err = self.run_guided(lines)
                self.assertEqual((code, err), (0, ''))
                self.assertIn(setup_guided.NO_CHANGES_NOTE, out)
                self.assertEqual(path.read_bytes(), before)
        self.assertIn(setup_guided.ROLE_MODEL_PROMPT.format('claude-debug') +
                      ' [' + ROLES['claude-debug'] + ']: ', out)

    def test_changed_values_only_are_shown_and_written(self):
        path = self.write_own_routes()
        expected = json.loads(path.read_text(encoding='utf-8'))
        expected['routes']['agy']['default_effort'] = 'medium'
        expected['roles']['codex-debug']['default_model'] = 'gpt-synthetic-new'
        # The claude route is answered with no: it stays in the file.
        code, out, err = self.run_guided(
            ['', '', 'yes', '', 'medium', 'no', '', '', '', '',
             'gpt-synthetic-new', '', '', '', 'yes'])
        self.assertEqual((code, err), (0, ''))
        self.assertIn(setup_guided.ROUTE_KEPT_NOTE.format('claude'), out)
        self.assertIn(
            '\n' + setup_guided.CHANGES_HEADING + '\n'
            '  routes.agy.default_effort = medium\n'
            '  roles.codex-debug.default_model = gpt-synthetic-new\n' +
            setup_guided.CONFIRM_PROMPT, out)
        self.assertEqual(json.loads(path.read_text(encoding='utf-8')), expected)

    def test_yes_sets_three_routes_and_five_roles_as_apply_form_does(self):
        code, out, err = self.run_guided([*CHOOSE_ALL, 'yes'])
        self.assertEqual((code, err), (0, ''))
        shown = out.split(setup_guided.CHANGES_HEADING)[1]
        for name, route in ROUTES.items():
            for field, value in route.items():
                self.assertIn(
                    '  routes.{}.{} = {}\n'.format(name, field, value), shown)
        for role, model in ROLES.items():
            self.assertIn(
                '  roles.{}.default_model = {}\n'.format(role, model), shown)
        self.assertNotIn('-pending', out)
        document = setup_guided.build_input_document(
            setup_guided.DEFAULT_ANSWERS)
        document['developer_routes'] = ROUTES
        document['roles'] = {role: {'default_model': model}
                             for role, model in ROLES.items()}
        self.assert_files_equal_apply_form(
            json.dumps(document, sort_keys=True).encode('utf-8'))

    def test_choosing_and_then_not_confirming_writes_nothing(self):
        code, out, _err = self.run_guided([*CHOOSE_ALL, 'no'])
        self.assertEqual(code, 1)
        self.assertIn(setup_guided.CHANGES_HEADING, out)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_wrong_family_and_empty_model_are_refused_and_asked_again(self):
        first_role = CHOOSE_ALL.index(ROLES['codex-reviewer'])
        lines = list(CHOOSE_ALL)
        lines[first_role:first_role] = [ROLES['claude-reviewer'], '']
        code, out, err = self.run_guided([*lines, 'yes'])
        self.assertEqual(code, 0, err)
        self.assertEqual(err, 'llmtool: ROUTE_CONFIG_INVALID\n' * 2)
        # No model is suggested where the user's file has none.
        self.assertEqual(out.count(
            setup_guided.ROLE_MODEL_PROMPT.format('codex-reviewer') + ': '), 3)

        other_home = self.base / 'empty-home'
        other_home.mkdir(mode=0o755)
        code, _out, err = self.run_guided(
            CHOOSE_ALL[:first_role] + [''] * setup_guided.MAX_ATTEMPTS,
            home=other_home)
        self.assertEqual(code, 1)
        self.assertIn(setup_guided.SETUP_GUIDED_ATTEMPTS_EXHAUSTED, err)
        self.assertEqual(list(other_home.iterdir()), [])

    def test_invalid_routes_file_is_refused_and_not_replaced(self):
        path = self.write_own_routes()
        path.write_text('{}', encoding='utf-8')
        before = snapshot(self.home)
        code, _out, err = self.run_guided([''] * setup_guided.MAX_ATTEMPTS)
        self.assertEqual(code, 1)
        self.assertIn('ROUTE_CONFIG_INVALID', err)
        self.assertEqual(snapshot(self.home), before)

    def test_claude_account_folder_writes_config_yaml(self):
        account_dir = self.base / 'claude-account'
        account_dir.mkdir(mode=0o700)
        lines = list(CHOOSE_ALL)
        lines[CLAUDE_ACCOUNT_INDEX] = str(account_dir)
        code, out, err = self.run_guided([*lines, 'yes'])
        self.assertEqual((code, err), (0, ''))
        self.assertIn(setup_guided.CLAUDE_ACCOUNT_NOTE, out)
        self.assertIn(setup_guided.CLAUDE_ACCOUNT_PROMPT, out)
        self.assertNotIn(str(account_dir), out)
        self.assertNotIn(str(account_dir), err)
        config_path = self.home / '.config' / 'llmtool' / 'config.yaml'
        self.assertTrue(config_path.is_file())
        document = setup_guided.build_input_document(
            setup_guided.DEFAULT_ANSWERS)
        document['developer_routes'] = ROUTES
        document['roles'] = {role: {'default_model': model}
                             for role, model in ROLES.items()}
        document['claude_account'] = {
            'config_dir': str(account_dir),
            'roles': list(user_config_claude_plan.CLAUDE_ROLES),
        }
        self.assert_files_equal_apply_form(
            json.dumps(document, sort_keys=True).encode('utf-8'))

    def test_claude_account_enter_alone_leaves_config_yaml_out(self):
        code, out, err = self.run_guided([*CHOOSE_ALL, 'yes'])
        self.assertEqual((code, err), (0, ''))
        self.assertIn(setup_guided.CLAUDE_ACCOUNT_NOTE, out)
        self.assertIn(setup_guided.CLAUDE_ACCOUNT_PROMPT, out)
        config_path = self.home / '.config' / 'llmtool' / 'config.yaml'
        self.assertFalse(config_path.exists())

    def test_refused_claude_account_then_enter_alone_clears_it(self):
        missing_dir = str(self.base / 'missing-claude-account')
        lines = list(CHOOSE_ALL)
        lines[CLAUDE_ACCOUNT_INDEX:CLAUDE_ACCOUNT_INDEX] = [missing_dir]
        code, out, err = self.run_guided([*lines, 'yes'])
        self.assertEqual(code, 0, err)
        self.assertIn('USER_CONFIG_PLAN_INPUT_INVALID', err)
        self.assertNotIn(missing_dir, out)
        self.assertNotIn(missing_dir, err)
        self.assertEqual(
            out.count(setup_guided.CLAUDE_ACCOUNT_PROMPT + ': '), 2)
        config_path = self.home / '.config' / 'llmtool' / 'config.yaml'
        self.assertFalse(config_path.exists())

    def test_present_config_yaml_is_never_changed(self):
        config_dir = self.home / '.config' / 'llmtool'
        config_dir.mkdir(mode=0o700, parents=True)
        config_path = config_dir / 'config.yaml'
        original = b'accounts: {}\n'
        config_path.write_bytes(original)
        config_path.chmod(0o600)
        account_dir = self.base / 'claude-account'
        account_dir.mkdir(mode=0o700)
        lines = list(CHOOSE_ALL)
        lines[CLAUDE_ACCOUNT_INDEX:CLAUDE_ACCOUNT_INDEX] = [str(account_dir)]
        code, out, err = self.run_guided([*lines, 'yes'])
        self.assertEqual(code, 0, err)
        self.assertIn('USER_CONFIG_PLAN_CLAUDE_ENTRY_BY_HAND', err)
        self.assertNotIn(str(account_dir), out)
        self.assertNotIn(str(account_dir), err)
        self.assertEqual(config_path.read_bytes(), original)


if __name__ == '__main__':
    unittest.main()
