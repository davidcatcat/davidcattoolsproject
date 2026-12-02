#!/usr/bin/env python3
"""#2367: the monitor shows work that was finally abandoned, or marked
unrecoverable and continued by a successor, until the PM clears it.

Test data rule (Owner #763 A): no test here holds a credential-shaped string.
The refusal flow injects the screen function (mon._abandon_sensitive) and still
checks what is shown; no production check is disabled or weakened.
"""

import contextlib
import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import unittest.mock
from unittest.mock import patch

MONITOR_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "llmtool_monitor.py")
if "llmtool_monitor" in sys.modules:
    mon = sys.modules["llmtool_monitor"]
else:
    spec = importlib.util.spec_from_file_location("llmtool_monitor", MONITOR_PATH)
    mon = importlib.util.module_from_spec(spec)
    sys.modules["llmtool_monitor"] = mon
    spec.loader.exec_module(mon)

ROOT, CHILD, REPLAN, OLD, NEXT, OTHER = ("a" * 32, "b" * 32, "c" * 32, "d" * 32, "e" * 32, "f" * 32)


def stamp(minute):
    return f"2026-12-01T10:{minute:02d}:00Z"


def lineage(kind, state, root=ROOT, replaces=(), reason=None, minute=0):
    return {"lineage_id": root, "kind": kind, "parent": None if kind == "root" else root,
            "replaces": list(replaces), "state": state, "reason": reason,
            "base_sha": None, "recorded_at": stamp(minute)}


class AbandonedRowsBase(unittest.TestCase):
    def setUp(self):
        mon.waiting_scan_reset()
        self.addCleanup(mon.waiting_scan_reset)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tasks = os.path.join(self.tmp.name, "tasks")
        os.makedirs(self.tasks)
        self.marker = os.path.join(self.tmp.name, "state", "cleared.json")
        # The screens are injected as "passes": the real one is checked on its own below.
        screen = patch.object(mon, "_abandon_sensitive", return_value=False)
        screen.start()
        self.addCleanup(screen.stop)

    def put(self, task, **fields):
        with open(os.path.join(self.tasks, task + ".json"), "w", encoding="utf-8") as stream:
            json.dump({"task_id": task, **fields}, stream)

    def read(self):
        mon.waiting_scan_reset()
        return mon.abandoned_records(self.tasks, self.marker)

    def final_lineage(self):
        """A ROOT that ended FAILED_FINAL after its child was explicitly dropped."""
        self.put(ROOT, lineage=lineage("root", "FAILED_FINAL", reason="requirement abandoned",
                                       minute=9))
        self.put(CHILD, lineage=lineage("child", "DROPPED", reason="requirement withdrawn",
                                        minute=5))


class AbandonedRowTests(AbandonedRowsBase):
    def test_final_drop_shows_one_row_with_root_child_reason_and_time(self):
        self.final_lineage()
        rows, problem = self.read()
        self.assertEqual(problem, "")
        self.assertEqual(rows, [mon.AbandonRow(
            "final:aaaaaaaa", "final", "aaaaaaaa", "bbbbbbbb", "requirement withdrawn",
            mon._dispatch_time(stamp(5)))])
        (line, style), = mon.abandoned_lines(rows)
        self.assertEqual(style, "!")
        for text in ("aaaaaaaa", "bbbbbbbb", "requirement withdrawn", "2026-12-01 10:05 UTC",
                     "final:aaaaaaaa"):
            self.assertIn(text, line)

    def test_abandoned_task_with_a_successor_shows_one_row(self):
        self.put(OLD, abandonment={"reason": "run unrecoverable", "abandoned_at": stamp(7),
                                   "pm_session_id": "pm-1"})
        self.put(NEXT, continues=OLD)
        rows, _ = self.read()
        self.assertEqual(rows, [mon.AbandonRow(
            "abandoned:dddddddd", "abandoned", "dddddddd", "eeeeeeee", "run unrecoverable",
            mon._dispatch_time(stamp(7)))])
        (line, _), = mon.abandoned_lines(rows)
        for text in ("dddddddd", "eeeeeeee", "run unrecoverable", "abandoned:dddddddd"):
            self.assertIn(text, line)

    def test_abandoned_task_without_a_successor_shows_nothing(self):
        self.put(OLD, abandonment={"reason": "run unrecoverable", "abandoned_at": stamp(7),
                                   "pm_session_id": "pm-1"})
        self.put(NEXT, continues=OTHER)   # continues some other Task
        self.assertEqual(self.read(), ([], ""))

    def test_replan_that_ends_failed_final_names_the_replan_not_the_dropped_child(self):
        # review #2985 v2 F1: child dropped, a replan supersedes it, the replan
        # ends FAILED_FINAL, then the ROOT ends FAILED_FINAL.
        self.put(ROOT, lineage=lineage("root", "FAILED_FINAL", reason="root ended", minute=20))
        self.put(OLD, lineage=lineage("child", "DROPPED", reason="first approach dropped",
                                      minute=5))
        self.put(REPLAN, lineage=lineage("replan", "FAILED_FINAL", replaces=[OLD],
                                         reason="replan failed too", minute=15))
        rows, _ = self.read()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0].task, rows[0].other, rows[0].reason, rows[0].when),
                         ("aaaaaaaa", "cccccccc", "replan failed too",
                          mon._dispatch_time(stamp(15))))
        (line, _), = mon.abandoned_lines(rows)
        self.assertIn("replan failed too", line)
        self.assertNotIn("first approach dropped", line)
        self.assertIn("10:15 UTC", line)

    def test_superseded_child_is_never_the_cause_even_with_an_earlier_replan_time(self):
        # The replan supersedes the child by `replaces`, whatever the recorded times say.
        self.put(ROOT, lineage=lineage("root", "FAILED_FINAL", reason="root ended", minute=20))
        self.put(OLD, lineage=lineage("child", "DROPPED", reason="first approach dropped",
                                      minute=18))
        self.put(REPLAN, lineage=lineage("replan", "FAILED_FINAL", replaces=[OLD],
                                         reason="replan failed too", minute=15))
        rows, _ = self.read()
        self.assertEqual((rows[0].other, rows[0].reason), ("cccccccc", "replan failed too"))

    def test_root_without_a_terminal_member_falls_back_to_its_own_reason_and_time(self):
        self.put(ROOT, lineage=lineage("root", "FAILED_FINAL", reason="requirement abandoned",
                                       minute=9))
        rows, _ = self.read()
        self.assertEqual(rows, [mon.AbandonRow(
            "final:aaaaaaaa", "final", "aaaaaaaa", "", "requirement abandoned",
            mon._dispatch_time(stamp(9)))])

    def test_normally_closed_and_open_work_shows_nothing(self):
        self.put(ROOT, lineage=lineage("root", "CLOSED", minute=9))
        self.put(CHILD, lineage=lineage("child", "CLOSED", minute=5))
        self.put(REPLAN, lineage=lineage("replan", "CLOSED", replaces=[OLD], minute=6))
        self.put(OLD, lineage=lineage("child", "OPEN", root=OTHER, minute=1))
        self.put(NEXT)   # a plain Task without lineage
        self.assertEqual(self.read(), ([], ""))

    def test_dropped_child_of_a_root_that_is_not_failed_final_shows_nothing(self):
        self.put(ROOT, lineage=lineage("root", "OPEN", minute=1))
        self.put(CHILD, lineage=lineage("child", "DROPPED", reason="split part dropped",
                                        minute=5))
        self.assertEqual(self.read(), ([], ""))

    def test_malformed_lineage_and_abandonment_give_no_rows_and_no_error(self):
        self.put(ROOT, lineage={"state": "FAILED_FINAL"})
        self.put(CHILD, lineage=lineage("root", "FAILED_FINAL", root=OTHER))   # ROOT of another id
        self.put(OLD, abandonment="stop", continues=5)
        self.put(NEXT, lineage=["FAILED_FINAL"], continues=NEXT)
        self.assertEqual(self.read(), ([], ""))

    def test_no_store_field_is_added_and_only_known_fields_are_read(self):
        facts = mon._abandon_facts({"task_id": ROOT, "extra_unknown_field": 1,
                                    "lineage": lineage("root", "FAILED_FINAL", minute=9)})
        self.assertEqual([fact.kind for fact in facts], ["lineage"])
        self.assertEqual(mon._abandon_facts({"task_id": ROOT}), ())
        self.assertEqual(mon._abandon_facts([ROOT]), ())

    def test_missing_task_folder_shows_nothing_and_a_shortfall_is_printed(self):
        rows, problem = mon.abandoned_records(os.path.join(self.tmp.name, "missing"), self.marker)
        self.assertEqual((rows, problem), ([], ""))   # no Task folder yet: nothing to show
        self.assertEqual(mon.abandoned_lines([], "task 目錄無法讀取，放棄記錄未確認"),
                         [("放棄記錄可能不完整：task 目錄無法讀取，放棄記錄未確認", "")])

    def test_monitor_without_a_read_shows_nothing_and_office_top_carries_the_rows(self):
        self.assertEqual(mon.abandoned_task_lines(types.SimpleNamespace()), [])
        self.assertEqual(mon.abandoned_task_lines(
            types.SimpleNamespace(abandoned_records=None)), [])
        self.final_lineage()
        found = self.read()
        lines = mon.abandoned_task_lines(types.SimpleNamespace(abandoned_records=found))
        self.assertEqual(len(lines), 1)
        top = mon.office_top(None, [], time.time(), incidents=[], abandoned=lines)
        self.assertIn(lines[0], top)
        self.assertNotIn(lines[0], mon.office_top(None, [], time.time(), incidents=[]))


class AbandonedScreenTests(AbandonedRowsBase):
    def test_a_reason_the_screen_refuses_is_hidden_and_the_screen_was_asked(self):
        self.final_lineage()
        with patch.object(mon, "_abandon_sensitive", return_value=True) as screen:
            rows, _ = self.read()
        screen.assert_any_call("requirement withdrawn")
        self.assertEqual(rows[0].reason, mon.WAITING_HIDDEN)
        (line, _), = mon.abandoned_lines(rows)
        self.assertNotIn("requirement withdrawn", line)
        self.assertIn(mon.WAITING_HIDDEN, line)
        # The row itself (ROOT, child, time, clear code) is still shown.
        self.assertIn("aaaaaaaa", line)
        self.assertIn("bbbbbbbb", line)

    def test_the_abandonment_reason_of_a_continued_task_is_screened_too(self):
        self.put(OLD, abandonment={"reason": "run unrecoverable", "abandoned_at": stamp(7),
                                   "pm_session_id": "pm-1"})
        self.put(NEXT, continues=OLD)
        with patch.object(mon, "_abandon_sensitive", return_value=True) as screen:
            rows, _ = self.read()
        screen.assert_any_call("run unrecoverable")
        self.assertEqual(rows[0].reason, mon.WAITING_HIDDEN)

    def test_reason_text_is_one_short_clean_line(self):
        shown = mon._abandon_shown
        self.assertEqual(shown("see /tmp/work and https://example.com/a"),
                         "see [路徑] and [連結]")
        self.assertEqual(shown("line one\nline two\t end"), "line one line two end")
        self.assertEqual(shown(None), "-")
        self.assertEqual(shown("  \n "), "-")
        long = shown("word " * 40)
        self.assertEqual(len(long), mon.ABANDON_REASON_SHOWN)
        self.assertTrue(long.endswith("…"))


class AbandonedRealScreenTests(unittest.TestCase):
    def test_an_ordinary_reason_passes_the_real_screens(self):
        if mon._checkout_llmtool_module("task_store", "_emitted_sensitive") is None:
            self.skipTest("llmtool.task_store cannot be loaded here")
        self.assertFalse(mon._abandon_sensitive("requirement withdrawn by the Owner"))
        self.assertEqual(mon._abandon_shown("requirement withdrawn by the Owner"),
                         "requirement withdrawn by the Owner")

    def test_the_screen_fails_closed_when_the_store_screen_is_unavailable(self):
        with patch.object(mon, "_checkout_llmtool_module", return_value=None):
            self.assertTrue(mon._abandon_sensitive("an ordinary reason"))
        broken = types.SimpleNamespace(_emitted_sensitive=unittest.mock.Mock(side_effect=ValueError))
        with patch.object(mon, "_checkout_llmtool_module", return_value=broken):
            self.assertTrue(mon._abandon_sensitive("an ordinary reason"))
        self.assertTrue(mon._abandon_sensitive(None))


class AbandonedClearTests(AbandonedRowsBase):
    def two_rows(self):
        self.final_lineage()
        self.put(OLD, abandonment={"reason": "run unrecoverable", "abandoned_at": stamp(7),
                                   "pm_session_id": "pm-1"})
        self.put(NEXT, continues=OLD)

    def test_marked_work_is_shown_and_cleared_work_is_gone(self):
        self.two_rows()
        rows, _ = self.read()
        self.assertEqual({row.key for row in rows}, {"final:aaaaaaaa", "abandoned:dddddddd"})
        self.assertEqual(mon.clear_abandoned(["final:aaaaaaaa"], self.marker),
                         ["final:aaaaaaaa"])
        rows, _ = self.read()
        self.assertEqual([row.key for row in rows], ["abandoned:dddddddd"])
        mon.clear_abandoned(["abandoned:dddddddd"], self.marker)
        self.assertEqual(self.read(), ([], ""))

    def test_a_cleared_row_stays_gone_across_restarts_of_the_scan(self):
        self.two_rows()
        mon.clear_abandoned(["final:aaaaaaaa"], self.marker)
        for _ in range(2):
            rows, _ = self.read()
            self.assertEqual([row.key for row in rows], ["abandoned:dddddddd"])

    def test_the_marker_is_private_local_state_with_the_clear_time(self):
        mon.clear_abandoned(["final:aaaaaaaa"], self.marker, now=1_800_000_000.0)
        with open(self.marker, encoding="utf-8") as stream:
            data = json.load(stream)
        self.assertEqual(data, {"schema_version": 1,
                                "cleared": {"final:aaaaaaaa": "2027-01-15T08:00:00Z"}})
        self.assertEqual(stat.S_IMODE(os.stat(self.marker).st_mode), 0o600)
        # A later clear of the same key keeps the first time.
        mon.clear_abandoned(["final:aaaaaaaa", "abandoned:dddddddd"], self.marker, now=1_900_000_000.0)
        with open(self.marker, encoding="utf-8") as stream:
            cleared = json.load(stream)["cleared"]
        self.assertEqual(cleared["final:aaaaaaaa"], "2027-01-15T08:00:00Z")
        self.assertIn("abandoned:dddddddd", cleared)

    def test_a_clear_code_must_be_a_row_code(self):
        for bad in ([], [""], ["final:AAAAAAAA"], ["final:aaaa"], ["all"], ["../x"],
                    ["abandoned:dddddddd", "other:dddddddd"], [5]):
            with self.subTest(keys=bad):
                with self.assertRaises(ValueError):
                    mon.clear_abandoned(bad, self.marker)
        self.assertFalse(os.path.exists(self.marker))

    def test_a_damaged_marker_never_hides_a_row_and_a_clear_repairs_it(self):
        self.two_rows()
        os.makedirs(os.path.dirname(self.marker))
        for content in ("{", "[]", '{"schema_version": 2, "cleared": {"final:aaaaaaaa": "x"}}',
                        '{"schema_version": 1, "cleared": ["final:aaaaaaaa"]}'):
            with self.subTest(content=content):
                with open(self.marker, "w", encoding="utf-8") as stream:
                    stream.write(content)
                rows, _ = self.read()
                self.assertEqual(len(rows), 2)
        mon.clear_abandoned(["final:aaaaaaaa"], self.marker)
        self.assertEqual([row.key for row in self.read()[0]], ["abandoned:dddddddd"])

    def test_an_unreadable_marker_is_not_overwritten_by_a_clear(self):
        os.makedirs(self.marker)   # a directory where the file should be
        with self.assertRaises(OSError):
            mon.clear_abandoned(["final:aaaaaaaa"], self.marker)
        self.assertTrue(os.path.isdir(self.marker))

    def test_the_marker_keeps_only_the_newest_entries(self):
        with patch.object(mon, "ABANDON_CLEAR_MAX", 3):
            for index in range(5):
                mon.clear_abandoned([f"final:{index:08x}"], self.marker, now=1_800_000_000.0 + index)
        self.assertEqual(sorted(mon._abandon_clear_load(self.marker)),
                         [f"final:{index:08x}" for index in (2, 3, 4)])

    def test_command_line_clear_records_the_codes(self):
        with patch.dict(os.environ, clear=False), patch.object(mon, "ABANDON_CLEAR_FILE", self.marker):
            self.assertEqual(mon.main(["--clear-abandoned", "final:aaaaaaaa", "abandoned:dddddddd"]), 0)
            with contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit) as refused:
                mon.main(["--clear-abandoned", "everything"])
        self.assertEqual(refused.exception.code, 2)
        self.assertEqual(sorted(mon._abandon_clear_load(self.marker)),
                         ["abandoned:dddddddd", "final:aaaaaaaa"])

    def test_two_overlapping_clears_in_one_process_never_lose_a_clear(self):
        # review #2985 v1 F1: every clear reads the marker, lingers, then writes.
        # Without the serialization the second write would drop the first key.
        original_load, original_save = mon._abandon_clear_load, mon._abandon_clear_save
        guard, inside, widest, errors = threading.Lock(), [0], [0], []

        def slow_load(path, strict=False):
            with guard:
                inside[0] += 1
                widest[0] = max(widest[0], inside[0])
            data = original_load(path, strict)
            time.sleep(0.3)
            return data

        def save(path, cleared):
            try:
                original_save(path, cleared)
            finally:
                with guard:
                    inside[0] -= 1

        def clear(key):
            try:
                mon.clear_abandoned([key], self.marker)
            except BaseException as exc:   # report from the thread
                errors.append(exc)

        with patch.object(mon, "_abandon_clear_load", slow_load), \
                patch.object(mon, "_abandon_clear_save", save):
            threads = [threading.Thread(target=clear, args=(key,))
                       for key in ("final:aaaaaaaa", "abandoned:dddddddd")]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(30)
        self.assertEqual(errors, [])
        self.assertEqual(widest[0], 1)   # never two read-and-write sections at once
        self.assertEqual(sorted(mon._abandon_clear_load(self.marker)),
                         ["abandoned:dddddddd", "final:aaaaaaaa"])

    def test_two_overlapping_clears_in_two_processes_never_lose_a_clear(self):
        code = (
            "import importlib.util, sys, time\n"
            "spec = importlib.util.spec_from_file_location('llmtool_monitor', sys.argv[1])\n"
            "mon = importlib.util.module_from_spec(spec)\n"
            "sys.modules['llmtool_monitor'] = mon\n"
            "spec.loader.exec_module(mon)\n"
            "original = mon._abandon_clear_load\n"
            "def slow(path, strict=False):\n"
            "    data = original(path, strict)\n"
            "    time.sleep(0.8)\n"
            "    return data\n"
            "mon._abandon_clear_load = slow\n"
            "mon.clear_abandoned([sys.argv[3]], sys.argv[2])\n")
        keys = ("final:aaaaaaaa", "abandoned:dddddddd", "final:bbbbbbbb")
        procs = [subprocess.Popen([sys.executable, "-I", "-c", code, MONITOR_PATH, self.marker, key],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                 for key in keys]
        for proc in procs:
            with contextlib.closing(proc.stderr):
                proc.wait(timeout=120)
                self.assertEqual(proc.returncode, 0, proc.stderr.read().decode("utf-8", "replace"))
        self.assertEqual(sorted(mon._abandon_clear_load(self.marker)), sorted(keys))

    def test_a_clear_that_cannot_get_the_lock_writes_nothing(self):
        import fcntl
        os.makedirs(os.path.dirname(self.marker))
        fd = os.open(self.marker + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        with patch.object(mon, "ABANDON_CLEAR_WAIT", 0.1):
            with self.assertRaises(TimeoutError):
                mon.clear_abandoned(["final:aaaaaaaa"], self.marker)
        self.assertFalse(os.path.exists(self.marker))


if __name__ == "__main__":
    unittest.main()
