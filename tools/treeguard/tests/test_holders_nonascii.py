"""Tests for lsof escape handling in the worktree holder check.

lsof prints non-ASCII bytes as backslash escapes (``\\xNN``) instead of the
raw bytes.  These tests pin that the holder check unescapes such paths before
comparing them with the worktree path, and that a path which cannot be turned
back into bytes is answered UNKNOWN rather than NONE.

The test module is discoverable with ``unittest discover -s
tools/treeguard/tests`` and needs neither a package marker file nor lsof.
The process runner is replaced, so no real lsof is started.  Every file the
tests create lives in a temporary directory made and removed by the test.
"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_MODULE_ROOT = Path(__file__).resolve().parents[1]
if str(_MODULE_ROOT) not in sys.path:
    sys.path.insert(0, str(_MODULE_ROOT))

from treeguard import holders  # noqa: E402


def _field_output(groups):
    """Build lsof ``-F pfn`` output from (pid, [(kind, path), ...]) groups."""

    lines = []
    for pid, uses in groups:
        lines.append('p%d' % pid)
        for kind, path in uses:
            lines.append('f%s' % kind)
            lines.append('n%s' % path)
    return '\n'.join(lines) + '\n'


def _lsof_escape(raw):
    """Escape *raw* (bytes) the way lsof prints non-ASCII bytes."""

    return ''.join('\\x%02x' % byte if byte > 0x7f else chr(byte)
                   for byte in raw)


class NonAsciiHolderTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root = self.base / 'wörktrée'
        self.root.mkdir()
        self.lsof = self.base / 'lsof'
        self.lsof.write_text('synthetic fake lsof, never executed\n',
                             encoding='utf-8')
        self.lsof.chmod(0o700)

    def _check(self, stdout='', returncode=0):
        calls = []

        def runner(argv, timeout):
            calls.append((argv, timeout))
            return subprocess.CompletedProcess(argv, returncode, stdout, '')

        with patch.object(holders, 'LSOF_PATHS', (str(self.lsof),)), \
                patch.object(holders, '_run_process', runner):
            answer = holders.find_worktree_holders(str(self.root))
        return answer

    def assert_unknown(self, answer, reason):
        self.assertIsInstance(answer, holders.HolderAnswer)
        self.assertEqual(answer.state, holders.STATE_UNKNOWN)
        self.assertEqual(answer.reason, reason)
        self.assertEqual(answer.pids, ())

    def test_escaped_nonascii_holder_is_reported(self):
        name = self.root / 'módulo_è'
        path_bytes = os.fsencode(str(name))
        self.assertIn(b'\xc3\xb6', os.fsencode(str(self.root)))
        stdout = _field_output([
            (11, [('cwd', _lsof_escape(os.fsencode(str(self.root))))]),
            (12, [('txt', _lsof_escape(path_bytes))]),
        ])
        answer = self._check(stdout=stdout)
        self.assertIsInstance(answer, holders.HolderAnswer)
        self.assertEqual(answer.state, holders.STATE_HOLDERS)
        self.assertEqual(answer.pids, (11, 12))
        self.assertIsNone(answer.reason)

    def test_unescaped_nonascii_path_still_counts(self):
        stdout = _field_output([
            (21, [('txt', str(self.root / 'inner' / 'file.py'))]),
        ])
        answer = self._check(stdout=stdout)
        self.assertEqual(answer.state, holders.STATE_HOLDERS)
        self.assertEqual(answer.pids, (21,))

    def test_escaped_path_outside_the_worktree_is_not_a_holder(self):
        outside = self.base / 'elsewörhe'
        stdout = _field_output([
            (31, [('txt', _lsof_escape(os.fsencode(str(outside))))]),
        ])
        answer = self._check(stdout=stdout)
        self.assertEqual(answer.state, holders.STATE_NONE)
        self.assertEqual(answer.pids, ())

    def test_unescapable_path_is_unknown_never_none(self):
        for label, stdout in (
                ('invalid hexadecimal digits',
                 b'p41\nf3\nn/tmp/x\\xGG\n'),
                ('lone backslash',
                 b'p41\nf3\nn/tmp/x\\\n'),
                ('escape cut short at end of field',
                 b'p41\nf3\nn/tmp/x\\x4\n')):
            with self.subTest(label=label):
                answer = self._check(stdout=stdout)
                self.assert_unknown(answer, holders.REASON_LSOF_UNESCAPABLE)

    def test_unescapable_entry_is_unknown_even_with_a_real_holder(self):
        holder = _field_output(
            [(51, [('cwd', _lsof_escape(os.fsencode(str(self.root))))])])
        outside = _field_output(
            [(52, [('txt', _lsof_escape(os.fsencode(
                str(self.base / 'elsewörhe'))))])])
        bad = b'p53\nf3\nn/tmp/x\\xZZ\n'
        answer = self._check(
            stdout=holder.encode('utf-8') + outside.encode('utf-8') + bad)
        self.assert_unknown(answer, holders.REASON_LSOF_UNESCAPABLE)

    def test_unescape_round_trips_escapes_and_ascii(self):
        raw = 'wörktrée/ü'.encode('utf-8')
        self.assertEqual(holders._unescape_lsof_path(
            _lsof_escape(raw)), raw)
        self.assertEqual(holders._unescape_lsof_path('/tmp/ascii'),
                         b'/tmp/ascii')
        self.assertIsNone(holders._unescape_lsof_path('/tmp/\\xGG'))
        self.assertIsNone(holders._unescape_lsof_path('/tmp/\\x1'))
        self.assertIsNone(holders._unescape_lsof_path('/tmp/\\n'))
        self.assertIsNone(holders._unescape_lsof_path('/tmp/\\'))


if __name__ == '__main__':
    unittest.main()
