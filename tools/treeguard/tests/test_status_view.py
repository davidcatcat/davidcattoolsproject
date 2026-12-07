"""Unit tests for treeguard.status_view pure JSON view builders."""

import copy
import json
import sys
import unittest
from pathlib import Path

_TREEGUARD_ROOT = Path(__file__).resolve().parents[1]
if str(_TREEGUARD_ROOT) not in sys.path:
    sys.path.insert(0, str(_TREEGUARD_ROOT))

from treeguard import status_view  # noqa: E402


class StatusViewTests(unittest.TestCase):
    def setUp(self):
        self.valid_records = [
            {
                "worktree_path": "/tmp/wt-zeta",
                "branch": "feat/zeta",
                "base": "main",
                "head": "1111111",
                "lease_state": "LEASED",
                "extra_ignored": object(),
            },
            {
                "worktree_path": "/tmp/wt-alpha",
                "branch": "feat/alpha",
                "base": "main",
                "head": "2222222",
                "lease_state": "FREE",
                "notes": "synthetic-note",
            },
        ]

    def test_valid_list_and_status_views(self):
        list_view = status_view.build_list_view(self.valid_records)
        self.assertEqual(list_view["code"], status_view.CODE_LIST_OK)
        self.assertEqual(list_view["count"], 2)
        self.assertEqual(
            [item["worktree_path"] for item in list_view["records"]],
            ["/tmp/wt-alpha", "/tmp/wt-zeta"],
        )
        expected_keys = {
            "valid",
            "worktree_path",
            "branch",
            "base",
            "head",
            "lease_state",
        }
        for item in list_view["records"]:
            self.assertEqual(set(item.keys()), expected_keys)
            self.assertTrue(item["valid"])

        status_result = status_view.build_status_view(self.valid_records, "/tmp/wt-alpha")
        self.assertEqual(status_result["code"], status_view.CODE_STATUS_OK)
        self.assertEqual(status_result["worktree_path"], "/tmp/wt-alpha")
        self.assertEqual(set(status_result["record"].keys()), expected_keys)
        self.assertEqual(status_result["record"]["branch"], "feat/alpha")
        self.assertEqual(status_result["record"]["lease_state"], "FREE")

        json.dumps(list_view)
        json.dumps(status_result)

    def test_empty_records_and_unknown_path(self):
        list_view = status_view.build_list_view(())
        self.assertEqual(list_view["code"], status_view.CODE_LIST_OK)
        self.assertEqual(list_view["count"], 0)
        self.assertEqual(list_view["records"], [])

        not_found = status_view.build_status_view(self.valid_records, "/tmp/wt-missing")
        self.assertEqual(not_found["code"], status_view.CODE_STATUS_NOT_FOUND)
        self.assertEqual(not_found["worktree_path"], "/tmp/wt-missing")
        self.assertIsNone(not_found["record"])
        json.dumps(not_found)

    def test_invalid_records_marked_and_other_records_preserved(self):
        mixed = [
            {
                "worktree_path": "/tmp/wt-beta",
                "branch": "feat/beta",
                "base": "main",
                "head": "3333333",
                "lease_state": "LEASED",
            },
            {
                "worktree_path": "/tmp/wt-missing-field",
                "branch": "feat/missing",
                "base": "main",
                "head": "4444444",
            },
            {
                "worktree_path": "/tmp/wt-wrong-type",
                "branch": "feat/wrong",
                "base": "main",
                "head": 12345,
                "lease_state": "FREE",
            },
            {
                "worktree_path": "/tmp/wt-empty-val",
                "branch": "   ",
                "base": "main",
                "head": "5555555",
                "lease_state": "FREE",
            },
            "not-a-mapping",
        ]

        list_view = status_view.build_list_view(mixed)
        self.assertEqual(list_view["code"], status_view.CODE_LIST_HAS_INVALID)
        self.assertEqual(list_view["count"], 5)
        json.dumps(list_view)

        by_path = {
            item["worktree_path"]: item
            for item in list_view["records"]
            if item["worktree_path"] is not None
        }
        self.assertTrue(by_path["/tmp/wt-beta"]["valid"])
        self.assertFalse(by_path["/tmp/wt-missing-field"]["valid"])
        self.assertEqual(
            by_path["/tmp/wt-missing-field"]["reason"],
            status_view.REASON_MISSING_FIELD,
        )
        self.assertEqual(by_path["/tmp/wt-missing-field"]["field"], "lease_state")
        self.assertNotIn("branch", by_path["/tmp/wt-missing-field"])

        self.assertFalse(by_path["/tmp/wt-wrong-type"]["valid"])
        self.assertEqual(
            by_path["/tmp/wt-wrong-type"]["reason"],
            status_view.REASON_WRONG_TYPE,
        )
        self.assertEqual(by_path["/tmp/wt-wrong-type"]["field"], "head")

        self.assertFalse(by_path["/tmp/wt-empty-val"]["valid"])
        self.assertEqual(
            by_path["/tmp/wt-empty-val"]["reason"],
            status_view.REASON_EMPTY_VALUE,
        )
        self.assertEqual(by_path["/tmp/wt-empty-val"]["field"], "branch")

        non_mapping = [item for item in list_view["records"] if item["worktree_path"] is None]
        self.assertEqual(len(non_mapping), 1)
        self.assertFalse(non_mapping[0]["valid"])
        self.assertEqual(non_mapping[0]["reason"], status_view.REASON_NOT_MAPPING)
        self.assertIsNone(non_mapping[0]["field"])

        bad_status = status_view.build_status_view(mixed, "/tmp/wt-wrong-type")
        self.assertEqual(bad_status["code"], status_view.CODE_STATUS_INVALID)
        self.assertFalse(bad_status["record"]["valid"])
        self.assertEqual(bad_status["record"]["reason"], status_view.REASON_WRONG_TYPE)
        json.dumps(bad_status)

    def test_invalid_inputs_do_not_raise(self):
        for bad_records in (None, "str-not-seq", b"bytes", 42, {"a": 1}):
            list_view = status_view.build_list_view(bad_records)
            self.assertEqual(list_view["code"], status_view.CODE_INVALID_RECORDS)
            self.assertEqual(list_view["count"], 0)
            self.assertEqual(list_view["records"], [])
            json.dumps(list_view)

            st_view = status_view.build_status_view(bad_records, "/tmp/wt-alpha")
            self.assertEqual(st_view["code"], status_view.CODE_INVALID_RECORDS)
            self.assertIsNone(st_view["record"])
            json.dumps(st_view)

        for bad_path in (None, "", "   ", 123):
            st_view = status_view.build_status_view(self.valid_records, bad_path)
            self.assertEqual(st_view["code"], status_view.CODE_STATUS_INVALID_PATH)
            self.assertIsNone(st_view["worktree_path"])
            self.assertIsNone(st_view["record"])
            json.dumps(st_view)

    def test_input_records_not_mutated(self):
        records = [
            {
                "worktree_path": "/tmp/wt-one",
                "branch": "feat/one",
                "base": "main",
                "head": "aaaaaaa",
                "lease_state": "FREE",
                "nested": {"k": "v"},
            }
        ]
        snapshot = copy.deepcopy(records)
        status_view.build_list_view(records)
        status_view.build_status_view(records, "/tmp/wt-one")
        self.assertEqual(records, snapshot)

    def test_codes_and_reasons_are_uppercase_strings(self):
        constants = [
            status_view.CODE_LIST_OK,
            status_view.CODE_LIST_HAS_INVALID,
            status_view.CODE_INVALID_RECORDS,
            status_view.CODE_STATUS_OK,
            status_view.CODE_STATUS_NOT_FOUND,
            status_view.CODE_STATUS_INVALID,
            status_view.CODE_STATUS_INVALID_PATH,
            status_view.REASON_NOT_MAPPING,
            status_view.REASON_MISSING_FIELD,
            status_view.REASON_WRONG_TYPE,
            status_view.REASON_EMPTY_VALUE,
        ]
        for value in constants:
            self.assertIsInstance(value, str)
            self.assertTrue(value)
            self.assertEqual(value, value.upper())


if __name__ == "__main__":
    unittest.main()
