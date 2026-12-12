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
ENTRY_KEY = "_entry"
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
    section_name: str,
    table: dict,
    path: str,
    *,
    is_loading: bool = False,
    visited: set | None = None,
) -> list[str]:
    """Judge ``obj`` against section ``section_name`` and, driven only by the
    table, every nested object or list element a field of it holds.

    A field whose value is an object or a list must name its section
    (``section``); every list element is judged against that section. A
    section whose only field is ``_entry`` describes a bare value (such as a
    string) that is itself the list element. A nested value the table does
    not describe is an error.
    """
    sections = table["sections"]
    unknown_marker = table["unknown_marker"]
    if section_name not in sections:
        return [f"{path}: section {section_name!r} is not in board_fields.json"]
    section_spec = sections[section_name]
    if visited is not None:
        visited.add(section_name)
    if set(section_spec) == {ENTRY_KEY}:
        err = validate_field(obj, section_spec[ENTRY_KEY], unknown_marker)
        if err:
            return [f"{path}: {err}"]
        if type(obj) in (dict, list):
            return [f"{path}: nested value has no section in board_fields.json"]
        return []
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
        value = obj[key]
        err = validate_field(value, spec, unknown_marker)
        if err:
            errors.append(f"{path}.{key}: {err}")
            continue
        errors.extend(_validate_nested(value, spec, table, f"{path}.{key}", visited))
    return errors


def _validate_nested(value, spec: dict, table: dict, path: str, visited: set | None) -> list[str]:
    if type(value) is dict:
        if not spec.get("section"):
            return [f"{path}: nested object has no section in board_fields.json"]
        return validate_section(value, spec["section"], table, path, visited=visited)
    if type(value) is list:
        errors = []
        for idx, element in enumerate(value):
            where = f"{path}[{idx}]"
            if spec.get("section"):
                errors.extend(validate_section(element, spec["section"], table, where, visited=visited))
            else:
                errors.append(f"{where}: list element has no section in board_fields.json")
        return errors
    return []


def validate_payload(payload: dict, table: dict, visited: set | None = None) -> list[str]:
    is_loading = type(payload) is dict and payload.get("loading") is True
    return validate_section(
        payload, "top_level", table, "top_level", is_loading=is_loading, visited=visited
    )


def table_problems(table: dict) -> list[str]:
    """Faults in the table itself: a structure-holding field without a section,
    a section that does not exist, or a section nothing reaches."""
    sections = table["sections"]
    problems = []
    reached = {"top_level"}
    for name, section in sections.items():
        for field, spec in section.items():
            shapes = set(spec.get("shapes") or ())
            target = spec.get("section")
            if target is not None:
                if target not in sections:
                    problems.append(f"{name}.{field}: section {target!r} does not exist")
                reached.add(target)
            if shapes & {"object", "array"} and not target:
                problems.append(f"{name}.{field}: object or array field names no section")
    for name in sections:
        if name not in reached:
            problems.append(f"{name}: no field names this section")
    return problems


def _wrong_value_for(spec: dict):
    shapes = set(spec.get("shapes") or ())
    if "object" not in shapes:
        return {"wrong": True}
    return "wrong-text"


def _build_real_payload(tmp_dir: str, process_source=None) -> dict:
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
                "run_place": {"where": "HOST", "position": 1},
                "commands": [{"command": "ls tests", "end": "SUCCEEDED"}],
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

    def read_advisor():
        return board.owner_prs({"data": {"repository": {
            "open": {"nodes": [{"number": 80, "title": "Synthetic independent-line PR",
                                "createdAt": _stamp(500), "headRefName": "owner/synthetic",
                                "isCrossRepository": False}]},
            "merged": {"nodes": []}}}})

    ci = board.CiSource(read=read_checks, read_extra=read_extra, read_stats=read_stats, read_asks=read_asks,
                        read_advisor=read_advisor)
    ci.refresh()
    # The CI list comes with the default checks read; the synthetic read above
    # replaces that, so the list is set here.
    ci.ci_runs = [
        {"ref": "PR #77", "pr": 77, "sha": SHA[:7], "workflow": "Mac CI",
         "jobs": "shards (1/3)", "running": 1, "queued": 0, "since": NOW - 300},
        {"ref": "main", "pr": None, "sha": SHA[:7], "workflow": "Linux CI",
         "jobs": "linux shard 1/3 (3.14)", "running": 0, "queued": 1, "since": None},
    ]
    b = board.Board(
        scan,
        process_source=process_source or (lambda: []),
        ci=ci,
        cli_source=lambda procs: {},
        host_source=lambda: {"load": 1.5, "cores": 4, "disk": 42, "free_gb": 100.0},
        # Owner 2026-12-09: one AI and one test machine that cannot work, from the real builders.
        service_source=lambda summaries, ci_state: (
            board.ai_service({"agy": "PAUSED"}, None, {})
            + board.machine_service(None, (NOW - 60, "SSH_FAILED"), None, None), []),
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

    def test_table_names_a_section_for_every_nested_structure(self):
        table = _load_table()
        self.assertEqual(table_problems(table), [])
        broken = copy.deepcopy(table)
        del broken["sections"]["card"]["events"]["section"]
        self.assertTrue(table_problems(broken))

    def test_every_nested_value_of_built_payloads_has_a_section(self):
        """Payloads come from Board.refresh and the builders it calls; no
        server is started and no request is made."""
        table = _load_table()
        visited: set = set()

        def failing_process_source():
            raise RuntimeError("synthetic process table failure")

        with tempfile.TemporaryDirectory() as tmp_dir:
            normal = _build_real_payload(tmp_dir)
        with tempfile.TemporaryDirectory() as tmp_dir:
            with_problems = _build_real_payload(tmp_dir, process_source=failing_process_source)
        self.assertTrue(normal["columns"])
        self.assertTrue(normal["asks"])
        self.assertTrue(normal["advisor"])
        self.assertEqual((normal["consult"], normal["notices"]), ([], []))
        self.assertTrue(normal["stats"]["days"])
        self.assertTrue(with_problems["problems"])
        self.assertEqual(with_problems["pm"]["state"], "UNKNOWN")
        for payload in (normal, with_problems):
            self.assertEqual(validate_payload(payload, table, visited), [])
        # The host figure as the server builds it when nothing can be read.
        with mock.patch.object(board.os, "getloadavg", side_effect=OSError), \
                mock.patch.object(board.os, "cpu_count", return_value=None), \
                mock.patch.object(board.monitor, "_disk_volume_stats", side_effect=OSError):
            unreadable = board.host_status()
        self.assertEqual(unreadable, {"load": None, "cores": None, "disk": None, "free_gb": None})
        self.assertEqual(validate_section(unreadable, "host", table, "host", visited=visited), [])
        # The host figure as the server builds it on this machine.
        self.assertEqual(validate_section(board.host_status(), "host", table, "host"), [])
        # Every section of the table is reached from a payload the server built.
        self.assertEqual(visited, set(table["sections"]))

    def test_nested_extra_field_or_missing_section_is_rejected(self):
        table = _load_table()

        def failing_process_source():
            raise RuntimeError("synthetic process table failure")

        with tempfile.TemporaryDirectory() as tmp_dir:
            base = _build_real_payload(tmp_dir, process_source=failing_process_source)
        self.assertEqual(validate_payload(base, table), [])
        for mutator in (
            lambda p: p["columns"][0].__setitem__("extra_column", 1),
            lambda p: p["counts"].__setitem__("extra_count", 1),
            lambda p: p["problems"].append({"extra": 1}),
            lambda p: p["problems"].append(5),
            lambda p: p["problems"].append(None),
            lambda p: p["pm"].__setitem__("extra_pm", "x"),
            lambda p: p["host"].__setitem__("extra_host", 1),
            lambda p: p["stats"].__setitem__("extra_stats", 1),
            lambda p: p["stats"]["days"][0].__setitem__("extra_day", 1),
            lambda p: p["asks"][0].__setitem__("extra_ask", 1),
            lambda p: p["ci_runs"][0].__setitem__("extra_run", 1),
            lambda p: p["ci_runs"][0].__setitem__("jobs", None),
            lambda p: p["advisor"][0].__setitem__("extra_item", 1),
            lambda p: p["consult"].append({"room": "consult"}),
            lambda p: p.__setitem__("notices", None),
            lambda p: p.__setitem__("extra_nested", {"a": 1}),
            lambda p: p.__setitem__("extra_list", [{"a": 1}]),
        ):
            bad = copy.deepcopy(base)
            mutator(bad)
            self.assertTrue(validate_payload(bad, table))
        # A nested value the table gives no section is an error, even where
        # the table lists the field.
        for section_name, field in (
            ("top_level", "columns"),
            ("top_level", "counts"),
            ("top_level", "pm"),
            ("top_level", "host"),
            ("top_level", "stats"),
            ("top_level", "asks"),
            ("top_level", "ci_runs"),
            ("top_level", "advisor"),
            ("top_level", "problems"),
            ("stats", "days"),
            ("card", "events"),
            ("card", "ci"),
        ):
            gappy = copy.deepcopy(table)
            spec = gappy["sections"][section_name][field]
            spec.pop("section", None)
            self.assertTrue(validate_payload(base, gappy), f"{section_name}.{field}")
            self.assertTrue(table_problems(gappy), f"{section_name}.{field}")
        unlisted = copy.deepcopy(table)
        unlisted["sections"]["top_level"]["extra_nested"] = {
            "shapes": ["object"], "nullable": False, "unknown": False,
        }
        withheld = copy.deepcopy(base)
        withheld["extra_nested"] = {"a": 1}
        self.assertTrue(validate_payload(withheld, unlisted))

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
