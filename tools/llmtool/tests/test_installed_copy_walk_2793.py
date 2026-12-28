"""scripts/installed_copy_walk.py (#2793): the report, the refusals and the clean-up.

The walk itself needs an empty account and is not run here. Stand-ins take the
place of its steps, and a temporary folder takes the place of the account's home.
"""

import importlib.util
import os
from pathlib import Path
import signal
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

_SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'installed_copy_walk.py'
_SPEC = importlib.util.spec_from_file_location('_installed_copy_walk_2793', _SCRIPT)
walk = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(walk)

_USER = (1000, 1000)


class InstalledCopyWalkTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve() / 'private-home'
        self.home.mkdir()
        self.lines = []

    def _walk(self, make_steps, user_ids=_USER):
        return walk.walk(self.home, self.lines.append, make_steps, user_ids)

    def _report(self):
        return [line for line in self.lines if line.count(' | ') == 3
                and line not in walk.NOTICE]

    def _make_llmtool_files(self, place):
        (place.work / 'copy').mkdir()
        for name in walk.LLMTOOL_DIRS:
            (self.home / name).mkdir(parents=True)
            (self.home / name / 'file').write_text('x', encoding='utf-8')

    def test_one_line_for_each_state_and_exit_zero(self):
        def fails():
            raise OSError('cannot read ' + str(self.home))

        steps = (
            walk.Step('first', (), lambda: walk.Outcome(walk.DONE, 0)),
            walk.Step('second', ('first',),
                      lambda: walk.Outcome(walk.REFUSED, 3, 'EXAMPLE_CODE')),
            walk.Step('third', ('second',), self.fail),
            walk.Step('fourth', ('first',), fails),
            walk.Step('fifth', impossible='WALK_EXAMPLE_REASON'),
            walk.Step('sixth', ('first',), lambda: walk.Outcome(walk.DONE, 0)),
        )
        self.assertEqual(self._walk(lambda place, signals: steps), 0)
        self.assertEqual(self._report(), [
            'first | done | exit 0 | -',
            'second | refused | exit 3 | EXAMPLE_CODE',
            'third | not reached | exit - | -',
            'fourth | refused | exit - | WALK_STEP_FAILED',
            'fifth | not possible here | exit - | WALK_EXAMPLE_REASON',
            'sixth | done | exit 0 | -',
        ])
        self.assertEqual(self.lines[:len(walk.NOTICE)], list(walk.NOTICE))
        self.assertIn('shows only that llmtool did not refuse it', ' '.join(walk.NOTICE))
        self.assertNotIn(str(self.home), '\n'.join(self.lines))

    def test_the_push_is_never_tried_or_faked(self):
        def make_steps(place, signals):
            steps = walk.Walk(_SCRIPT.parents[1], place, signals).steps()
            for step in steps:
                step.run = lambda: walk.Outcome(walk.DONE, 0)
            return steps

        self.assertEqual(self._walk(make_steps), 0)
        self.assertEqual(self._report()[-3:], [
            'advance-to-pull-request | not possible here | exit - | '
            'WALK_PUSH_NEEDS_REAL_GITHUB',
            'reviewer-start | not reached | exit - | -',
            'merge | not reached | exit - | -',
        ])

    def test_refuses_an_account_with_llmtool_files_and_keeps_them(self):
        for name in walk.LLMTOOL_DIRS:
            with self.subTest(name=name):
                self.lines.clear()
                folder = self.home / name
                folder.parent.mkdir(parents=True, exist_ok=True)
                folder.symlink_to(self.home / 'absent')  # Even a broken link counts.
                self.assertEqual(self._walk(self.fail), walk.EXIT_NOT_STARTED)
                self.assertEqual(len(self.lines), 1)
                self.assertIn('WALK_ACCOUNT_HAS_LLMTOOL_FILES', self.lines[0])
                self.assertNotIn(str(self.home), self.lines[0])
                self.assertTrue(folder.is_symlink())
                folder.unlink()

    def test_refuses_root(self):
        for user_ids in ((0, 0), (1000, 0)):
            self.assertEqual(self._walk(self.fail, user_ids), walk.EXIT_NOT_STARTED)
            self.assertIn('WALK_ROOT_REFUSED', self.lines.pop())
        self.assertEqual(list(self.home.iterdir()), [])

    def test_the_home_comes_from_the_account_and_not_from_the_environment(self):
        account = SimpleNamespace(pw_dir=str(self.home), pw_name='someone')
        elsewhere = {'HOME': '/elsewhere', 'XDG_CONFIG_HOME': '/elsewhere/config',
                     'XDG_STATE_HOME': '/elsewhere/state'}
        with mock.patch.dict(os.environ, elsewhere), \
                mock.patch.object(walk.pwd, 'getpwuid', return_value=account):
            self.assertEqual(walk.account_home(), self.home)
            place = walk.Place(walk.account_home())
            env = walk.Walk(_SCRIPT.parents[1], place, walk.Signals()).env
        self.assertEqual(env['HOME'], str(self.home))
        self.assertNotIn('/elsewhere', ' '.join(env.values()))
        self.assertFalse([name for name in env if name.startswith('XDG_')])

    def test_only_a_fixed_code_leaves_the_output_of_a_command(self):
        account = SimpleNamespace(pw_name='some_one')
        with mock.patch.object(walk.pwd, 'getpwuid', return_value=account), \
                mock.patch.object(walk.socket, 'gethostname', return_value='HOST_ONE.example'):
            for text, code in (
                    ('llmtool: TRUST_MISSING\n', 'TRUST_MISSING'),
                    ('STOP: D6 lifecycle rejected (TRUST_MISSING)\n', 'TRUST_MISSING'),
                    ('{"allowed":false,"reason":"WORKER_PAUSED"}', 'WORKER_PAUSED'),
                    ('{"codes":["PM_CALLER_SESSION_MISSING"]}', 'PM_CALLER_SESSION_MISSING'),
                    ('error: /srv/BIG_DATA/x and BIG_DATA/x and SOME_ONE at HOST_ONE\n', None),
            ):
                with self.subTest(text=text):
                    self.assertEqual(walk.fixed_code(text), code)

    def test_cleans_up_after_a_step_that_fails_and_keeps_other_files(self):
        other = self.home / '.config' / 'other'
        other.mkdir(parents=True)

        def make_steps(place, signals):
            def fails():
                self._make_llmtool_files(place)
                (place.work / 'copy').chmod(0o500)
                raise OSError('stop')
            return (walk.Step('fails', (), fails),)

        self.assertEqual(self._walk(make_steps), 0)
        self.assertEqual(sorted(self.home.rglob('*')), [self.home / '.config', other])
        self.assertEqual(self.lines[-1], 'The walk took away what it made.')

    def test_says_so_when_the_clean_up_is_incomplete(self):
        with mock.patch.object(walk, '_remove_tree'):
            self.assertEqual(self._walk(lambda place, signals: ()),
                             walk.EXIT_CLEAN_UP_INCOMPLETE)
        self.assertIn('clean-up incomplete', self.lines[-1])
        self.assertNotIn(str(self.home), self.lines[-1])

    def test_an_interruption_ends_the_command_and_cleans_up(self):
        # The command itself sends the signal, so the order of events is fixed.
        code = ('import os, signal, sys\n'
                'os.kill(os.getppid(), int(sys.argv[1]))\n'
                'signal.pause()\n')
        for number in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(number=number):
                self.lines.clear()
                started = []
                popen = walk.subprocess.Popen

                def remember(*args, **options):
                    started.append(popen(*args, **options))
                    return started[-1]

                def make_steps(place, signals):
                    prepared = walk.Walk(_SCRIPT.parents[1], place, signals)

                    def interrupted():
                        self._make_llmtool_files(place)
                        prepared.command([sys.executable, '-I', '-c', code, int(number)])
                    return (walk.Step('interrupted', (), interrupted),
                            walk.Step('after', (), self.fail))

                before = signal.getsignal(number)
                try:
                    if before == signal.SIG_IGN:
                        signal.signal(number, signal.SIG_DFL)
                    expected_after_walk = signal.getsignal(number)
                    with mock.patch.object(walk.subprocess, 'Popen', remember):
                        self.assertEqual(self._walk(make_steps), 128 + number)
                    self.assertEqual(len(started), 1)
                    self.assertIsNotNone(started[0].returncode)
                    self.assertEqual(list(self.home.iterdir()), [])
                    self.assertEqual(self._report(), [])
                    self.assertIn('The walk was interrupted.', self.lines)
                    self.assertEqual(signal.getsignal(number), expected_after_walk)
                finally:
                    signal.signal(number, before)
                self.assertEqual(signal.getsignal(number), before)


if __name__ == '__main__':
    unittest.main()
