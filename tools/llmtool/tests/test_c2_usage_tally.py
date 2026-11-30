"""Synthetic tests for the A11c C2 per-route usage tally."""

import unittest
from collections import UserDict

from llmtool.c2_usage_tally import UNREADABLE, summarize_runs


def make(route="r1", kind="first", outcome="success", has_usage=True,
         unknown_reason=None):
    """One synthetic run summary; no credential-shaped values."""
    return {"route": route, "kind": kind, "outcome": outcome,
            "has_usage": has_usage, "unknown_reason": unknown_reason}


class TallyTests(unittest.TestCase):
    def test_empty_input_gives_empty_routes_and_zero_unreadable(self):
        self.assertEqual(summarize_runs([]),
                         {"routes": {}, "unreadable": 0})

    def test_per_route_counts_splits_and_usage_rate(self):
        result = summarize_runs([
            make("r1", "first", "success", True, None),
            make("r1", "first", "success", False, "usage line missing"),
            make("r1", "repair", "failure", False, None),
            make("r1", "first", "unknown", False, ""),
            make("r2", "correction", "failure", False, "log lost"),
        ])
        r1 = result["routes"]["r1"]
        self.assertEqual(r1["run_count"], 4)
        self.assertEqual(r1["with_usage"], 1)
        self.assertEqual(r1["without_usage_with_reason"], 1)
        self.assertEqual(r1["without_usage_without_reason"], 2)
        self.assertEqual(r1["usage_rate"], 0.25)
        self.assertEqual(r1["splits"]["first"]["success"],
                         {"with_usage": 1,
                          "without_usage_with_reason": 1,
                          "without_usage_without_reason": 0})
        self.assertEqual(r1["splits"]["first"]["unknown"],
                         {"with_usage": 0,
                          "without_usage_with_reason": 0,
                          "without_usage_without_reason": 1})
        self.assertEqual(r1["splits"]["repair"]["failure"],
                         {"with_usage": 0,
                          "without_usage_with_reason": 0,
                          "without_usage_without_reason": 1})
        self.assertEqual(r1["splits"]["correction"]["success"],
                         {"with_usage": 0,
                          "without_usage_with_reason": 0,
                          "without_usage_without_reason": 0})
        r2 = result["routes"]["r2"]
        self.assertEqual(r2["run_count"], 1)
        self.assertEqual(r2["usage_rate"], 0.0)
        self.assertEqual(r2["splits"]["correction"]["failure"],
                         {"with_usage": 0,
                          "without_usage_with_reason": 1,
                          "without_usage_without_reason": 0})
        self.assertEqual(result["unreadable"], 0)

    def test_missing_or_wrongly_typed_fields_are_counted_not_dropped(self):
        missing_field = {"route": "r1", "kind": "first",
                         "outcome": "success", "has_usage": True}
        entries = [
            make("r1", "first", "success", True, None),
            missing_field,
            make("r1", "first", "success", True, 42),
            make("r1", kind="refactor", outcome="failure",
                 has_usage=False, unknown_reason=None),
            make("r1", kind="retry", outcome="timeout",
                 has_usage=False, unknown_reason=None),
            make("r1", kind="first", outcome="success",
                 has_usage="true", unknown_reason=None),
            make("r1", kind="retry", outcome="failure",
                 has_usage=None, unknown_reason=None),
        ]
        result = summarize_runs(entries)
        self.assertEqual(result["unreadable"], 0)
        r1 = result["routes"]["r1"]
        self.assertEqual(r1["run_count"], 1)
        self.assertEqual(r1["with_usage"], 1)
        self.assertEqual(r1["without_usage_with_reason"], 0)
        self.assertEqual(r1["without_usage_without_reason"], 0)
        self.assertEqual(r1["usage_rate"], 1.0)
        self.assertEqual(r1[UNREADABLE], 6)
        self.assertEqual(r1["splits"]["first"]["success"],
                         {"with_usage": 1,
                          "without_usage_with_reason": 0,
                          "without_usage_without_reason": 0})

    def test_route_missing_or_wrongly_typed_goes_to_top_level_unreadable(self):
        no_route = make("r1", "repair", "failure", False, "cut off")
        del no_route["route"]
        bad_route = make("r1", "retry", "unknown", False, None)
        bad_route["route"] = 7
        entries = [
            make(),
            make("r1", "repair", "failure", False, "truncated log"),
            no_route,
            bad_route,
            make("r9", kind="first", outcome="success",
                 has_usage=True, unknown_reason=3),
        ]
        result = summarize_runs(entries)
        self.assertEqual(result["unreadable"], 2)
        r1 = result["routes"]["r1"]
        self.assertEqual(r1["run_count"], 2)
        self.assertEqual(r1["with_usage"], 1)
        self.assertEqual(r1["without_usage_with_reason"], 1)
        self.assertEqual(r1["usage_rate"], 0.5)
        self.assertEqual(r1["splits"]["first"]["success"],
                         {"with_usage": 1,
                          "without_usage_with_reason": 0,
                          "without_usage_without_reason": 0})
        self.assertEqual(r1["splits"]["repair"]["failure"],
                         {"with_usage": 0,
                          "without_usage_with_reason": 1,
                          "without_usage_without_reason": 0})
        r9 = result["routes"]["r9"]
        self.assertEqual(r9["run_count"], 0)
        self.assertIsNone(r9["usage_rate"])
        self.assertEqual(r9[UNREADABLE], 1)

    def test_non_mapping_summaries_are_counted_in_unreadable(self):
        result = summarize_runs([make(), None, "not a summary", 5, []])
        self.assertEqual(result["unreadable"], 4)
        self.assertEqual(result["routes"]["r1"]["run_count"], 1)
        self.assertEqual(result["routes"]["r1"]["usage_rate"], 1.0)

    def test_non_dict_mapping_summary_contributes_to_route(self):
        summary = UserDict(route="r5", kind="retry", outcome="unknown",
                           has_usage=False, unknown_reason="partial log")
        result = summarize_runs([summary])
        self.assertEqual(result["unreadable"], 0)
        r5 = result["routes"]["r5"]
        self.assertEqual(r5["run_count"], 1)
        self.assertEqual(r5["with_usage"], 0)
        self.assertEqual(r5["without_usage_with_reason"], 1)
        self.assertEqual(r5["without_usage_without_reason"], 0)
        self.assertEqual(r5["usage_rate"], 0.0)
        self.assertEqual(r5["splits"]["retry"]["unknown"],
                         {"with_usage": 0,
                          "without_usage_with_reason": 1,
                          "without_usage_without_reason": 0})


if __name__ == "__main__":
    unittest.main()
