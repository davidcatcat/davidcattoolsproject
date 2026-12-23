"""Claude Developer commands on the user's own machine (issue #2793).

The guided form writes no such entry, an input file that has one is refused,
and doctor names a refused local place on a line of its own machine.  Every
value is synthetic, every home is temporary, and no host is asked.
"""

import contextlib
import copy
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from llmtool import cli, developer_place_selection, doctor, setup_cli, setup_guided
from llmtool import setup_plan, user_config_apply, user_config_places_plan
import test_place_catalogue as catalogue
from test_setup_guided_3094 import READY, FakeInput, FakeOutput, snapshot

CODE = 'DEPLOYMENT_LOCAL_COMMANDS_UNAVAILABLE'
REFUSAL = 'PLACE_CANNOT_CONFINE_COMMANDS'
LOCAL_LINE = 'local_claude_developer=refused code=' + REFUSAL


def _never_transport(*_args, **_kwargs):
    raise AssertionError('doctor asked a host')


def _places():
    gateway = catalogue._gateway_route()
    return {'places': [
        catalogue._local_place(routes={
            'claude': catalogue._route(), 'gw-agent': gateway}),
        catalogue._ssh_place(),
    ]}


def _role(places, commands=(), **extra):
    entry = dict(places=list(places), **extra)
    if commands:
        entry['commands'] = {name: 'on' for name in commands}
    return entry


class LocalClaudeCommandsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.home = self.base / 'home'
        self.home.mkdir(mode=0o755)
        self.config_dir = self.home / '.config' / 'llmtool'
        self.route_path = self.config_dir / 'claude-route.json'
        self.env = {'PATH': str(self.base / 'bin')}

    def document(self, roles):
        document = setup_guided.build_input_document(setup_guided.DEFAULT_ANSWERS)
        document['places'] = _places()
        document['deployment'] = {'roles': roles}
        return document

    def setup_cli(self, document, *arguments):
        """Run ``llmtool setup`` with ``document`` as its input file."""
        user_file = self.base / 'user-config.json'
        user_file.write_text(json.dumps(document), encoding='utf-8')
        args = cli.parser_for_cli().parse_args(
            ['setup', *arguments, '--user-config', str(user_file)])
        out, err = io.StringIO(), io.StringIO()
        with patch.object(doctor, 'readiness', return_value=READY), \
                patch('subprocess.Popen') as popen, \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = setup_cli.run_setup(args, env=self.env, home=self.home)
        popen.assert_not_called()
        return status, out.getvalue() + err.getvalue()

    def plan(self, document):
        with patch.object(doctor, 'readiness', return_value=READY):
            plan = setup_plan.build_setup_plan(
                home=str(self.home), environ=self.env,
                user_config=json.dumps(document).encode('utf-8'))
        step = next(step for step in plan.steps
                    if step.name == setup_plan.USER_CONFIG_STEP)
        return plan, step.refusal

    def write_pair(self, roles):
        """Write a settings pair that is there already, not through setup."""
        self.config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        for name, value in (('places.json', _places()),
                            ('deployment.json', {'roles': roles})):
            path = self.config_dir / name
            path.write_text(json.dumps(value), encoding='utf-8')
            path.chmod(0o600)

    def doctor_output(self, **kwargs):
        environment = {'HOME': str(self.home), 'PATH': self.env['PATH'],
                       'LLMTOOL_HOME': str(self.base / 'state')}
        # clear=True also removes XDG_CONFIG_HOME and XDG_STATE_HOME.
        with patch.dict(os.environ, environment, clear=True), \
                patch('llmtool.config.Path.home', return_value=self.home), \
                patch('llmtool.config.Path.cwd', return_value=self.base):
            # The OpenCode line has a setting of its own; none is there.
            return doctor.doctor_output(
                remote_transport=_never_transport,
                opencode_route_setting_path=self.base / 'opencode-route.json',
                **kwargs)

    def test_guided_form_for_the_own_machine_gives_a_place_without_refusal(self):
        stderr = FakeOutput()
        with patch.object(doctor, 'readiness', return_value=READY), \
                patch('subprocess.Popen') as popen:
            status = setup_guided.run_guided_setup(
                env=self.env, home=self.home, stdout=FakeOutput(), stderr=stderr,
                stdin=FakeInput(['', '', '', 'local', 'yes', '', 'yes']))
        popen.assert_not_called()
        self.assertEqual(status, 0, stderr.getvalue())
        deployment = json.loads(
            (self.config_dir / 'deployment.json').read_text(encoding='utf-8'))
        self.assertEqual(deployment['roles'],
                         {'claude-developer': {'places': ['local']}})
        selection = developer_place_selection.select('claude', self.route_path)
        self.assertIsNone(selection.error)
        self.assertEqual(selection.names, ('local',))
        self.assertIsNone(selection.first.refusal)
        self.assertEqual(self.doctor_output(), self.doctor_output(remote=False))

    def test_guided_form_for_a_remote_host_keeps_its_commands(self):
        document = setup_guided.build_input_document(
            dict(setup_guided.DEFAULT_ANSWERS, tests_location='remote'))
        self.assertEqual(document['deployment']['roles'], {'claude-developer': {
            'places': ['exact-head'], 'commands': {'exact-head': 'on'}}})

    def test_input_file_with_local_commands_is_refused_and_nothing_is_written(self):
        self.assertIn(CODE, user_config_places_plan.REFUSAL_CODES)
        for label, role in (
                ('first place', _role(['local-1'], ['local-1'])),
                ('overflow place', _role(['run-1'], ['run-1', 'local-1'],
                                         overflow='local-1'))):
            with self.subTest(case=label):
                document = self.document({'claude-developer': role})
                before = snapshot(self.home)
                status, text = self.setup_cli(document, '--plan')
                self.assertEqual(status, 1, text)
                self.assertIn(CODE, text)
                plan, refusal = self.plan(document)
                self.assertEqual(refusal, CODE)
                status, text = self.setup_cli(
                    document, '--apply', '--plan-digest', plan.digest)
                self.assertEqual(status, 1, text)
                self.assertIn(setup_cli.SETUP_CLI_PLAN_NOT_APPLIABLE, text)
                with self.assertRaises(Exception) as caught:
                    user_config_apply.apply_user_config_plan(
                        json.dumps(document).encode('utf-8'), '0' * 64,
                        env=self.env, home=str(self.home))
                self.assertEqual(getattr(caught.exception, 'code', None), CODE)
                self.assertEqual(snapshot(self.home), before)

    def test_same_input_without_the_entry_is_accepted_and_written(self):
        refused = self.document({'claude-developer': _role(['local-1'], ['local-1'])})
        document = copy.deepcopy(refused)
        del document['deployment']['roles']['claude-developer']['commands']
        plan, refusal = self.plan(document)
        self.assertIsNone(refusal)
        status, text = self.setup_cli(
            document, '--apply', '--plan-digest', plan.digest)
        self.assertEqual(status, 0, text)
        self.assertEqual(
            json.loads((self.config_dir / 'deployment.json').read_text(encoding='utf-8')),
            document['deployment'])

    def test_remote_commands_and_other_roles_are_judged_as_before(self):
        for label, roles in (
                ('remote place', {'claude-developer': _role(
                    ['run-1'], ['run-1'], overflow='local-1')}),
                ('other role', {'gw-agent': _role(['local-1'], ['local-1'])})):
            with self.subTest(case=label):
                self.assertIsNone(self.plan(self.document(roles))[1])

    def test_doctor_names_a_refused_local_place_on_its_own_line(self):
        self.write_pair({'claude-developer': _role(['local-1'], ['local-1'])})
        without = self.doctor_output(remote=False)
        output = self.doctor_output()
        self.assertEqual(output[0], without[0] + LOCAL_LINE + '\n')
        self.assertEqual(output[1:], without[1:])

    def test_doctor_line_for_a_refused_remote_place_is_unchanged(self):
        self.write_pair({'claude-developer': _role(['run-1'], ['run-1'])})
        places = _places()
        del places['places'][1]['routes']['claude']['confinement']
        path = self.config_dir / 'places.json'
        path.write_text(json.dumps(places), encoding='utf-8')
        self.assertEqual(
            self.doctor_output()[0],
            self.doctor_output(remote=False)[0] +
            'remote_claude_cli=unknown version=unknown signed_in=unknown code=' +
            REFUSAL + '\n')

    def test_doctor_line_for_an_unreadable_setting_is_unchanged(self):
        self.write_pair({'claude-developer': _role(['local-1'], ['local-1'])})
        (self.config_dir / 'deployment.json').write_text('{', encoding='utf-8')
        self.assertEqual(
            doctor.remote_claude_line(self.route_path, transport=_never_transport),
            'remote_claude_cli=unknown version=unknown signed_in=unknown '
            'code=SETTINGS_MIGRATION_INVALID')


if __name__ == '__main__':
    unittest.main()
