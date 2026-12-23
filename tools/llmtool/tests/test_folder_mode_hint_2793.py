"""One more line names the folder whose write rights cause a refusal (#2793).

Every folder is made in a temporary home that is passed to the commands, with
an environment that sets neither XDG_CONFIG_HOME nor XDG_STATE_HOME unless a
test says so.  No network, Git or process is started.
"""

import contextlib
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from llmtool import (cli, doctor, folder_mode_hint, project_cli, setup_cli,
                     setup_data_dirs, setup_guided, setup_plan)

READY = doctor.Readiness((), False, 'ready')


def _line(name):
    return ('llmtool: the folder ' + name + ' may be written to by group or '
            'others; to take that right away: chmod go-w ' + name + '\n')


CONFIG_LINE = _line('~/.config')


class _Terminal(io.StringIO):
    def isatty(self):
        return True


class FolderModeHintTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.home = self.folder(self.base / 'home', 0o755)
        self.config = self.home / '.config'
        self.env = {'PATH': str(self.base / 'bin')}
        self.project_file = self.base / 'project.json'
        self.project_file.write_text('{}', encoding='utf-8')
        self.project_file.chmod(0o600)

    def folder(self, path, mode):
        path.mkdir()
        path.chmod(mode)
        return path

    def setup(self, *argv, build_plan=None):
        args = cli.parser_for_cli().parse_args(['setup', *argv])
        out, err = io.StringIO(), io.StringIO()
        with patch.object(doctor, 'readiness', return_value=READY), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = setup_cli.run_setup(args, env=self.env, home=self.home,
                                       build_plan=build_plan)
        return code, out.getvalue(), err.getvalue()

    def guided(self, *answers):
        out, err = _Terminal(), io.StringIO()
        with patch.object(doctor, 'readiness', return_value=READY):
            code = setup_guided.run_guided_setup(
                env=self.env, home=self.home,
                stdin=_Terminal('\n'.join(answers) + '\n'), stdout=out,
                stderr=err)
        return code, out.getvalue(), err.getvalue()

    def register(self, *argv):
        args = cli.parser_for_cli().parse_args(
            ['project', 'register', 'demo', *argv,
             '--config', str(self.project_file)])
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = project_cli.run_project_register(args, home=str(self.home))
        return code, out.getvalue(), err.getvalue()

    def plan(self):
        with patch.object(doctor, 'readiness', return_value=READY):
            return setup_plan.build_setup_plan(home=self.home,
                                               environ=self.env)

    def test_each_command_names_the_folder_and_changes_no_rights(self):
        self.folder(self.config, 0o775)
        plan = self.plan()

        code, out, err = self.setup('--plan')
        self.assertEqual((code, err), (1, CONFIG_LINE))
        self.assertEqual(out, setup_cli._format_text(
            plan, setup_cli._roles_report(
                env=self.env, home=str(self.home))) + '\n')
        self.assertIn('refusal=DATA_DIR_WRITABLE entry=config\n', out)

        self.assertEqual(
            self.setup('--apply', '--plan-digest', plan.digest),
            (1, '', 'llmtool: SETUP_CLI_PLAN_NOT_APPLIABLE\n' + CONFIG_LINE))

        self.assertEqual(self.guided('', '', '', '', 'no')[::2],
                         (1, CONFIG_LINE))
        self.assertEqual(
            self.guided('', '', '', '', 'yes')[::2],
            (1, CONFIG_LINE + 'llmtool: SETUP_CLI_PLAN_NOT_APPLIABLE\n'))

        for form in (('--plan',), ('--apply', '--plan-digest', 'a' * 64)):
            with self.subTest(form=form):
                self.assertEqual(self.register(*form), (
                    1, '', 'llmtool: TRUST_ANCESTOR_INVALID\n' + CONFIG_LINE))

        self.assertEqual(stat.S_IMODE(self.config.lstat().st_mode), 0o775)
        self.assertEqual(list(self.config.iterdir()), [])

    def test_the_named_command_ends_the_refusal(self):
        self.folder(self.config, 0o777).chmod(0o755)
        self.assertEqual(self.setup('--plan')[::2], (0, ''))
        self.assertNotIn('TRUST_ANCESTOR_INVALID', self.register('--plan')[2])

    def test_json_plan_has_no_line(self):
        self.folder(self.config, 0o775)
        code, out, err = self.setup('--plan', '--json')
        self.assertEqual((code, err), (1, ''))
        self.assertEqual(json.loads(out)['steps'][0], {
            'name': 'data_directories', 'state': 'refused',
            'refusal': 'DATA_DIR_WRITABLE', 'entry': 'config'})

    def test_a_folder_of_another_entry_and_a_data_folder_are_named(self):
        self.folder(self.home / '.local', 0o775)
        self.assertEqual(self.setup('--plan')[2], _line('~/.local'))
        self.folder(self.config, 0o755)
        self.folder(self.config / 'llmtool', 0o720)
        self.assertEqual(self.setup('--plan')[2], _line('~/.config/llmtool'))

    def test_a_refused_project_step_alone_gives_the_line(self):
        self.folder(self.config, 0o775)
        step = setup_plan.SetupStep(setup_plan.PROJECT_REGISTER_STEP,
                                    refusal='TRUST_ANCESTOR_INVALID')
        self.assertEqual(
            setup_cli._folder_line((step,), env=self.env, home=self.home) +
            '\n', CONFIG_LINE)

    def test_a_folder_made_writable_after_the_plan_is_named_by_apply(self):
        plan = self.plan()

        def build_plan(**_inputs):
            self.folder(self.config, 0o775)
            return plan

        code, out, err = self.setup('--apply', '--plan-digest', plan.digest,
                                    build_plan=build_plan)
        self.assertEqual(code, 1)
        self.assertIn('result=refused refusal=DATA_DIR_WRITABLE\n', out)
        self.assertEqual(err, 'llmtool: DATA_DIR_WRITABLE\n' + CONFIG_LINE)

    def test_a_link_adds_no_line(self):
        self.config.symlink_to(self.folder(self.base / 'real', 0o775))
        self.assertEqual(self.setup('--plan')[::2], (1, ''))
        self.assertEqual(self.register('--plan'),
                         (1, '', 'llmtool: TRUST_ANCESTOR_INVALID\n'))

    def test_a_folder_of_another_user_adds_no_line(self):
        self.folder(self.config, 0o775)
        with patch.object(folder_mode_hint.os, 'geteuid',
                          return_value=os.geteuid() + 1):
            self.assertIsNone(folder_mode_hint.data_folder_line(
                self.config / 'llmtool', self.home))
            self.assertIsNone(folder_mode_hint.registry_line(self.home))

    def test_a_writable_home_folder_adds_no_line(self):
        # The home folder is refused first, so it and not ~/.config is the
        # cause that the registry readers report.
        self.folder(self.config, 0o775)
        self.home.chmod(0o775)
        self.assertEqual(self.register('--plan'),
                         (1, '', 'llmtool: TRUST_ANCESTOR_INVALID\n'))

    def test_a_folder_outside_the_home_folder_is_not_shown(self):
        outside = self.folder(self.base / 'outside', 0o755)
        self.folder(outside / 'llmtool', 0o775)
        # A writable folder in the home folder is not the refused one here.
        self.folder(self.home / '.local', 0o775)
        for value in (outside, self.home / '..' / 'outside'):
            with self.subTest(value=value.name):
                self.env['XDG_CONFIG_HOME'] = str(value)
                code, out, err = self.setup('--plan')
                self.assertEqual((code, err), (1, ''))
                self.assertIn('refusal=DATA_DIR_WRITABLE entry=config', out)

    def test_a_name_that_a_shell_reads_or_cannot_be_printed_is_not_shown(self):
        for name in ('a b', 'a;b', '$a', 'a*', 'a\nb', 'a\x1bb', "a'b", '~a'):
            with self.subTest(name=name):
                self.folder(self.home / name, 0o775)
                self.env['XDG_CONFIG_HOME'] = str(self.home / name)
                self.assertEqual(self.setup('--plan')[::2], (1, ''))

    def test_a_failing_hint_leaves_the_refusal_as_it_is(self):
        self.folder(self.config, 0o775)
        with patch.object(folder_mode_hint.os, 'lstat', side_effect=OSError):
            self.assertIsNone(folder_mode_hint.data_folder_line(
                self.config, self.home))
            self.assertIsNone(folder_mode_hint.registry_line(self.home))
        step = self.plan().steps[0]
        with patch.object(setup_data_dirs, 'plan_data_directories',
                          side_effect=OSError):
            self.assertIsNone(setup_cli._folder_line(
                (step,), env=self.env, home=self.home))
        closed = io.StringIO()
        closed.close()
        folder_mode_hint.write_line('line', closed)


if __name__ == '__main__':
    unittest.main()
