"""Issue #3979: a refused EC2 test-line call leaves the cause on stderr."""

import io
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

    def test_refusal_line_holds_no_path_user_or_task_data(self):
        error = PermissionError(
            13, 'denied /home/example-user/task-3979',
            '/home/example-user/task-3979')
        result, err, send, _ = self._run(enter_error=error)
        self.assertEqual(result, (ec2_test_line.REFUSED, ec2_test_line.LINE_UNSAFE))
        self.assertEqual(len(err.splitlines()), 1)
        self.assertNotIn('/home', err)
        self.assertNotIn('example-user', err)
        self.assertNotIn('task-3979', err)
        send.assert_not_called()
