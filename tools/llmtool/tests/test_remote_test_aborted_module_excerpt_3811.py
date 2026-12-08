"""#3811: an aborted module keeps a bounded filtered tail as its failure excerpt.

The remote script's ``failure_excerpt`` is compiled from ``remote_test`` and
called in memory. No test writes a file outside a temporary directory, starts
a network or SSH connection, or uses credential-shaped data.
"""

import ast
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from llmtool import remote_test  # noqa: E402

SHA = 'a' * 40
WORK = '/tmp/llmtool-remote-test.Abc123'
HOME = '/tmp/llmtool-remote-home.Abc123'
LOG_PATH = '/tmp/llmtool-remote-log.Abc123/remote-test.log'
MODULE = 'test_aborted_module'


def excerpt_namespace(sensitive=None):
    parsed = ast.parse(remote_test._REMOTE_SCRIPT)
    sensitive_node = next(
        node for node in parsed.body
        if isinstance(node, ast.Assign) and
        any(isinstance(target, ast.Name) and target.id == 'SENSITIVE'
            for target in node.targets))
    helper = next(
        node for node in parsed.body
        if isinstance(node, ast.FunctionDef) and node.name == 'failure_excerpt')
    namespace = {'re': re, '_emitted_sensitive': remote_test._emitted_sensitive}
    exec(compile(ast.Module(body=[sensitive_node, helper], type_ignores=[]),
                 '<remote-excerpt-3811>', 'exec'), namespace)
    if sensitive is not None:
        namespace['SENSITIVE'] = sensitive
    return namespace


def failure_excerpt(output, stderr='', sensitive=None):
    namespace = excerpt_namespace(sensitive)
    return namespace['failure_excerpt'](
        [output.encode('utf-8'), stderr.encode('utf-8')], WORK, HOME)


def receipt_bytes(excerpt):
    receipt = {
        'result': 'FAIL', 'exit_code': 1, 'source_sha': SHA, 'tree': 'c' * 40,
        'fetch_head': SHA, 'modules': [MODULE], 'identity': {'uid': 65534},
        'started_at': '2026-12-08T00:00:00Z', 'ended_at': '2026-12-08T00:00:01Z',
        'elapsed_s': 1.0, 'ran_total': 0, 'final': ['NO_FINAL'],
        'failures': [MODULE], 'log_bytes': 0, 'log_sha256': 'd' * 64,
        'remote_log_path': LOG_PATH, 'failure_excerpt': excerpt,
    }
    return json.dumps(receipt, separators=(',', ':')).encode('utf-8')


class AbortedModuleExcerptTests(unittest.TestCase):
    def test_bare_traceback_tail_keeps_the_last_line(self):
        stderr = (
            'Traceback (most recent call last):\n'
            f'  File "{WORK}/tests/{MODULE}.py", line 7, in <module>\n'
            '    raise RuntimeError("boom")\n'
            'RuntimeError: boom'
        )
        excerpt = failure_excerpt('', stderr)
        self.assertTrue(excerpt)
        self.assertEqual(excerpt.splitlines()[-1], 'RuntimeError: boom')
        self.assertIn('<REMOTE_WORKDIR>/tests/' + MODULE + '.py', excerpt)

    def test_tail_applies_the_same_per_line_screen(self):
        marker = re.compile('DROP_MARKER_LINE')
        output = (
            'Traceback (most recent call last):\n'
            '  File "module.py", line 7, in <module>\n'
            'DROP_MARKER_LINE should be removed\n'
            'RuntimeError: boom'
        )
        excerpt = failure_excerpt(output, sensitive=marker)
        self.assertNotIn('DROP_MARKER_LINE', excerpt)
        self.assertIn('RuntimeError: boom', excerpt)

    def test_filtered_report_block_does_not_fall_back_to_module_output(self):
        marker = re.compile('HIDDEN')
        report = (
            'FAIL: HIDDEN (test_mod.Case)\n'
            'HIDDEN traceback detail\n'
            'HIDDEN assertion detail\n'
            '----------------------------------------------------------------------\n'
        )
        excerpt = failure_excerpt(
            'RuntimeError: unrelated tail\n', report, sensitive=marker)
        self.assertEqual(excerpt, '')
        self.assertNotIn('unrelated tail', excerpt)

    def test_long_tail_stays_bounded_and_the_validator_accepts_it(self):
        cases = (
            ('line-bound', '\n'.join(
                f'short detail {index:03d} ' + ('x' * 40) for index in range(80))),
            ('byte-bound', '\n'.join(
                f'long detail {index:03d} ' + ('y' * 200) for index in range(40))),
        )
        for name, body in cases:
            with self.subTest(name=name):
                output = body + '\nRuntimeError: boom'
                excerpt = failure_excerpt(output)
                self.assertEqual(excerpt.splitlines()[-1], 'RuntimeError: boom')
                self.assertLessEqual(len(excerpt.splitlines()), 40)
                self.assertLessEqual(len(excerpt.encode('utf-8')), 4096)
                if name == 'line-bound':
                    self.assertEqual(len(excerpt.splitlines()), 40)
                else:
                    self.assertLess(len(excerpt.splitlines()), 40)
                parsed = remote_test._validate_remote_receipt(
                    receipt_bytes(excerpt), sha=SHA, modules=(MODULE,))
                self.assertIsNotNone(parsed)
                self.assertEqual(parsed['failure_excerpt'], excerpt)

    def test_oversized_final_traceback_line_stays_non_empty(self):
        output = (
            'Traceback (most recent call last):\n'
            'RuntimeError: ' + ('z' * 5000)
        )
        excerpt = failure_excerpt(output)
        self.assertTrue(excerpt)
        self.assertTrue(excerpt.startswith('RuntimeError: '))
        self.assertLessEqual(len(excerpt.splitlines()), 40)
        self.assertLessEqual(len(excerpt.encode('utf-8')), 4096)
        parsed = remote_test._validate_remote_receipt(
            receipt_bytes(excerpt), sha=SHA, modules=(MODULE,))
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed['failure_excerpt'], excerpt)

    def test_multiple_aborted_modules_each_keep_a_tail(self):
        first = ('\n'.join(
            f'first module detail {index:03d}' for index in range(60))
            + '\nRuntimeError: first boom')
        second = (
            'Traceback (most recent call last):\n'
            f'  File "{WORK}/tests/test_second_module.py", line 7, in <module>\n'
            '    raise ValueError("second")\n'
            'ValueError: second boom'
        )
        namespace = excerpt_namespace()
        excerpt = namespace['failure_excerpt'](
            [first.encode('utf-8'), b'', second.encode('utf-8'), b''], WORK, HOME)
        self.assertIn('RuntimeError: first boom', excerpt)
        self.assertIn('ValueError: second boom', excerpt)
        self.assertIn(
            '<REMOTE_WORKDIR>/tests/test_second_module.py', excerpt)
        self.assertLessEqual(len(excerpt.splitlines()), 40)
        self.assertLessEqual(len(excerpt.encode('utf-8')), 4096)
        parsed = remote_test._validate_remote_receipt(
            receipt_bytes(excerpt), sha=SHA, modules=(MODULE,))
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed['failure_excerpt'], excerpt)

    def test_report_block_is_preserved_before_aborted_module_tail(self):
        # #3811 F1 (v4): a 39-line unittest report block must survive byte for
        # byte; the aborted module keeps the one remaining line (its final
        # traceback line) instead of shrinking the report.
        report_lines = (
            ['FAIL: test_first (test_first.Case.test_first)',
             'Traceback (most recent call last):',
             '  File "test_first.py", line 9, in test_first',
             'AssertionError: first']
            + [f'  report detail {index:03d}' for index in range(35)])
        separator = '-' * 70
        report = (
            report_lines[0] + '\n' + separator + '\n'
            + '\n'.join(report_lines[1:]) + '\n' + separator + '\n'
        )
        aborted = (
            'Traceback (most recent call last):\n'
            f'  File "{WORK}/tests/test_second_module.py", line 7, in <module>\n'
            '    raise ValueError("second")\n'
            'ValueError: second boom'
        )
        namespace = excerpt_namespace()
        excerpt = namespace['failure_excerpt'](
            [report.encode('utf-8'), b'', aborted.encode('utf-8'), b''], WORK, HOME)
        expected_report = '\n'.join(report_lines)
        # The report-only excerpt is unchanged, and the mixed excerpt starts
        # with that exact report prefix.
        self.assertEqual(failure_excerpt(report), expected_report)
        self.assertTrue(excerpt.startswith(expected_report + '\n'))
        self.assertEqual(
            excerpt.splitlines()[len(report_lines):],
            ['ValueError: second boom'])
        self.assertEqual(len(excerpt.splitlines()), 40)
        self.assertLessEqual(len(excerpt.encode('utf-8')), 4096)
        parsed = remote_test._validate_remote_receipt(
            receipt_bytes(excerpt), sha=SHA, modules=(MODULE,))
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed['failure_excerpt'], excerpt)

    def test_unittest_report_block_excerpt_is_unchanged(self):
        output = (
            'FAIL: test_expected (test_remote_test.Case)\n'
            'Traceback (most recent call last):\n'
            f'  File "{WORK}/test.py", line 9\n'
            'AssertionError: expected value\n'
            '----------------------------------------------------------------------\n'
        )
        expected = (
            'FAIL: test_expected (test_remote_test.Case)\n'
            'Traceback (most recent call last):\n'
            '  File "<REMOTE_WORKDIR>/test.py", line 9\n'
            'AssertionError: expected value'
        )
        self.assertEqual(failure_excerpt(output), expected)

    def test_passing_run_still_emits_no_failure_excerpt(self):
        self.assertIn(
            'if result!="PASS": receipt["failure_excerpt"]=failure_excerpt(',
            remote_test._REMOTE_SCRIPT)
        passing = json.loads(receipt_bytes('RuntimeError: boom').decode('utf-8'))
        passing.update(result='PASS', exit_code=0)
        self.assertIsNone(remote_test._validate_remote_receipt(
            json.dumps(passing, separators=(',', ':')).encode('utf-8'),
            sha=SHA, modules=(MODULE,)))


if __name__ == '__main__':
    unittest.main()
