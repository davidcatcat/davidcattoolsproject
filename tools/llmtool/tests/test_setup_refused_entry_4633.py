"""``setup --plan`` names the refused data folder (issue #4633).

Pins ``setup_cli._format_text`` and ``setup_cli._step_json`` through
``setup_cli.run_setup``: a refused data_directories step shows the refused
entry name in text and JSON, a planned step shows none, and the combined
digest from ``setup_plan.build_setup_plan`` is unchanged by the entry.
"""

import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from llmtool import cli, doctor, setup_cli, setup_data_dirs, setup_plan

READY = doctor.Readiness((), False, 'ready')


def _plan(home, refused_name=None):
    entries = []
    for name in ('config', 'project_registry', 'task_store', 'diagnostics'):
        path = Path(home) / ('dir-' + name)
        if name == refused_name:
            entries.append(setup_data_dirs.DataDirEntry(
                name=name, path=path, status=setup_data_dirs.REFUSED,
                refusal=setup_data_dirs.DATA_DIR_WRITABLE))
        else:
            entries.append(setup_data_dirs.DataDirEntry(
                name=name, path=path, status=setup_data_dirs.CREATE,
                mode=setup_data_dirs.OWNER_ONLY_MODE))
    entries = tuple(entries)
    return setup_data_dirs.DataDirsPlan(
        entries=entries, plan_digest=setup_data_dirs._compute_digest(entries))


class SetupRefusedEntryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.home = self.base / 'home'
        self.home.mkdir(mode=0o755)
        self.env = {'PATH': str(self.base / 'bin')}

    def _run(self, data_plan, *, as_json=False):
        argv = ['setup', '--plan'] + (['--json'] if as_json else [])
        args = cli.parser_for_cli().parse_args(argv)
        stdout = io.StringIO()
        stderr = io.StringIO()
        with patch.object(doctor, 'readiness', return_value=READY), \
                patch.object(setup_data_dirs, 'plan_data_directories',
                             return_value=data_plan), \
                patch('subprocess.Popen') as popen, \
                contextlib.redirect_stdout(stdout), \
                contextlib.redirect_stderr(stderr):
            code = setup_cli.run_setup(args, env=self.env, home=self.home)
        popen.assert_not_called()
        return code, stdout.getvalue(), stderr.getvalue()

    def test_refused_folder_shows_entry_name_in_text_and_json(self):
        data_plan = _plan(self.home, refused_name='task_store')
        code, out, err = self._run(data_plan)
        self.assertEqual((code, err), (1, ''))
        self.assertEqual(
            out.splitlines()[0],
            'step=data_directories state=refused refusal=DATA_DIR_WRITABLE'
            ' entry=task_store')
        self.assertNotIn(str(self.home), out)

        code, out, err = self._run(data_plan, as_json=True)
        self.assertEqual((code, err), (1, ''))
        step = json.loads(out)['steps'][0]
        self.assertEqual(step, {
            'name': 'data_directories',
            'state': 'refused',
            'refusal': 'DATA_DIR_WRITABLE',
            'entry': 'task_store',
        })
        self.assertNotIn(str(self.home), out)

    def test_planned_step_shows_no_entry_name(self):
        data_plan = _plan(self.home)
        code, out, err = self._run(data_plan)
        self.assertEqual((code, err), (0, ''))
        self.assertEqual(
            out.splitlines()[0],
            'step=data_directories state=planned digest=' + data_plan.plan_digest)
        self.assertNotIn('entry=', out.splitlines()[0])

        code, out, err = self._run(data_plan, as_json=True)
        self.assertEqual((code, err), (0, ''))
        self.assertNotIn('entry', json.loads(out)['steps'][0])

    def test_plan_digest_unchanged_and_step_without_plan_shows_no_entry(self):
        data_plan = _plan(self.home, refused_name='config')
        with patch.object(doctor, 'readiness', return_value=READY), \
                patch.object(setup_data_dirs, 'plan_data_directories',
                             return_value=data_plan):
            plan = setup_plan.build_setup_plan(home=self.home, environ=self.env)
        without_plan = setup_plan.SetupStep(
            setup_plan.DATA_DIRECTORIES_STEP,
            refusal=setup_data_dirs.DATA_DIR_WRITABLE)
        self.assertEqual(
            plan.digest,
            setup_plan._combined_digest((without_plan,) + plan.steps[1:]))

        code, out, _ = self._run(data_plan)
        self.assertEqual(code, 1)
        self.assertIn('entry=config', out.splitlines()[0])
        self.assertEqual(out.splitlines()[-1], 'plan_digest=' + plan.digest)
        code, out, _ = self._run(data_plan, as_json=True)
        self.assertEqual(json.loads(out)['digest'], plan.digest)

        self.assertEqual(
            setup_cli._step_json(without_plan),
            {'name': 'data_directories', 'state': 'refused',
             'refusal': 'DATA_DIR_WRITABLE'})
        self.assertIsNone(setup_cli._refused_entry(without_plan))


if __name__ == '__main__':
    unittest.main()
