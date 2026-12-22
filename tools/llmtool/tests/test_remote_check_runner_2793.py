"""#2793: one declared check at one exact commit on the user's own host.

No network and no real SSH: the injected transport runs the fixed host
programs as local processes on a temporary repository, as
test_remote_run_dir_3718.py does.
"""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from llmtool import local_check_runner, remote_check_runner as rcr, remote_run_dir as rrd

import test_remote_run_dir_3718 as directory

USER = directory.USER
HOST = directory.HOST
SHA = '0123456789abcdef0123456789abcdef01234567'
# Far more than any step needs; only a broken run ever reaches it.
PATIENCE = 120
# A command that starts a child in its group, names the child, and never ends.
WITH_CHILD = '''import os, subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(3600)"])
with open(sys.argv[1] + ".part", "w") as handle:
    handle.write(str(child.pid))
os.rename(sys.argv[1] + ".part", sys.argv[1])
time.sleep(3600)
'''


def _wait_until(condition):
    end = time.monotonic() + PATIENCE
    while not condition():
        if time.monotonic() > end:
            return False
        time.sleep(0.02)
    return True


def _running(pid):
    """False for no such process and for one that is dead but not yet reaped."""
    shown = subprocess.run(['ps', '-o', 'stat=', '-p', str(pid)], stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, check=False).stdout.decode().strip()
    return bool(shown) and not shown.startswith('Z')


class Host(directory.LocalHost):
    """The local host; ``on_run`` may take the place of the run call."""

    def __init__(self, on_run=None):
        super().__init__()
        self.on_run = on_run

    def __call__(self, argv, script, timeout):
        if self.on_run is not None and directory._words(argv)[0] == 'run':
            self.calls.append((list(argv), timeout))
            return self.on_run(argv, script)
        return super().__call__(argv, script, timeout)

    def execute(self, argv, script):
        return subprocess.run([sys.executable, *directory.FLAGS, *directory._words(argv)],
                              input=script.encode('utf-8'), stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=PATIENCE, check=False,
                              env=directory._env())


class _Case(unittest.TestCase):
    def assert_refused(self, code, **change):
        with self.assertRaises(rcr.RemoteCheckError) as caught:
            self.check(**change)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(caught.exception.args, (code,))
        self.assertIsNone(caught.exception.__context__)


@unittest.skipUnless(shutil.which('git'), 'git is required')
@unittest.skipIf(hasattr(os, 'geteuid') and os.geteuid() == 0,
                 'the host program refuses to run as root')
class HostTests(_Case):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        if not rrd._absolute(str(self.root)):
            self.skipTest('temporary path has characters the module refuses')
        self.repo = self.root / 'repo'
        directory._git('init', '-q', self.repo)
        (self.repo / 'a.txt').write_bytes(b'one\n')
        directory.HostProgramTests._commit(self.repo, 'one')
        self.sha = directory._git('-C', self.repo, 'rev-parse', 'HEAD')
        (self.repo / 'a.txt').write_bytes(b'two\n')
        directory.HostProgramTests._commit(self.repo, 'two')
        self.base = self.root / 'runs'
        self.base.mkdir()
        self.host = Host()

    def check(self, code='pass', *arguments, **change):
        values = dict(user=USER, host=HOST, repo_path=str(self.repo), sha=self.sha,
                      argv=[sys.executable, '-c', code, *arguments], timeout_seconds=3600,
                      max_output_bytes=1 << 20, base=str(self.base), transport=self.host)
        values.update(change)
        return rcr.run_remote_check(**values)

    def assert_gone(self):
        self.assertEqual(list(self.base.iterdir()), [])

    def test_exit_zero_at_the_exact_commit_with_digests_and_mode(self):
        result = self.check(
            'import sys; sys.stdout.write(open("a.txt").read()); sys.stderr.write("abcdef")',
            max_output_bytes=4)
        self.assertIs(type(result), local_check_runner.LocalCheckResult)
        self.assertEqual((result.status, result.exit_code, result.execution_mode),
                         ('EXITED', 0, 'remote'))
        self.assertGreaterEqual(result.duration_seconds, 0.0)
        self.assertEqual(result.stdout, local_check_runner.StreamDigest(
            hashlib.sha256(b'one\n').hexdigest(), 4, 4, 0))
        self.assertEqual(result.stderr, local_check_runner.StreamDigest(
            hashlib.sha256(b'abcd').hexdigest(), 6, 4, 2))
        self.assertEqual(self.host.ops(), ['prepare', 'run', 'remove'])
        self.assert_gone()

    def test_a_failed_test_is_a_result_and_the_directory_is_gone(self):
        # The read-only folder must not keep the private home from going away.
        result = self.check('import os, sys; os.makedirs(os.environ["HOME"] + "/a/b"); '
                            'os.chmod(os.environ["HOME"] + "/a", 0o500); sys.exit(7)')
        self.assertEqual((result.status, result.exit_code), ('EXITED', 7))
        self.assert_gone()

    def test_arguments_arrive_unchanged_and_not_in_the_ssh_argument_list(self):
        touched = self.root / 'touched'
        arguments = ['two words', "it's", '"quoted"', '$HOME', '$(touch %s)' % touched,
                     '; touch %s' % touched, '`id`', 'a\nb', '*', '\\', 'é']
        result = self.check(
            'import json, sys; sys.stdout.write(json.dumps(sys.argv[1:]))', *arguments)
        self.assertEqual(result.stdout.sha256,
                         hashlib.sha256(json.dumps(arguments).encode()).hexdigest())
        self.assertFalse(touched.exists())
        run = self.host.calls[1][0]
        self.assertEqual(run[:len(rrd._SSH_OPTIONS) + 1], ['ssh', *rrd._SSH_OPTIONS])
        words = directory._words(run)
        self.assertEqual(words[:2], ['run', str(self.base)])
        self.assertEqual(len(words), 3)

    def test_environment_of_the_command(self):
        seen = self.root / 'seen'
        result = self.check('''import json, os, stat, sys
places = {name: os.environ[name] for name in ("HOME", "TMPDIR")}
json.dump({"names": sorted(os.environ), "path": os.environ["PATH"], "places": places,
           "cwd": os.getcwd(), "stdin": sys.stdin.read(),
           "listed": [os.listdir(place) for place in places.values()],
           "modes": [stat.S_IMODE(os.stat(place).st_mode) for place in places.values()]},
          open(sys.argv[1], "w"))''', str(seen))
        self.assertEqual(result.exit_code, 0)
        facts = json.loads(seen.read_text())
        # Python and macOS may add a locale or encoding name of their own.
        self.assertEqual(set(facts['names']) - {'LC_CTYPE', '__CF_USER_TEXT_ENCODING'},
                         {'HOME', 'PATH', 'TMPDIR'})
        self.assertEqual(facts['path'], '/usr/bin:/bin:/usr/sbin:/sbin')
        self.assertEqual((facts['stdin'], facts['listed'], facts['modes']),
                         ('', [[], []], [0o700, 0o700]))
        self.assertNotEqual(facts['places']['HOME'], facts['places']['TMPDIR'])
        for place in facts['places'].values():
            self.assertTrue(place.startswith(str(self.base) + '/'))
            self.assertFalse(place.startswith(facts['cwd'] + '/'))
        self.assert_gone()

    def test_time_limit_ends_the_command(self):
        # The command would take an hour: only the limit can end it.
        result = self.check('import time; time.sleep(3600)', timeout_seconds=0.5)
        self.assertEqual((result.status, result.exit_code, result.execution_mode),
                         ('TIMEOUT', None, 'remote'))
        self.assertGreaterEqual(result.duration_seconds, 0.5)
        self.assertEqual(self.host.ops(), ['prepare', 'run', 'remove'])
        self.assert_gone()

    def test_time_limit_ends_the_child_process_too(self):
        # The limit is reached when the child exists, not after some seconds.
        named = self.root / 'child'
        clock = 'return time.monotonic()>=end\n\n\ndef supervise'

        def on_run(argv, script):
            self.assertEqual(script.count(clock), 1)
            return self.host.execute(argv, script.replace(
                clock, 'return os.path.exists(%r)\n\n\ndef supervise' % str(named)))
        self.host = Host(on_run)
        result = self.check(WITH_CHILD, str(named))
        self.assertEqual((result.status, result.exit_code), ('TIMEOUT', None))
        child = int(named.read_text())
        self.assertTrue(_wait_until(lambda: not _running(child)))
        self.assert_gone()

    def test_lost_connection_ends_the_command_and_removes_the_directory(self):
        named = self.root / 'child'

        def on_run(argv, script):
            process = subprocess.Popen(
                [sys.executable, *directory.FLAGS, *directory._words(argv)],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, env=directory._env())
            self.addCleanup(process.wait)
            process.stdin.write(script.encode('utf-8'))
            process.stdin.close()
            self.assertTrue(_wait_until(named.exists))
            return subprocess.CompletedProcess(argv, 255, b'', b'')
        self.host = Host(on_run)
        self.assert_refused(rcr.REMOTE_CHECK_HOST_UNREACHABLE,
                            argv=[sys.executable, '-c', WITH_CHILD, str(named)])
        child = int(named.read_text())
        self.assertTrue(_wait_until(lambda: not _running(child)))
        self.assertEqual(self.host.ops(), ['prepare', 'run', 'clean', 'remove'])
        self.assert_gone()

    def test_a_command_that_cannot_start_is_refused(self):
        self.assert_refused(rcr.REMOTE_CHECK_START_FAILED, argv=['./no-such-program'])
        self.assertEqual(self.host.ops(), ['prepare', 'run', 'clean', 'remove'])
        self.assert_gone()

    def test_unavailable_commit_is_refused_before_any_run(self):
        self.assert_refused(rcr.REMOTE_CHECK_COMMIT_UNAVAILABLE, sha=SHA)
        self.assertEqual(self.host.ops(), ['prepare', 'remove'])
        self.assert_gone()

    def test_broken_foreign_or_too_large_answers_are_refused(self):
        def changed(**change):
            def answer(raw):
                return json.dumps({**json.loads(raw), **change}).encode()
            return answer
        invalid = rcr.REMOTE_CHECK_ANSWER_INVALID
        cases = (
            (invalid, lambda raw: b'not json'),
            (invalid, lambda raw: b'[' * 4000),
            (invalid, changed(nonce='0' * 32)),
            (invalid, changed(commit=SHA)),
            (invalid, changed(extra=1)),
            (invalid, changed(exit_code=None)),
            (invalid, changed(state='TIMEOUT')),
            (invalid, changed(duration=float('nan'))),
            (invalid, changed(stdout={'sha256': '0' * 64, 'seen': 1, 'read': 2})),
            (rcr.REMOTE_CHECK_ANSWER_TOO_LARGE, lambda raw: raw + b' ' * 5000),
        )
        for index, (code, change) in enumerate(cases):
            with self.subTest(case=index):
                def on_run(argv, script, change=change):
                    return subprocess.CompletedProcess(
                        argv, 0, change(self.host.execute(argv, script).stdout), b'')
                self.host = Host(on_run)
                self.assert_refused(code)
                self.assertEqual(self.host.ops(), ['prepare', 'run', 'clean', 'remove'])
                self.assert_gone()

    def test_a_directory_that_stays_is_refused_although_the_check_passed(self):
        # The command puts a file beside its files, so remove refuses.
        self.assert_refused(rcr.REMOTE_CHECK_CLEANUP_FAILED,
                            argv=[sys.executable, '-c', 'open("../other", "w").close()'])
        self.assertEqual(self.host.ops(), ['prepare', 'run', 'remove'])


class OwnSideTests(_Case):
    def check(self, **change):
        values = dict(user=USER, host=HOST, repo_path='/srv/repo', sha=SHA, argv=['true'],
                      timeout_seconds=5, max_output_bytes=10, transport=self.transport)
        values.update(change)
        return rcr.run_remote_check(**values)

    def test_no_connection_is_refused_without_a_second_try(self):
        for failure in (OSError(HOST), subprocess.TimeoutExpired(['ssh', HOST], 1), (255, b'')):
            with self.subTest(failure=type(failure).__name__):
                self.transport = directory.Scripted(lambda words, failure=failure: failure)
                self.assert_refused(rcr.REMOTE_CHECK_HOST_UNREACHABLE)
                self.assertEqual(self.transport.ops(), ['prepare', 'remove'])

    def test_a_failed_prepare_that_left_its_directory_says_so(self):
        self.transport = directory.Scripted(lambda words: (0, json.dumps(
            {'ok': False, 'code': 'PREPARE_FAILED' if words[0] == 'prepare'
             else 'REMOVE_FAILED'}).encode()))
        self.assert_refused(rcr.REMOTE_CHECK_CLEANUP_FAILED)

    def test_wrong_input_is_refused_before_any_call(self):
        self.transport = directory.Scripted(lambda words: AssertionError('called'))
        for change in (dict(user='a b'), dict(host='-oProxyCommand=x'), dict(repo_path='repo'),
                       dict(base='/tmp/../x'), dict(sha=SHA[:12]), dict(sha=None),
                       dict(argv=[]), dict(argv='true'), dict(argv=['a\x00b']),
                       dict(argv=['\ud800']), dict(argv=['x' * (rcr.MAX_COMMAND_BYTES + 1)]),
                       dict(timeout_seconds=0), dict(max_output_bytes=-1)):
            with self.subTest(change=sorted(change)):
                self.assert_refused(rcr.REMOTE_CHECK_INPUT_INVALID, **change)
        self.assertEqual(self.transport.calls, [])


if __name__ == '__main__':
    unittest.main()
