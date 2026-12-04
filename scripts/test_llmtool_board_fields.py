"""Contract tests for scripts/llmtool_board_web/board_fields.json against scripts/llmtool_board.py."""
from __future__ import annotations

import copy
import json
import math
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import llmtool_board as board  # noqa: E402

TABLE_PATH = os.path.join(HERE, "llmtool_board_web", "board_fields.json")
NOW = 1_800_000_000.0
ROOT = "a" * 32
BLOCKED_ID = "b" * 32
EXTERNAL_ID = "c" * 32
SHA = "d" * 40


def _stamp(seconds_ago: float) -> str:
    return datetime.fromtimestamp(NOW - seconds_ago, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load_table() -> dict:
    with open(TABLE_PATH, encoding="utf-8") as handle:
        return json.load(handle)


def _matches_shape(value, shape: str) -> bool:
    if shape == "string":
        return type(value) is str
    if shape == "integer":
        return type(value) is int
    if shape == "number":
        return type(value) in (int, float) and math.isfinite(value)
    if shape == "boolean":
        return type(value) is bool
    if shape == "array":
        return type(value) is list
    if shape == "object":
        return type(value) is dict
    raise ValueError(f"unknown shape in table: {shape}")


def validate_field(value, spec: dict, unknown_marker: str = "UNKNOWN") -> str | None:
    """Return None if ``value`` satisfies ``spec``, else an error description."""
    if value is None:
        return None if spec.get("nullable") else "null is not accepted"
    if value == unknown_marker:
        if not spec.get("unknown"):
            return f"{unknown_marker} is not accepted"
        if "string" not in spec.get("shapes", ()):
            return f"{unknown_marker} requires string shape"
        return None
    if any(_matches_shape(value, shape) for shape in spec.get("shapes", ())):
        return None
    return f"got {type(value).__name__}, expected {spec.get('shapes')}"


def validate_section(
    obj: dict,
    section_spec: dict,
    unknown_marker: str,
    path: str,
    *,
    is_loading: bool = False,
) -> list[str]:
    errors = []
    if type(obj) is not dict:
        return [f"{path}: expected object, got {type(obj).__name__}"]
    for key in obj:
        if key not in section_spec:
            errors.append(f"{path}.{key}: unexpected field not in board_fields.json")
    for key, spec in section_spec.items():
        if key not in obj:
            required = not spec.get("optional") or (
                not is_loading and spec.get("required_when_loaded")
            )
            if required:
                errors.append(f"{path}.{key}: missing required field")
            continue
        err = validate_field(obj[key], spec, unknown_marker)
        if err:
            errors.append(f"{path}.{key}: {err}")
    return errors


def validate_payload(payload: dict, table: dict) -> list[str]:
    sections = table["sections"]
    unknown_marker = table["unknown_marker"]
    is_loading = type(payload) is dict and payload.get("loading") is True
    errors = validate_section(
        payload,
        sections["top_level"],
        unknown_marker,
        "top_level",
        is_loading=is_loading,
    )
    for idx, card in enumerate(payload.get("cards") or []):
        errors.extend(validate_section(card, sections["card"], unknown_marker, f"cards[{idx}]"))
        if type(card) is dict:
            for e_idx, event in enumerate(card.get("events") or []):
                errors.extend(
                    validate_section(event, sections["event"], unknown_marker, f"cards[{idx}].events[{e_idx}]")
                )
            if "ci" in card and card["ci"] is not None:
                errors.extend(validate_section(card["ci"], sections["ci"], unknown_marker, f"cards[{idx}].ci"))
    stats = payload.get("stats")
    if type(stats) is dict:
        for r_idx, row in enumerate(stats.get("days") or []):
            errors.extend(validate_section(row, sections["stats_row"], unknown_marker, f"stats.days[{r_idx}]"))
    for a_idx, ask in enumerate(payload.get("asks") or []):
        errors.extend(validate_section(ask, sections["ask"], unknown_marker, f"asks[{a_idx}]"))
    return errors


def _wrong_value_for(spec: dict):
    shapes = set(spec.get("shapes") or ())
    if "object" not in shapes:
        return {"wrong": True}
    return "wrong-text"


def _build_real_payload(tmp_dir: str) -> dict:
    records = [
        {
            "task_id": ROOT,
            "created_at": _stamp(600),
            "request": "#42 synthetic task card",
            "pm_session_id": "pm-0123abcd-0000-0000-0000-000000000000",
            "pm_assignment": {"goal": "Synthetic goal for #42.", "route": "claude"},
            "developer": {
                "state": "DEVELOPER_RESPONDED",
                "provider_profile": "claude",
                "model": "claude-sonnet-5-5",
                "created_at": _stamp(500),
                "execution": {"elapsed_ms": 12000},
            },
            "published_pr": {"pr": 77, "head_sha": SHA, "recorded_at": _stamp(300)},
            "review_dispatch_claim": [
                {"version": 1, "head_sha": SHA, "account": "codex", "state": "COMPLETED",
                 "claimed_at": _stamp(200), "updated_at": _stamp(100),
                 "review_result": {"verdict": "PASS"}}
            ],
            "high_debug": [{"status": "RCA_CONFIRMED"}],
        },
        {
            "task_id": BLOCKED_ID,
            "created_at": _stamp(400),
            "request": "#43 synthetic blocked card",
            "pm_session_id": "pm-0123abcd-0000-0000-0000-000000000000",
            "pm_assignment": {"goal": "Synthetic blocked goal.", "route": "agy"},
            "developer": {
                "state": "BLOCKED",
                "provider_profile": "agy",
                "model": "gemini-model",
                "created_at": _stamp(350),
                "error_code": "AGY_WRITE_SCOPE_VIOLATION",
            },
        },
        {
            "task_id": EXTERNAL_ID,
            "created_at": _stamp(300),
            "request": "#44 synthetic external card",
            "pm_session_id": "pm-0123abcd-0000-0000-0000-000000000000",
            "pm_assignment": {"goal": "Synthetic external goal.", "route": "opencode"},
            "developer": {
                "state": "DEVELOPER_RESPONDED",
                "provider_profile": "opencode",
                "model": "opencode-model",
                "created_at": _stamp(250),
            },
            "published_pr": {"pr": 78, "head_sha": SHA, "recorded_at": _stamp(200)},
        },
    ]
    for rec in records:
        path = os.path.join(tmp_dir, rec["task_id"] + ".json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(rec, handle)
        os.utime(path, (NOW - 10, NOW - 10))

    steps = {
        ROOT: "READY_FOR_INTEGRATION",
        BLOCKED_ID: "DEVELOPER_ATTENTION",
        EXTERNAL_ID: "RUN_REMOTE_TEST",
    }
    scan = board.TaskScan(tmp_dir, step_reader=mock.Mock(
        task_step=lambda rec, read_child: steps[rec["task_id"]]))

    def read_checks():
        return {
            (77, SHA): board.monitor.HeadChecks(
                frozenset({"linux", "mac"}),
                {"linux": ("completed", "success"), "mac": ("completed", "success")},
            ),
            (78, SHA): board.monitor.HeadChecks(None, None),
        }

    def read_extra():
        return board.github_extra({
            "data": {
                "repository": {
                    "pullRequests": {"nodes": []},
                    "issues": {
                        "totalCount": 1,
                        "nodes": [
                            {"number": 99, "title": "Synthetic open issue", "createdAt": _stamp(1200)}
                        ],
                    },
                }
            }
        })

    def read_stats():
        _, labels = board.stats_query(NOW, days=2)
        return board.github_stats({
            "data": {
                "repository": {"pullRequests": {"totalCount": 2}},
                "opened0": {"issueCount": 1},
                "closed0": {"issueCount": 0},
                "merged0": {"issueCount": 1},
                "opened1": {"issueCount": 2},
                "closed1": {"issueCount": 1},
                "merged1": {"issueCount": 0},
            }
        }, labels)

    def read_asks():
        return board.owner_asks(
            [board.monitor.OwnerPending(NOW - 900, "#99", "WAITING", "Synthetic ask", "waiting_owner", False)],
            {"#99": "Synthetic open issue"},
        )

    ci = board.CiSource(read=read_checks, read_extra=read_extra, read_stats=read_stats, read_asks=read_asks)
    ci.refresh()
    b = board.Board(
        scan,
        process_source=lambda: [],
        ci=ci,
        cli_source=lambda procs: {},
        host_source=lambda: {"load": 1.5, "cores": 4, "disk": 42, "free_gb": 100.0},
    )
    return json.loads(b.refresh(NOW))


class BoardFieldsTests(unittest.TestCase):
    def test_loading_payload_matches_table(self):
        table = _load_table()
        with tempfile.TemporaryDirectory() as tmp_dir:
            b = board.Board(board.TaskScan(tmp_dir))
            payload = json.loads(b.get_bytes())
        self.assertIs(payload.get("loading"), True)
        self.assertEqual(payload.get("cards"), [])
        self.assertEqual(validate_payload(payload, table), [])
        without_loading = copy.deepcopy(payload)
        without_loading.pop("loading")
        self.assertTrue(validate_payload(without_loading, table))

    def test_server_payload_matches_table(self):
        table = _load_table()
        with tempfile.TemporaryDirectory() as tmp_dir:
            payload = _build_real_payload(tmp_dir)
        cards = payload["cards"]
        self.assertTrue(any(c.get("kind") != "issue" and c.get("column") not in ("blocked", "external") for c in cards))
        self.assertTrue(any(c.get("kind") == "issue" for c in cards))
        self.assertTrue(any(c.get("column") == "blocked" for c in cards))
        self.assertTrue(any(c.get("column") == "external" for c in cards))
        self.assertTrue(any(c.get("events") for c in cards))
        self.assertTrue(any(c.get("ci") for c in cards))
        self.assertIsNotNone(payload.get("stats"))
        self.assertEqual(validate_payload(payload, table), [])

    def test_extra_field_is_rejected(self):
        table = _load_table()
        with tempfile.TemporaryDirectory() as tmp_dir:
            base = _build_real_payload(tmp_dir)
        for mutator in (
            lambda p: p.__setitem__("extra_top", 1),
            lambda p: p["cards"][0].__setitem__("extra_card", "x"),
            lambda p: next(c for c in p["cards"] if c.get("events"))["events"][0].__setitem__("extra_ev", 1),
            lambda p: next(c for c in p["cards"] if c.get("ci"))["ci"].__setitem__("extra_ci", "pass"),
            lambda p: p["stats"]["days"][0].__setitem__("extra_stat", 0),
        ):
            bad = copy.deepcopy(base)
            mutator(bad)
            self.assertTrue(validate_payload(bad, table))

    def test_wrong_shape_rejected_for_every_field(self):
        table = _load_table()
        unknown_marker = table["unknown_marker"]
        for section_name, section in table["sections"].items():
            for field_name, spec in section.items():
                wrong = _wrong_value_for(spec)
                self.assertIsNotNone(
                    validate_field(wrong, spec, unknown_marker),
                    f"{section_name}.{field_name} accepted wrong shape {wrong!r}",
                )
                if not spec.get("nullable"):
                    self.assertIsNotNone(
                        validate_field(None, spec, unknown_marker),
                        f"{section_name}.{field_name} accepted null",
                    )
                if not spec.get("unknown"):
                    self.assertIsNotNone(
                        validate_field(unknown_marker, spec, unknown_marker),
                        f"{section_name}.{field_name} accepted {unknown_marker}",
                    )


if __name__ == "__main__":
    unittest.main()
