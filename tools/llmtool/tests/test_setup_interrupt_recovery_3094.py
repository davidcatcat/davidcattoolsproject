"""Recovery of an interrupted ``llmtool setup --apply`` (issue #3094).

A setup apply stopped part way is completed by running ``setup --plan`` and
``setup --apply`` again.  Three stop points are covered:

1. inside the user-config step, after some but not all of its files
   (``user_config_apply._write_plan`` stopped at its second write);
2. between the user-config step and the project registration step
   (``setup_cli._apply_step`` reaches the registration commit, which stops);
3. while a child process holds the per-user lock
   (``project_registry_lock.acquire_registry_lock``) inside the user-config
   step; the child is killed.

Each stop is made by an injected failure or by killing a child process at a
point the child reports through a pipe; no test waits on a time margin.  In
each case the new plan shows only what is left (files already written show
as ``keep``), the old combined digest is refused by
``setup_cli._apply_confirmed_plan`` with ``SETUP_CLI_PLAN_DIGEST_MISMATCH``
and writes nothing, and the apply with the new digest ends byte for byte in
the state of an uninterrupted run.

Every test uses a temporary home and synthetic inputs.  Readiness is fixed
(``doctor.readiness`` patched), no program is started (``subprocess.Popen``
patched), and the registration plan and commit
(``project_register_plan.build_register_plan`` and
``project_register_commit.commit_register_plan``) are synthetic stand-ins,
because the real registration plan reads a Git repository.  The stand-in
commit takes the real per-user lock and writes through the real
``project_atomic_write.write_project_file``.
"""

import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import signal
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from llmtool import (cli, doctor, project_atomic_write, project_register_commit,
                     project_register_plan, project_registry_lock, setup_cli,
                     setup_plan, user_config_plan)

READY = doctor.Readiness((), False, 'ready')
PROJECT_KEY = 'alpha'
REGISTRY_FILE = 'registry.json'
LOCK_FILE = project_registry_lock.REGISTRY_LOCK_NAME
POLICY = user_config_plan.POLICY_FILE
ROUTES = user_config_plan.ROUTES_FILE
SINGLE_AI = user_config_plan.SINGLE_AI_MODE_FILE
APPLIED_LINES = [
    'step=data_directories result=applied',
    'step=user_config result=applied',
    'step=project_register result=applied',
]


class Interrupted(BaseException):
    """Stands for a process stop; no handler in the setup code catches it."""


def _user_config_bytes():
    # Synthetic input: three planned files (policy, routes, single-AI mode).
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
        'single_ai_mode': True,
    }).encode('utf-8')


def _fake_build_register_plan(key, config_path, *, home, **_seams):
    """Synthetic registration plan: its digest covers the key and config."""
    raw = Path(config_path).read_bytes()
    digest = hashlib.sha256(key.encode('ascii') + b'\x00' + raw).hexdigest()
    return SimpleNamespace(project_id=key, plan_digest=digest)


def _fake_commit_register_plan(plan, confirmed_digest, config_path, *, home):
    """Synthetic registration commit under the real lock and atomic writer."""
    if confirmed_digest != plan.plan_digest:
        raise project_register_commit.RegisterCommitError(
            project_register_commit.PROJECT_INPUT_REQUIRED)
    directory = Path(home) / '.config' / 'llmtool'
    raw = json.dumps({'projects': [plan.project_id]},
                     sort_keys=True).encode('ascii')
    with project_registry_lock.acquire_registry_lock(directory):
        project_atomic_write.write_project_file(directory / REGISTRY_FILE, raw)


def _snapshot(root):
    """Every entry below ``root``: kind, mode and, for a file, its bytes."""
    result = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(dirnames) + sorted(filenames):
            path = Path(dirpath) / name
            info = path.lstat()
            relative = str(path.relative_to(root))
            if stat.S_ISREG(info.st_mode):
                result[relative] = ('file', stat.S_IMODE(info.st_mode),
                                    path.read_bytes())
            else:
                result[relative] = (stat.S_IFMT(info.st_mode),
                                    stat.S_IMODE(info.st_mode))
    return result


class SetupInterruptRecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.home = self.base / 'home'
        self.home.mkdir(mode=0o755)
        self.config_dir = self.home / '.config' / 'llmtool'
        self.env = {'PATH': str(self.base / 'bin')}
        self.user_bytes = _user_config_bytes()
        self.user_file = self.base / 'user-config.json'
        self.user_file.write_bytes(self.user_bytes)
        self.project_file = self.base / 'project.json'
        self.project_file.write_bytes(b'{"synthetic": true}\n')
        self.step_argv = [
            '--user-config', str(self.user_file),
            '--project', PROJECT_KEY,
            '--project-config', str(self.project_file),
        ]
        # The uninterrupted run, in this same home, is the reference state.
        digest = self._plan()['digest']
        code, out, err = self._run(['--apply', '--plan-digest', digest])
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip().splitlines(), APPLIED_LINES)
        self.reference = _snapshot(self.home)
        self.assertEqual(
            sorted(name for name in self.reference
                   if name.startswith('.config/llmtool/')),
            sorted('.config/llmtool/' + name for name in
                   (LOCK_FILE, POLICY, ROUTES, SINGLE_AI, REGISTRY_FILE)))
        shutil.rmtree(self.home)
        self.home.mkdir(mode=0o755)

    # -- helpers ---------------------------------------------------------------

    def _run(self, argv, *extra_patches):
        args = cli.parser_for_cli().parse_args(
            ['setup', *argv, *self.step_argv])
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(
                patch.object(doctor, 'readiness', return_value=READY))
            popen = stack.enter_context(patch('subprocess.Popen'))
            stack.enter_context(patch.object(
                project_register_plan, 'build_register_plan',
                side_effect=_fake_build_register_plan))
            stack.enter_context(patch.object(
                project_register_commit, 'commit_register_plan',
                side_effect=_fake_commit_register_plan))
            for extra in extra_patches:
                stack.enter_context(extra)
            stack.enter_context(contextlib.redirect_stdout(stdout))
            stack.enter_context(contextlib.redirect_stderr(stderr))
            code = setup_cli.run_setup(args, env=self.env, home=self.home)
            popen.assert_not_called()
        return code, stdout.getvalue(), stderr.getvalue()

    def _plan(self):
        code, out, err = self._run(['--plan', '--json'])
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertTrue(payload['appliable'])
        return payload

    def _step_plans(self):
        """The user-config file actions and the registration step state."""
        with patch.object(doctor, 'readiness', return_value=READY), \
                patch.object(project_register_plan, 'build_register_plan',
                             side_effect=_fake_build_register_plan):
            plan = setup_plan.build_setup_plan(
                home=str(self.home), environ=self.env,
                user_config=self.user_bytes,
                registration=setup_plan.Registration(
                    PROJECT_KEY, str(self.project_file)))
        _data_step, user_step, register_step = plan.steps
        self.assertEqual(user_step.state, setup_plan.PLANNED)
        return ({item.name: item.action for item in user_step.plan.files},
                register_step.state)

    def _config_names(self):
        return sorted(path.name for path in self.config_dir.iterdir())

    def _recover(self, old_digest, expected_actions):
        """New plan shows what is left; old digest refused; new one converges."""
        actions, register_state = self._step_plans()
        self.assertEqual(actions, expected_actions)
        self.assertEqual(register_state, setup_plan.PLANNED)
        new_digest = self._plan()['digest']
        self.assertNotEqual(new_digest, old_digest)

        before = _snapshot(self.home)
        code, out, err = self._run(['--apply', '--plan-digest', old_digest])
        self.assertEqual(code, 1)
        self.assertEqual(out, '')
        self.assertEqual(
            err.strip(),
            'llmtool: ' + setup_cli.SETUP_CLI_PLAN_DIGEST_MISMATCH)
        self.assertEqual(_snapshot(self.home), before)

        code, out, err = self._run(['--apply', '--plan-digest', new_digest])
        self.assertEqual(code, 0, err)
        self.assertEqual(err, '')
        self.assertEqual(out.strip().splitlines(), APPLIED_LINES)
        self.assertEqual(_snapshot(self.home), self.reference)

    def _stop_at_second_write(self, on_stop):
        """Patch the atomic writer to call ``on_stop`` at its second write."""
        real_write = project_atomic_write.write_project_file
        names = []

        def stopping_write(path, raw):
            names.append(Path(path).name)
            if len(names) == 2:
                on_stop()
            return real_write(path, raw)

        return names, patch.object(
            project_atomic_write, 'write_project_file', stopping_write)

    # -- stop points -------------------------------------------------------------

    def test_stop_after_some_user_config_files_converges(self):
        old_digest = self._plan()['digest']

        def stop():
            raise Interrupted()

        names, stopping = self._stop_at_second_write(stop)
        with self.assertRaises(Interrupted):
            self._run(['--apply', '--plan-digest', old_digest], stopping)
        self.assertEqual(names, [POLICY, ROUTES])
        self.assertEqual(self._config_names(), sorted([LOCK_FILE, POLICY]))

        self._recover(old_digest, {
            POLICY: 'keep', ROUTES: 'create', SINGLE_AI: 'create'})

    def test_stop_between_user_config_and_registration_converges(self):
        old_digest = self._plan()['digest']

        stopping = patch.object(project_register_commit, 'commit_register_plan',
                                side_effect=Interrupted())
        with self.assertRaises(Interrupted):
            self._run(['--apply', '--plan-digest', old_digest], stopping)
        self.assertEqual(self._config_names(),
                         sorted([LOCK_FILE, POLICY, ROUTES, SINGLE_AI]))

        self._recover(old_digest, {
            POLICY: 'keep', ROUTES: 'keep', SINGLE_AI: 'keep'})

    @unittest.skipUnless(hasattr(os, 'fork'), 'needs os.fork')
    def test_holder_killed_while_holding_the_lock_converges(self):
        old_digest = self._plan()['digest']
        ready_read, ready_write = os.pipe()
        hold_read, hold_write = os.pipe()
        pid = os.fork()
        if pid == 0:  # pragma: no cover - child process, ended by SIGKILL
            try:
                os.close(ready_read)
                os.close(hold_write)

                def hold():
                    # The first file is written and the lock is held: report
                    # it, then block until the parent kills this process.
                    os.write(ready_write, b'H')
                    os.read(hold_read, 1)

                _names, holding = self._stop_at_second_write(hold)
                self._run(['--apply', '--plan-digest', old_digest], holding)
            finally:
                os._exit(1)

        os.close(ready_write)
        os.close(hold_read)
        try:
            self.assertEqual(os.read(ready_read, 1), b'H')
            # The child holds the per-user lock at the stop point.
            with self.assertRaises(project_registry_lock.RegistryLockError):
                project_registry_lock.acquire_registry_lock(
                    self.config_dir, timeout=0)
        finally:
            os.kill(pid, signal.SIGKILL)
            _pid, status = os.waitpid(pid, 0)
            os.close(ready_read)
            os.close(hold_write)
        self.assertTrue(os.WIFSIGNALED(status))
        self.assertEqual(os.WTERMSIG(status), signal.SIGKILL)
        self.assertEqual(self._config_names(), sorted([LOCK_FILE, POLICY]))

        self._recover(old_digest, {
            POLICY: 'keep', ROUTES: 'create', SINGLE_AI: 'create'})


if __name__ == '__main__':
    unittest.main()
