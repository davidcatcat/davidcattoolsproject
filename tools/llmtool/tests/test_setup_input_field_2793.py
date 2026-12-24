"""``setup --plan`` names the declared input field at fault (issue #2793).

Covers ``USER_CONFIG_PLAN_INPUT_INVALID`` in both text and JSON output forms
of ``llmtool setup --plan --user-config <file>``: missing role on a first
set-up, wrong type in a nested field, unknown name whose text must not appear,
and a wrong ``claude_account`` section.  All fixture values are synthetic.
"""

import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from llmtool import cli, doctor, setup_cli, setup_data_dirs, setup_plan
from llmtool import user_config_plan

READY = doctor.Readiness((), False, 'ready')


def _base_document():
    return {
        'schema_version': 1,
        'repository': {
            'slug': 'example-org/example-repo',
            'dispatch_issue': 1,
            'dispatch_evidence_pr': 2,
        },
        'policy': {
            'evidence_ref': 'https://github.com/example-org/example-repo/issues/1#issuecomment-1',
            'decided_at': '2026-01-01',
        },
        'developer_routes': {
            'agy': {
                'default_model': 'gemini-synthetic-model',
                'default_effort': 'high',
            },
        },
    }


def _data_plan(home):
    entries = tuple(
        setup_data_dirs.DataDirEntry(
            name=name,
            path=Path(home) / ('dir-' + name),
            status=setup_data_dirs.CREATE,
            mode=setup_data_dirs.OWNER_ONLY_MODE,
        )
        for name in ('config', 'project_registry', 'task_store', 'diagnostics')
    )
    return setup_data_dirs.DataDirsPlan(
        entries=entries, plan_digest=setup_data_dirs._compute_digest(entries))


class SetupInputFieldTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.home = self.base / 'home'
        self.home.mkdir(mode=0o755)
        self.env = {'PATH': str(self.base / 'bin')}

    def _run_plan(self, document, *, as_json=False):
        input_file = self.base / 'user-config.json'
        input_file.write_text(json.dumps(document), encoding='utf-8')
        input_file.chmod(0o600)
        argv = ['setup', '--plan', '--user-config', str(input_file)]
        if as_json:
            argv.append('--json')
        args = cli.parser_for_cli().parse_args(argv)
        stdout = io.StringIO()
        stderr = io.StringIO()
        with patch.object(doctor, 'readiness', return_value=READY), \
                patch.object(setup_data_dirs, 'plan_data_directories',
                             return_value=_data_plan(self.home)), \
                patch('subprocess.Popen') as popen, \
                contextlib.redirect_stdout(stdout), \
                contextlib.redirect_stderr(stderr):
            code = setup_cli.run_setup(args, env=self.env, home=self.home)
        popen.assert_not_called()
        return code, stdout.getvalue(), stderr.getvalue()

    def _assert_refused_field(self, document, expected_field, forbidden=()):
        code, out, err = self._run_plan(document)
        self.assertEqual((code, err), (1, ''))
        user_line = out.splitlines()[1]
        self.assertEqual(
            user_line,
            'step=user_config state=refused '
            'refusal=USER_CONFIG_PLAN_INPUT_INVALID '
            'field=' + expected_field)
        for text in forbidden:
            self.assertNotIn(text, out)

        code, out, err = self._run_plan(document, as_json=True)
        self.assertEqual((code, err), (1, ''))
        step = json.loads(out)['steps'][1]
        self.assertEqual(step, {
            'name': 'user_config',
            'state': 'refused',
            'refusal': 'USER_CONFIG_PLAN_INPUT_INVALID',
            'field': expected_field,
        })
        for text in forbidden:
            self.assertNotIn(text, out)

    def test_missing_role_on_first_setup_names_first_missing_role(self):
        document = _base_document()
        document['roles'] = {
            'codex-reviewer': {'default_model': 'gpt-synthetic-reviewer'},
            'claude-reviewer': {'default_model': 'claude-synthetic-reviewer'},
        }
        self._assert_refused_field(document, 'roles.agy-reviewer')

    def test_wrong_type_in_nested_field_names_field(self):
        document = _base_document()
        document['developer_routes']['agy']['default_model'] = ['not-a-string-val']
        self._assert_refused_field(
            document,
            'developer_routes.agy.default_model',
            forbidden=('not-a-string-val',),
        )

    def test_unknown_name_names_enclosing_section_without_leaking_name(self):
        nested = _base_document()
        nested['developer_routes']['agy']['invented_nested_key'] = 'secret-val'
        self._assert_refused_field(
            nested,
            'developer_routes.agy',
            forbidden=('invented_nested_key', 'secret-val'),
        )

        top = _base_document()
        top['invented_top_key'] = 'top-secret-val'
        self._assert_refused_field(
            top,
            'input',
            forbidden=('invented_top_key', 'top-secret-val'),
        )

    def test_wrong_claude_section_names_field_without_leaking_folder(self):
        missing_folder = self.base / 'missing-claude-dir'
        document = _base_document()
        document['claude_account'] = {
            'config_dir': str(missing_folder),
            'roles': ['claude-developer'],
        }
        self._assert_refused_field(
            document,
            'claude_account.config_dir',
            forbidden=(str(missing_folder), 'missing-claude-dir'),
        )

        bad_role = _base_document()
        private_folder = self.base / 'private-claude-dir'
        private_folder.mkdir(mode=0o700)
        bad_role['claude_account'] = {
            'config_dir': str(private_folder),
            'roles': ['invented-role'],
        }
        self._assert_refused_field(
            bad_role,
            'claude_account.roles',
            forbidden=('invented-role', str(private_folder)),
        )

    def test_other_refusal_keeps_present_answer_and_no_field(self):
        document = _base_document()
        document['single_ai_mode'] = True
        alt_env = dict(self.env, XDG_CONFIG_HOME=str(self.base / 'xdg-cfg'))
        plan = setup_plan.build_setup_plan(
            home=self.home,
            environ=alt_env,
            user_config=json.dumps(document).encode('utf-8'),
        )
        step = plan.steps[1]
        self.assertEqual(step.refusal,
                         user_config_plan.USER_CONFIG_PLAN_SINGLE_AI_MODE_DIR_MISMATCH)
        self.assertIsNone(step.field)
        self.assertEqual(
            setup_cli._step_json(step),
            {
                'name': 'user_config',
                'state': 'refused',
                'refusal': user_config_plan.USER_CONFIG_PLAN_SINGLE_AI_MODE_DIR_MISMATCH,
            },
        )
        self.assertNotIn('field=', setup_cli._format_text(plan))


if __name__ == '__main__':
    unittest.main()
