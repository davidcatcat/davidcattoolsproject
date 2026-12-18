"""CLI tests for ``llmtool setup --plan`` (issue #3094)."""

import contextlib
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from llmtool import cli, doctor, project_register_plan, setup_cli, setup_plan, user_config_plan
from llmtool.trust import TrustError

READY = doctor.Readiness((), False, 'ready')
NOT_READY_REQUIRED = doctor.Readiness(
    (doctor._component('config', 'CONFIG_INVALID', 'FAIL'),),
    False,
    'not-ready',
)
NOT_READY_OPTIONAL = doctor.Readiness(
    (doctor._component('project_registry', 'PROJECT_REGISTRY_MISSING', 'FAIL'),),
    False,
    'not-ready',
)


def _user_config_bytes():
    return json.dumps({
        'schema_version': 1,
        'repository': {
            'slug': 'example/project',
            'dispatch_issue': 1,
            'dispatch_evidence_pr': 2,
        },
        'policy': {
            'evidence_ref': 'https://github.com/example/project/issues/1#issuecomment-5',
            'decided_at': '2026-12-01',
        },
        'developer_routes': {
            'agy': {'default_model': 'gemini-3-pro', 'default_effort': 'high'},
        },
    }).encode('utf-8')


class SetupCliTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.home = self.base / 'home'
        self.home.mkdir(mode=0o755)
        self.env = {'PATH': str(self.base / 'bin')}

    def _run(self, argv, *, readiness=READY):
        args = cli.parser_for_cli().parse_args(['setup', *argv])
        stdout = io.StringIO()
        stderr = io.StringIO()
        with patch.object(doctor, 'readiness', return_value=readiness), \
                patch('subprocess.Popen') as popen, \
                contextlib.redirect_stdout(stdout), \
                contextlib.redirect_stderr(stderr):
            code = setup_cli.run_setup(args, env=self.env, home=self.home)
        popen.assert_not_called()
        return code, stdout.getvalue(), stderr.getvalue()

    def test_no_step_options_shows_not_requested_readiness_and_writes_nothing(self):
        code, out, err = self._run(['--plan'])
        self.assertEqual(code, 0, err)
        self.assertEqual(err, '')
        self.assertEqual(list(self.home.iterdir()), [])
        with patch.object(doctor, 'readiness', return_value=READY):
            expected = setup_plan.build_setup_plan(home=self.home, environ=self.env)
        lines = out.strip().splitlines()
        self.assertEqual(lines[0], 'step=user_config state=not_requested')
        self.assertEqual(lines[1], 'step=project_register state=not_requested')
        self.assertEqual(lines[2], 'readiness=ready degraded=no required_failures=none')
        self.assertEqual(lines[3], 'appliable=yes')
        self.assertEqual(lines[4], 'plan_digest=' + expected.digest)

    def test_user_config_and_project_show_digests_and_combined_digest(self):
        user_file = self.base / 'user-config.json'
        user_bytes = _user_config_bytes()
        user_file.write_bytes(user_bytes)
        project_file = self.base / 'project.json'
        project_file.write_text('{}', encoding='utf-8')
        fake_reg_plan = SimpleNamespace(plan_digest='f' * 64)

        with patch.object(project_register_plan, 'build_register_plan',
                          return_value=fake_reg_plan) as mocked_reg:
            code, out, err = self._run([
                '--plan',
                '--user-config', str(user_file),
                '--project', 'alpha',
                '--project-config', str(project_file),
            ])
        mocked_reg.assert_called_once()
        self.assertEqual(code, 0, err)
        self.assertEqual(err, '')
        with patch.object(doctor, 'readiness', return_value=READY), \
                patch.object(project_register_plan, 'build_register_plan',
                             return_value=fake_reg_plan):
            expected = setup_plan.build_setup_plan(
                home=self.home,
                environ=self.env,
                user_config=user_bytes,
                registration=setup_plan.Registration('alpha', str(project_file)),
            )
        user_digest = user_config_plan.build_user_config_plan(
            user_bytes, env=self.env, home=str(self.home)).plan_digest
        lines = out.strip().splitlines()
        self.assertEqual(lines[0], f'step=user_config state=planned digest={user_digest}')
        self.assertEqual(lines[1], f'step=project_register state=planned digest={"f" * 64}')
        self.assertEqual(lines[4], 'plan_digest=' + expected.digest)

    def test_refused_steps_show_refusal_codes_and_exit_one(self):
        user_file = self.base / 'bad-user.json'
        user_file.write_bytes(b'not json')
        project_file = self.base / 'project.json'
        project_file.write_text('{}', encoding='utf-8')

        with patch.object(project_register_plan, 'build_register_plan',
                          side_effect=TrustError('PROJECT_CONFIG_INVALID')):
            code, out, err = self._run([
                '--plan',
                '--user-config', str(user_file),
                '--project', 'alpha',
                '--project-config', str(project_file),
            ])
        self.assertEqual(code, 1)
        self.assertEqual(err, '')
        lines = out.strip().splitlines()
        self.assertEqual(
            lines[0],
            'step=user_config state=refused refusal=USER_CONFIG_PLAN_INPUT_NOT_JSON',
        )
        self.assertEqual(
            lines[1],
            'step=project_register state=refused refusal=PROJECT_CONFIG_INVALID',
        )
        self.assertEqual(lines[3], 'appliable=no')

    def test_json_output_and_appliable_exit_status(self):
        with patch.object(doctor, 'readiness', return_value=NOT_READY_REQUIRED):
            expected = setup_plan.build_setup_plan(home=self.home, environ=self.env)
        code, out, err = self._run(['--plan', '--json'], readiness=NOT_READY_REQUIRED)
        self.assertEqual(code, 1)
        self.assertEqual(err, '')
        payload = json.loads(out)
        self.assertEqual(payload, {
            'schema_version': 1,
            'appliable': False,
            'digest': expected.digest,
            'steps': [
                {'name': 'user_config', 'state': 'not_requested'},
                {'name': 'project_register', 'state': 'not_requested'},
            ],
            'readiness': {
                'overall': 'not-ready',
                'degraded': False,
                'required_failures': ['config'],
            },
        })

        # Optional failure still leaves the plan appliable (exit 0).
        code_opt, out_opt, _ = self._run(['--plan', '--json'], readiness=NOT_READY_OPTIONAL)
        self.assertEqual(code_opt, 0)
        self.assertTrue(json.loads(out_opt)['appliable'])

    def test_usage_errors_return_two(self):
        for argv in (
            [],
            ['--plan', '--project', 'alpha'],
            ['--plan', '--project-config', str(self.base / 'p.json')],
            ['--project', 'alpha', '--project-config', str(self.base / 'p.json')],
        ):
            with self.subTest(argv=argv):
                code, out, err = self._run(argv)
                self.assertEqual(code, 2)
                self.assertEqual(out, '')
                self.assertEqual(err.strip(), setup_cli.USAGE_MESSAGE)

    def test_missing_user_config_file_refuses_with_exit_one(self):
        code, out, err = self._run(['--plan', '--user-config', str(self.base / 'missing.json')])
        self.assertEqual(code, 1)
        self.assertEqual(out, '')
        self.assertEqual(err.strip(), 'llmtool: ' + setup_cli.SETUP_CLI_INPUT_INVALID)

    def test_cli_main_dispatches_setup(self):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with patch.object(cli, 'run_setup', return_value=0) as mocked_run, \
                contextlib.redirect_stdout(stdout), \
                contextlib.redirect_stderr(stderr):
            code = cli.main(['setup', '--plan'])
        self.assertEqual(code, 0)
        mocked_run.assert_called_once()


if __name__ == '__main__':
    unittest.main()
