"""#2119 WP-1 part (b): _validate_remote_receipt takes an optional module_results field."""
import json
import sys
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from llmtool import remote_test as rt  # noqa: E402

SHA = 'b' * 40
MODULES = ('test_a', 'test_b')
LOG_PATH = '/tmp/llmtool-remote-log.Abc123/remote-test.log'


def raw(result='PASS', **changes):
    body = dict(result=result, exit_code=0 if result == 'PASS' else 1, source_sha=SHA)
    body.update(tree='c' * 40, fetch_head=SHA, modules=list(MODULES), identity=dict(uid=65534))
    body.update(started_at='2026-11-16T00:00:00Z', ended_at='2026-11-16T00:00:01Z', elapsed_s=1.0)
    body.update(ran_total=5, final=['OK', 'OK'], failures=[], log_bytes=0, log_sha256='d' * 64)
    body.update(remote_log_path=LOG_PATH)
    body.update(changes)
    return json.dumps(body, separators=(',', ':')).encode()


def results(first='OK', second='OK', ran=(2, 3)):
    one = dict(module='test_a', ran=ran[0], skipped=0, final=first)
    return [one, dict(module='test_b', ran=ran[1], skipped=0, final=second)]


def validate(data):
    return rt._validate_remote_receipt(data, sha=SHA, modules=MODULES)


class ValidatorModuleResultsTests(unittest.TestCase):
    def test_legacy_receipt_is_still_accepted(self):
        parsed = validate(raw())
        self.assertIsNotNone(parsed)
        self.assertNotIn('module_results', parsed)

    def test_valid_module_results_are_kept(self):
        parsed = validate(raw(module_results=results()))
        self.assertEqual(parsed['module_results'], results())

    def test_fail_with_excerpt_and_module_results_is_accepted(self):
        final = ['OK', 'FAILED (failures=1)']
        entries = results(second='FAILED (failures=1)')
        extra = dict(failures=['test_b'], module_results=entries, failure_excerpt='AssertionError')
        parsed = validate(raw('FAIL', final=final, **extra))
        self.assertEqual(parsed['module_results'], entries)

    def test_inconsistent_module_results_are_refused(self):
        self.assertIsNone(validate(raw(module_results=results(ran=(2, 4)))))
        self.assertIsNone(validate(raw(module_results=results()[:1])))
        self.assertIsNone(validate(raw(module_results={})))

    def test_pass_accepts_modules_regardless_of_their_skipped_count(self):
        entries = [
            dict(module='test_a', ran=0, skipped=1, final='OK (skipped=1)'),
            dict(module='test_b', ran=8, skipped=5, final='OK (skipped=5)'),
        ]
        parsed = validate(raw(
            ran_total=8, final=['OK (skipped=1)', 'OK (skipped=5)'],
            module_results=entries))

        self.assertEqual(parsed['module_results'], entries)
        self.assertTrue(rt.pass_receipt_covers(parsed, MODULES))

    def test_pass_with_no_test_ran_anywhere_is_refused(self):
        entries = [
            dict(module='test_a', ran=0, skipped=2, final='OK (skipped=2)'),
            dict(module='test_b', ran=0, skipped=4, final='OK (skipped=4)'),
        ]
        self.assertIsNone(validate(raw(
            ran_total=0, final=['OK (skipped=2)', 'OK (skipped=4)'],
            module_results=entries)))
        receipt = dict(
            result='PASS', modules=list(MODULES),
            final=['OK (skipped=2)', 'OK (skipped=4)'], ran_total=0,
            module_results=entries, failures=[])
        self.assertFalse(rt.pass_receipt_covers(receipt, MODULES))

    def test_legacy_receipt_applies_run_totals_using_its_skipped_count(self):
        # A legacy receipt has no module_results, so its final line supplies the
        # skipped count and the run's Ran total must be greater than it.
        receipt = dict(result='PASS', modules=['test_a'],
                       final=['OK (skipped=5)'], ran_total=6, failures=[])
        self.assertTrue(rt.pass_receipt_covers(receipt, ('test_a',)))
        for total in (5, 3, 1, 0):
            with self.subTest(ran_total=total):
                self.assertFalse(rt.pass_receipt_covers(
                    dict(receipt, ran_total=total), ('test_a',)))
        self.assertFalse(rt.pass_receipt_covers(
            dict(receipt, final=['OK (skipped=1)'], ran_total=1), ('test_a',)))

    def test_unknown_extra_field_is_still_refused(self):
        self.assertIsNone(validate(raw(module_results=results(), note='x')))
        self.assertIsNone(validate(raw(note='x')))

    def test_oversized_integer_is_refused_not_raised(self):
        big = b'9' * 5000
        self.assertIsNone(validate(b'{"ran_total":' + big + b'}'))
        data = raw(module_results=results()).replace(b'"ran":2', b'"ran":' + big)
        self.assertIsNone(validate(data))

    def test_deeply_nested_json_is_refused_not_raised(self):
        nested = b'[' * 16000 + b'0' + b']' * 16000
        self.assertIsNone(validate(nested))
        marker = b'"module_results":['
        data = raw(module_results=results()).replace(marker, marker + nested + b',', 1)
        self.assertIsNone(validate(data))

    def test_parser_errors_are_contained_but_interrupts_propagate(self):
        for error in (MemoryError, RecursionError, OverflowError):
            with self.subTest(error=error.__name__):
                with mock.patch.object(rt.json, 'loads', side_effect=error):
                    self.assertIsNone(validate(raw()))
        for error in (KeyboardInterrupt, SystemExit):
            with self.subTest(error=error.__name__):
                with mock.patch.object(rt.json, 'loads', side_effect=error):
                    with self.assertRaises(error):
                        validate(raw())


if __name__ == '__main__':
    unittest.main()
