#!/usr/bin/env python3
"""Tests for the monitor's abandonment rows (#2367).

The Owner is shown when a requirement was finally abandoned (a ROOT in
FAILED_FINAL after a final drop) and when an old Task was abandoned and
continued by a successor. Rows come from existing Task fields only, stay until
the PM clears them, and the clear marker is the monitor's own local file.

Test data: reasons are plain sentences. The refusal-flow tests inject the screen
function (Owner #763 A) and still check the real row text.
"""

import importlib.util
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
from types import SimpleNamespace

MONITOR_PATH = os.path.join(os.path.dirname(__file__), "llmtool_monitor.py")
if "llmtool_monitor" in sys.modules:
    mon = sys.modules["llmtool_monitor"]
else:
    spec = importlib.util.spec_from_file_location("llmtool_monitor", MONITOR_PATH)
    mon = importlib.util.module_from_spec(spec)
    sys.modules["llmtool_monitor"] = mon
    spec.loader.exec_module(mon)

REAL_SCREEN = mon._reason_screened   # the row tests patch it; the screen tests call this

T1 = "2026-12-01T10:00:00Z"
T2 = "2026-12-01T12:30:00Z"
T3 = "2026-12-01T15:45:00Z"


def tid(number: int) -> str:
    """A 32-hex Task id whose first 8 characters (the shown short id) differ per number."""
    return format(number, "08x") + "0" * 24


def lineage(kind, lineage_id, state, reason=None, at=T1, replaces=()):
    return {"lineage_id": lineage_id, "kind": kind,
            "parent": None if kind == "root" else lineage_id,
            "replaces": list(replaces), "state": state, "reason": reason,
            "base_sha": None, "recorded_at": at}


def record(task, **fields):
    found = {"task_id": task, "created_at": "2026-12-01T09:00:00Z"}
    found.update(fields)
    return found


class AbandonedRowsCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tasks = os.path.join(self.tmp.name, "tasks")
        os.makedirs(self.tasks)
        self.cleared = os.path.join(self.tmp.name, "state", "cleared.json")
        mon.abandon_scan_reset()
        self.addCleanup(mon.abandon_scan_reset)
        # The row-content tests run with the reason screen injected as "clean"
        # so they do not depend on loading TaskStore; the screen's own
        # behaviour is tested below with the screen injected as "refusing".
        patcher = unittest.mock.patch.object(mon, "_reason_screened", return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def put(self, task, **fields):
        with open(os.path.join(self.tasks, f"{task}.json"), "w") as handle:
            json.dump(record(task, **fields), handle)

    def read(self, **kwargs):
        kwargs.setdefault("reuse", 0.0)
        return mon.abandoned_records(self.tasks, self.cleared, **kwargs)

    def text(self, rows):
        return "\n".join(line for line, _ in mon.abandon_lines(rows))

    # -- final abandonment -------------------------------------------------
    def test_final_drop_shows_root_dropped_child_reason_and_time(self):
        root, child = tid(1), tid(2)
        self.put(root, lineage=lineage("root", root, "FAILED_FINAL", None, T3))
        self.put(child, lineage=lineage("child", root, "DROPPED", "requirement withdrawn", T2))
        rows, problem = self.read()
        self.assertEqual(problem, "")
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row.kind, row.task, row.other), ("final", root[:8], child[:8]))
        self.assertEqual(row.key, f"final:{root}")
        self.assertEqual(row.reason, "requirement withdrawn")
        self.assertEqual(row.at, mon._dispatch_time(T2))
        lines = mon.abandon_lines(rows)
        self.assertEqual(len(lines), 1)
        line, style = lines[0]
        self.assertEqual(style, "!")
        for part in (root[:8], child[:8], "requirement withdrawn", "2026-12-01 12:30 UTC",
                     f"final:{root[:8]}"):
            self.assertIn(part, line)

    def test_dropped_child_superseded_by_a_final_replan_shows_the_replan(self):
        # review #2985 v2 F1: the cause is the terminal lineage fact (the replan),
        # not the earlier dropped child.
        root, child, replan = tid(1), tid(2), tid(3)
        self.put(root, lineage=lineage("root", root, "FAILED_FINAL", None, T3))
        self.put(child, lineage=lineage("child", root, "DROPPED", "first approach was wrong", T1))
        self.put(replan, lineage=lineage("replan", root, "FAILED_FINAL", "second approach also failed",
                                         T2, replaces=[child]))
        rows, problem = self.read()
        self.assertEqual(problem, "")
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row.task, row.other), (root[:8], replan[:8]))
        self.assertEqual(row.reason, "second approach also failed")
        self.assertEqual(row.at, mon._dispatch_time(T2))
        line = self.text(rows)
        self.assertIn(replan[:8], line)
        self.assertIn("second approach also failed", line)
        self.assertIn("2026-12-01 12:30 UTC", line)
        self.assertNotIn(child[:8], line)
        self.assertNotIn("first approach was wrong", line)
        self.assertNotIn("2026-12-01 10:00 UTC", line)

    def test_dropped_child_superseded_by_a_stopped_replan_shows_the_replan(self):
        # review #2985 v3 F1: a STOPPED replan replaces the dropped child and the
        # ROOT ends FAILED_FINAL; the row shows the replan, not the child or ROOT.
        root, child, replan = tid(1), tid(2), tid(3)
        self.put(root, lineage=lineage("root", root, "FAILED_FINAL", "root level reason", T3))
        self.put(child, lineage=lineage("child", root, "DROPPED", "first approach was wrong", T1))
        self.put(replan, lineage=lineage("replan", root, "STOPPED", "replan was stopped", T2,
                                         replaces=[child]))
        rows, problem = self.read()
        self.assertEqual(problem, "")
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row.task, row.other), (root[:8], replan[:8]))
        self.assertEqual(row.reason, "replan was stopped")
        self.assertEqual(row.at, mon._dispatch_time(T2))
        line = self.text(rows)
        self.assertIn(replan[:8], line)
        self.assertIn("replan was stopped", line)
        self.assertIn("2026-12-01 12:30 UTC", line)
        self.assertNotIn(child[:8], line)
        self.assertNotIn("first approach was wrong", line)
        self.assertNotIn("root level reason", line)

    def test_dropped_child_covered_by_a_closed_replacement_child_is_not_the_cause(self):
        # review #2985 v3 F1: child B dropped first, child A dropped later, then a
        # replacement split child that replaces A ended CLOSED. The ROOT is
        # FAILED_FINAL because B stays uncovered, so the row shows B, not the
        # later but covered A.
        root, child_b, child_a, replacement = tid(1), tid(2), tid(3), tid(4)
        self.put(root, lineage=lineage("root", root, "FAILED_FINAL", None, T3))
        self.put(child_b, lineage=lineage("child", root, "DROPPED", "requirement b withdrawn", T1))
        self.put(child_a, lineage=lineage("child", root, "DROPPED", "requirement a withdrawn", T2))
        self.put(replacement, lineage=lineage("child", root, "CLOSED", None, T3, replaces=[child_a]))
        rows, problem = self.read()
        self.assertEqual(problem, "")
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row.task, row.other), (root[:8], child_b[:8]))
        self.assertEqual(row.reason, "requirement b withdrawn")
        self.assertEqual(row.at, mon._dispatch_time(T1))
        line = self.text(rows)
        self.assertIn(child_b[:8], line)
        self.assertIn("requirement b withdrawn", line)
        self.assertNotIn(child_a[:8], line)
        self.assertNotIn("requirement a withdrawn", line)

    def test_stopped_child_without_replaces_is_the_cause(self):
        # review #2985 v4 F1: an uncovered STOPPED child rolls the ROOT up to
        # FAILED_FINAL; the row names that child, its reason and its time.
        root, child = tid(1), tid(2)
        self.put(root, lineage=lineage("root", root, "FAILED_FINAL", "root level reason", T3))
        self.put(child, lineage=lineage("child", root, "STOPPED", "test repairs exhausted", T2))
        rows, problem = self.read()
        self.assertEqual(problem, "")
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row.kind, row.task, row.other), ("final", root[:8], child[:8]))
        self.assertEqual(row.reason, "test repairs exhausted")
        self.assertEqual(row.at, mon._dispatch_time(T2))
        line = self.text(rows)
        self.assertIn(child[:8], line)
        self.assertIn("test repairs exhausted", line)
        self.assertIn("2026-12-01 12:30 UTC", line)
        self.assertNotIn("root level reason", line)

    def test_newer_stopped_child_wins_over_an_older_dropped_sibling(self):
        root, dropped, stopped = tid(1), tid(2), tid(3)
        self.put(root, lineage=lineage("root", root, "FAILED_FINAL", None, T3))
        self.put(dropped, lineage=lineage("child", root, "DROPPED", "older drop", T1))
        self.put(stopped, lineage=lineage("child", root, "STOPPED", "newer stop", T2))
        rows, _ = self.read()
        self.assertEqual([(row.other, row.reason, row.at) for row in rows],
                         [(stopped[:8], "newer stop", mon._dispatch_time(T2))])
        self.assertNotIn("older drop", self.text(rows))

    def test_stopped_child_covered_by_a_closed_replacement_is_not_the_cause(self):
        root, dropped, stopped, replacement = tid(1), tid(2), tid(3), tid(4)
        self.put(root, lineage=lineage("root", root, "FAILED_FINAL", None, T3))
        self.put(dropped, lineage=lineage("child", root, "DROPPED", "earlier drop", T1))
        self.put(stopped, lineage=lineage("child", root, "STOPPED", "later stop", T2))
        self.put(replacement, lineage=lineage("child", root, "CLOSED", None, T3, replaces=[stopped]))
        rows, _ = self.read()
        self.assertEqual([(row.other, row.reason) for row in rows], [(dropped[:8], "earlier drop")])
        self.assertNotIn("later stop", self.text(rows))

    def test_stopped_child_under_an_unfinished_root_shows_nothing(self):
        root, child = tid(1), tid(2)
        self.put(root, lineage=lineage("root", root, "OPEN"))
        self.put(child, lineage=lineage("child", root, "STOPPED", "paused for now", T1))
        self.assertEqual(self.read(), ([], ""))

    def test_closed_replacement_child_alone_shows_nothing(self):
        root, child, replacement = tid(1), tid(2), tid(3)
        self.put(root, lineage=lineage("root", root, "OPEN"))
        self.put(child, lineage=lineage("child", root, "DROPPED", "replaced", T1))
        self.put(replacement, lineage=lineage("child", root, "CLOSED", None, T2, replaces=[child]))
        self.assertEqual(self.read(), ([], ""))

    def test_replan_chain_shows_only_the_last_member(self):
        root, child, first, second = tid(1), tid(2), tid(3), tid(4)
        self.put(root, lineage=lineage("root", root, "FAILED_FINAL", None, T3))
        self.put(child, lineage=lineage("child", root, "DROPPED", "reason one", T1))
        self.put(first, lineage=lineage("replan", root, "DROPPED", "reason two", T2, replaces=[child]))
        self.put(second, lineage=lineage("replan", root, "FAILED_FINAL", "reason three", T3,
                                         replaces=[first]))
        rows, _ = self.read()
        self.assertEqual([(row.other, row.reason) for row in rows], [(second[:8], "reason three")])

    def test_latest_independent_drop_is_the_final_one(self):
        root, early, late = tid(1), tid(2), tid(3)
        self.put(root, lineage=lineage("root", root, "FAILED_FINAL", None, T3))
        self.put(early, lineage=lineage("child", root, "DROPPED", "dropped early", T1))
        self.put(late, lineage=lineage("child", root, "DROPPED", "dropped last", T2))
        rows, _ = self.read()
        self.assertEqual([(row.other, row.reason) for row in rows], [(late[:8], "dropped last")])

    def test_final_root_without_a_dropped_member_still_shows_one_row(self):
        root = tid(1)
        self.put(root, lineage=lineage("root", root, "FAILED_FINAL", "no way forward", T2))
        rows, _ = self.read()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0].task, rows[0].other, rows[0].reason), (root[:8], "", "no way forward"))
        self.assertNotIn("子任務", self.text(rows))

    def test_a_dropped_child_alone_does_not_show(self):
        # The ROOT is still OPEN: the dropped child is an ordinary replan step.
        root, child = tid(1), tid(2)
        self.put(root, lineage=lineage("root", root, "OPEN"))
        self.put(child, lineage=lineage("child", root, "DROPPED", "will be replanned", T1))
        self.assertEqual(self.read(), ([], ""))

    # -- abandoned Task with a successor ----------------------------------
    def test_abandoned_task_with_a_successor_shows_task_reason_and_successor(self):
        old, new = tid(10), tid(11)
        self.put(old, abandonment={"reason": "worktree is unrecoverable", "abandoned_at": T2,
                                   "pm_session_id": "pm-1"})
        self.put(new, continues=old, created_at=T3)
        rows, problem = self.read()
        self.assertEqual(problem, "")
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row.kind, row.task, row.other), ("abandoned", old[:8], new[:8]))
        self.assertEqual(row.key, f"abandoned:{old}")
        # Owner 2026-12-07: a taken-over Task is counted in one plain line, not
        # listed; its ids, reason and time are not on the screen.
        self.assertEqual(mon.abandon_lines(rows),
                         [("另有 1 筆舊 Task 已由後繼 Task 接手，工作繼續中，不需處理", "")])
        line = self.text(rows)
        for part in (old[:8], new[:8], "worktree is unrecoverable", "2026-12-01 12:30 UTC",
                     "abandoned:"):
            self.assertNotIn(part, line)

    def test_taken_over_tasks_are_one_count_line_after_the_final_rows(self):
        root = tid(1)
        self.put(root, lineage=lineage("root", root, "FAILED_FINAL", "no way forward", T2))
        for number in (10, 12, 14):
            old, new = tid(number), tid(number + 1)
            self.put(old, abandonment={"reason": "worktree is unrecoverable", "abandoned_at": T2,
                                       "pm_session_id": "pm-1"})
            self.put(new, continues=old, created_at=T3)
        rows, problem = self.read()
        self.assertEqual((problem, len(rows)), ("", 4))
        lines = mon.abandon_lines(rows)
        self.assertEqual(len(lines), 2)
        self.assertIn(f"需求已最終放棄：ROOT {root[:8]}", lines[0][0])
        self.assertEqual(lines[0][1], "!")
        self.assertEqual(lines[1], ("另有 3 筆舊 Task 已由後繼 Task 接手，工作繼續中，不需處理", ""))
        # a shortfall still follows, and cleared rows leave the count
        self.assertEqual(mon.abandon_lines(rows, mon.ABANDON_UNREAD)[-1],
                         (f"放棄紀錄清單可能不完整：{mon.ABANDON_UNREAD}", ""))
        self.assertEqual(mon.clear_abandoned([f"abandoned:{tid(10)}"], self.cleared), 1)
        self.assertEqual(mon.abandon_lines(self.read()[0])[-1][0][:6], "另有 2 筆")

    def test_abandoned_task_without_a_successor_does_not_show(self):
        self.put(tid(10), abandonment={"reason": "worktree is unrecoverable", "abandoned_at": T2,
                                       "pm_session_id": "pm-1"})
        self.assertEqual(self.read(), ([], ""))

    def test_a_successor_of_a_task_that_is_not_abandoned_does_not_show(self):
        self.put(tid(10))
        self.put(tid(11), continues=tid(10))
        self.assertEqual(self.read(), ([], ""))

    def test_earliest_successor_is_named(self):
        old, early, late = tid(10), tid(11), tid(12)
        self.put(old, abandonment={"reason": "unrecoverable", "abandoned_at": T2, "pm_session_id": "pm-1"})
        self.put(late, continues=old, created_at=T3)
        self.put(early, continues=old, created_at="2026-12-01T13:00:00Z")
        rows, _ = self.read()
        self.assertEqual([row.other for row in rows], [early[:8]])

    # -- normal work shows nothing ----------------------------------------
    def test_closed_work_shows_nothing(self):
        root, child, replan = tid(1), tid(2), tid(3)
        self.put(root, lineage=lineage("root", root, "CLOSED", None, T3))
        self.put(child, lineage=lineage("child", root, "CLOSED", None, T2))
        self.put(replan, lineage=lineage("replan", root, "CLOSED", None, T2, replaces=[tid(4)]))
        self.put(tid(5))                                         # no lineage at all
        self.put(tid(6), lineage=lineage("root", tid(6), "STOPPED"))
        self.put(tid(7), lineage=lineage("root", tid(7), "OPEN"))
        self.put(tid(8), continues=tid(5))                       # continues a normal Task
        self.assertEqual(self.read(), ([], ""))
        self.assertEqual(mon.abandon_lines([], ""), [])

    # -- marked work is shown until the PM clears it ----------------------
    def test_rows_stay_until_cleared_and_then_are_gone(self):
        root, child, old, new = tid(1), tid(2), tid(10), tid(11)
        self.put(root, lineage=lineage("root", root, "FAILED_FINAL", None, T3))
        self.put(child, lineage=lineage("child", root, "DROPPED", "requirement withdrawn", T2))
        self.put(old, abandonment={"reason": "worktree is unrecoverable", "abandoned_at": T2,
                                   "pm_session_id": "pm-1"})
        self.put(new, continues=old)
        for _ in range(3):   # a row is not consumed by being read or shown
            rows, _ = self.read()
            self.assertEqual({row.key for row in rows}, {f"final:{root}", f"abandoned:{old}"})
        self.assertEqual(mon.clear_abandoned([f"final:{root}"], self.cleared), 1)
        rows, problem = self.read()
        self.assertEqual((problem, [row.key for row in rows]), ("", [f"abandoned:{old}"]))
        self.assertEqual(mon.clear_abandoned([f"abandoned:{old}"], self.cleared), 1)
        self.assertEqual(self.read(), ([], ""))
        # A repeated clear adds nothing and keeps both clears.
        self.assertEqual(mon.clear_abandoned([f"final:{root}", f"abandoned:{old}"], self.cleared), 0)
        self.assertEqual(set(mon._read_cleared_file(self.cleared)),
                         {f"final:{root}", f"abandoned:{old}"})

    def test_clear_marker_is_a_monitor_file_and_never_changes_a_task_file(self):
        root = tid(1)
        self.put(root, lineage=lineage("root", root, "FAILED_FINAL", "no way forward", T2))
        path = os.path.join(self.tasks, f"{root}.json")
        with open(path, "rb") as handle:
            before = handle.read()
        mon.clear_abandoned([f"final:{root}"], self.cleared)
        with open(path, "rb") as handle:
            self.assertEqual(handle.read(), before)
        self.assertEqual(sorted(os.listdir(self.tasks)), [f"{root}.json"])
        with open(self.cleared) as handle:
            data = json.load(handle)
        self.assertEqual(set(data), {"version", "cleared"})
        self.assertEqual(list(data["cleared"]), [f"final:{root}"])

    def test_invalid_keys_are_never_written(self):
        self.assertEqual(mon.clear_abandoned(["final:abc", "x" * 40, 5, None], self.cleared), 0)
        self.assertFalse(os.path.exists(self.cleared))

    # -- serialised clear marker (review #2985 v1 F1) ---------------------
    def test_two_overlapping_clears_never_lose_a_clear(self):
        keys = [f"final:{tid(1)}", f"abandoned:{tid(2)}"]
        real = mon._read_cleared_file
        guard, state, errors = threading.Lock(), {"inside": 0, "most": 0}, []

        def slow_read(path):
            with guard:
                state["inside"] += 1
                state["most"] = max(state["most"], state["inside"])
            try:
                found = real(path)
                time.sleep(0.2)   # the other clear starts while this one holds the marker
                return found
            finally:
                with guard:
                    state["inside"] -= 1

        def clear(key):
            try:
                mon.clear_abandoned([key], self.cleared)
            except BaseException as exc:   # reported below, never swallowed
                errors.append(exc)

        with unittest.mock.patch.object(mon, "_read_cleared_file", slow_read):
            threads = [threading.Thread(target=clear, args=(key,)) for key in keys]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(20)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(errors, [])
        self.assertEqual(state["most"], 1, "the read-and-write of the marker must be serialised")
        self.assertEqual(set(real(self.cleared)), set(keys))

    def test_many_overlapping_clears_keep_every_key(self):
        keys = [f"final:{tid(number)}" for number in range(1, 9)]
        errors = []

        def clear(key):
            try:
                mon.clear_abandoned([key], self.cleared)
            except BaseException as exc:
                errors.append(exc)

        threads = [threading.Thread(target=clear, args=(key,)) for key in keys]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(20)
        self.assertEqual(errors, [])
        self.assertEqual(set(mon._read_cleared_file(self.cleared)), set(keys))

    def test_malformed_marker_is_not_overwritten_and_shows_a_shortfall(self):
        root = tid(1)
        self.put(root, lineage=lineage("root", root, "FAILED_FINAL", "no way forward", T2))
        os.makedirs(os.path.dirname(self.cleared))
        with open(self.cleared, "w") as handle:
            handle.write("not json")
        with self.assertRaises(ValueError):
            mon.clear_abandoned([f"final:{root}"], self.cleared)
        with open(self.cleared) as handle:
            self.assertEqual(handle.read(), "not json")
        rows, problem = self.read()
        self.assertEqual([row.key for row in rows], [f"final:{root}"])   # shown again, not hidden
        self.assertEqual(problem, mon.ABANDON_CLEARED_UNREADABLE)

    # -- the clear command ------------------------------------------------
    def test_clear_command_by_row_id_and_all(self):
        root, child, old, new = tid(1), tid(2), tid(10), tid(11)
        self.put(root, lineage=lineage("root", root, "FAILED_FINAL", None, T3))
        self.put(child, lineage=lineage("child", root, "DROPPED", "requirement withdrawn", T2))
        self.put(old, abandonment={"reason": "worktree is unrecoverable", "abandoned_at": T2,
                                   "pm_session_id": "pm-1"})
        self.put(new, continues=old)
        said = []
        code = mon.run_clear_abandoned([f"final:{root[:8]}"], self.tasks, self.cleared, said.append)
        self.assertEqual(code, 0)
        self.assertEqual([row.key for row in self.read()[0]], [f"abandoned:{old}"])
        self.assertEqual(len(said), 1)
        self.assertNotIn("withdrawn", said[0])   # counts only, never a reason
        said.clear()
        self.assertEqual(mon.run_clear_abandoned(["all"], self.tasks, self.cleared, said.append), 0)
        self.assertEqual(self.read(), ([], ""))

    def test_clear_command_with_an_unknown_row_clears_nothing(self):
        root = tid(1)
        self.put(root, lineage=lineage("root", root, "FAILED_FINAL", "no way forward", T2))
        said = []
        code = mon.run_clear_abandoned([f"final:{root[:8]}", "final:deadbeef"], self.tasks,
                                       self.cleared, said.append)
        self.assertEqual(code, 2)
        self.assertFalse(os.path.exists(self.cleared))
        self.assertEqual([row.key for row in self.read()[0]], [f"final:{root}"])

    def test_a_short_id_shared_by_two_rows_clears_neither_and_the_full_key_clears_one(self):
        # review #3220 v1 F1: two Task ids with the same first eight characters.
        first, second = tid(1)[:-1] + "a", tid(1)[:-1] + "b"
        self.assertEqual(first[:8], second[:8])
        self.put(first, lineage=lineage("root", first, "FAILED_FINAL", "first reason", T2))
        self.put(second, lineage=lineage("root", second, "FAILED_FINAL", "second reason", T3))
        rows, problem = self.read()
        self.assertEqual((problem, len(rows)), ("", 2))
        shown = [line for line, _ in mon.abandon_lines(rows)]
        self.assertEqual(len(shown), 2)
        self.assertTrue(any(f"final:{first}" in line for line in shown))
        self.assertTrue(any(f"final:{second}" in line for line in shown))
        said = []
        code = mon.run_clear_abandoned([f"final:{first[:8]}"], self.tasks, self.cleared, said.append)
        self.assertEqual(code, 2)
        self.assertFalse(os.path.exists(self.cleared))
        self.assertEqual(len(self.read()[0]), 2)
        self.assertEqual(len(said), 1)
        self.assertNotIn("reason", said[0])
        # The full key names exactly one row.
        said.clear()
        self.assertEqual(mon.run_clear_abandoned([f"final:{first}"], self.tasks, self.cleared,
                                                 said.append), 0)
        self.assertEqual([row.key for row in self.read()[0]], [f"final:{second}"])
        # The remaining row shows its short id again, and that id names only it.
        remaining = [line for line, _ in mon.abandon_lines(self.read()[0])]
        self.assertEqual(len(remaining), 1)
        self.assertIn(f"final:{second[:8]}", remaining[0])
        self.assertEqual(mon.run_clear_abandoned([f"final:{second[:8]}"], self.tasks, self.cleared,
                                                 said.append), 0)
        self.assertEqual(self.read(), ([], ""))

    def test_a_short_id_shared_by_two_rows_is_refused_in_a_mixed_request_without_any_clear(self):
        first, second, other = tid(1)[:-1] + "a", tid(1)[:-1] + "b", tid(5)
        for task in (first, second, other):
            self.put(task, lineage=lineage("root", task, "FAILED_FINAL", "no way forward", T2))
        said = []
        code = mon.run_clear_abandoned([f"final:{other[:8]}", f"final:{first[:8]}"], self.tasks,
                                       self.cleared, said.append)
        self.assertEqual(code, 2)
        self.assertFalse(os.path.exists(self.cleared))
        self.assertEqual(len(self.read()[0]), 3)

    def test_clear_command_refuses_when_the_task_folder_cannot_be_confirmed(self):
        said = []
        with unittest.mock.patch.object(mon, "_abandon_facts", return_value=([], "partial")):
            code = mon.run_clear_abandoned(["all"], self.tasks, self.cleared, said.append)
        self.assertEqual(code, 1)
        self.assertFalse(os.path.exists(self.cleared))

    def test_main_routes_clear_abandoned_to_the_clear_command(self):
        # main() sets and clears GitHub variables in os.environ; restore them.
        with unittest.mock.patch.dict(os.environ), \
                unittest.mock.patch.object(mon, "run_clear_abandoned", return_value=0) as run:
            self.assertEqual(mon.main(["--clear-abandoned", "final:12345678", "all"]), 0)
        run.assert_called_once_with(["final:12345678", "all"])

    # -- reasons pass the existing screens --------------------------------
    def test_a_screened_reason_is_hidden_but_the_rest_of_the_row_shows(self):
        root, child, old, new = tid(1), tid(2), tid(10), tid(11)
        self.put(root, lineage=lineage("root", root, "FAILED_FINAL", None, T3))
        self.put(child, lineage=lineage("child", root, "DROPPED", "plain reason one", T2))
        self.put(old, abandonment={"reason": "plain reason two", "abandoned_at": T2,
                                   "pm_session_id": "pm-1"})
        self.put(new, continues=old)
        rows, _ = self.read()
        with unittest.mock.patch.object(mon, "_reason_screened", return_value=True) as screen:
            lines = mon.abandon_lines(rows)
        self.assertEqual(screen.call_count, 1)    # the taken-over Task's reason is not shown at all
        text = "\n".join(line for line, _ in lines)
        self.assertNotIn("plain reason", text)
        self.assertEqual(text.count(mon.WAITING_HIDDEN), 1)
        for part in (root[:8], child[:8]):
            self.assertIn(part, text)

    def test_an_unavailable_screen_hides_the_reason(self):
        # Fail closed: without TaskStore's screen no reason text is shown.
        with unittest.mock.patch.object(mon, "_store_waiting_module", return_value=None), \
                unittest.mock.patch.object(mon, "_reason_screened", REAL_SCREEN):
            self.assertTrue(REAL_SCREEN("plain reason"))
            self.assertEqual(mon._abandon_reason_text("plain reason"), mon.WAITING_HIDDEN)

    def test_screen_function_decides_and_a_raising_screen_hides(self):
        # The TaskStore module is injected with a stand-in screen function.
        fake = SimpleNamespace(_emitted_sensitive=lambda text: text == "refuse me")
        with unittest.mock.patch.object(mon, "_store_waiting_module", return_value=fake):
            self.assertTrue(REAL_SCREEN("refuse me"))
            self.assertFalse(REAL_SCREEN("plain reason"))
            with unittest.mock.patch.object(mon, "_reason_screened", REAL_SCREEN):
                self.assertEqual(mon._abandon_reason_text("refuse me"), mon.WAITING_HIDDEN)
                self.assertEqual(mon._abandon_reason_text("plain reason"), "plain reason")

        def boom(text):
            raise RuntimeError("screen failed")
        with unittest.mock.patch.object(mon, "_store_waiting_module",
                                        return_value=SimpleNamespace(_emitted_sensitive=boom)):
            self.assertTrue(REAL_SCREEN("plain reason"))

    def test_reason_text_is_one_bounded_line(self):
        long_reason = "word " * 60
        shown = mon._abandon_reason_text(long_reason)
        self.assertLessEqual(len(shown), mon.ABANDON_REASON_SHOWN)
        self.assertTrue(shown.endswith("…"))
        self.assertEqual(mon._abandon_reason_text("two\nlines  here"), "two lines here")
        self.assertEqual(mon._abandon_reason_text(""), mon.ABANDON_NO_REASON)
        self.assertEqual(mon._abandon_reason_text(None), mon.ABANDON_NO_REASON)
        self.assertEqual(mon._abandon_reason_text("bell\x07char"), mon.WAITING_HIDDEN)

    # -- reading the folder -----------------------------------------------
    def test_missing_folder_is_no_work_and_unreadable_file_is_a_shortfall(self):
        self.assertEqual(mon.abandoned_records(os.path.join(self.tmp.name, "none"), self.cleared,
                                               reuse=0.0), ([], ""))
        with open(os.path.join(self.tasks, f"{tid(9)}.json"), "w") as handle:
            handle.write("{broken")
        rows, problem = self.read()
        self.assertEqual((rows, problem), ([], mon.ABANDON_UNREAD))
        self.assertEqual(mon.abandon_lines(rows, problem),
                         [(f"放棄紀錄清單可能不完整：{mon.ABANDON_UNREAD}", "")])

    def test_a_linked_task_file_is_never_read(self):
        root = tid(1)
        self.put(root, lineage=lineage("root", root, "FAILED_FINAL", "no way forward", T2))
        os.link(os.path.join(self.tasks, f"{root}.json"), os.path.join(self.tmp.name, "other.json"))
        self.assertEqual(self.read(), ([], ""))

    def test_changed_files_are_read_again_and_unchanged_ones_come_from_the_cache(self):
        root = tid(1)
        self.put(root, lineage=lineage("root", root, "OPEN"))
        self.assertEqual(self.read(), ([], ""))
        self.put(root, lineage=lineage("root", root, "FAILED_FINAL", "no way forward", T2))
        self.assertEqual([row.key for row in self.read()[0]], [f"final:{root}"])
        with unittest.mock.patch.object(mon, "_remote_test_open",
                                        side_effect=AssertionError("unchanged file was read")):
            self.assertEqual([row.key for row in self.read()[0]], [f"final:{root}"])

    def test_the_start_up_read_finishes_an_unfinished_pass_beside_the_screen(self):
        """#3746: with the start-up read on, a pass that needs more calls is
        finished by one worker; meanwhile the list says it is still being read."""
        tasks = [tid(1), tid(2), tid(3)]
        for task in tasks:
            self.put(task, lineage=lineage("root", task, "FAILED_FINAL", "no way forward", T2))
        size = os.path.getsize(os.path.join(self.tasks, f"{tasks[0]}.json"))
        held = []
        self.addCleanup(mon.task_catch_up_disable)
        mon.task_catch_up_enable(held.append)
        rows, problem = self.read(budget=size)
        self.assertIsInstance(problem, mon.TaskReading)
        self.assertEqual(problem, "task 檔還在讀取中（已讀 1/3 個，33%）")
        self.assertEqual((len(rows), len(held)), (1, 1))
        line = mon.abandon_lines(rows, problem)[-1]
        self.assertEqual(line, (f"放棄紀錄清單：{problem}；已找到的先列出", ""))
        self.assertNotIn("可能不完整", line[0])
        held.pop()()   # the worker reads the rest; no further rebuild is needed
        rows, problem = self.read(budget=size)
        self.assertEqual((len(rows), problem, held), (3, "", []))
        # off: the plain shortfall and one call a rebuild, as before
        mon.task_catch_up_disable()
        mon.abandon_scan_reset()
        self.assertEqual(self.read(budget=size)[1], mon.ABANDON_PARTIAL)

    def test_a_complete_read_is_reused_within_the_reuse_window(self):
        root = tid(1)
        self.put(root, lineage=lineage("root", root, "OPEN"))
        self.assertEqual(mon.abandoned_records(self.tasks, self.cleared, reuse=300.0), ([], ""))
        self.put(root, lineage=lineage("root", root, "FAILED_FINAL", "no way forward", T2))
        self.assertEqual(mon.abandoned_records(self.tasks, self.cleared, reuse=300.0), ([], ""))
        self.assertEqual(len(mon.abandoned_records(self.tasks, self.cleared, reuse=0.0)[0]), 1)

    def test_the_byte_budget_leaves_the_rest_to_the_next_call(self):
        first, second = tid(1), tid(2)
        self.put(first, lineage=lineage("root", first, "FAILED_FINAL", "no way forward", T2))
        self.put(second, lineage=lineage("root", second, "FAILED_FINAL", "no way forward", T3))
        size = os.path.getsize(os.path.join(self.tasks, f"{first}.json"))
        rows, problem = self.read(budget=size)
        self.assertEqual(problem, mon.ABANDON_PARTIAL)
        self.assertEqual(len(rows), 1)
        rows, problem = self.read(budget=size)   # incomplete reads are not reused: it moves on
        self.assertEqual((len(rows), problem), (2, ""))

    def put_many(self):
        """Six Task files in name order: an abandoned Task, filler, its successor,
        filler, a final ROOT and its dropped child. Returns (old, successor, root)."""
        old, filler_a, successor, filler_b, root, child = (tid(number) for number in range(1, 7))
        self.put(old, abandonment={"reason": "unrecoverable", "abandoned_at": T2, "pm_session_id": "pm-1"})
        self.put(filler_a)
        self.put(successor, continues=old, created_at=T3)
        self.put(filler_b)
        self.put(root, lineage=lineage("root", root, "FAILED_FINAL", None, T3))
        self.put(child, lineage=lineage("child", root, "DROPPED", "requirement withdrawn", T2))
        return old, successor, root

    def test_more_files_than_the_name_limit_are_all_reached_over_several_calls(self):
        old, successor, root = self.put_many()
        with unittest.mock.patch.object(mon, "ABANDON_NAMES", 2):
            # reuse is on: an incomplete read is never reused, so each call moves on
            rows, problem = self.read(reuse=300.0)
            self.assertEqual((rows, problem), ([], mon.ABANDON_PARTIAL))
            rows, problem = self.read(reuse=300.0)
            self.assertEqual([row.key for row in rows], [f"abandoned:{old}"])   # kept from now on
            self.assertEqual(problem, mon.ABANDON_PARTIAL)
            rows, problem = self.read(reuse=300.0)
            self.assertEqual(sorted(row.key for row in rows), [f"abandoned:{old}", f"final:{root}"])
            self.assertEqual(problem, "")
            # the complete read is reused within the window
            with unittest.mock.patch.object(mon.os, "scandir",
                                            side_effect=AssertionError("a complete read was not reused")):
                self.assertEqual(len(mon.abandoned_records(self.tasks, self.cleared, reuse=300.0)[0]), 2)

    def test_rows_found_in_earlier_batches_stay_while_the_pass_goes_on(self):
        old, successor, root = self.put_many()
        with unittest.mock.patch.object(mon, "ABANDON_NAMES", 3):
            self.read()                         # files 1-3: the abandoned Task and its successor
            rows, problem = self.read()         # files 4-6 finish the pass
            self.assertEqual((len(rows), problem), (2, ""))
            rows, problem = self.read()         # a new pass starts: nothing disappears
            self.assertEqual(len(rows), 2)
            rows, problem = self.read()
            self.assertEqual((len(rows), problem), (2, ""))

    def test_a_deleted_file_is_dropped_and_a_late_file_appears(self):
        old, successor, root = self.put_many()
        with unittest.mock.patch.object(mon, "ABANDON_NAMES", 3):
            self.read()
            self.read()
            os.remove(os.path.join(self.tasks, f"{successor}.json"))
            self.put(tid(7), lineage=lineage("root", tid(7), "FAILED_FINAL", "no way forward", T2))
            rows = []
            for _ in range(2):   # a new pass over the five remaining files and the new one
                rows, problem = self.read()
            self.assertEqual(problem, "")
            self.assertEqual(sorted(row.key for row in rows), [f"final:{root}", f"final:{tid(7)}"])

    def test_clear_command_reads_every_file_whatever_the_name_limit(self):
        old, successor, root = self.put_many()
        said = []
        with unittest.mock.patch.object(mon, "ABANDON_NAMES", 2):
            self.assertEqual(mon.run_clear_abandoned(["all"], self.tasks, self.cleared, said.append), 0)
            self.assertEqual(said, ["已清除 2 列（指定 2 列）"])
            self.assertEqual(self.read(), ([], mon.ABANDON_PARTIAL))   # nothing left, pass goes on
            self.assertEqual(self.read(), ([], mon.ABANDON_PARTIAL))
            self.assertEqual(self.read(), ([], ""))

    def test_clear_command_names_a_row_found_beyond_the_name_limit(self):
        old, successor, root = self.put_many()
        said = []
        with unittest.mock.patch.object(mon, "ABANDON_NAMES", 2):
            self.assertEqual(mon.run_clear_abandoned([f"final:{root[:8]}"], self.tasks, self.cleared,
                                                     said.append), 0)
            rows = []
            for _ in range(3):
                rows, problem = self.read()
            self.assertEqual((problem, [row.key for row in rows]), ("", [f"abandoned:{old}"]))

    def test_an_unreadable_file_keeps_the_shortfall_and_stops_the_clear(self):
        with open(os.path.join(self.tasks, f"{tid(1)}.json"), "w") as handle:
            handle.write("{broken")
        self.put(tid(2))
        self.put(tid(3))
        said = []
        with unittest.mock.patch.object(mon, "ABANDON_NAMES", 2):
            self.assertEqual(self.read()[1], mon.ABANDON_UNREAD)
            self.assertEqual(self.read()[1], mon.ABANDON_UNREAD)   # the broken file is in an earlier batch
            self.assertEqual(mon.run_clear_abandoned(["all"], self.tasks, self.cleared, said.append), 1)
        self.assertFalse(os.path.exists(self.cleared))

    # -- the screen ---------------------------------------------------------
    def test_office_top_and_monitor_lines_place_the_rows_after_stuck_alerts(self):
        root = tid(1)
        self.put(root, lineage=lineage("root", root, "FAILED_FINAL", "no way forward", T2))
        found = self.read()
        lines = mon.abandoned_task_lines(SimpleNamespace(abandoned_records=found))
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0][1], "!")
        top = mon.office_top(None, ["quota"], 0, stuck=["stuck"], abandoned=lines,
                             waiting=[("waiting", "")])
        self.assertEqual(top[-3:], [("stuck", "!"), lines[0], ("waiting", "")])
        self.assertEqual(mon.office_top(None, [], 0), [mon.owner_count_line(None)])
        self.assertEqual(mon.abandoned_task_lines(SimpleNamespace()), [])
        self.assertEqual(mon.abandoned_task_lines(SimpleNamespace(abandoned_records=None)), [])
        self.assertEqual(mon.abandoned_task_lines(SimpleNamespace(abandoned_records=5)), [])
        self.assertEqual(mon.abandoned_task_lines(SimpleNamespace(abandoned_records=([], 5))), [])


class AbandonedRealScreenCase(unittest.TestCase):
    """The reason screen is TaskStore's own, loaded from this checkout."""

    def test_a_plain_reason_passes_the_real_screen(self):
        if mon._store_waiting_module() is None:
            self.skipTest("TaskStore cannot be loaded here; the fail-closed path is tested above")
        self.assertFalse(mon._reason_screened("requirement withdrawn by the Owner"))
        self.assertEqual(mon._abandon_reason_text("requirement withdrawn by the Owner"),
                         "requirement withdrawn by the Owner")


if __name__ == "__main__":
    unittest.main()
