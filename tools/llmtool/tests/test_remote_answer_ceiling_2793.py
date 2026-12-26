"""#2793: the module's own SSH transport stops at the answer ceiling.

No network and no real SSH. A local program named ``ssh`` is found first on
PATH and stands in for ssh, so its stdout can be an endless answer, an answer
exactly at the limit, or silence. Every test uses its own temporary folder.
"""

import os
import sys
import tempfile
import textwrap
import tracemalloc
import unittest
from pathlib import Path
from unittest import mock

from llmtool import remote_run_dir as rrd

USER = 'runner'
HOST = 'build-host.example'
DIRECTORY = '/tmp/llmtool-run-dir.' + 'e' * 32 + '/files'
LIMIT = rrd._SMALL_ANSWER_LIMIT
ANSWER = b'{"ok":true,"state":"ALREADY_GONE"}'


def _program(body):
    return '#!' + sys.executable + '\n' + textwrap.dedent(body).lstrip()


def _running(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class AnswerCeilingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / 'home'
        self.home.mkdir()
        self.config = self.home / 'config'
        self.config.mkdir()
        self.state = self.home / 'state'
        self.state.mkdir()
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.pid_file = self.root / 'ssh.pid'

    def _environment(self):
        return mock.patch.dict(os.environ, {
            'PATH': str(self.bin),
            'HOME': str(self.home),
            'XDG_CONFIG_HOME': str(self.config),
            'XDG_STATE_HOME': str(self.state),
        })

    def _write_ssh(self, body):
        path = self.bin / 'ssh'
        path.write_text(_program(body), encoding='utf-8')
        path.chmod(0o755)

    def _call(self, timeout):
        with self._environment():
            return rrd.remove(user=USER, host=HOST, directory=DIRECTORY, timeout=timeout)

    def _pid(self):
        return int(self.pid_file.read_text(encoding='ascii'))

    def test_an_answer_that_never_ends_is_stopped_at_the_limit_and_its_program_ends(self):
        self._write_ssh(f'''
            import os
            with open({str(self.pid_file)!r}, 'w', encoding='ascii') as handle:
                handle.write(str(os.getpid()))
            chunk = b'x' * 8192
            while True:
                os.write(1, chunk)
        ''')
        result = self._call(timeout=30)
        self.assertEqual(result, {'ok': False, 'code': 'ANSWER_TOO_LARGE'})
        self.assertFalse(_running(self._pid()))

    def test_an_answer_exactly_at_the_limit_is_accepted(self):
        answer = ANSWER + b' ' * (LIMIT - len(ANSWER))
        self.assertEqual(len(answer), LIMIT)
        self._write_ssh(f'''
            import os
            data = {answer!r}
            for start in range(0, len(data), 7):
                os.write(1, data[start:start + 7])
        ''')
        result = self._call(timeout=30)
        self.assertEqual(result, {'ok': True, 'state': 'ALREADY_GONE'})

    def test_the_reader_holds_one_buffer_for_an_answer_in_one_byte_pieces(self):
        answer = bytes(range(256)) * (2 * LIMIT // 256) + b'end'
        self.assertGreater(len(answer), rrd._SMALL_ANSWER_LIMIT)
        limit = len(answer)

        class Pieces:
            def __init__(self, width):
                self.width = width
                self.at = 0

            def read(self, size):
                piece = answer[self.at:self.at + self.width]
                self.at += len(piece)
                return piece

        def read_with_peak(width):
            holder = {}
            stream = Pieces(width)
            tracemalloc.start()
            try:
                rrd._read_bounded(stream, limit, holder)
                _, high = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
            return holder, high

        one_byte, one_byte_peak = read_with_peak(1)
        wide, wide_peak = read_with_peak(rrd._ANSWER_CHUNK)
        self.assertEqual(one_byte, {'out': answer})
        self.assertEqual(wide, {'out': answer})
        self.assertLess(one_byte_peak, 4 * len(answer))
        self.assertLess(one_byte_peak, 3 * wide_peak)

    def test_a_silent_program_ends_with_ssh_timeout_and_the_program_ends(self):
        self._write_ssh(f'''
            import os, time
            with open({str(self.pid_file)!r}, 'w', encoding='ascii') as handle:
                handle.write(str(os.getpid()))
            time.sleep(300)
        ''')
        result = self._call(timeout=5)
        self.assertEqual(result, {'ok': False, 'code': 'SSH_TIMEOUT'})
        self.assertFalse(_running(self._pid()))


if __name__ == '__main__':
    unittest.main()
