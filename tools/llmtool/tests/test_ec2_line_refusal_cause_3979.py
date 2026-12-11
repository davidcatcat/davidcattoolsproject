"""Issue #3979: a refused EC2 test-line call leaves the cause on stderr."""

import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr
from unittest import mock

from llmtool import ec2_test_line


class _Held:
    """A place whose wait fails with ``error``."""

    def __init__(self, error):
        self.error = error
        self.left = False

    def wait_turn(self):
        raise self.error

    def leave(self):
        self.left = True


class RefusalCauseTests(unittest.TestCase):
    def _run(self, *, enter_error=None, wait_error=None):
        send = mock.Mock()
        held = _Held(wait_error) if wait_error is not None else None
        enter = mock.Mock(side_effect=enter_error, return_value=held)
        err = io.StringIO()
        with mock.patch.object(ec2_test_line, '_enter', enter), redirect_stderr(err):
            result = ec2_test_line.run_in_line(
                lambda send_line: send_line(),
                send=send,
                budget=0,
                place=('task-3979', 'a' * 40),
                line_dir='/home/example-user/state/ec2-test-line',
            )
        return result, err.getvalue(), send, held

    def test_filesystem_error_taking_a_place_names_the_error(self):
        cause = FileNotFoundError(
            2, 'no such directory', '/home/example-user/task-3979')
        result, err, send, _ = self._run(
            enter_error=ec2_test_line.LineUnsafe(cause))
        self.assertEqual(result, (ec2_test_line.REFUSED, ec2_test_line.LINE_UNSAFE))
        self.assertEqual(err.splitlines(),
                         ['ec2-test-line refused: FileNotFoundError'])
        send.assert_not_called()

    def test_filesystem_error_waiting_names_the_error(self):
        error = PermissionError(
            13, 'denied', '/home/example-user/task-3979')
        result, err, send, held = self._run(wait_error=error)
        self.assertEqual(result, (ec2_test_line.REFUSED, ec2_test_line.LINE_UNSAFE))
        self.assertEqual(err.splitlines(),
                         ['ec2-test-line refused: PermissionError'])
        send.assert_not_called()
        self.assertTrue(held.left)

    def test_refusal_line_holds_no_path_file_name_or_environment_value(self):
        error = PermissionError(
            13, 'denied for XDG_STATE_HOME=/srv/private-state',
            '/home/example-user/state/ec2-test-line/place-000000000001.json')
        result, err, send, _ = self._run(enter_error=error)
        self.assertEqual(result, (ec2_test_line.REFUSED, ec2_test_line.LINE_UNSAFE))
        self.assertEqual(len(err.splitlines()), 1)
        for value in ('/home', 'example-user', '/srv/private-state',
                      'XDG_STATE_HOME', 'place-000000000001.json'):
            self.assertNotIn(value, err)
        send.assert_not_called()


class RefusalStepTests(unittest.TestCase):
    def _line(self, error):
        err = io.StringIO()
        with redirect_stderr(err):
            ec2_test_line._refusal_line(error)
        return err.getvalue()

    def _assert_step(self, caught, step, label):
        error = caught.exception
        self.assertEqual(error.code, ec2_test_line.LINE_UNSAFE)
        self.assertEqual(error.step, step)
        line = self._line(error)
        self.assertEqual(line, f'ec2-test-line refused: {label}: FileNotFoundError\n')
        self.assertNotIn('/home', line)
        self.assertNotIn('example-user', line)
        self.assertNotIn('private', line)

    def test_opening_the_directory_names_its_step(self):
        with tempfile.TemporaryDirectory() as temp:
            with mock.patch.object(
                    ec2_test_line.os, 'open',
                    side_effect=FileNotFoundError(
                        2, 'no such directory', '/home/example-user/private')):
                with self.assertRaises(ec2_test_line.LineUnsafe) as caught:
                    ec2_test_line._open_dir(os.path.join(temp, 'line'))
        self._assert_step(caught, ec2_test_line.STEP_OPEN_DIR, 'open-dir')

    def test_listing_the_directory_names_its_step(self):
        with tempfile.TemporaryDirectory() as temp:
            dir_fd = os.open(temp, os.O_RDONLY | os.O_DIRECTORY)
            try:
                with mock.patch.object(
                        ec2_test_line.os, 'listdir',
                        side_effect=FileNotFoundError(
                            2, 'no such directory', '/home/example-user/private')):
                    with self.assertRaises(ec2_test_line.LineUnsafe) as caught:
                        ec2_test_line._names(dir_fd, temp)
            finally:
                os.close(dir_fd)
        self._assert_step(caught, ec2_test_line.STEP_LIST_DIR, 'list-dir')

    def test_this_calls_own_place_names_its_step(self):
        with tempfile.TemporaryDirectory() as temp:
            place = ec2_test_line._enter(temp, 'task-3979', 'a' * 40)
            try:
                with mock.patch.object(
                        ec2_test_line.os, 'stat',
                        side_effect=FileNotFoundError(
                            2, 'no such file', '/home/example-user/private')):
                    with self.assertRaises(ec2_test_line.LineUnsafe) as caught:
                        place._still_placed()
            finally:
                place.leave()
        self._assert_step(caught, ec2_test_line.STEP_OWN_PLACE, 'own-place')

