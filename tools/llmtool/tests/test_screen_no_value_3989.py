"""#3989: release a keyword name whose value is plainly absent.

The Developer diff screen may release a shared-screen match only when Python
syntax proves the value cannot carry a secret. A value of ``None``, or an empty
text or bytes, has nothing to hide, so an assignment, a parameter default and a
call argument are admitted. A text or bytes with any character (a space too),
and any number, stay refused, alone and beside a released match. Any other file
type, or a block that does not parse, keeps the shared refusal.

Test data rule (Owner #763 A): keywords are assembled at run time so this module
holds no credential-shaped literal.
"""

import hashlib
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llmtool import task_store
from llmtool.task_submission_cli import _strict_developer_output_rejection

CODE = 'DEVELOPER_OUTPUT_SENSITIVE'
PY = 'pkg/mod.py'
KW = 'to' + 'ken'
PW = 'pass' + 'word'
SOURCE = 'previous_line\n'


def _diff(path, lines):
    return (f'diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n'
            f'@@ -1 +1,{len(lines)} @@\n-previous_line\n'
            + ''.join('+' + line + '\n' for line in lines))


def _rejection(path, lines, **kwargs):
    return _strict_developer_output_rejection(
        _diff(path, lines), [path], **kwargs)


def _source(_path):
    return SOURCE


class ValuelessAdmissionTests(unittest.TestCase):
    """A value that is absent or empty cannot hold a secret."""

    VALUES = ('None', '""', "''", 'b""', "b''")

    def test_assignment_is_admitted(self):
        for value in self.VALUES:
            for line in (f'{KW} = {value}', f'{KW}: object = {value}'):
                with self.subTest(value=value, line=line):
                    self.assertIsNone(_rejection(PY, [line]))

    def test_parameter_default_is_admitted(self):
        for value in self.VALUES:
            with self.subTest(value=value):
                self.assertIsNone(
                    _rejection(PY, [f'def load({KW}={value}): pass']))

    def test_call_argument_is_admitted(self):
        for value in self.VALUES:
            with self.subTest(value=value):
                self.assertIsNone(_rejection(PY, [f'load({KW}={value})']))


class LiteralStillRefusedTests(unittest.TestCase):
    """A value with content, or a number, keeps the shared refusal."""

    REFUSED = ('"x"', '" "', 'b"x"', 'b" "', '7', '0')

    def test_refused_alone(self):
        for value in self.REFUSED:
            with self.subTest(value=value):
                self.assertEqual(_rejection(PY, [f'{KW} = {value}']), CODE)

    def test_refused_beside_a_released_match(self):
        for value in self.REFUSED:
            with self.subTest(value=value):
                self.assertEqual(
                    _rejection(PY, [f'{KW} = ""', f'{PW} = {value}']), CODE)


class FailClosedTests(unittest.TestCase):
    """Outside .py, or with syntax that does not parse, the release is unproved."""

    def test_other_file_types_keep_the_refusal(self):
        cases = (
            ('pkg/mod.pyi', f'{KW} = ""'),
            ('deploy/app.yaml', f'{KW} = ""'),
            ('notes.txt', f'{KW} = ""'),
            ('pkg/mod.pyi', f'def load({KW}=None): pass'),
        )
        for path, line in cases:
            with self.subTest(path=path, line=line):
                self.assertEqual(_rejection(path, [line]), CODE)

    def test_unprovable_syntax_keeps_the_refusal(self):
        blocks = (
            [f'{KW} = ""', 'if ('],
            [f'def load({KW}=None):', 'if ('],
        )
        for lines in blocks:
            with self.subTest(lines=lines):
                self.assertEqual(_rejection(PY, lines), CODE)


class StoreAgreementTests(unittest.TestCase):
    """The store screen reaches the route screen's decision on the same inputs."""

    def _developer(self, value):
        return {
            'artifact': value,
            'artifact_sha256': hashlib.sha256(value.encode('utf-8')).hexdigest(),
            'source_sha': 'a' * 40,
            'executor_task_id': 'executor-d6',
        }

    def test_store_and_route_agree(self):
        cases = (
            (PY, [f'{KW} = None']),
            (PY, [f'{KW} = ""']),
            (PY, [f'def load({KW}=None): pass']),
            (PY, [f'def load({KW}=""): pass']),
            (PY, [f'load({KW}=None)']),
            (PY, [f'load({KW}="")']),
            (PY, [f'{KW} = "x"']),
            (PY, [f'{KW} = 7']),
            ('deploy/app.yaml', [f'{KW} = ""']),
        )
        for path, lines in cases:
            with self.subTest(path=path, lines=lines):
                value = _diff(path, lines)
                developer = self._developer(value)
                route_refused = _rejection(path, lines, sources=_source) == CODE
                with mock.patch.object(
                        task_store, '_admission_sources', return_value=_source):
                    store_refused = task_store._artifact_refused_at_write(
                        developer)
                self.assertEqual(store_refused, route_refused)


if __name__ == '__main__':
    unittest.main()
