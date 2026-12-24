"""#4950: one remote Developer run whose directory holds a practice repository.

No network and no real SSH. Directory calls run the real host program of
remote_run_dir as a local process on small temporary repositories. A stand-in
for the host's runner does the Developer's work in the run directory.
"""

import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_remote_developer_run_3718 as run_tests
import test_remote_run_dir_3718 as directory_tests
import test_remote_run_practice_4950 as practice_tests
import test_remote_run_test_request_4199 as channel_tests
from llmtool import place_run
from llmtool import remote_developer_run as rdr
from llmtool import remote_run_dir as rrd
from llmtool import remote_run_process as rrp
from llmtool import remote_sandbox_evidence as rse
from llmtool import test_request_record
from llmtool import test_request_run
from llmtool.developer_routes.base import RouteError

_git = directory_tests._git
GIT_METADATA = 'REMOTE_RESULT_PATH_GIT_METADATA'
CLI = '/usr/local/bin/claude'
FINISHED = b'LLMTOOL_RUN_V1:STARTED\nB boot-1\nS\nO 3\nok\nX 0\n'
STOPPED = b'LLMTOOL_RUN_V1:STARTED\nB boot-1\nS\nT 1 0 -\n'
WRITE_PATHS = ('a.txt', 'dir/b.txt', 'saved.txt')
# A listed test that shows which files its fresh directory holds.
SHOW = {'cwd': '.', 'argv': [sys.executable, '-c', (
    'import os; print(open("a.txt").read(), open("saved.txt").read(), '
    'os.path.lexists(".git"))')]}


@unittest.skipUnless(shutil.which('git'), 'git is required')
@unittest.skipIf(hasattr(os, 'geteuid') and os.geteuid() == 0,
                 'the host program refuses to run as root')
class PracticeRunTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        if not rrd._absolute(str(self.root)):
            self.skipTest('temporary path has characters the module refuses')
        self.repo = self.root / 'original'
        _git('init', '-q', self.repo)
        (self.repo / 'dir').mkdir()
        (self.repo / 'a.txt').write_bytes(b'alpha\n')
        (self.repo / 'dir' / 'b.txt').write_bytes(b'beta\n')
        _git('-C', self.repo, 'add', '-A')
        _git('-C', self.repo, '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
             '-c', 'commit.gpgsign=false', 'commit', '-q', '-m', 'one')
        self.sha = _git('-C', self.repo, 'rev-parse', 'HEAD')
        self.d6 = self.root / 'd6'
        _git('-C', self.repo, 'worktree', 'add', '-q', '-b', 'task', self.d6)
        self.base = self.root / 'runs'
        self.base.mkdir()
        self.dirs = practice_tests.LocalHost()
        self.launched = []
        locks = mock.patch.object(rdr, '_lock_dir', return_value=self.root / 'locks')
        locks.start()
        self.addCleanup(locks.stop)

    def entry(self):
        return {'host': 'build-host.example', 'user': 'runner', 'repo_path': str(self.repo),
                'executable': CLI, 'config_dirs': {'acct-alpha': '/srv/claude/alpha'},
                'base': str(self.base)}

    def directory(self):
        [directory] = self.base.glob('*/files')
        return directory

    def ops(self):
        return [words[0] for words in self.dirs.calls]

    def host(self, work, frames=FINISHED):
        """The host's runner: ``work`` happens in the run directory."""
        def transport(argv, script, _timeout):
            self.launched.append((tuple(argv), script))
            work(self.directory())
            return subprocess.CompletedProcess(argv, 0, frames, b'')
        return transport

    def run_fn(self, runner, _mapper):
        try:
            return runner([CLI, '-p', 'hi'], str(self.d6), {}, 60)
        except TimeoutError:
            raise RouteError('CLAUDE_TIMEOUT') from None

    def run_remote(self, transport, **options):
        return rdr.run_remote_developer(**{
            'host_entry': self.entry(), 'd6_root': self.d6, 'head_sha': self.sha, 'ref': 'task',
            'write_paths': WRITE_PATHS, 'account_name': 'acct-alpha', 'run_fn': self.run_fn,
            'timeout': 120, 'dir_transport': self.dirs, 'process_transport': transport,
            **options})

    def commit_one_leave_one(self, directory):
        (directory / 'a.txt').write_bytes(b'committed\n')
        (directory / 'saved.txt').write_bytes(b'committed too\n')
        _git('-C', directory, 'add', '-A')
        _git('-C', directory, 'commit', '-q', '-m', 'a state')
        (directory / 'dir' / 'b.txt').write_bytes(b'loose\n')

    def deeper(self, directory):
        _git('init', '-q', directory / 'dir')

    def assert_worktree(self, *changed):
        """The head and the branch are where they were; only files differ."""
        self.assertEqual(_git('-C', self.d6, 'rev-parse', 'HEAD', 'task'),
                         self.sha + '\n' + self.sha)
        self.assertEqual(_git('-C', self.d6, 'symbolic-ref', 'HEAD'), 'refs/heads/task')
        status = _git('-C', self.d6, 'status', '--porcelain', '-uall').splitlines()
        self.assertEqual({line.split()[-1] for line in status}, set(changed))

    def test_committed_and_uncommitted_changes_come_back_as_files(self):
        result = self.run_remote(self.host(self.commit_one_leave_one), practice=True)
        self.assertTrue(result['ok'], result)
        self.assertIs(result['practice_repository'], True)
        self.assertEqual(result['applied_paths'], WRITE_PATHS)
        self.assert_worktree(*WRITE_PATHS)
        self.assertEqual([(self.d6 / path).read_bytes() for path in WRITE_PATHS],
                         [b'committed\n', b'loose\n', b'committed too\n'])
        [(_, script)] = self.launched
        self.assertIn(repr(rse.SANDBOX_PRACTICE_PROBE_STEP), script)
        self.assertEqual([(words[0], words[-1] == 'practice') for words in self.dirs.calls],
                         [('prepare', True), ('collect', True), ('remove', False)])
        self.assertEqual(list(self.base.iterdir()), [])

    def test_a_committed_file_outside_the_write_list_and_a_deeper_git_are_refused(self):
        def outside(directory):
            (directory / 'other.txt').write_bytes(b'x\n')
            self.commit_one_leave_one(directory)

        for work, code in ((outside, 'REMOTE_RESULT_PATH_OUTSIDE_WRITE_PATHS'),
                           (self.deeper, GIT_METADATA)):
            with self.subTest(code=code):
                result = self.run_remote(self.host(work), practice=True)
                self.assertEqual((result['ok'], result['code']), (False, code))
                self.assertIs(result['practice_repository'], True)
                self.assert_worktree()

    def test_a_failed_creation_starts_nothing_and_is_not_tried_again(self):
        shim = self.root / 'shim'
        shim.mkdir()
        (shim / 'git').write_text(
            '#!/bin/sh\ncase " $* " in *" commit "*) exit 1;; esac\n'
            'exec "' + shutil.which('git') + '" "$@"\n', encoding='utf-8')
        os.chmod(shim / 'git', 0o755)
        self.dirs.extra['PATH'] = str(shim) + os.pathsep + os.environ['PATH']
        run_fn = mock.Mock()
        result = self.run_remote(self.host(self.fail), practice=True, run_fn=run_fn)
        self.assertEqual((result['ok'], result['code'], result['launch_state']),
                         (False, 'PRACTICE_FAILED', rdr.LAUNCH_STATE_NOT_LAUNCHED))
        self.assertNotIn('practice_repository', result)
        run_fn.assert_not_called()
        self.assertEqual(self.launched, [])
        self.assertEqual(self.ops(), ['prepare', 'remove'])
        self.assert_worktree()

    def test_a_stopped_run_is_counted_without_the_repository(self):
        result = self.run_remote(self.host(self.commit_one_leave_one, STOPPED), practice=True)
        self.assertEqual(result['code'], 'CLAUDE_TIMEOUT')
        self.assertIs(result['practice_repository'], True)
        self.assertEqual({name: result['stopped_run'][name]
                          for name in ('changed_files', 'changed_bytes')},
                         {'changed_files': 3, 'changed_bytes': 10 + 14 + 6})
        self.assertEqual(self.ops(), ['prepare', 'counts', 'remove'])
        self.assert_worktree()

    def request(self, directory, **options):
        place = {name: self.entry()[name] for name in ('user', 'host', 'repo_path', 'base')}
        return test_request_run.run_test_request(**{
            'head_sha': self.sha, 'run_place': place, 'test_place': place,
            'directory': str(directory), 'write_paths': WRITE_PATHS, 'test_commands': [SHOW],
            'timeout': 60, 'limit': 1000, 'dirs': rrd,
            'summarize': test_request_record.summarize_test_request,
            'run_transport': self.dirs, 'test_transport': self.dirs, **options})

    def test_a_test_request_during_the_run_gets_its_answer(self):
        def transport(argv, script, wait):
            self.commit_one_leave_one(self.directory())
            # The generated host's own request command and channel.
            program = (script.split("if __name__ == '__main__':")[0] + channel_tests._HOST +
                       'start()\nfinish(invoke())\n_remove_staging()\n')
            return rrp._start_anchored_transport(
                [sys.executable, *shlex.split(' '.join(argv[-4:]))], program, wait)

        def request_tests(*, directory, timeout):
            return self.request(directory, timeout=timeout, practice=True)

        result = self.run_remote(transport, practice=True, request_tests=request_tests)
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['result'][2], b'\x00committed\n committed too\n False\n')
        self.assertEqual([status for status, _ in result['test_requests']['results']], [0])
        # The run's directory, the fresh one of the tests, the run's again.
        self.assertEqual([(words[0], words[-1] == 'practice') for words in self.dirs.calls], [
            ('prepare', True), ('collect', True), ('prepare', False), ('tests', False),
            ('remove', False), ('collect', True), ('remove', False)])
        self.assert_worktree(*WRITE_PATHS)

    def test_a_test_request_refuses_every_other_git_entry(self):
        def during(directory):
            self.assertEqual(self.request(directory), (GIT_METADATA, None))
            self.assertEqual(self.request(directory, practice=1), ('ARGUMENT_INVALID', None))
            self.deeper(directory)
            self.assertEqual(self.request(directory, practice=True), (GIT_METADATA, None))

        result = self.run_remote(self.host(during), practice=True)
        self.assertEqual(result['code'], GIT_METADATA)
        self.assertEqual(self.ops(), ['prepare', 'collect', 'collect', 'collect', 'remove'])

    def test_without_the_option_the_words_to_the_host_are_as_before(self):
        def work(directory):
            (directory / 'a.txt').write_bytes(b'new\n')
            self.assertEqual(self.request(directory, write_paths=('a.txt',), test_commands=[
                {'argv': ['true'], 'cwd': '.'}])[0], {'exit_code': 0, 'excerpt': ''})

        limits = [str(rdr._DEFAULT_MAX_FILE_BYTES), str(rdr.DEFAULT_MAX_TOTAL_BYTES),
                  str(rdr.DEFAULT_MAX_ENTRIES)]
        run, nonce, tests, tests_nonce = (letter * 32 for letter in 'abcd')
        place = [str(self.base), f'{self.base}/llmtool-run-dir.{run}/files']
        commit = [str(self.repo), self.sha]
        fresh = f'{self.base}/llmtool-run-dir.{tests}/files'
        expected = [
            ['prepare', *place, *commit, 'task', nonce],
            ['collect', *place, *commit, *limits],
            ['prepare', str(self.base), fresh, *commit, self.sha, tests_nonce],
            ['tests', fresh],
            ['remove', str(self.base), fresh]]
        sent = []
        for frames, last in ((FINISHED, ['collect', *place, *commit, *limits]),
                             (STOPPED, ['counts', *place, *commit])):
            for option in ({}, {'practice': False}):
                with self.subTest(last=last[0], option=option):
                    self.dirs.calls, self.launched = [], []
                    with mock.patch.object(rrd, '_token', side_effect=[
                            run, nonce, tests, tests_nonce]):
                        result = self.run_remote(self.host(work, frames), **option)
                    self.assertEqual(result['ok'], frames is FINISHED, result)
                    self.assertNotIn('practice_repository', result)
                    # Without the seconds, which follow the clock in a request.
                    self.assertEqual([words[:1] + words[2:] for words in self.dirs.calls],
                                     [*expected, last, ['remove', *place]])
                    [(argv, script)] = self.launched
                    self.assertNotIn('practice', script)
                    payload = run_tests._decode_runner_payload(script)
                    payload.pop('timeout')
                    sent.append((argv, payload))
        self.assertEqual(sent, [sent[0]] * 4)
        self.assertEqual(set(sent[0][1]), {
            'executable', 'dir', 'args', 'max_stdout_bytes', 'max_stderr_bytes',
            'sandbox_executable', 'config_dir', 'launch_record_path', 'claude_stream'})

    def placed(self, run_remote=None, **option):
        executor = place_run.PreparedExecutor(
            host_entry=self.entry(), account_name='acct-alpha', run_fn=self.run_fn,
            dir_transport=self.dirs, process_transport=self.host(self.fail),
            run_remote=run_remote, **option)
        return place_run.run(place_run.RunRequest(
            role='claude-developer', route='claude', d6_root=self.d6, head_sha=self.sha,
            ref='task', write_paths=WRITE_PATHS,
            bounds=dict.fromkeys(place_run.BOUND_KEYS, 1000)), executor)

    def test_the_place_run_hands_the_option_on_only_when_it_is_on(self):
        for option, expected in (({}, {}), ({'practice': False}, {}),
                                 ({'practice': True}, {'practice': True})):
            with self.subTest(option=option):
                remote = mock.Mock(return_value={})
                self.placed(remote, **option)
                given = remote.call_args.kwargs
                self.assertEqual({name: given[name] for name in given if name == 'practice'},
                                 expected)

    def test_a_value_that_is_no_boolean_is_refused_before_any_connection(self):
        for value in (1, 0, None, 'practice'):
            with self.subTest(value=value):
                result = self.run_remote(self.host(self.fail), practice=value)
                self.assertEqual(result, {
                    'ok': False, 'code': rdr.REMOTE_ARGUMENT_INVALID, 'removal': None,
                    'removal_confirmed': True, 'launch_state': rdr.LAUNCH_STATE_NOT_LAUNCHED})
                self.assertEqual(self.placed(practice=value)['code'],
                                 rdr.REMOTE_ARGUMENT_INVALID)
        self.assertEqual((self.dirs.calls, self.launched), ([], []))


if __name__ == '__main__':
    unittest.main()
