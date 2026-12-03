"""#3329: pin the behaviour of ``llmtool.terminal.silence_broken_pipe``.

The issue named only this one function of ``llmtool/terminal.py``; the rest
of the module is covered elsewhere. What is pinned here:

* a stream with a real file descriptor has that descriptor redirected to
  ``os.devnull`` with ``os.dup2``, so later writes through the stream do
  not raise;
* a stream without a ``fileno`` attribute, and a stream whose ``fileno``
  raises ``OSError`` or ``ValueError``, returns quietly with no exception;
* no file descriptor is leaked: the temporary ``os.devnull`` sink opened by
  the function is closed before the call returns, and the quiet exit path
  opens and closes nothing (checked through spies on ``os.open`` and
  ``os.close``);

Only temporary pipes (``os.pipe``) and temporary files
(``tempfile.NamedTemporaryFile``) are used; every descriptor and file is
closed in ``finally`` blocks.
"""

import os
import stat
import tempfile
import unittest
from unittest import mock

from llmtool.terminal import silence_broken_pipe


def is_devnull_descriptor(fd):
    """Return True when ``fd`` refers to the system devnull device."""
    mode = os.fstat(fd).st_mode
    if not stat.S_ISCHR(mode):
        return False
    devnull_mode = os.stat(os.devnull).st_mode
    return (os.major(mode), os.minor(mode)) == \
        (os.major(devnull_mode), os.minor(devnull_mode))


class SilenceBrokenPipeRedirectTest(unittest.TestCase):
    """A real descriptor is redirected to devnull; writes then stay silent."""

    def test_real_descriptor_is_redirected_to_devnull(self):
        read_fd, write_fd = os.pipe()
        write_stream = os.fdopen(write_fd, 'wb')
        try:
            silence_broken_pipe(write_stream)
            self.assertTrue(is_devnull_descriptor(write_fd),
                            'the stream descriptor was not redirected to '
                            'devnull')
            write_stream.write(b'bytes that must not surface anywhere\n')
            write_stream.flush()
            self.assertEqual(os.read(read_fd, 4096), b'')
        finally:
            write_stream.close()
            os.close(read_fd)

    def test_a_real_file_descriptor_is_redirected_to_devnull(self):
        probe_path = None
        try:
            probe = tempfile.NamedTemporaryFile(delete=False)
            probe_path = probe.name
            silence_broken_pipe(probe)
            self.assertTrue(is_devnull_descriptor(probe.fileno()),
                            'the temporary file descriptor was not redirected '
                            'to devnull')
            probe.write(b'lost on purpose\n')
            probe.flush()
            probe.close()
            with open(probe_path, 'rb') as kept:
                self.assertEqual(kept.read(), b'')
        finally:
            if probe_path is not None:
                os.unlink(probe_path)


class SilenceBrokenPipeQuietExitTest(unittest.TestCase):
    """Streams without a usable descriptor are left untouched."""

    def test_stream_without_fileno_returns_quietly(self):
        class NoFilenoStream:
            pass

        stream = NoFilenoStream()
        self.assertIsNone(silence_broken_pipe(stream))
        self.assertFalse(hasattr(stream, 'fileno'))

    def test_stream_with_fileno_method_but_no_file_returns_quietly(self):
        class BufferedOnlyStream:
            def __init__(self):
                self._buffer = bytearray()

            def write(self, data):
                self._buffer.extend(data)

            def fileno(self):
                raise ValueError(
                    'wrapped %r object has no fileno()' % bytearray)

        stream = BufferedOnlyStream()
        self.assertIsNone(silence_broken_pipe(stream))
        stream.write(b'still writable\n')
        self.assertEqual(bytes(stream._buffer), b'still writable\n')

    def test_fileno_raising_value_error_returns_quietly(self):
        class ValueErroRingStream:
            def fileno(self):
                raise ValueError('the underlying file is gone')

        self.assertIsNone(silence_broken_pipe(ValueErroRingStream()))

    def test_fileno_raising_oserror_returns_quietly(self):
        class OSErroringStream:
            def fileno(self):
                raise OSError(9, 'Bad file descriptor')

        self.assertIsNone(silence_broken_pipe(OSErroringStream()))


class SilenceBrokenPipeNoLeakTest(unittest.TestCase):
    """The temporary devnull sink is closed; nothing is left open.

    The call is wrapped in spies on ``os.open`` and ``os.close`` (the real
    functions are recorded and forwarded to) so the check observes exactly
    the descriptors the function opened and closed, rather than the whole
    process's fd set, which can hold unrelated descriptors owned by the
    surrounding test environment.
    """

    def test_no_file_descriptor_is_leaked_for_a_real_descriptor(self):
        read_fd, write_fd = os.pipe()
        write_stream = os.fdopen(write_fd, 'wb')
        # A wraps spy records the calls but its return_value stays a Mock,
        # so the recorder forwards to the real function and captures the
        # actual descriptor os.open produced.
        real_open = os.open
        real_close = os.close
        opened = []
        closed = []
        sink_fds = []

        def spy_open(*args, **kwargs):
            fd = real_open(*args, **kwargs)
            opened.append(mock.call(*args, **kwargs))
            sink_fds.append(fd)
            return fd

        def spy_close(fd, *args, **kwargs):
            closed.append(fd)
            return real_close(fd, *args, **kwargs)

        try:
            with mock.patch('os.open', spy_open), \
                    mock.patch('os.close', spy_close):
                silence_broken_pipe(write_stream)
        finally:
            write_stream.close()
            os.close(read_fd)
        self.assertEqual(len(opened), 1,
                         'silence_broken_pipe opened an unexpected '
                         'descriptor')
        self.assertEqual(opened[0].args, (os.devnull, os.O_WRONLY),
                         'the temporary sink is not opened on devnull')
        self.assertEqual(len(sink_fds), 1,
                         'the temporary sink fd was not captured')
        sink_fd = sink_fds[0]
        self.assertIsInstance(sink_fd, int,
                              'the temporary sink fd was not captured')
        self.assertNotIn(sink_fd, (read_fd, write_fd),
                         'the sink reused a descriptor owned by the test')
        self.assertEqual(closed, [sink_fd],
                         'the temporary devnull sink was not closed')

    def test_no_file_descriptor_is_leaked_for_a_quiet_exit(self):
        class NoFilenoStream:
            pass

        with mock.patch('os.open', wraps=os.open) as spy_open, \
                mock.patch('os.close', wraps=os.close) as spy_close:
            silence_broken_pipe(NoFilenoStream())
        self.assertEqual(list(spy_open.call_args_list), [],
                         'the quiet exit path opened a descriptor')
        self.assertEqual(list(spy_close.call_args_list), [],
                         'the quiet exit path closed an unrelated '
                         'descriptor')


if __name__ == '__main__':
    unittest.main()
