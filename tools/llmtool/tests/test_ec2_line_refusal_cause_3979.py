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
            enter_error=ec2_test_line.LineUnsafe(
                cause, step=ec2_test_line.STEP_TAKE_TICKET))
        self.assertEqual(result, (ec2_test_line.REFUSED, ec2_test_line.LINE_UNSAFE))
        self.assertEqual(err.splitlines(),
                         ['ec2-test-line refused: take-ticket: FileNotFoundError'])
        send.assert_not_called()

    def test_filesystem_error_waiting_names_the_error(self):
        error = ec2_test_line.LineUnsafe(
            PermissionError(13, 'denied', '/home/example-user/task-3979'),
            step=ec2_test_line.STEP_OWN_PLACE)
        result, err, send, held = self._run(wait_error=error)
        self.assertEqual(result, (ec2_test_line.REFUSED, ec2_test_line.LINE_UNSAFE))
        self.assertEqual(err.splitlines(),
                         ['ec2-test-line refused: own-place: PermissionError'])
        send.assert_not_called()
        self.assertTrue(held.left)

    def test_refusal_line_holds_no_path_file_name_or_environment_value(self):
        error = PermissionError(
            13, 'denied for XDG_STATE_HOME=/srv/private-state',
            '/home/example-user/state/ec2-test-line/place-000000000001.json')
        result, err, send, _ = self._run(
            enter_error=ec2_test_line.LineUnsafe(
                error, step=ec2_test_line.STEP_OPEN_FILE))
        self.assertEqual(result, (ec2_test_line.REFUSED, ec2_test_line.LINE_UNSAFE))
        self.assertEqual(err.splitlines(),
                         ['ec2-test-line refused: open-file: PermissionError'])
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

    def _assert_step(self, caught, step, label, kind='FileNotFoundError'):
        error = caught.exception
        self.assertEqual(error.code, ec2_test_line.LINE_UNSAFE)
        self.assertEqual(error.step, step)
        line = self._line(error)
        self.assertEqual(line, f'ec2-test-line refused: {label}: {kind}\n')
        self.assertNotIn('/home', line)
        self.assertNotIn('example-user', line)
        self.assertNotIn('private', line)

    def test_resolving_the_line_directory_names_its_step(self):
        with self.assertRaises(ec2_test_line.LineUnsafe) as caught:
            ec2_test_line.default_line_dir(
                env={'XDG_STATE_HOME': 'relative-state'},
                home='/home/example-user')
        self._assert_step(caught, ec2_test_line.STEP_LINE_DIR, 'line-dir',
                          'UserStateDirError')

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
                        side_effect=PermissionError(
                            13, 'denied', '/home/example-user/private')):
                    with self.assertRaises(ec2_test_line.LineUnsafe) as caught:
                        place._still_placed()
            finally:
                place.leave()
        self._assert_step(caught, ec2_test_line.STEP_OWN_PLACE, 'own-place',
                          'PermissionError')

    def test_opening_a_file_names_its_step(self):
        with tempfile.TemporaryDirectory() as temp:
            dir_fd = os.open(temp, os.O_RDONLY | os.O_DIRECTORY)
            try:
                with mock.patch.object(
                        ec2_test_line.os, 'open',
                        side_effect=FileNotFoundError(
                            2, 'no such file', '/home/example-user/private')):
                    with self.assertRaises(ec2_test_line.LineUnsafe) as caught:
                        ec2_test_line._open_file(
                            dir_fd, 'place-000000000001.json', os.O_RDONLY)
            finally:
                os.close(dir_fd)
        self._assert_step(caught, ec2_test_line.STEP_OPEN_FILE, 'open-file')

    def test_taking_the_ticket_lock_names_its_step(self):
        with tempfile.TemporaryDirectory() as temp:
            with mock.patch.object(
                    ec2_test_line.fcntl, 'flock',
                    side_effect=OSError(5, 'i/o error')):
                with self.assertRaises(ec2_test_line.LineUnsafe) as caught:
                    ec2_test_line._enter(temp, 'task-3979', 'a' * 40)
        self._assert_step(caught, ec2_test_line.STEP_TAKE_TICKET, 'take-ticket',
                          'OSError')

    def test_reading_the_ticket_counter_names_its_step(self):
        with tempfile.TemporaryDirectory() as temp:
            with mock.patch.object(
                    ec2_test_line, '_read_counter',
                    side_effect=OSError(5, 'i/o error')):
                with self.assertRaises(ec2_test_line.LineUnsafe) as caught:
                    ec2_test_line._enter(temp, 'task-3979', 'a' * 40)
        self._assert_step(caught, ec2_test_line.STEP_TAKE_TICKET, 'take-ticket',
                          'OSError')

    def test_writing_the_place_record_names_its_step(self):
        with tempfile.TemporaryDirectory() as temp:
            with mock.patch.object(
                    ec2_test_line.os, 'write',
                    side_effect=OSError(5, 'i/o error')):
                with self.assertRaises(ec2_test_line.LineUnsafe) as caught:
                    ec2_test_line._enter(temp, 'task-3979', 'a' * 40)
        self._assert_step(caught, ec2_test_line.STEP_TAKE_TICKET, 'take-ticket',
                          'OSError')

    def test_reading_places_names_its_step(self):
        with tempfile.TemporaryDirectory() as temp:
            with mock.patch.object(
                    ec2_test_line.os, 'open',
                    side_effect=OSError(5, 'i/o error', '/home/example-user/private')):
                with self.assertRaises(ec2_test_line.LineUnsafe) as caught:
                    ec2_test_line.places(temp)
        self._assert_step(caught, ec2_test_line.STEP_READ_PLACES, 'read-places',
                          'OSError')

