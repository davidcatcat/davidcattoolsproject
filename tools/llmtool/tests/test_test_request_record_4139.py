"""#4139: the test-request record module builds and validates one shape."""

import ast
from pathlib import Path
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

    def test_no_llmtool_module_imports_it_yet(self):
        for path in sorted(PACKAGE.rglob("*.py")):
            if path == MODULE:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            self.assertFalse(_imports_record(tree), path.name)


def _imports_record(tree):
    for node in ast.walk(tree):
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
