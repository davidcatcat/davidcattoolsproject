"""Roles report in ``llmtool setup --plan`` and guided setup (issue #3094).

Every run uses a temporary home and a synthetic environment.  As in
``test_roles_cli``, ``roles_cli.role_config`` is replaced by an in-memory
double, so no real user config, trust data or account data is read.

Pinned behaviour:
* text, JSON and guided forms show the report from ``roles_cli.role_lines``
  after the steps, for the same home and environment the plan uses;
* a role that fails to resolve shows its code as ``llmtool roles`` does;
* the report never changes the combined digest, the appliable state or the
  exit status, writes nothing and shows no path;
* when ``role_lines`` raises, the report shows one fixed code and the plan
  is otherwise unchanged;
* ``setup --apply`` neither builds nor shows the report.
"""

import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from llmtool import cli, doctor, roles_cli, setup_cli, setup_guided, setup_plan
from llmtool.errors import LLMToolError

READY = doctor.Readiness((), False, 'ready')
NOT_READY_REQUIRED = doctor.Readiness(
    (doctor._component('config', 'CONFIG_INVALID', 'FAIL'),),
    False,
    'not-ready',
)

OK_LINES = [
    'reviewer\tp-reviewer\tacct-reviewer\tmodel-reviewer\teffort-reviewer'
    '\tconfig\texplicit',
    'writer\tp-writer\tacct-writer\tmodel-writer\teffort-writer'
    '\tconfig\texplicit',
]


def _resolve(name, *, fail_writer):
    if fail_writer and name == 'writer':
        error = LLMToolError('configuration problem (double)')
        error.role_config_code = 'ROLE_UNKNOWN'
        raise error
    return {
        'provider': 'p-' + name,
        'account': 'acct-' + name,
        'model': 'model-' + name,
        'effort': 'effort-' + name,
        'source': 'config',
        'model_source': 'explicit',
    }


def _role_config_double(*, fail_writer=False):
    double = MagicMock(name='role_config_double')
    double.KNOWN_ROLES = frozenset({'reviewer', 'writer'})
    double.ROUTE_ROLES = {'writer': 'writer-route'}
    double.LEGACY_ROLE_ALIASES = {}
    double.configured_roles = MagicMock(name='configured_roles',
                                        return_value=[])
    double.resolve_role = MagicMock(
        name='resolve_role',
        side_effect=lambda name, **_kw: _resolve(name,
                                                 fail_writer=fail_writer))
    return double


class FakeInput(io.StringIO):
    def __init__(self, lines):
        super().__init__('\n'.join(lines) + '\n')

    def isatty(self):
        return True


class FakeOutput(io.StringIO):
    def isatty(self):
        return True


class SetupRolesReportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.home = self.base / 'home'
        self.home.mkdir(mode=0o755)
        self.env = {'PATH': str(self.base / 'bin')}

    def _run(self, argv, *, double, readiness=READY, extra=()):
        args = cli.parser_for_cli().parse_args(['setup', *argv])
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(
                patch.object(doctor, 'readiness', return_value=readiness))
            popen = stack.enter_context(patch('subprocess.Popen'))
            stack.enter_context(
                patch.object(roles_cli, 'role_config', double))
            for item in extra:
                stack.enter_context(item)
            stack.enter_context(contextlib.redirect_stdout(stdout))
            stack.enter_context(contextlib.redirect_stderr(stderr))
            code = setup_cli.run_setup(args, env=self.env, home=self.home)
        popen.assert_not_called()
        return code, stdout.getvalue(), stderr.getvalue()

    def _expected_plan(self, readiness=READY):
        with patch.object(doctor, 'readiness', return_value=readiness):
            return setup_plan.build_setup_plan(
                home=str(self.home), environ=self.env)

    def test_text_form_shows_report_after_steps_for_same_home_and_env(self):
        double = _role_config_double()
        code, out, err = self._run(['--plan'], double=double)
        self.assertEqual(code, 0, err)
        self.assertEqual(err, '')
        expected = self._expected_plan()
        lines = out.strip().splitlines()
        self.assertEqual([line.split()[0] for line in lines[:3]],
                         ['step=data_directories', 'step=user_config',
                          'step=project_register'])
        self.assertEqual(lines[3:6], [
            'roles_report=ok',
            'role=' + OK_LINES[0],
            'role=' + OK_LINES[1],
        ])
        self.assertEqual(lines[6:], [
            'readiness=ready degraded=no required_failures=none',
            'appliable=yes',
            'plan_digest=' + expected.digest,
        ])
        double.configured_roles.assert_called_once_with(str(self.home))
        double.resolve_role.assert_any_call(
            'writer', environ=self.env, home=str(self.home))
        self.assertEqual(list(self.home.iterdir()), [])
        self.assertNotIn(str(self.base), out)

    def test_failing_role_shows_its_code_and_leaves_digest_and_exit(self):
        code, out, err = self._run(
            ['--plan'], double=_role_config_double(fail_writer=True))
        self.assertEqual(code, 0, err)
        expected = self._expected_plan()
        lines = out.strip().splitlines()
        self.assertEqual(lines[3:6], [
            'roles_report=failed',
            'role=' + OK_LINES[0],
            'role=writer\tERROR\tROLE_UNKNOWN',
        ])
        self.assertEqual(lines[-2:], ['appliable=yes',
                                      'plan_digest=' + expected.digest])
        self.assertEqual(list(self.home.iterdir()), [])

    def test_json_form_has_report_as_own_field(self):
        code, out, err = self._run(
            ['--plan', '--json'], double=_role_config_double(fail_writer=True))
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        expected = self._expected_plan()
        self.assertEqual(payload['roles_report'], {
            'state': 'failed',
            'lines': [OK_LINES[0], 'writer\tERROR\tROLE_UNKNOWN'],
        })
        self.assertEqual(payload['digest'], expected.digest)
        self.assertTrue(payload['appliable'])
        self.assertEqual([step['name'] for step in payload['steps']],
                         [step.name for step in expected.steps])
        self.assertNotIn(str(self.base), out)

        # The report never makes a not-appliable plan appliable either.
        code2, out2, _ = self._run(
            ['--plan', '--json'], double=_role_config_double(),
            readiness=NOT_READY_REQUIRED)
        self.assertEqual(code2, 1)
        payload2 = json.loads(out2)
        self.assertFalse(payload2['appliable'])
        self.assertEqual(payload2['roles_report'],
                         {'state': 'ok', 'lines': OK_LINES})

    def test_role_lines_raising_shows_one_fixed_code_plan_unchanged(self):
        raising = patch.object(roles_cli, 'role_lines',
                               side_effect=RuntimeError('double failure'))
        code, out, err = self._run(['--plan'], double=_role_config_double(),
                                   extra=(raising,))
        self.assertEqual(code, 0, err)
        self.assertEqual(err, '')
        expected = self._expected_plan()
        lines = out.strip().splitlines()
        self.assertEqual(
            lines[3],
            'roles_report=unavailable refusal=' +
            setup_cli.SETUP_CLI_ROLES_REPORT_FAILED)
        self.assertEqual(lines[:3] + lines[4:],
                         setup_cli._format_text(expected).splitlines())

        raising = patch.object(roles_cli, 'role_lines',
                               side_effect=RuntimeError('double failure'))
        code2, out2, _ = self._run(['--plan', '--json'],
                                   double=_role_config_double(),
                                   extra=(raising,))
        self.assertEqual(code2, 0)
        payload = json.loads(out2)
        self.assertEqual(payload.pop('roles_report'), {
            'state': 'unavailable',
            'lines': [],
            'refusal': setup_cli.SETUP_CLI_ROLES_REPORT_FAILED,
        })
        self.assertEqual(payload, setup_cli._plan_json(expected))
        self.assertEqual(list(self.home.iterdir()), [])

    def test_apply_neither_builds_nor_shows_report(self):
        code, out, err = self._run(['--plan'], double=_role_config_double())
        self.assertEqual(code, 0, err)
        digest = out.strip().splitlines()[-1].split('=', 1)[1]
        unused = MagicMock(name='role_lines')
        code2, out2, err2 = self._run(
            ['--apply', '--plan-digest', digest],
            double=_role_config_double(),
            extra=(patch.object(roles_cli, 'role_lines', unused),))
        self.assertEqual(code2, 0, err2)
        unused.assert_not_called()
        self.assertEqual(out2.strip().splitlines(), [
            'step=data_directories result=applied',
            'step=user_config result=not_requested',
            'step=project_register result=not_requested',
        ])

    def test_guided_form_shows_report_after_steps(self):
        stdout = FakeOutput()
        stderr = FakeOutput()
        with patch.object(doctor, 'readiness', return_value=READY), \
                patch('subprocess.Popen') as popen, \
                patch.object(roles_cli, 'role_config',
                             _role_config_double(fail_writer=True)):
            code = setup_guided.run_guided_setup(
                env=self.env, home=self.home,
                stdin=FakeInput(['', '', '', '', 'no']), stdout=stdout,
                stderr=stderr)
        popen.assert_not_called()
        self.assertEqual(code, 1)
        out = stdout.getvalue()
        self.assertIn(
            '\nroles_report=failed\n'
            'role=' + OK_LINES[0] + '\n'
            'role=writer\tERROR\tROLE_UNKNOWN\n'
            'readiness=', out)
        self.assertNotIn(str(self.base), out)
        self.assertEqual(list(self.home.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
