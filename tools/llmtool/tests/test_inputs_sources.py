"""#3346: edge tests for llmtool.inputs source selection and decoding.

Pins the validate_input_sources / read_input rules at their boundary and
one step past it:

- source selection: text and --file together are refused; text or --file
  together with a real pipe or socket stdin that holds queued data are
  refused, while an empty pipe is accepted;
- size: exactly 16 MiB passes and 16 MiB + 1 byte is refused;
- encoding: valid UTF-8 passes and non-UTF-8 bytes are refused;
- control characters: tab, LF, CR, FF and ESC pass and any other C0
  control character is refused;
- --file target: a regular file passes and a directory (or a missing
  path) is refused;
- content: non-blank input passes and whitespace-only input is refused.

Every refusal is an LLMToolError. All input is synthetic; every file lives
in a fresh temporary directory torn down after each test. No production
code is touched.
"""

import os
import shutil
import socket
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from llmtool.errors import LLMToolError
from llmtool.inputs import (INPUT_LIMIT, read_input,
                            validate_input_sources)

_LIMIT_PLUS_ONE = INPUT_LIMIT + 1


class PipeStdin:
    """A real pipe or socket descriptor behind a stdin-shaped interface.

    Exposes ``fileno()`` (used by the FIONREAD probe), ``isatty()`` and a
    ``buffer`` (used by the stdin read path).
    """

    def __init__(self, stream):
        self.buffer = stream

    def isatty(self):
        return False

    def fileno(self):
        return self.buffer.fileno()


def _tty():
    tty = Mock()
    tty.isatty.return_value = True
    return tty


class InputSourceEdgeTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="llmtool-inputs-"))
        self.addCleanup(shutil.rmtree, self.dir)

    def write_file(self, name, data):
        path = self.dir / name
        if isinstance(data, str):
            path.write_text(data, encoding="utf-8")
        else:
            path.write_bytes(data)
        return path

    # -- source selection ---------------------------------------------------

    def test_single_sources_validate(self):
        file = self.write_file("note.txt", "from file\n")
        tty = _tty()
        validate_input_sources("from text", None, tty)
        validate_input_sources(None, str(file), tty)
        validate_input_sources(None, None, tty)

    def test_text_and_file_together_refused(self):
        file = self.write_file("note.txt", "from file\n")
        with self.assertRaisesRegex(LLMToolError, "provide only one"):
            read_input("from text", str(file), _tty())

    def test_queued_pipe_with_text_refused(self):
        read_fd, write_fd = os.pipe()
        self.addCleanup(os.close, write_fd)
        reader = os.fdopen(read_fd, "rb")
        self.addCleanup(reader.close)
        pipe = PipeStdin(reader)
        self.assertTrue(stat.S_ISFIFO(os.fstat(reader.fileno()).st_mode))
        os.write(write_fd, b"queued synthetic data")
        with self.assertRaisesRegex(LLMToolError, "provide only one"):
            validate_input_sources("from text", None, pipe)
        with self.assertRaisesRegex(LLMToolError, "provide only one"):
            read_input("from text", None, pipe)

    def test_queued_pipe_with_file_refused(self):
        read_fd, write_fd = os.pipe()
        self.addCleanup(os.close, write_fd)
        reader = os.fdopen(read_fd, "rb")
        self.addCleanup(reader.close)
        pipe = PipeStdin(reader)
        os.write(write_fd, b"queued synthetic data")
        file = self.write_file("note.txt", "from file\n")
        with self.assertRaisesRegex(LLMToolError, "provide only one"):
            validate_input_sources(None, str(file), pipe)

    def test_empty_pipe_is_accepted(self):
        read_fd, write_fd = os.pipe()
        self.addCleanup(os.close, write_fd)
        reader = os.fdopen(read_fd, "rb")
        self.addCleanup(reader.close)
        pipe = PipeStdin(reader)
        self.assertTrue(stat.S_ISFIFO(os.fstat(reader.fileno()).st_mode))
        file = self.write_file("note.txt", "from file\n")
        validate_input_sources("from text", None, pipe)
        validate_input_sources(None, str(file), pipe)

    @unittest.skipUnless(os.name == "posix", "FIONREAD probe is POSIX-only")
    def test_queued_socket_with_text_refused(self):
        upstream, downstream = socket.socketpair()
        self.addCleanup(upstream.close)
        self.addCleanup(downstream.close)
        pipe = PipeStdin(downstream)
        self.assertTrue(stat.S_ISSOCK(os.fstat(downstream.fileno()).st_mode))
        upstream.send(b"queued synthetic data")
        with self.assertRaisesRegex(LLMToolError, "provide only one"):
            validate_input_sources("from text", None, pipe)

    # -- size ---------------------------------------------------------------

    def test_exactly_16_mib_passes_and_one_byte_more_is_refused(self):
        self.assertEqual(read_input("a" * INPUT_LIMIT, None, _tty()),
                         "a" * INPUT_LIMIT)
        with self.assertRaisesRegex(LLMToolError, r"exceeds 16 MiB"):
            read_input("a" * _LIMIT_PLUS_ONE, None, _tty())

    def test_stdin_size_boundary(self):
        stdin = Mock()
        stdin.isatty.return_value = False
        stdin.buffer.read.return_value = b"a" * INPUT_LIMIT
        self.assertEqual(read_input(None, None, stdin), "a" * INPUT_LIMIT)
        stdin.buffer.read.return_value = b"a" * _LIMIT_PLUS_ONE
        with self.assertRaisesRegex(LLMToolError, r"exceeds 16 MiB"):
            read_input(None, None, stdin)

    # -- encoding and control characters ------------------------------------

    def test_non_utf8_refused_and_valid_utf8_passes(self):
        bad = self.write_file("bad.bin", b"\xff\xfe\x80\x01")
        with self.assertRaisesRegex(LLMToolError, "UTF-8"):
            read_input(None, str(bad), _tty())
        good = self.write_file("good.txt", "héllo wörld\n")
        self.assertEqual(read_input(None, str(good), _tty()),
                         "héllo wörld\n")

    def test_control_character_allowlist(self):
        allowed = "x\t\n\r\f\x1b"
        self.assertEqual(read_input(allowed, None, _tty()), allowed)
        for char in ("\x00", "\x01", "\x0b", "\x1f"):
            with self.subTest(char=char):
                with self.assertRaisesRegex(
                        LLMToolError, "binary input is not supported"):
                    read_input("x" + char, None, _tty())

    # -- --file target --------------------------------------------------------

    def test_regular_file_passes(self):
        file = self.write_file("note.txt", "hello file\n")
        self.assertEqual(read_input(None, str(file), _tty()), "hello file\n")

    def test_directory_refused(self):
        directory = self.dir / "subdir"
        directory.mkdir()
        with self.assertRaisesRegex(LLMToolError, "readable regular file"):
            read_input(None, str(directory), _tty())

    def test_missing_file_refused(self):
        missing = self.dir / "absent.txt"
        with self.assertRaisesRegex(LLMToolError, "readable regular file"):
            read_input(None, str(missing), _tty())

    # -- content ---------------------------------------------------------------

    def test_blank_input_refused_and_non_blank_passes(self):
        for text in ("", "   \n\t", " \r\n\f\t "):
            with self.subTest(text=repr(text)):
                with self.assertRaisesRegex(LLMToolError, "input is empty"):
                    read_input(text, None, _tty())
        blank_file = self.write_file("blank.txt", " \n\t ")
        with self.assertRaisesRegex(LLMToolError, "input is empty"):
            read_input(None, str(blank_file), _tty())
        self.assertEqual(read_input(" ok \n", None, _tty()), " ok \n")


if __name__ == "__main__":
    unittest.main()
