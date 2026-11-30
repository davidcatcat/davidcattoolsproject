"""Offline tests for #2367 in scripts/llmtool_monitor.py: the rows for a finally
abandoned ROOT and for an abandoned Task that a successor continues, and the
PM's clear step. Task records and the marker file are synthetic temporary files;
screen refusals are injected.

Run: python3 -B -m unittest discover -s scripts -p 'test_llmtool_monitor_abandoned_2367.py'
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import re
import stat
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

_PATH = Path(__file__).with_name("llmtool_monitor.py")
_SPEC = importlib.util.spec_from_file_location("llmtool_monitor_abandoned_under_test", _PATH)
mon = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = mon
_SPEC.loader.exec_module(mon)

NOW = 1_800_000_000.0
ROOT = "a" * 32
CHILD = "b" * 32
OLD = "c" * 32
NEW = "d" * 32
OTHER = "e" * 32
DROP_REASON = "requirement given up after the last attempt"
OLD_REASON = "worktree cannot be recovered"


def stamp(age: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - age))


def local(age: float) -> str:
    return time.strftime("%m/%d %H:%M", time.localtime(NOW - age))


def lineage(task, kind, state, *, root=ROOT, reason=None, age=600):
    return {"task_id": task,
            "lineage": {"lineage_id": root, "kind": kind,
                        "parent": None if kind == "root" else root, "replaces": [],
                        "state": state, "reason": reason, "base_sha": None,
                        "recorded_at": stamp(age)}}


def abandoned(task=OLD, reason=OLD_REASON, age=900):
    return {"task_id": task, "abandonment": {
        "reason": reason, "abandoned_at": stamp(age), "pm_session_id": "pm-session"}}


def successor(task=NEW, previous=OLD):
    return {"task_id": task, "continues": previous}


def final_drop():
    return [lineage(ROOT, "root", "FAILED_FINAL", age=500),
            lineage(CHILD, "child", "DROPPED", reason=DROP_REASON, age=600)]


FINAL_LINE = (f"最終放棄：ROOT aaaaaaaa，放棄子任務 bbbbbbbb（{local(600)}）原因：{DROP_REASON}", "!")
SUCCESSOR_LINE = (f"放棄後接續：task cccccccc（{local(900)}）原因：{OLD_REASON}；接手 task dddddddd",
                  "!")


class AbandonedTestCase(unittest.TestCase):
    def setUp(self):
        mon.waiting_scan_reset()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        # Cleanups run last first: the scan is closed before its folder goes.
        self.addCleanup(mon.waiting_scan_reset)
        base = Path(temporary.name)
        self.tasks = base / "tasks"
        self.tasks.mkdir()
        self.marker = base / "state" / "abandoned-cleared.json"
        for name, value in (("LLMTOOL_TASKS", str(self.tasks)),
                            ("ABANDONED_CLEARED_FILE", str(self.marker))):
            patcher = patch.object(mon, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def write(self, *records):
        for record in records:
            path = self.tasks / f"{record['task_id']}.json"
            path.write_text(json.dumps(record), encoding="utf-8")

    def lines(self):
        mon.waiting_scan_reset()   # a fresh whole pass over the current files
        return mon.abandoned_task_lines(
            SimpleNamespace(abandoned_records=mon.abandoned_records()))


class AbandonedRowTests(AbandonedTestCase):
    def test_final_drop_shows_root_child_reason_and_time(self):
        self.write(*final_drop())
        self.assertEqual(self.lines(), [FINAL_LINE])

    def test_replan_child_counts_and_the_newest_drop_is_shown(self):
        self.write(lineage(ROOT, "root", "FAILED_FINAL"),
                   lineage(OTHER, "child", "DROPPED", reason="an earlier drop", age=5000),
                   lineage(CHILD, "replan", "DROPPED", reason=DROP_REASON, age=600))
        self.assertEqual(self.lines(), [FINAL_LINE])

    def test_abandoned_task_with_successor_shows_task_reason_and_successor(self):
        self.write(abandoned(), successor())
        self.assertEqual(self.lines(), [SUCCESSOR_LINE])

    def test_both_cases_show_one_row_each_newest_first(self):
        self.write(*final_drop(), abandoned(), successor())
        self.assertEqual(self.lines(), [FINAL_LINE, SUCCESSOR_LINE])

    def test_closed_and_unfinished_work_shows_nothing(self):
        cases = {
            "closed root with a dropped child": [
                lineage(ROOT, "root", "CLOSED"),
                lineage(CHILD, "child", "DROPPED", reason=DROP_REASON)],
            "closed child under a failed root": [
                lineage(ROOT, "root", "FAILED_FINAL"), lineage(CHILD, "child", "CLOSED")],
            "parked root with a dropped child": [
                lineage(ROOT, "root", "PARKED"),
                lineage(CHILD, "child", "DROPPED", reason=DROP_REASON)],
            "failed root without a dropped child": [lineage(ROOT, "root", "FAILED_FINAL")],
            "dropped child of another root": [
                lineage(ROOT, "root", "FAILED_FINAL"),
                lineage(CHILD, "child", "DROPPED", root=OTHER, reason=DROP_REASON)],
            "abandoned without a successor": [abandoned()],
            "successor of a Task not abandoned": [{"task_id": OLD}, successor()],
            "closed successor chain": [
                lineage(OLD, "root", "CLOSED", root=OLD), successor()],
        }
        for label, records in cases.items():
            with self.subTest(label=label):
                for path in self.tasks.iterdir():
                    path.unlink()
                self.write(*records)
                self.assertEqual(self.lines(), [])
        self.assertFalse(self.marker.exists())

    def test_old_task_behind_many_newer_files_is_still_shown(self):
        self.write(abandoned(), successor())
        for path in self.tasks.iterdir():
            os.utime(path, (NOW - 30 * 86400, NOW - 30 * 86400))
        self.write(*({"task_id": f"{index:032x}"}
                     for index in range(mon.REMOTE_TEST_FILES + 8)))
        self.assertEqual(self.lines(), [SUCCESSOR_LINE])

    def test_incomplete_and_unreadable_reads_are_named(self):
        self.write(abandoned(), successor())
        with patch.object(mon, "WAITING_SCAN", 1):
            facts, problem = mon.abandoned_records()
        self.assertEqual(problem, mon.ABANDONED_UNSEEN)
        self.assertIn((f"放棄紀錄清單可能不完整：{mon.ABANDONED_UNSEEN}", ""),
                      mon.abandoned_lines(facts, problem=problem))
        mon.waiting_scan_reset()
        with patch.object(mon, "_waiting_open", side_effect=PermissionError("denied")):
            self.assertEqual(self.lines(),
                             [(f"放棄紀錄清單可能不完整：{mon.ABANDONED_UNREADABLE}", "")])

    def test_reason_refused_by_either_screen_is_hidden(self):
        module = mon._store_waiting_module()
        self.assertIsNotNone(module)
        marker = "synthetic screen marker"
        self.write(lineage(ROOT, "root", "FAILED_FINAL"),
                   lineage(CHILD, "child", "DROPPED", reason=marker),
                   abandoned(reason=marker), successor())
        screens = {
            "store": patch.object(module, "_emitted_sensitive",
                                  side_effect=lambda text: marker in text),
            "monitor": patch.object(mon, "SECRETISH", re.compile(marker)),
            "failing": patch.object(module, "_emitted_sensitive",
                                    side_effect=RuntimeError("boom")),
            "unavailable": patch.object(mon, "_store_waiting_module", return_value=None),
        }
        for label, screen in screens.items():
            with self.subTest(screen=label), screen:
                lines = self.lines()
                self.assertEqual(len(lines), 2)
                for text, _ in lines:
                    self.assertIn(f"原因：{mon.WAITING_HIDDEN}", text)
                    self.assertNotIn(marker, text)

    def test_reason_is_shown_as_bounded_plain_text(self):
        self.assertEqual(mon._end_reason("first line\nsecond line"), "first line second line")
        # The store screen is injected: only the monitor's own cleanup is checked here.
        with patch.object(mon._store_waiting_module(), "_emitted_sensitive", return_value=False):
            self.assertEqual(mon._end_reason("see https://example.invalid/a now"),
                             "see [連結] now")
        shown = mon._end_reason("given up " * 40)
        self.assertEqual(len(shown), mon.ABANDONED_REASON_SHOWN)
        self.assertTrue(shown.endswith("…"))
        for bad in (None, 5, "", "   ", "control \x1b[31m text",
                    "x " * mon.ABANDONED_REASON_MAX):
            with self.subTest(reason=str(bad)[:20]):
                self.assertEqual(mon._end_reason(bad), mon.WAITING_HIDDEN)

    def test_malformed_records_give_no_facts(self):
        for record in (None, [], {}, {"task_id": "short", "continues": OLD},
                       {"task_id": NEW, "continues": NEW},
                       {"task_id": NEW, "continues": 5},
                       {"task_id": OLD, "abandonment": "stop"},
                       {"task_id": ROOT, "lineage": {"state": "FAILED_FINAL"}},
                       lineage(CHILD, "child", ["DROPPED"], reason=DROP_REASON)):
            with self.subTest(record=record):
                self.assertEqual(mon._end_facts(record), ())

    def test_rows_reach_the_office_view(self):
        self.write(*final_drop())
        top = mon.office_top(None, [], NOW, incidents=[], abandoned=self.lines())
        self.assertIn(FINAL_LINE, top)
        view = mon.office_view([], top=top, now=NOW)
        self.assertIn(FINAL_LINE, view)

    def test_screen_paint_includes_the_rows(self):
        self.write(*final_drop())
        monitor = SimpleNamespace(
            version="test", polls=0, disk_usage=None, error=None, processes=[], lingering=[],
            github=None, tasks=[], stale=False, behind=False, office=[], office_error=None,
            quota=[], pm_board_stamp=None, ec2_heads=None, incidents=[],
            pm_board=mon.PmBoard("missing", None, [], [], []),
            abandoned_records=mon.abandoned_records())
        drawn = []
        screen = SimpleNamespace(getmaxyx=lambda: (40, 200), erase=lambda: None,
                                 move=lambda y, x: None, refresh=lambda: None)
        with patch.object(mon, "summary", return_value="status"), \
                patch.object(mon, "stuck_lines", return_value=[]):
            mon._paint_screen(screen, monitor, "office", 0, False, {},
                              lambda row, text, attr=0, x=0: drawn.append(text))
        self.assertIn(FINAL_LINE[0], drawn)

    def test_poll_stores_a_good_read_and_keeps_it_after_a_failure(self):
        monitor = mon.Monitor()
        self.assertIsNone(monitor.abandoned_records)
        expected = ([mon.EndFact("abandoned", OLD, "", OLD_REASON, NOW)], "")
        quiet = {
            "read_pm_board": mon.PmBoard("missing", None, [], [], []),
            "pm_board_stamp": None, "collect": mon.Snapshot([], {}, []), "scan_tasks": [],
            "llmtool_task_records": [], "llmtool_route_outcomes": {},
            "load_dispatch": (None, ""), "quota_warnings": [], "main_script_blob": "",
            "office_rows": [], "d6_task_lines": [], "ec2_head_results": ({}, ""),
            "stuck_records": ([], ""), "waiting_records": ([], ""),
            "waiting_notify_hours": 24, "main_incident_lines": [], "monitor_routes": [],
        }
        patchers = [patch.object(mon, name, return_value=value)
                    for name, value in quiet.items()]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        with patch.object(mon, "abandoned_records", return_value=expected):
            monitor.poll()
        self.assertEqual(monitor.abandoned_records, expected)
        monitor.office_due = 0.0
        with patch.object(mon, "abandoned_records", side_effect=OSError("offline")):
            monitor.poll()
        self.assertIs(monitor.abandoned_records, expected)


class ClearTests(AbandonedTestCase):
    def run_main(self, wanted):
        output = io.StringIO()
        with patch.dict(os.environ), redirect_stdout(output):
            code = mon.main(["--clear-abandoned", wanted])
        return code, output.getvalue()

    def test_cleared_row_is_gone_and_stays_gone_others_remain(self):
        self.write(*final_drop(), abandoned(), successor())
        before = {path.name: path.read_bytes() for path in self.tasks.iterdir()}
        code, said = self.run_main(ROOT[:8])
        self.assertEqual(code, 0, said)
        self.assertEqual(self.lines(), [SUCCESSOR_LINE])
        code, said = self.run_main(OLD)
        self.assertEqual(code, 0, said)
        self.assertEqual(self.lines(), [])
        self.assertEqual(json.loads(self.marker.read_text(encoding="utf-8")), {
            "schema_version": 1, "cleared": [f"final:{ROOT}", f"successor:{OLD}"]})
        self.assertEqual(stat.S_IMODE(self.marker.stat().st_mode), 0o600)
        # Only the monitor's own marker is written; the Task store is untouched.
        self.assertEqual({path.name: path.read_bytes() for path in self.tasks.iterdir()},
                         before)
        self.assertEqual(os.listdir(self.marker.parent), [self.marker.name])

    def test_rows_stay_until_cleared(self):
        self.write(*final_drop())
        self.assertEqual(self.lines(), [FINAL_LINE])
        for path in self.tasks.iterdir():
            os.utime(path, (NOW - 365 * 86400, NOW - 365 * 86400))
        self.assertEqual(self.lines(), [FINAL_LINE])

    def test_concurrent_clears_keep_both_rows_cleared(self):
        self.write(*final_drop(), abandoned(), successor())
        # One finished read, shared: only the marker step runs in the two threads.
        found = mon.abandoned_records()
        read, save = mon._read_abandoned_cleared, mon._save_abandoned_cleared
        first_saving, release, second_read = (threading.Event(), threading.Event(),
                                              threading.Event())
        results = {}

        def seen_read(path=None):
            if threading.current_thread().name == "second":
                second_read.set()
            return read(path)

        def held_save(keys, path=None):
            if threading.current_thread().name == "first":
                first_saving.set()
                release.wait(10)
            return save(keys, path)

        def clear(wanted):
            results[wanted] = mon.clear_abandoned(wanted)[0]

        first = threading.Thread(target=clear, args=(ROOT,), name="first", daemon=True)
        second = threading.Thread(target=clear, args=(OLD,), name="second", daemon=True)
        with patch.object(mon, "abandoned_records", return_value=found), \
                patch.object(mon, "_read_abandoned_cleared", side_effect=seen_read), \
                patch.object(mon, "_save_abandoned_cleared", side_effect=held_save):
            try:
                first.start()
                self.assertTrue(first_saving.wait(10))
                second.start()
                # The second clear must not read the marker while the first holds it.
                self.assertFalse(second_read.wait(0.5))
            finally:
                release.set()
                for thread in (first, second):
                    if thread.ident is not None:
                        thread.join(10)
        self.assertEqual(results, {ROOT: True, OLD: True})
        self.assertTrue(second_read.is_set())
        self.assertEqual(json.loads(self.marker.read_text(encoding="utf-8"))["cleared"],
                         [f"final:{ROOT}", f"successor:{OLD}"])
        self.assertEqual(self.lines(), [])

    def test_failed_lock_reports_not_cleared(self):
        self.write(*final_drop())
        with patch.object(mon.fcntl, "flock", side_effect=OSError("no lock")):
            done, said = mon.clear_abandoned(ROOT)
        self.assertFalse(done)
        self.assertIn("無法寫入", said)
        self.assertFalse(self.marker.exists())
        self.assertEqual(self.lines(), [FINAL_LINE])

    def test_clear_waits_for_the_whole_scan(self):
        self.write(*final_drop())
        with patch.object(mon, "WAITING_SCAN", 1):
            done, said = mon.clear_abandoned(ROOT)
        self.assertTrue(done, said)
        self.assertEqual(self.lines(), [])

    def test_unknown_or_malformed_id_clears_nothing(self):
        self.write(*final_drop())
        for wanted in ("", "aaaa", "A" * 8, "z" * 8, ROOT + "a", CHILD, OTHER[:8]):
            with self.subTest(wanted=wanted):
                code, _ = self.run_main(wanted)
                self.assertEqual(code, 1)
        self.assertFalse(self.marker.exists())
        self.assertEqual(self.lines(), [FINAL_LINE])

    def test_ambiguous_short_id_needs_the_full_id(self):
        first, second = "c" * 31 + "1", "c" * 31 + "2"
        self.write(abandoned(first), successor(NEW, first),
                   abandoned(second), successor(OTHER, second))
        done, said = mon.clear_abandoned("c" * 8)
        self.assertFalse(done)
        self.assertIn(first, said)
        self.assertIn(second, said)
        self.assertFalse(self.marker.exists())
        done, said = mon.clear_abandoned(first)
        self.assertTrue(done, said)
        self.assertEqual(len(self.lines()), 1)

    def test_unreadable_marker_shows_rows_and_is_not_overwritten(self):
        self.write(*final_drop())
        self.marker.parent.mkdir()
        for content in ("{", "[]", '{"schema_version": 2, "cleared": []}',
                        '{"schema_version": 1, "cleared": ["other"]}'):
            with self.subTest(content=content):
                self.marker.write_text(content, encoding="utf-8")
                lines = self.lines()
                self.assertEqual(lines[0], FINAL_LINE)
                self.assertIn("清除檔無法讀取", lines[1][0])
                done, _ = mon.clear_abandoned(ROOT)
                self.assertFalse(done)
                self.assertEqual(self.marker.read_text(encoding="utf-8"), content)

    def test_linked_marker_is_not_followed(self):
        self.write(*final_drop())
        self.marker.parent.mkdir()
        target = self.marker.parent / "target.json"
        content = json.dumps({"schema_version": 1, "cleared": [f"final:{ROOT}"]})
        target.write_text(content, encoding="utf-8")
        self.marker.symlink_to(target)
        self.assertEqual(self.lines()[0], FINAL_LINE)
        self.assertFalse(mon.clear_abandoned(ROOT)[0])
        self.assertEqual(target.read_text(encoding="utf-8"), content)

    def test_failed_write_reports_not_cleared(self):
        self.write(*final_drop())
        with patch.object(mon.os, "replace", side_effect=OSError("read only")):
            done, said = mon.clear_abandoned(ROOT)
        self.assertFalse(done)
        self.assertIn("無法寫入", said)
        self.assertEqual(os.listdir(self.marker.parent), [])
        self.assertEqual(self.lines(), [FINAL_LINE])


if __name__ == "__main__":
    unittest.main()
