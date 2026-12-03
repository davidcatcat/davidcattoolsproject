"""#3329: pin the behaviour of ``llmtool.terminal.silence_broken_pipe``.

The issue named only this one function of ``llmtool/terminal.py``; the rest
of the module is covered elsewhere. What is pinned here:

* a stream with a real file descriptor has that descriptor redirected to
  ``os.devnull`` with ``os.dup2``, so later writes through the stream do
  not raise;
* a stream without a ``fileno`` attribute, and a stream whose ``fileno``
  raises ``OSError`` or ``ValueError``, returns quietly with no exception;
* no file descriptor is leaked: the temporary ``os.devnull`` sink opened by
  the function is closed, so the set of open descriptors is unchanged.

Only temporary pipes (``os.pipe``) and temporary files
(``tempfile.NamedTemporaryFile``) are used; every descriptor and file is
closed in ``finally`` blocks.
"""

import os
import stat
import tempfile
import unittest

from llmtool.terminal import silence_broken_pipe


def is_devnull_descriptor(fd):
    """Return True when ``fd`` refers to the system devnull device."""
    mode = os.fstat(fd).st_mode
    if not stat.S_ISCHR(mode):
        return False
    devnull_mode = os.stat(os.devnull).st_mode
    return (os.major(mode), os.minor(mode)) == \
        (os.major(devnull_mode), os.minor(devnull_mode))


def open_fds():
    """Return the set of file descriptors open in this process.

    Prefers ``/proc/self/fd``; falls back to probing candidate descriptors
    with ``os.fstat`` on platforms without procfs. ``os.fstat`` is used
    (not ``os.fdopen``) because it raises no matter which access mode a
    descriptor was opened with and leaves no new object behind.
    """
    try:
        return {int(name) for name in os.listdir('/proc/self/fd')}
    except OSError:
        return {fd for fd in range(3, 1024) if _fd_is_open(fd)}


def _fd_is_open(fd):
    """Return True when this process has descriptor ``fd`` open."""
    try:
        os.fstat(fd)
        return True
    except OSError:
        return False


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
    """The temporary devnull sink is closed; no descriptor is left open."""

    def test_no_file_descriptor_is_leaked_for_a_real_descriptor(self):
        before = open_fds()
        read_fd, write_fd = os.pipe()
        write_stream = os.fdopen(write_fd, 'wb')
        try:
            silence_broken_pipe(write_stream)
            self.assertEqual(
                open_fds(), before | {read_fd, write_fd},
                'silence_broken_pipe leaked a file descriptor')
        finally:
            write_stream.close()
            os.close(read_fd)
        self.assertEqual(open_fds(), before,
                         'a file descriptor is still open after cleanup')

    def test_no_file_descriptor_is_leaked_for_a_quiet_exit(self):
        class NoFilenoStream:
            pass

        before = open_fds()
        silence_broken_pipe(NoFilenoStream())
        self.assertEqual(open_fds(), before,
                         'the quiet exit path leaked a file descriptor')


if __name__ == '__main__':
    unittest.main()
