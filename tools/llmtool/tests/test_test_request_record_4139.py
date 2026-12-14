"""#4139: the test-request record module builds and validates one shape."""

import ast
from pathlib import Path
import hashlib
import unittest

from llmtool import test_request_record as record


DIGEST = "a" * 64
PACKAGE = Path(__file__).resolve().parents[1] / "llmtool"
MODULE = PACKAGE / "test_request_record.py"


def _entry(exit_code=0, digest=DIGEST):
    return {"exit_code": exit_code, "output_sha256": digest}


class BuildTests(unittest.TestCase):
    def test_no_results_gives_count_zero_and_no_entries(self):
        self.assertEqual(record.build_test_request_record([]),
                         {"count": 0, "results": []})

    def test_one_result_keeps_its_exit_code_and_digest(self):
        self.assertEqual(record.build_test_request_record([(1, DIGEST)]),
                         {"count": 1, "results": [_entry(1, DIGEST)]})

    def test_several_results_keep_their_order(self):
        results = [(0, "a" * 64), (2, "b" * 64), (0, "c" * 64)]
        built = record.build_test_request_record(results)
        self.assertEqual(built["count"], 3)
        self.assertEqual([entry["exit_code"] for entry in built["results"]],
                         [0, 2, 0])
        self.assertEqual([entry["output_sha256"] for entry in built["results"]],
                         [digest for _, digest in results])


class RoundTripTests(unittest.TestCase):
    def test_every_built_record_is_accepted(self):
        for results in ([], [(0, DIGEST)], [(1, "b" * 64), (0, "c" * 64)]):
            with self.subTest(count=len(results)):
                built = record.build_test_request_record(results)
                self.assertIs(record.validate_test_request_record(built), True)


class RefusalTests(unittest.TestCase):
    def assertRefused(self, value):
        with self.assertRaises(record.TestRequestRecordError) as raised:
            record.validate_test_request_record(value)
        error = raised.exception
        self.assertEqual(error.code, record.RECORD_ERROR_CODE)
        self.assertEqual(str(error), record.RECORD_ERROR_CODE)
        return str(error)

    def test_refuses_a_value_that_is_not_a_mapping(self):
        for value in (None, [], "record", 7):
            with self.subTest(kind=type(value).__name__):
                message = self.assertRefused(value)
                self.assertNotIn("record", message)

    def test_refuses_a_count_that_does_not_equal_the_entries(self):
        self.assertRefused({"count": 2, "results": []})
        self.assertRefused({"count": 0, "results": [_entry()]})

    def test_refuses_an_exit_code_that_is_not_a_whole_number(self):
        for exit_code in (1.5, "0", None):
            with self.subTest(exit_code=exit_code):
                self.assertRefused({"count": 1,
                                    "results": [_entry(exit_code)]})

    def test_refuses_a_truth_value_where_a_whole_number_belongs(self):
        for exit_code in (True, False):
            with self.subTest(exit_code=exit_code):
                self.assertRefused({"count": 1,
                                    "results": [_entry(exit_code)]})
        self.assertRefused({"count": True, "results": []})

    def test_refuses_a_digest_that_is_not_64_lowercase_hex(self):
        for digest in ("A" * 64, "a" * 63, "a" * 65, "g" * 64, 7):
            with self.subTest(digest=digest):
                message = self.assertRefused({"count": 1,
                                              "results": [_entry(digest=digest)]})
                self.assertNotIn(str(digest), message)

    def test_refuses_unknown_or_missing_keys(self):
        self.assertRefused({"count": 0, "results": [], "other": 1})
        self.assertRefused({"count": 1,
                            "results": [dict(_entry(), other=1)]})
        for value in ({"count": 0}, {"results": []}, {}):
            with self.subTest(missing=sorted(value)):
                self.assertRefused(value)
        for entry in ({"exit_code": 0}, {"output_sha256": DIGEST}, {}):
            with self.subTest(missing_entry=sorted(entry)):
                self.assertRefused({"count": 1, "results": [entry]})
        self.assertRefused({"count": 1, "results": ["not a mapping"]})


def _screen(text):
    return f"[screened:{len(text)}]"


class SummarizeTests(unittest.TestCase):
    def test_short_output_is_wholly_excerpted_and_digest_covers_it(self):
        output = b"hello test run"
        response, result = record.summarize_test_request(
            0, output, 1000, _screen)
        self.assertEqual(response,
                         {"exit_code": 0, "excerpt": "[screened:14]"})
        self.assertEqual(result,
                         (0, hashlib.sha256(output).hexdigest()))

    def test_long_output_is_excerpted_from_its_end(self):
        output = b"filler " * 9 + b"the outcome"
        response, result = record.summarize_test_request(2, output, 10,
                                                         _screen)
        self.assertEqual(response["exit_code"], 2)
        self.assertEqual(response["excerpt"], "[screened:10]")
        self.assertEqual(result,
                         (2, hashlib.sha256(output).hexdigest()))

    def test_empty_output_yields_an_empty_excerpt(self):
        response, result = record.summarize_test_request(0, b"", 5, _screen)
        self.assertEqual(response, {"exit_code": 0, "excerpt": "[screened:0]"})
        self.assertEqual(result[0], 0)
        self.assertEqual(result[1], "e3b0c44298fc1c149afbf4c8996fb924"
                                     "27ae41e4649b934ca495991b7852b855")

    def test_undecodable_bytes_are_replaced_before_the_excerpt(self):
        response, result = record.summarize_test_request(0, b"ab\xff", 20,
                                                         _screen)
        self.assertEqual(response["excerpt"], "[screened:3]")
        self.assertEqual(result,
                         (0, hashlib.sha256(b"ab\xff").hexdigest()))

    def test_the_screen_result_is_the_excerpt(self):
        response, _ = record.summarize_test_request(0, b"data", 5,
                                                    lambda tail: tail[::-1])
        self.assertEqual(response["excerpt"], "atad")

    def test_the_result_pair_is_accepted_by_the_record_builder(self):
        for output in (b"hello test run", b"filler " * 9 + b"the outcome"):
            with self.subTest(size=len(output)):
                response, result = record.summarize_test_request(
                    1, output, 10, _screen)
                record.validate_test_request_record(
                    record.build_test_request_record([result]))
                self.assertEqual(response["exit_code"], result[0])

    def test_refuses_an_exit_code_that_is_not_a_whole_number(self):
        for exit_code in (1.5, "0", None, True):
            with self.subTest(exit_code=exit_code):
                message = self.assertSummarizeRefused(exit_code=exit_code)
                self.assertNotIn(str(exit_code), message)

    def test_refuses_an_output_that_is_not_bytes(self):
        for output in ("bytes", b"one".hex(), None, 7):
            with self.subTest(kind=type(output).__name__):
                message = self.assertSummarizeRefused(output=output)
                self.assertNotIn(str(output), message)

    def test_refuses_a_limit_that_is_not_a_positive_whole_number(self):
        for limit in (-1, 0, 1.5, "5", None, True):
            with self.subTest(limit=limit):
                message = self.assertSummarizeRefused(limit=limit)
                self.assertNotIn(str(limit), message)

    def test_refuses_a_rule_that_cannot_be_called(self):
        for screen in (None, "screen", 5, b"screen", 7.0):
            with self.subTest(kind=type(screen).__name__):
                message = self.assertSummarizeRefused(screen=screen)
                self.assertNotIn(str(screen), message)

    def assertSummarizeRefused(self, **arguments):
        kwargs = {"exit_code": 0, "output": b"one", "limit": 5,
                  "screen": _screen}
        kwargs.update(arguments)
        with self.assertRaises(record.TestRequestRecordError) as raised:
            record.summarize_test_request(**kwargs)
        error = raised.exception
        self.assertEqual(error.code, record.RECORD_ERROR_CODE)
        self.assertEqual(str(error), record.RECORD_ERROR_CODE)
        return str(error)


class IsolationTests(unittest.TestCase):
    def test_module_imports_no_other_llmtool_module(self):
        tree = ast.parse(MODULE.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotEqual(alias.name.split(".")[0], "llmtool")
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0)
                self.assertNotEqual((node.module or "").split(".")[0], "llmtool")

    def test_exact_record_importers(self):
        users = []
        for path in sorted(PACKAGE.rglob("*.py")):
            if path == MODULE:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            if _imports_record(tree):
                users.append(path.relative_to(PACKAGE).as_posix())
        self.assertEqual(users, ["task_store.py", "test_request_offer.py"])


def _imports_record(tree):
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and node.args and
                isinstance(node.args[0], ast.Constant) and
                node.args[0].value in (".test_request_record", "llmtool.test_request_record")):
            return True
        if isinstance(node, ast.Import):
            if any(alias.name.split(".")[-1] == "test_request_record"
                   for alias in node.names):
                return True
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module.split(".")[-1] == "test_request_record":
                return True
            if module in ("", "llmtool") and any(
                    alias.name == "test_request_record" for alias in node.names):
                return True
    return False


if __name__ == "__main__":
    unittest.main()
