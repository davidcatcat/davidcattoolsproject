"""#5117: the one way to run a local check of a user's project contained.

Made-up boundary modules play macOS and Linux on every system; their words
start a small shell script that marks the command as contained and then runs
it. The three system calls that find the programs of a check on macOS are made
up there too. The last classes run real checks where this system can contain
them. All folders are made up, in a temporary place; nothing uses the internet.
"""

import ctypes
import itertools
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock
import uuid

from llmtool import local_check_boundary, local_check_boundary_linux
from llmtool import local_check_runner, project_check_containment as containment
from llmtool import selfdev_local_check

COMMIT = 'a' * 40
SENSITIVE_PATHS = Path(__file__).resolve().parents[1] / 'sensitive-paths.json'
SYSTEMS = ('darwin', 'linux')
MADE_UP = 2 ** 30  # No system has a process with this number or a higher one.

# Drops the words of the boundary, marks the command as contained and runs it.
STAND_IN = ('while [ "$1" != -- ]; do shift; done; shift; '
            'CONTAINED=yes; export CONTAINED; exec "$@"')


# Leaves the process group of the check, tells the test so over a connection that
# every fork of it keeps open, and ends by itself after 25 seconds.
DETACHED = r"""
use Socket; use POSIX ();
my ($port, $forks, $stays) = @ARGV;
my $end = time + 25;
socket(my $test, PF_INET, SOCK_STREAM, 0) or die;
connect($test, sockaddr_in($port, INADDR_LOOPBACK)) or die;
pipe(my $ready, my $tell) or die;
my $child = fork;
die unless defined $child;
if ($child) { close $tell; <$ready>; sleep 25 if $stays; exit 0; }
POSIX::setsid();
close STDOUT; close STDERR;
syswrite $test, "detached";
close $tell;
while (time < $end) {
    select undef, undef, undef, 0.02;
    if ($forks) { exit 0 if fork; }
}
"""


def _no_real_place():
    """Why no check can be contained here; asks the system, not the modules."""
    if sys.platform == 'darwin':
        words = ['/usr/bin/sandbox-exec', '-p', '(version 1)(allow default)']
    elif sys.platform.startswith('linux'):
        if not os.path.isfile('/usr/bin/python3'):
            return 'needs /usr/bin/python3'
        words = ['/usr/bin/bwrap', '--unshare-user', '--unshare-pid', '--unshare-net',
                 '--ro-bind', '/', '/', '--proc', '/proc']
    else:
        return 'needs macOS or Linux'
    try:
        done = subprocess.run([*words, '/bin/sh', '-c', ':'], stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=60, check=False)
    except (OSError, subprocess.SubprocessError):
        return 'the program that contains a check cannot be run here'
    return None if done.returncode == 0 else 'a check cannot be contained here'


_NO_REAL_PLACE = _no_real_place()


class _Checks(unittest.TestCase):
    def setUp(self):
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='llmtool-5117-')))
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.parent = self.folder('parent')
        self.outside = self.folder('outside')

    def folder(self, name):
        path = self.base / name
        path.mkdir(parents=True)
        return path

    def program(self, folder, name='tool'):
        path = folder / name
        path.write_text('#!/bin/sh\necho ran\n', encoding='utf-8')
        path.chmod(0o700)
        return path

    def run_check(self, runner, argv, timeout_seconds=60, export=lambda copy: None):
        return selfdev_local_check.run_exported_local_check(
            COMMIT, argv, export, timeout_seconds=timeout_seconds,
            max_output_bytes=4096, runner=runner, temp_parent=str(self.parent)).outcome

    def kept(self, runner, argv):
        """The result and the kept output of a check that fails."""
        with local_check_runner.keep_failed_output(4096) as kept:
            outcome = self.run_check(runner, argv)
        return outcome, kept.stdout

    def assert_programs_end_at_the_time_limit(self, runner):
        mark = 'llmtool-5117-' + uuid.uuid4().hex

        def running():
            return mark in subprocess.run(['ps', '-A', '-ww', '-o', 'args='],
                                          stdout=subprocess.PIPE, check=True, timeout=60,
                                          ).stdout.decode('utf-8', 'replace')
        child = '/bin/sh -c "echo started; sleep 600; : ' + mark + '" & wait'
        outcome = self.run_check(runner, ['/bin/sh', '-c', child], timeout_seconds=3)
        self.assertTrue(outcome.timed_out)
        self.assertEqual(outcome.stdout.bytes_seen, len('started\n'))
        self.assertIsNone(runner.not_run)
        deadline = time.monotonic() + 30
        while running() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(running())


class _MadeUpModules(_Checks):
    def setUp(self):
        super().setUp()
        self.hidden = self.folder('user')
        self.calls = []
        self.missing = None
        self.refusal = None
        self.answer = True
        self.last_words = None
        self.system = SimpleNamespace(platform='linux')
        for name, value in (
                ('sys', self.system),
                ('local_check_boundary', SimpleNamespace(
                    prepare=self.prepare,
                    LocalCheckBoundaryError=local_check_boundary.LocalCheckBoundaryError)),
                ('local_check_boundary_linux', SimpleNamespace(
                    unavailable_reason=lambda: self.missing,
                    verify_boundary=self.verify_boundary,
                    boundary_words=self.boundary_words,
                    LocalCheckBoundaryError=(
                        local_check_boundary_linux.LocalCheckBoundaryError)))):
            patch = mock.patch.object(containment, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.make_up_the_mac_calls()

    def make_up_the_mac_calls(self):
        """A made-up macOS that knows the program tried out and ``programs``."""
        self.programs = {}  # A process of the test: can it write to the holder too?
        self.others = iter(())  # What each list after the run holds besides them.
        self.ended = ()  # The numbers of the processes that have ended.
        self.tried = []
        self.found = True

        def popen(*args, **kwargs):
            self.tried.append(subprocess.Popen(*args, **kwargs))
            return self.tried[-1]

        def proc_listpids(kind, uid, buffer, size):
            self.assertEqual((kind, uid), (4, os.getuid()))
            pids = [one.pid for one in self.tried if one.returncode is None]
            if not pids:
                pids = next(self.others, [])
                pids = pids + [one.pid for one in self.programs if one.poll() is None]
            pids = [os.getpid(), *pids]
            self.assertLess(len(pids) * 4, size)
            buffer[:len(pids)] = pids
            return len(pids) * 4

        def sandbox_check(pid, operation, kind, path):
            self.assertEqual((operation, kind), (b'file-write-data', 0x40000001))
            self.assertNotEqual(pid, os.getpid())
            path = Path(os.fsdecode(path.value))
            wide = {one.pid: wide for one, wide in self.programs.items()}
            if path.parent == self.parent:
                return 0 if wide.get(pid) else 1
            self.assertEqual((path.name, path.parent.parent), ('tree', self.parent))
            known = pid in wide or (self.found and pid in [one.pid for one in self.tried])
            return 0 if known and path.is_dir() and not path.is_symlink() else 1

        def proc_pidinfo(pid, flavour, argument, buffer, size):
            self.assertEqual((flavour, argument, size), (3, 0, 136))
            self.assertEqual(ctypes.sizeof(buffer), size)
            return 0 if pid in self.ended else size

        self.library = SimpleNamespace(proc_listpids=proc_listpids,
                                       sandbox_check=sandbox_check,
                                       proc_pidinfo=proc_pidinfo)
        for name, value in (
                ('_system_library', lambda: self.library),
                ('subprocess', SimpleNamespace(Popen=popen, DEVNULL=subprocess.DEVNULL))):
            patch = mock.patch.object(containment, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def each_system(self):
        for system in SYSTEMS:
            with self.subTest(system=system):
                self.system.platform = system
                self.calls.clear()
                yield system

    def made(self, folders, tools, internet, named):
        self.calls.append(('words', folders, tools, internet))
        if self.refusal is not None:
            code, words = self.refusal
            if self.system.platform == 'darwin':
                raise local_check_boundary.LocalCheckBoundaryError('LOCAL_CHECK_' + code, words)
            raise local_check_boundary_linux.LocalCheckBoundaryError(code, words)
        if self.last_words is not None:
            return self.last_words
        return ['/bin/sh', '-c', STAND_IN, 'stand-in', *named, '--']

    def prepare(self, copy, home, temp, *, tool_dirs, internet):
        named = ['-D', 'HIDDEN_0=' + str(self.hidden)]
        for number, tool in enumerate(tool_dirs):
            named += ['-D', 'TOOL_' + str(number) + '=' + tool]
        prefix = tuple(self.made((copy, home, temp), tool_dirs, internet, named))

        def check_itself():
            self.calls.append(('check', (copy, home, temp), tool_dirs, internet))
            return self.answer
        return SimpleNamespace(prefix=prefix, check_itself=check_itself)

    def verify_boundary(self, copy, home, temp, tools, *, internet):
        self.calls.append(('check', (copy, home, temp), tools, internet))
        return local_check_boundary_linux.BoundaryCheck(
            self.answer, 'It says no about /a/path.')

    def boundary_words(self, copy, home, temp, tools, *, internet):
        named = []
        for place in ('/bin', '/usr', '/etc', '/lib', '/lib64'):
            named += ['--ro-bind-try', place, place]
        for tool in tools:
            named += ['--ro-bind', tool, tool]
        for own in (copy, home, temp):
            named += ['--bind', own, own]
        return self.made((copy, home, temp), tools, internet, named)

    def assert_not_run(self, code, argv=None, tools=()):
        """The command does not run; returns the words for the user."""
        ran = self.outside / 'ran'
        argv = argv or ['/bin/sh', '-c', 'echo ran > "$0"', str(ran)]
        runner = containment.ContainedCheckRunner(tools, internet=False)
        with mock.patch.object(local_check_runner, 'run_local_check') as run:
            with self.assertRaises(selfdev_local_check.SelfdevLocalCheckError) as caught:
                self.run_check(runner, argv)
        run.assert_not_called()
        self.assertEqual(caught.exception.code,
                         selfdev_local_check.SELFDEV_LOCAL_RUNNER_FAILED)
        self.assertFalse(ran.exists())
        self.assertEqual(runner.not_run.code, code)
        words = runner.not_run.words
        self.assertNotIn('/', words)
        self.assertIn('mode github or remote', words)
        return words


class RunTests(_MadeUpModules):
    def test_the_command_runs_under_words_made_fresh_after_the_check(self):
        script = 'echo "$CONTAINED $1"; pwd; echo "$HOME"; echo "$TMPDIR"; exit 7'
        for _system in self.each_system():
            tools = [str(self.outside)]
            for internet in (True, False):
                self.calls.clear()
                runner = containment.ContainedCheckRunner(tools, internet=internet)
                self.assertIsNone(runner.not_run)
                outcome, output = self.kept(runner, ['/bin/sh', '-c', script, 'x', 'a b'])
                self.assertEqual((outcome.status, outcome.exit_code), ('EXITED', 7))
                marked, *folders = output.decode('utf-8').splitlines()
                self.assertEqual(marked, 'yes a b')
                self.assertIsNone(runner.not_run)
                # The check of itself, then the words, for exactly this run.
                self.assertEqual([call[0] for call in self.calls][-2:], ['check', 'words'])
                for call in self.calls:
                    self.assertEqual(call[1:], (tuple(folders), tuple(tools), internet))

    def test_a_check_that_passes_passes(self):
        for _system in self.each_system():
            runner = containment.ContainedCheckRunner(internet=False)
            self.assertEqual(self.run_check(runner, ['true']).exit_code, 0)

    def test_the_time_limit_ends_the_child_programs(self):
        self.assert_programs_end_at_the_time_limit(
            containment.ContainedCheckRunner(internet=False))

    def test_a_second_call_is_refused(self):
        runner = containment.ContainedCheckRunner(internet=False)
        self.run_check(runner, ['true'])
        self.calls.clear()
        with self.assertRaises(selfdev_local_check.SelfdevLocalCheckError):
            self.run_check(runner, ['true'])
        self.assertEqual(self.calls, [])
        self.assertEqual(runner.not_run.code, containment.PROJECT_CHECK_RUNNER_USED)

    def test_a_start_that_fails_has_a_reason(self):
        runner = containment.ContainedCheckRunner(internet=False)
        self.last_words = [str(self.base / 'gone'), '--bind', '/bin', '/bin',
                           '--bind', '/usr', '/usr', '--']
        with self.assertRaises(selfdev_local_check.SelfdevLocalCheckError) as caught:
            self.run_check(runner, ['/bin/sh', '-c', ':'])
        self.assertEqual(caught.exception.code,
                         selfdev_local_check.SELFDEV_LOCAL_RUNNER_REFUSED)
        self.assertEqual(runner.not_run.code, containment.PROJECT_CHECK_NOT_STARTED)
        self.assertNotIn('/', runner.not_run.words)


class NotRunTests(_MadeUpModules):
    def test_another_system(self):
        self.system.platform = 'win32'
        self.assert_not_run(containment.PROJECT_CHECK_CONTAINMENT_UNAVAILABLE)
        self.assertEqual(self.calls, [])

    def test_a_missing_program_is_named(self):
        self.missing = 'the program /usr/bin/bwrap is missing'
        self.assertIn('bwrap', self.assert_not_run(
            containment.PROJECT_CHECK_CONTAINMENT_UNAVAILABLE))
        self.system.platform = 'darwin'
        self.refusal = ('BOUNDARY_UNAVAILABLE', 'The program sandbox-exec is missing.')
        self.assertIn('sandbox-exec', self.assert_not_run(
            containment.PROJECT_CHECK_CONTAINMENT_UNAVAILABLE))

    def test_a_refused_folder(self):
        for _system in self.each_system():
            for words, shown in (('The tool folder is a link.', True),
                                 ('The folder /a/path is a link.', False)):
                self.refusal = ('BOUNDARY_FOLDER_REFUSED', words)
                found = self.assert_not_run(
                    containment.PROJECT_CHECK_CONTAINMENT_FOLDER_REFUSED)
                self.assertEqual(words in found, shown)

    def test_a_no_or_an_unclear_answer_of_the_check_of_itself(self):
        for _system in self.each_system():
            for self.answer in (False, None, 'yes'):
                self.assert_not_run(containment.PROJECT_CHECK_CONTAINMENT_NOT_PROVEN)

    def test_words_that_changed_after_the_check_on_macos(self):
        self.system.platform = 'darwin'
        prefixes = iter((('/bin/sh', '--'), ('/bin/echo', '--')))
        with mock.patch.object(containment.local_check_boundary, 'prepare',
                               side_effect=lambda *_a, **_k: SimpleNamespace(
                                   prefix=next(prefixes), check_itself=lambda: True)):
            self.assert_not_run(containment.PROJECT_CHECK_CONTAINMENT_NOT_PROVEN)

    def test_any_error_and_words_that_contain_nothing(self):
        for _system in self.each_system():
            for self.last_words in ([], ['--'], ['/bin/sh', '-c'], 5):
                self.assert_not_run(containment.PROJECT_CHECK_CONTAINMENT_FAILED)
            self.last_words = None
            with mock.patch.object(self, 'made', side_effect=OSError('/a/path')):
                self.assert_not_run(containment.PROJECT_CHECK_CONTAINMENT_FAILED)

    def test_a_program_that_does_not_exist(self):
        for _system in self.each_system():
            for program in ('llmtool-no-such-program', str(self.hidden / 'missing'),
                            './missing'):
                self.assert_not_run(containment.PROJECT_CHECK_PROGRAM_NOT_FOUND, [program])


class HiddenProgramTests(_MadeUpModules):
    def test_the_words_say_to_name_the_folder(self):
        real = self.program(self.folder('user/real'))
        links = self.folder('user/links')
        (links / 'tool').symlink_to(real)
        (self.hidden / 'now').symlink_to('real')
        for _system in self.each_system():
            for program, tools in (
                    (real, ()), (links / 'tool', ()),
                    (links / 'tool', [str(links)]),  # Where the link leads is hidden.
                    (links / 'tool', [str(real.parent)]),  # The link itself is hidden.
                    (self.hidden / 'now' / 'tool', [str(real.parent)])):
                with self.subTest(program=program.relative_to(self.base), tools=len(tools)):
                    words = self.assert_not_run(
                        containment.PROJECT_CHECK_PROGRAM_HIDDEN, [str(program)], tools)
                    self.assertIn('as a tool folder', words)

    def test_a_named_folder_and_a_program_of_the_copy_run(self):
        real = self.program(self.folder('user/real'))
        links = self.folder('user/links')
        (links / 'tool').symlink_to('../real/tool')
        for _system in self.each_system():
            for program, tools in ((real, [str(real.parent)]),
                                   (links / 'tool', [str(links), str(real.parent)]),
                                   ('./tool', ())):
                runner = containment.ContainedCheckRunner(tools, internet=False)
                outcome = self.run_check(runner, [str(program)],
                                         export=lambda copy: self.program(Path(copy)))
                self.assertEqual((outcome.exit_code, outcome.stdout.bytes_seen), (0, 4))

    def test_a_link_of_the_copy_to_a_hidden_program(self):
        real = self.program(self.hidden)
        for _system in self.each_system():
            runner = containment.ContainedCheckRunner(internet=False)
            with self.assertRaises(selfdev_local_check.SelfdevLocalCheckError):
                self.run_check(runner, ['./tool'],
                               export=lambda copy: (Path(copy) / 'tool').symlink_to(real))
            self.assertEqual(runner.not_run.code, containment.PROJECT_CHECK_PROGRAM_HIDDEN)


class MacProgramTests(_MadeUpModules):
    """The programs that are left after a run, with made-up system calls."""

    def setUp(self):
        super().setUp()
        self.system.platform = 'darwin'

    def left_over(self, wide=False):
        program = subprocess.Popen(['/bin/sleep', '30'])
        self.addCleanup(program.wait)
        self.addCleanup(program.kill)
        self.programs[program] = wide
        return program

    def run_and_end(self, argv=('true',)):
        runner = containment.ContainedCheckRunner(internet=False)
        self.assertEqual(self.run_check(runner, list(argv)).exit_code, 0)
        self.assertIsNone(runner.not_run)

    def assert_ended(self, program):
        self.assertEqual(program.wait(timeout=20), -signal.SIGKILL)

    def fast_clock(self):
        ticks = itertools.count()
        patch = mock.patch.object(containment, 'time', SimpleNamespace(
            monotonic=lambda: next(ticks), sleep=lambda _seconds: None))
        patch.start()
        self.addCleanup(patch.stop)

    def assert_no_result(self):
        runner = containment.ContainedCheckRunner(internet=False)
        with self.assertRaises(selfdev_local_check.SelfdevLocalCheckError) as caught:
            self.run_check(runner, ['true'])
        self.assertEqual(caught.exception.code,
                         selfdev_local_check.SELFDEV_LOCAL_RUNNER_FAILED)
        self.assertEqual(runner.not_run.code, containment.PROJECT_CHECK_PROGRAMS_NOT_ENDED)
        self.assertIn('may still run', runner.not_run.words)
        self.assertNotIn('did not run', runner.not_run.words)
        self.assertNotIn('/', runner.not_run.words)

    def test_only_a_program_of_the_check_is_ended(self):
        of_check, other = self.left_over(), self.left_over(wide=True)
        self.run_and_end()
        self.assert_ended(of_check)
        self.assertIsNone(other.poll())

    def test_also_when_the_run_raises(self):
        of_check = self.left_over()
        runner = containment.ContainedCheckRunner(internet=False)
        with mock.patch.object(local_check_runner, 'run_local_check', side_effect=OSError):
            with self.assertRaises(selfdev_local_check.SelfdevLocalCheckError):
                self.run_check(runner, ['true'])
        self.assert_ended(of_check)

    def test_processes_of_others_that_come_and_go_do_not_matter(self):
        self.fast_clock()
        self.others = ([number] for number in itertools.count(MADE_UP))
        self.run_and_end()

    def test_a_zombie_that_stays_does_not_matter(self):
        self.fast_clock()
        self.others = itertools.repeat([MADE_UP])
        self.ended = (MADE_UP,)
        self.run_and_end()

    def test_the_child_of_a_process_that_ended_before_its_question_is_ended(self):
        children = []

        def others():
            yield [MADE_UP]
            children.append(self.left_over())
            yield from itertools.repeat([MADE_UP])
        self.others = others()
        self.ended = (MADE_UP,)
        self.run_and_end()
        self.assertEqual(len(children), 1)
        self.assert_ended(children[0])

    def test_a_number_that_left_the_list_is_asked_again(self):
        of_check = self.left_over()
        del self.programs[of_check]

        def others():
            self.ended = (of_check.pid,)
            yield [of_check.pid]
            self.ended = (MADE_UP,)
            yield [MADE_UP]
            self.programs[of_check] = False
            yield []
        self.others = others()
        self.run_and_end()
        self.assert_ended(of_check)

    def test_an_answer_while_the_copy_was_away_does_not_count(self):
        of_check = self.left_over()

        def others():
            copy, = self.parent.glob('*/tree')
            shutil.rmtree(copy)
            yield []
        self.others = others()
        self.run_and_end()
        self.assert_ended(of_check)

    def test_an_unclear_answer_gives_no_result(self):
        self.fast_clock()
        works = self.library.sandbox_check
        self.others = itertools.repeat([MADE_UP])
        self.library.sandbox_check = lambda pid, *rest: (
            -1 if pid == MADE_UP else works(pid, *rest))
        self.assert_no_result()

    def test_a_check_that_puts_a_link_in_place_of_its_copy(self):
        of_check = self.left_over()
        self.run_and_end(['/bin/sh', '-c', 'rm -r "$PWD" && ln -s /usr "$PWD"'])
        self.assert_ended(of_check)

    def test_no_clear_look_in_ten_seconds(self):
        self.fast_clock()
        # In every list another process that ends before its question.
        self.others = ([number] for number in itertools.count(MADE_UP))
        self.ended = range(MADE_UP, 2 * MADE_UP)
        self.assert_no_result()

    def test_a_call_that_fails_after_the_run(self):
        works = self.library.proc_listpids

        def proc_listpids(*args):
            return works(*args) if self.tried[-1].returncode is None else 0
        self.library.proc_listpids = proc_listpids
        self.assert_no_result()

    def test_a_missing_call_or_a_program_that_is_not_found(self):
        for name in ('proc_listpids', 'sandbox_check', 'proc_pidinfo'):
            with self.subTest(missing=name):
                call = getattr(self.library, name)
                delattr(self.library, name)
                self.assert_not_run(containment.PROJECT_CHECK_CONTAINMENT_NOT_PROVEN)
                setattr(self.library, name, call)
        self.fast_clock()
        self.found = False
        self.assert_not_run(containment.PROJECT_CHECK_CONTAINMENT_NOT_PROVEN)
        self.assertIsNotNone(self.tried[-1].returncode)


class SensitiveListTests(unittest.TestCase):
    def test_module_is_on_the_exact_list(self):
        exact = json.loads(SENSITIVE_PATHS.read_text(encoding='utf-8'))['exact']
        self.assertIn('tools/llmtool/llmtool/project_check_containment.py', exact)


@unittest.skipIf(_NO_REAL_PLACE, _NO_REAL_PLACE)
class RealCheckTests(_Checks):
    def test_it_writes_in_its_copy_and_cannot_read_outside(self):
        outside_file = self.outside / 'file'
        outside_file.write_text('outside\n', encoding='utf-8')
        argv = ['/bin/sh', '-c', 'echo made > new && cat new; cat "$0" && exit 3; exit 7',
                str(outside_file)]
        # Without containment the same command reads the file.
        outcome, output = self.kept(None, argv)
        self.assertEqual((outcome.exit_code, output), (3, b'made\noutside\n'))
        runner = containment.ContainedCheckRunner(internet=False)
        outcome, output = self.kept(runner, argv)
        self.assertEqual((outcome.exit_code, output), (7, b'made\n'))
        self.assertIsNone(runner.not_run)

    def test_the_time_limit_ends_the_child_programs(self):
        self.assert_programs_end_at_the_time_limit(
            containment.ContainedCheckRunner(internet=False))

    def test_a_program_in_a_hidden_folder(self):
        program = self.program(self.folder('tools'))
        runner = containment.ContainedCheckRunner(internet=False)
        with self.assertRaises(selfdev_local_check.SelfdevLocalCheckError):
            self.run_check(runner, [str(program)])
        self.assertEqual(runner.not_run.code, containment.PROJECT_CHECK_PROGRAM_HIDDEN)
        runner = containment.ContainedCheckRunner([str(program.parent)], internet=False)
        self.assertEqual(self.run_check(runner, [str(program)]).exit_code, 0)

    @unittest.skipUnless(sys.platform == 'darwin', 'on Linux the contained place ends them')
    def test_a_program_with_its_own_session_is_ended(self):
        for forks, stays in itertools.product(('0', '1'), repeat=2):
            with self.subTest(forks=forks, stays=stays), socket.socket() as listener:
                listener.bind(('127.0.0.1', 0))
                listener.listen(1)
                listener.settimeout(5)
                runner = containment.ContainedCheckRunner(internet=False)
                outcome = self.run_check(
                    runner, ['/usr/bin/perl', '-e', DETACHED,
                             str(listener.getsockname()[1]), forks, stays],
                    timeout_seconds=3 if stays == '1' else 15)
                self.assertEqual(outcome.timed_out, stays == '1')
                self.assertIsNone(runner.not_run)
                connection = listener.accept()[0]
                with connection:
                    connection.settimeout(5)
                    # The end comes only when no program holds the connection.
                    received = b''
                    while True:
                        part = connection.recv(64)
                        if not part:
                            break
                        received += part
                self.assertEqual(received, b'detached')


if __name__ == '__main__':
    unittest.main()
