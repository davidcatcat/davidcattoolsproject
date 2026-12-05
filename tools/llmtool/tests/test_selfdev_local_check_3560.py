"""Tests for llmtool.selfdev_local_check (#3560 S2, first part).

Every repository here is a temporary one built by the test. No network is
used. The runner is the real bounded local runner where a process outcome is
the point (success, failure, timeout) and a recording stand-in elsewhere.
"""

import fcntl
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from llmtool import local_check_runner
from llmtool import selfdev_local_check as slc

_GIT_PATH = os.pathsep.join(('/usr/bin', '/bin', '/usr/sbin', '/sbin'))

# Names a parent process commonly holds and a check must never receive.
_PARENT_ONLY_NAMES = (
    'GH_TOKEN',
    'GITHUB_TOKEN',
    'ANTHROPIC_API_KEY',
    'OPENAI_API_KEY',
    'AWS_SECRET_ACCESS_KEY',
    'GW_AGENT_API_KEY',
    'SSH_AUTH_SOCK',
    'XDG_CONFIG_HOME',
)
_PARENT_MARKER = 'parent-only-value'


def _outcome(status=local_check_runner.STATUS_EXITED, exit_code=0):
    digest = local_check_runner.StreamDigest(
        sha256='0' * 64, bytes_seen=0, bytes_read=0, bytes_truncated=0)
    return local_check_runner.LocalCheckResult(
        status=status, exit_code=exit_code, duration_seconds=0.0,
        stdout=digest, stderr=digest)


class _Recorder:
    """A runner stand-in that records what it was given and what it saw."""

    def __init__(self, action=None):
        self.calls = []
        self.seen = {}
        self._action = action

    def __call__(self, argv, cwd, timeout_seconds, max_output_bytes, env):
        self.calls.append((argv, cwd, timeout_seconds, max_output_bytes, dict(env)))
        files = {}
        for directory, names, filenames in os.walk(cwd):
            for name in filenames + [n for n in names
                                     if os.path.islink(os.path.join(directory, n))]:
                path = os.path.join(directory, name)
                relative = os.path.relpath(path, cwd)
                info = os.lstat(path)
                if stat.S_ISLNK(info.st_mode):
                    files[relative] = ('link', os.readlink(path))
                else:
                    files[relative] = (
                        'exec' if info.st_mode & 0o100 else 'file', Path(path).read_bytes())
        self.seen = {
            'files': files,
            'home_is_dir': os.path.isdir(env.get('HOME', '')),
            'tmp_is_dir': os.path.isdir(env.get('TMPDIR', '')),
        }
        if self._action is not None:
            return self._action(cwd)
        return _outcome()


class SelfdevLocalCheckTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='llmtool-selfdev-test-')
        self.addCleanup(self._tmp.cleanup)
        root = Path(os.path.realpath(self._tmp.name))
        self.repo = root / 'repo'
        self.temp_parent = root / 'temp-parent'
        self.git_home = root / 'git-home'
        for directory in (self.repo, self.temp_parent, self.git_home):
            directory.mkdir()
        self._git('init', '--quiet')
        (self.repo / 'a.txt').write_bytes(b'alpha\n')
        (self.repo / 'dir').mkdir()
        (self.repo / 'dir' / 'run.py').write_bytes(b'print(1)\n')
        os.chmod(self.repo / 'dir' / 'run.py', 0o755)
        os.symlink('a.txt', self.repo / 'link')
        (self.repo / '.gitignore').write_bytes(b'ignored.txt\n')
        self._git('add', '-A')
        self._git('commit', '--quiet', '-m', 'first')
        self.commit = self._git('rev-parse', 'HEAD').strip()
        (self.repo / 'ignored.txt').write_bytes(b'not part of any commit\n')

    def _git(self, *arguments):
        environment = {
            'PATH': _GIT_PATH,
            'HOME': str(self.git_home),
            'GIT_CONFIG_GLOBAL': os.devnull,
            'GIT_CONFIG_NOSYSTEM': '1',
            'GIT_AUTHOR_NAME': 'Test',
            'GIT_AUTHOR_EMAIL': 'test@example.invalid',
            'GIT_COMMITTER_NAME': 'Test',
            'GIT_COMMITTER_EMAIL': 'test@example.invalid',
        }
        done = subprocess.run(
            ('git', '-C', str(self.repo)) + arguments, env=environment,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            check=True)
        return done.stdout.decode('utf-8')

    def _run(self, **changes):
        arguments = {
            'repository': str(self.repo),
            'commit': self.commit,
            'argv': [sys.executable, '-c', 'pass'],
            'timeout_seconds': 30,
            'max_output_bytes': 4096,
            'temp_parent': str(self.temp_parent),
        }
        arguments.update(changes)
        repository = arguments.pop('repository')
        commit = arguments.pop('commit')
        argv = arguments.pop('argv')
        return slc.run_selfdev_local_check(repository, commit, argv, **arguments)

    def _assert_refused(self, code, **changes):
        with self.assertRaises(slc.SelfdevLocalCheckError) as raised:
            self._run(**changes)
        self.assertEqual(raised.exception.code, code)
        self.assertEqual(str(raised.exception), code)
        self.assertIsNone(raised.exception.__cause__)
        self._assert_nothing_left()

    def _assert_nothing_left(self):
        self.assertEqual(os.listdir(self.temp_parent), [])

    # -- refusals before anything is created --------------------------------

    def test_commit_and_tree_refusals_create_nothing(self):
        self._git('tag', '-a', 'v1', '-m', 'tag')
        tag_object = self._git('rev-parse', 'refs/tags/v1').strip()
        self.assertNotEqual(tag_object, self.commit)
        recorder = _Recorder()
        self._assert_refused(slc.SELFDEV_LOCAL_COMMIT_MISMATCH,
                             commit=tag_object, runner=recorder)
        self._assert_refused(slc.SELFDEV_LOCAL_COMMIT_UNRESOLVED,
                             commit='f' * len(self.commit), runner=recorder)
        (self.repo / 'a.txt').write_bytes(b'changed\n')
        self._assert_refused(slc.SELFDEV_LOCAL_TREE_DIRTY, runner=recorder)
        self._git('checkout', '--quiet', '--', 'a.txt')
        (self.repo / 'new.txt').write_bytes(b'untracked\n')
        self._assert_refused(slc.SELFDEV_LOCAL_TREE_DIRTY, runner=recorder)
        self.assertEqual(recorder.calls, [])

    def test_repository_that_is_not_a_work_tree_top_level_refuses(self):
        recorder = _Recorder()
        self._assert_refused(slc.SELFDEV_LOCAL_REPOSITORY_INVALID,
                             repository=str(self.repo / 'dir'), runner=recorder)
        self._assert_refused(slc.SELFDEV_LOCAL_REPOSITORY_INVALID,
                             repository=str(self.git_home), runner=recorder)
        self._assert_refused(slc.SELFDEV_LOCAL_REPOSITORY_INVALID,
                             repository=str(self.repo / 'missing'), runner=recorder)
        self.assertEqual(recorder.calls, [])

    def test_malformed_inputs_refuse_with_the_input_code(self):
        cases = {
            'repository not text': {'repository': 7},
            'repository bytes': {'repository': b'/tmp'},
            'repository empty': {'repository': ''},
            'repository relative': {'repository': 'repo'},
            'repository with NUL': {'repository': '/tmp/a\x00b'},
            'commit not text': {'commit': 7},
            'commit short': {'commit': self.commit[:12]},
            'commit upper case': {'commit': self.commit.upper()},
            'commit a branch name': {'commit': 'HEAD'},
            'commit with trailing newline': {'commit': self.commit + '\n'},
            'argv not a sequence': {'argv': 'true'},
            'argv empty': {'argv': []},
            'argv item not text': {'argv': [sys.executable, 7]},
            'argv item empty': {'argv': ['']},
            'timeout a boolean': {'timeout_seconds': True},
            'timeout zero': {'timeout_seconds': 0},
            'timeout negative': {'timeout_seconds': -1},
            'timeout not a number': {'timeout_seconds': '30'},
            'timeout not finite': {'timeout_seconds': float('nan')},
            'timeout over the runner limit': {
                'timeout_seconds': local_check_runner.MAX_TIMEOUT_SECONDS + 1},
            'output bound a boolean': {'max_output_bytes': True},
            'output bound negative': {'max_output_bytes': -1},
            'output bound over the runner limit': {
                'max_output_bytes': local_check_runner.MAX_OUTPUT_BYTES + 1},
            'environment not a mapping': {'env': [('LANG', 'C')]},
            'environment name not text': {'env': {7: 'x'}},
            'environment value not text': {'env': {'LANG': 7}},
            'environment name with equals': {'env': {'LANG=C': 'x'}},
            'runner not callable': {'runner': 'run'},
            'temp parent not text': {'temp_parent': 7},
            'temp parent relative': {'temp_parent': 'tmp'},
        }
        for label, changes in cases.items():
            with self.subTest(case=label):
                if 'runner' not in changes:
                    changes = dict(changes, runner=_Recorder())
                self._assert_refused(slc.SELFDEV_LOCAL_INPUT_INVALID, **changes)

    def test_names_off_the_allowlist_refuse(self):
        for name in ('PATH', 'HOME', 'TMPDIR', 'PYTHONPATH', 'LD_PRELOAD') + _PARENT_ONLY_NAMES:
            with self.subTest(name=name):
                recorder = _Recorder()
                self._assert_refused(slc.SELFDEV_LOCAL_ENV_NOT_ALLOWED,
                                     env={name: 'x'}, runner=recorder)
                self.assertEqual(recorder.calls, [])

    def test_temporary_place_inside_the_repository_or_a_worktree_refuses(self):
        inside = self.repo / 'dir'
        recorder = _Recorder()
        self._assert_refused(slc.SELFDEV_LOCAL_TEMP_PLACE_INVALID,
                             temp_parent=str(inside), runner=recorder)
        linked = Path(os.path.realpath(self._tmp.name)) / 'linked'
        self._git('worktree', 'add', '--quiet', '--detach', str(linked), self.commit)
        before = sorted(os.listdir(linked))
        with self.assertRaises(slc.SelfdevLocalCheckError) as raised:
            self._run(temp_parent=str(linked), runner=recorder)
        self.assertEqual(raised.exception.code, slc.SELFDEV_LOCAL_TEMP_PLACE_INVALID)
        self.assertEqual(sorted(os.listdir(linked)), before)
        self._assert_refused(slc.SELFDEV_LOCAL_TEMP_PLACE_INVALID,
                             temp_parent=str(self.repo / 'missing'), runner=recorder)
        self.assertEqual(recorder.calls, [])

    # -- the environment and the exported tree ------------------------------

    def test_environment_is_the_allowlist_only_with_a_temporary_home(self):
        recorder = _Recorder()
        parent = {name: _PARENT_MARKER for name in _PARENT_ONLY_NAMES}
        parent['PYTHONPATH'] = _PARENT_MARKER
        with mock.patch.dict(os.environ, parent):
            self._run(runner=recorder, env={'LANG': 'C', 'TZ': 'UTC'})
        (_argv, cwd, _timeout, _bound, env), = recorder.calls
        self.assertEqual(set(env), {'LANG', 'TZ', 'PATH', 'HOME', 'TMPDIR'})
        self.assertEqual((env['LANG'], env['TZ']), ('C', 'UTC'))
        self.assertNotIn(_PARENT_MARKER, env.values())
        self.assertNotEqual(env['HOME'], os.environ.get('HOME'))
        base = os.path.dirname(cwd)
        self.assertEqual(os.path.dirname(base), str(self.temp_parent))
        self.assertEqual(os.path.dirname(env['HOME']), base)
        self.assertEqual(os.path.dirname(env['TMPDIR']), base)
        self.assertTrue(recorder.seen['home_is_dir'])
        self.assertTrue(recorder.seen['tmp_is_dir'])
        self._assert_nothing_left()

    def test_the_check_sees_exactly_the_tree_of_the_commit(self):
        recorder = _Recorder()
        result = self._run(runner=recorder)
        self.assertEqual(recorder.seen['files'], {
            '.gitignore': ('file', b'ignored.txt\n'),
            'a.txt': ('file', b'alpha\n'),
            os.path.join('dir', 'run.py'): ('exec', b'print(1)\n'),
            'link': ('link', 'a.txt'),
        })
        (_argv, cwd, _timeout, _bound, _env), = recorder.calls
        self.assertFalse(cwd.startswith(str(self.repo) + os.sep))
        self.assertEqual(result.backend, 'local')
        self.assertEqual(result.commit, self.commit)
        self.assertTrue(result.passed)
        self._assert_nothing_left()

    def test_an_older_commit_is_exported_not_the_checked_out_one(self):
        (self.repo / 'a.txt').write_bytes(b'second\n')
        self._git('commit', '--quiet', '-am', 'second')
        recorder = _Recorder()
        result = self._run(runner=recorder)
        self.assertEqual(recorder.seen['files']['a.txt'], ('file', b'alpha\n'))
        self.assertEqual(result.commit, self.commit)

    def test_an_export_that_differs_from_the_tree_refuses(self):
        (self.repo / 'skip.txt').write_bytes(b'left out of archives\n')
        (self.repo / '.gitattributes').write_bytes(b'skip.txt export-ignore\n')
        self._git('add', '-A')
        self._git('commit', '--quiet', '-m', 'attributes')
        recorder = _Recorder()
        self._assert_refused(slc.SELFDEV_LOCAL_EXPORT_FAILED,
                             commit=self._git('rev-parse', 'HEAD').strip(), runner=recorder)
        self.assertEqual(recorder.calls, [])

    # -- outcomes and cleanup on every exit path ----------------------------

    def test_success_failure_and_timeout_are_results_and_leave_nothing(self):
        passed = self._run(argv=[sys.executable, '-c', 'import os; os.stat("a.txt")'])
        self.assertTrue(passed.passed)
        self.assertEqual(passed.outcome.exit_code, 0)
        self._assert_nothing_left()

        failed = self._run(argv=[sys.executable, '-c', 'raise SystemExit(3)'])
        self.assertFalse(failed.passed)
        self.assertEqual(failed.outcome.status, local_check_runner.STATUS_EXITED)
        self.assertEqual(failed.outcome.exit_code, 3)
        self.assertEqual((failed.backend, failed.commit), ('local', self.commit))
        self._assert_nothing_left()

        timed_out = self._run(
            argv=[sys.executable, '-c', 'import time; time.sleep(60)'], timeout_seconds=1)
        self.assertFalse(timed_out.passed)
        self.assertEqual(timed_out.outcome.status, local_check_runner.STATUS_TIMEOUT)
        self._assert_nothing_left()

    def test_a_check_that_leaves_read_only_files_is_still_removed(self):
        script = ('import os; os.mkdir("locked"); open("locked/f", "w").close(); '
                  'os.chmod("locked", 0o500)')
        result = self._run(argv=[sys.executable, '-c', script])
        self.assertTrue(result.passed)
        self._assert_nothing_left()

    def test_runner_errors_refuse_and_leave_nothing(self):
        def raises(_cwd):
            raise RuntimeError('boom')

        def refuses(_cwd):
            raise local_check_runner.LocalCheckError(
                local_check_runner.LOCAL_CHECK_SPAWN_FAILED)

        self._assert_refused(slc.SELFDEV_LOCAL_RUNNER_FAILED, runner=_Recorder(raises))
        self._assert_refused(slc.SELFDEV_LOCAL_RUNNER_REFUSED, runner=_Recorder(refuses))
        self._assert_refused(slc.SELFDEV_LOCAL_RUNNER_FAILED,
                             runner=_Recorder(lambda _cwd: 'not a result'))
        self._assert_refused(slc.SELFDEV_LOCAL_RUNNER_REFUSED,
                             argv=[str(self.repo / 'no-such-program')])

    def test_an_error_while_preparing_refuses_and_leaves_nothing(self):
        recorder = _Recorder()
        with mock.patch.object(slc, '_unpack_archive', side_effect=RuntimeError('boom')):
            self._assert_refused(slc.SELFDEV_LOCAL_INTERNAL, runner=recorder)
        with mock.patch.object(slc, '_checked_inputs', side_effect=KeyError('boom')):
            self._assert_refused(slc.SELFDEV_LOCAL_INTERNAL, runner=recorder)
        self.assertEqual(recorder.calls, [])
        # The limit is free again after a refusal inside a run.
        self.assertTrue(self._run(runner=recorder).passed)

    # -- one run at a time ----------------------------------------------------

    def test_a_second_run_while_one_is_active_refuses(self):
        inner = {}

        def second_run(_cwd):
            try:
                self._run(runner=_Recorder())
            except slc.SelfdevLocalCheckError as refusal:
                inner['code'] = refusal.code
            inner['entries'] = len(os.listdir(self.temp_parent))
            return _outcome()

        self.assertTrue(self._run(runner=_Recorder(second_run)).passed)
        self.assertEqual(inner, {'code': slc.SELFDEV_LOCAL_BUSY, 'entries': 1})
        self._assert_nothing_left()

    def test_a_run_held_by_another_process_lock_refuses(self):
        descriptor = os.open(str(self.temp_parent), os.O_RDONLY)
        self.addCleanup(os.close, descriptor)
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        recorder = _Recorder()
        self._assert_refused(slc.SELFDEV_LOCAL_BUSY, runner=recorder)
        self.assertEqual(recorder.calls, [])
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        self.assertTrue(self._run(runner=recorder).passed)

    # -- what the module says about itself ----------------------------------

    def test_module_text_states_the_limit_of_the_protection(self):
        text = ' '.join(slc.__doc__.split())
        self.assertIn('are not a security sandbox', text)
        self.assertIn('same-user code may still read every file that user can read', text)

    def test_every_refusal_code_is_fixed_and_upper_case(self):
        for name in slc.__all__:
            if name.startswith('SELFDEV_LOCAL_'):
                self.assertEqual(getattr(slc, name), name)
        self.assertEqual(slc.SelfdevLocalCheckError('anything else').code,
                         slc.SELFDEV_LOCAL_INTERNAL)


if __name__ == '__main__':
    unittest.main()
