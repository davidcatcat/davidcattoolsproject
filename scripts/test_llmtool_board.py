"""Tests for scripts/llmtool_board.py (read-only task board). Synthetic records only."""
from __future__ import annotations

import http.client
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import llmtool_board as board  # noqa: E402

NOW = 1_800_000_000.0
ROOT = "a" * 32
CHILD = "b" * 32
OTHER = "c" * 32


def stamp(seconds_ago: float) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(NOW - seconds_ago, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def record(task_id: str, *, ago: float = 60, request: str = "#42 synthetic work item",
           developer: dict | None = None, **extra) -> dict:
    rec = {
        "task_id": task_id,
        "created_at": stamp(ago),
        "request": request,
        "pm_session_id": "pm-0123abcd-0000-0000-0000-000000000000",
        "pm_assignment": {"goal": "Synthetic goal for #42.", "route": "claude"},
    }
    if developer is not False:
        rec["developer"] = developer or {
            "state": "DEVELOPER_RESPONDED", "provider_profile": "claude",
            "model": "claude-sonnet-5-5", "created_at": stamp(ago),
            "execution": {"elapsed_ms": 120000}}
    rec.update(extra)
    return rec


def summaries(*records, steps=None) -> dict:
    steps = steps or {}
    out = {}
    for rec in records:
        s = board.summarize(rec, steps.get(rec["task_id"], ""))
        s["id"] = rec["task_id"]
        out[rec["task_id"]] = s
    return out


def cards_for(sums, steps, live=None, **kw):
    return board.build_cards(sums, live or {}, NOW,
                             step_of=lambda tid: steps.get(tid, board.UNKNOWN), **kw)


class ColumnTests(unittest.TestCase):
    def test_a_card_whose_creation_time_is_not_readable_has_no_start_and_no_work_time(self):
        rec = record(ROOT)
        rec["created_at"] = "not a time"
        cards, _ = board.build_cards(summaries(rec), {}, NOW, step_of=lambda tid: board.UNKNOWN)
        self.assertEqual((cards[0]["started"], cards[0]["work_seconds"]), (None, None))
        known = record(ROOT, ago=120)
        cards, _ = board.build_cards(summaries(known), {}, NOW, step_of=lambda tid: board.UNKNOWN)
        self.assertEqual(cards[0]["started"], NOW - 120)
        self.assertEqual(cards[0]["work_seconds"], 120)

    def test_each_known_step_has_its_column(self):
        for step, column in board.STEP_COLUMN.items():
            cards, _ = cards_for(summaries(record(ROOT)), {ROOT: step})
            self.assertEqual(cards[0]["column"], column, step)
            self.assertFalse(cards[0]["blocked"])

    def test_unknown_or_attention_step_is_blocked_with_its_code(self):
        for step in ("DEVELOPER_ATTENTION", "WAITING_OWNER", "SOME_FUTURE_STEP", board.UNKNOWN):
            cards, counts = cards_for(summaries(record(ROOT, ago=3600)), {ROOT: step})
            self.assertEqual(cards[0]["column"], board.BLOCKED)
            self.assertEqual(cards[0]["step"], step)
            self.assertEqual(counts[board.BLOCKED], 1)
            self.assertAlmostEqual(cards[0]["waiting_seconds"], 3600, delta=1)
        self.assertEqual(cards[0]["step_text"], board.STEP_TEXT[board.UNKNOWN])

    def test_no_developer_is_queued(self):
        rec = record(ROOT, developer=False)
        self.assertEqual(board.TaskScan(step_reader=object())._step(rec, {}), "QUEUED")
        cards, _ = cards_for(summaries(rec), {ROOT: "QUEUED"})
        self.assertEqual(cards[0]["column"], "queued")

    def test_malformed_developer_is_unknown_never_queued(self):
        reader = mock.Mock(task_step=mock.Mock(return_value="QUEUED"))
        scan = board.TaskScan(step_reader=reader)
        for bad in ("bad", ["not-a-dict"], 123, True):
            rec = record(ROOT, developer=False)
            rec["developer"] = bad
            self.assertEqual(scan._step(rec, {}), board.UNKNOWN, bad)
            cards, _ = board.build_cards(summaries(rec), {}, NOW,
                                         step_of=lambda tid, r=rec: scan._step(r, {}))
            self.assertEqual((cards[0]["column"], cards[0]["step"]),
                             (board.BLOCKED, board.UNKNOWN), bad)
        reader.task_step.assert_not_called()
        rec_none = record(ROOT, developer=False)
        rec_none["developer"] = None
        self.assertEqual(scan._step(rec_none, {}), "QUEUED")

    def test_queued_with_a_live_developer_process_is_developing(self):
        sums = summaries(record(ROOT, developer=False))
        cards, _ = cards_for(sums, {ROOT: "QUEUED"}, live={ROOT: "developer"})
        self.assertEqual((cards[0]["column"], cards[0]["step"]),
                         ("developing", "DEVELOPER_RUNNING"))
        cards, _ = cards_for(sums, {ROOT: "QUEUED"}, live={ROOT: "drive"})
        self.assertEqual((cards[0]["column"], cards[0]["step"]), ("queued", "QUEUED"))

    def test_missing_step_reader_is_unknown_never_guessed(self):
        self.assertEqual(board.TaskScan(step_reader=None)._step(record(ROOT), {}), board.UNKNOWN)


class WaitTests(unittest.TestCase):
    """Owner 2026-12-03: 阻塞 only for work a person must act on."""
    HEAD = "e" * 40

    def _published(self, *claims, **extra):
        return record(ROOT, ago=3600, published_pr={"pr": 88, "head_sha": self.HEAD},
                      review_dispatch_claim=list(claims), **extra)

    def _claim(self, state, version, **extra):
        claim = {"head_sha": self.HEAD, "pr": 88, "state": state, "version": version,
                 "updated_at": stamp(100)}
        claim.update(extra)
        return claim

    def test_record_cannot_tell_review_waits_in_reviewing_with_reason(self):
        for state, text in (("CLAIMED", "審查進行中"), ("COMPLETED", "審查已完成，等 drive 記錄結果"),
                            ("UNKNOWN", "審查結果待確認，等 drive 處理")):
            for step in ("REVIEW_OUTCOME_UNKNOWN", "REVIEW_CLAIMS_AMBIGUOUS",
                         "REVIEW_CLAIM_REFUSED"):
                rec = self._published(self._claim("UNKNOWN", 1),
                                      self._claim(state, 2, native_session_id="s1"))
                cards, counts = cards_for(summaries(rec), {ROOT: step})
                card = cards[0]
                self.assertEqual((card["column"], card["step"], card["wait"], card["step_text"]),
                                 ("reviewing", step, text, text), (state, step))
                self.assertFalse(card["blocked"])
                self.assertEqual(counts[board.BLOCKED], 0)

    def test_review_verdict_places_the_waiting_card(self):
        for verdict, column, text in (("PASS", "merging", "審查 PASS，等 drive 收尾合併"),
                                      ("FIX", "repairing", "審查未通過，等 drive 下一步"),
                                      ("FAIL", "repairing", "審查未通過，等 drive 下一步")):
            rec = self._published(self._claim("COMPLETED", 1, review_result={"verdict": verdict}))
            cards, _ = cards_for(summaries(rec), {ROOT: "REVIEW_CLAIMS_AMBIGUOUS"})
            self.assertEqual((cards[0]["column"], cards[0]["wait"]), (column, text), verdict)

    def test_a_claim_on_an_older_head_is_not_evidence(self):
        rec = self._published(dict(self._claim("CLAIMED", 1), head_sha="f" * 40))
        cards, _ = cards_for(summaries(rec), {ROOT: "REVIEW_OUTCOME_UNKNOWN"})
        self.assertEqual((cards[0]["column"], cards[0]["wait"]), ("reviewing", "狀態待確認"))

    def test_a_refused_review_stays_blocked(self):
        rec = self._published(self._claim("COMPLETED", 1, failure_reason="REFUSED"))
        cards, _ = cards_for(summaries(rec), {ROOT: "REVIEW_CLAIM_REFUSED"})
        self.assertEqual((cards[0]["column"], cards[0]["wait"]), (board.BLOCKED, ""))

    def test_a_running_review_is_shown_at_its_reviewer(self):
        done = self._claim("COMPLETED", 91, review_kind="security", account="codex",
                           claimed_at=stamp(200), review_result={"verdict": "PASS"})
        for kind, earlier, version, step in (("security", [], 91, "DISPATCH_REVIEW"),
                                             ("formal", [done], 1, "REVIEW_OUTCOME_UNKNOWN")):
            run = self._claim("CLAIMED", version, review_kind=kind, account="claude",
                              claimed_at=stamp(20))
            cards, _ = cards_for(summaries(self._published(*earlier, run)), {ROOT: step})
            self.assertEqual((cards[0]["column"], cards[0]["wait"], cards[0]["review_by"],
                              cards[0]["review_version"]),
                             ("reviewing", "審查進行中", "claude", version), kind)

    def test_a_claim_left_by_a_dead_run_is_not_a_running_review(self):
        run = self._claim("CLAIMED", 91, review_kind="security", account="claude",
                          claimed_at=stamp(board.REVIEW_RUN_SECONDS + 60))
        cards, _ = cards_for(summaries(self._published(run)), {ROOT: "DISPATCH_REVIEW"})
        self.assertEqual(cards[0]["wait"], "")

    def test_live_drive_is_named(self):
        rec = self._published(self._claim("CLAIMED", 1))
        cards, _ = cards_for(summaries(rec), {ROOT: "REVIEW_OUTCOME_UNKNOWN"}, live={ROOT: "drive"})
        self.assertEqual(cards[0]["wait"], "審查進行中・drive 執行中")

    def test_repair_claim_codes_wait_in_repairing(self):
        cards, _ = cards_for(summaries(self._published()), {ROOT: "REPAIR_CLAIM_NOT_LIVE"})
        self.assertEqual((cards[0]["column"], cards[0]["wait"]), ("repairing", "修復紀錄待接續"))

    def test_quota_stop_waits_with_its_reset_time(self):
        dev = {"state": "BLOCKED", "provider_profile": "claude", "model": "m",
               "created_at": stamp(60), "error_code": "CLAUDE_QUOTA_EXHAUSTED",
               "reported": {"summary": "You've hit your 5-hour limit · resets 12:30am (Asia/Taipei)"}}
        cards, _ = cards_for(summaries(record(ROOT, developer=dev)), {ROOT: "DEVELOPER_ATTENTION"})
        self.assertEqual((cards[0]["column"], cards[0]["wait"]),
                         ("developing", "等額度恢復（12:30am (Asia/Taipei)）"))

    def test_other_developer_attention_stays_blocked(self):
        dev = {"state": "BLOCKED", "provider_profile": "agy", "model": "m",
               "created_at": stamp(60), "error_code": "AGY_GIT_STATE_CHANGED_SNAPSHOT"}
        cards, _ = cards_for(summaries(record(ROOT, developer=dev)), {ROOT: "DEVELOPER_ATTENTION"})
        self.assertEqual(cards[0]["column"], board.BLOCKED)

    def test_card_label_is_the_lead_task(self):
        old = record(ROOT, ago=9000)
        new = record(OTHER, ago=300, continues=ROOT)
        cards, _ = cards_for(summaries(old, new), {OTHER: "PUBLISH"})
        self.assertEqual((cards[0]["id"], cards[0]["root"], cards[0]["short"]),
                         (ROOT, ROOT, OTHER[:8]))


class PmPackTests(unittest.TestCase):
    """Owner 2026-12-04 「1+2」: the PM's board improvements."""

    def test_lead_skips_a_newer_task_on_a_closed_pr(self):
        old = record(ROOT, ago=9000, published_pr={"pr": 3352, "head_sha": "d" * 40})
        new = record(OTHER, ago=300, continues=ROOT,
                     published_pr={"pr": 3336, "head_sha": "e" * 40})
        sums = summaries(old, new)
        steps = {ROOT: "RUN_TASK_COMPLETE", OTHER: "PUBLISH"}
        cards, _ = cards_for(sums, steps, closed_prs={3336})
        self.assertEqual((cards[0]["short"], cards[0]["pr"]), (ROOT[:8], 3352))
        cards, _ = cards_for(sums, steps)
        self.assertEqual(cards[0]["short"], OTHER[:8])

    def test_ended_work_whose_pr_is_merged_on_github_is_done(self):
        for state, column in (("STOPPED", "done"), ("OPEN", "reviewing")):
            rec = record(ROOT, published_pr={"pr": 3945, "head_sha": "d" * 40},
                         lineage={"kind": "root", "state": state, "lineage_id": ROOT})
            for merged, expected in (({3945: NOW - 60}, column), ({}, "reviewing"),
                                     (None, "reviewing")):
                cards, _ = cards_for(summaries(rec), {ROOT: "DISPATCH_REVIEW"}, merged_prs=merged)
                self.assertEqual(cards[0]["column"], expected, (state, merged))

    def test_ended_work_with_no_process_is_not_drawn_as_developing(self):
        """Owner 2026-12-14: two ended OpenCode Tasks stayed in the development area."""
        for state in ("STOPPED", "FAILED_FINAL"):
            rec = record(ROOT, lineage={"kind": "root", "state": state, "lineage_id": ROOT})
            cards, counts = cards_for(summaries(rec), {ROOT: "DEVELOPER_RUNNING"})
            self.assertEqual(cards, [], state)
            # A process still running it keeps the card where it is.
            cards, _ = cards_for(summaries(rec), {ROOT: "DEVELOPER_RUNNING"},
                                 live={ROOT: "developer"})
            self.assertEqual(cards[0]["column"], "developing", state)
        # Work that was not ended keeps its card.
        cards, _ = cards_for(summaries(record(ROOT)), {ROOT: "DEVELOPER_RUNNING"})
        self.assertEqual(cards[0]["column"], "developing")

    def test_repair_stopped_by_quota_waits(self):
        root = record(ROOT, ago=7200, published_pr={"pr": 77, "head_sha": "d" * 40})
        child = record(CHILD, ago=100, request=f"REPAIR 1/5 of {ROOT}", developer={
            "state": "BLOCKED", "provider_profile": "claude", "model": "m",
            "created_at": stamp(100), "error_code": "CLAUDE_QUOTA_EXHAUSTED",
            "reported": {"summary": "limit · resets 12:30am (Asia/Taipei)"}})
        cards, _ = cards_for(summaries(root, child), {ROOT: "REPAIR_REVIEW"})
        self.assertEqual((cards[0]["column"], cards[0]["wait"], cards[0]["quota"]),
                         ("repairing", "修復等額度恢復（12:30am (Asia/Taipei)）", True))

    def test_an_open_debug_worktree_puts_its_card_in_debug_until_a_result_is_recorded(self):
        """#3617 batch 2: the Debug clinic shows work whose AI Debug worktree is
        open in the D6 registry and has no recorded result yet."""
        d6 = "work-claude-42-20261205"
        open_d6, old_d6 = d6 + "-hd2-abc1234", d6 + "-hd1-0123abc"
        rec = record(ROOT, completion={"executor_task_id": d6},
                     high_debug=[{"status": "RCA_CONFIRMED", "d6": old_d6}])
        sums = summaries(rec)
        self.assertEqual((sums[ROOT]["rca"], sums[ROOT]["debug_d6"]), (True, [old_d6]))
        details = {
            open_d6: ("ACTIVE", "codex-high-debug-gpt-6.1-sol", NOW - 120, NOW - 120, ""),
            old_d6: ("ACTIVE", "codex-high-debug-gpt-6.1-sol", NOW - 9000, NOW - 9000, ""),
            d6: ("ACTIVE", "claude-developer", NOW - 50, NOW - 50, ""),
            "other-agy-7-20261205-hd1-abc1234": ("ACTIVE", "agy", NOW - 50, NOW - 50, ""),
            "gone-claude-8-20261205-hd1-abc1234": ("RETIRE_READY", "claude-high-debug-claude-opus-5-5",
                                                   NOW - 50, NOW - 50, ""),
            "stale-claude-9-20261205-hd1-abc1234": ("ACTIVE", "claude-high-debug-claude-opus-5-5",
                                                    NOW - board.monitor.D6_WINDOW - 1, NOW, ""),
        }
        runs = board.debug_runs(details, set(sums[ROOT]["debug_d6"]), NOW)
        self.assertEqual(runs, {d6: {"by": "codex", "since": NOW - 120}})
        self.assertEqual(board.debug_runs(None, set(), NOW), {})
        self.assertEqual(board.debug_runs({open_d6: "bad", 5: ()}, set(), NOW), {})
        cards, _ = cards_for(sums, {ROOT: "REPAIR_REVIEW"}, debugging=runs)
        self.assertEqual((cards[0]["debug_now"], cards[0]["debug_since"], cards[0]["rca"]),
                         ("codex", NOW - 120, True))
        # once the result is recorded, the same worktree no longer counts as open
        self.assertEqual(board.debug_runs(details, {open_d6, old_d6}, NOW), {})
        cards, _ = cards_for(sums, {ROOT: "REPAIR_REVIEW"})
        self.assertEqual((cards[0]["debug_now"], cards[0]["debug_since"]), ("", None))
        plain, _ = cards_for(summaries(record(ROOT)), {ROOT: "REPAIR_REVIEW"}, debugging=runs)
        self.assertEqual((plain[0]["debug_now"], plain[0]["rca"]), ("", False))

    def test_a_running_high_debug_command_puts_its_card_in_debug_before_the_worktree_is_registered(self):
        """#3650: PR #3726 stayed in the review area while `task high-debug`
        ran, because its Debug worktree is registered minutes after the start."""
        d6 = "work-agy-42-20261207"
        sums = summaries(record(ROOT, completion={"executor_task_id": d6}))
        procs = [mock.Mock(debug_task=ROOT, role="llmtool CLI", elapsed="03:20"),
                 mock.Mock(debug_task=ROOT, role="llmtool CLI", elapsed="01:00"),
                 mock.Mock(debug_task=OTHER, role="llmtool CLI (zombie)", elapsed="00:10"),
                 mock.Mock(debug_task=CHILD, role="llmtool CLI", elapsed="?"),
                 mock.Mock(debug_task="", role="llmtool CLI", elapsed="00:10"),
                 mock.Mock(role="Codex CLI", elapsed="00:10")]
        running = board.debug_tasks(procs, NOW)
        self.assertEqual(running, {ROOT: NOW - 200, CHILD: None})
        self.assertEqual(board.debug_tasks(None, NOW), {})
        cards, _ = cards_for(sums, {ROOT: "RECORD_REVIEW_RESULT"}, debug_live=running)
        self.assertEqual((cards[0]["debug_now"], cards[0]["debug_since"]),
                         (board.DEBUG_STARTING, NOW - 200))
        # the start is not readable: still in Debug, the time is unknown
        cards, _ = cards_for(sums, {ROOT: "RECORD_REVIEW_RESULT"}, debug_live={ROOT: None})
        self.assertEqual((cards[0]["debug_now"], cards[0]["debug_since"]),
                         (board.DEBUG_STARTING, None))
        # once the worktree is registered, the registry says who diagnoses
        runs = {d6: {"by": "codex", "since": NOW - 30}}
        cards, _ = cards_for(sums, {ROOT: "RECORD_REVIEW_RESULT"}, debugging=runs,
                             debug_live=running)
        self.assertEqual((cards[0]["debug_now"], cards[0]["debug_since"]), ("codex", NOW - 30))
        # a Debug for another Task, or none, leaves the card where it was
        for live in ({OTHER: NOW - 5}, {}, None):
            cards, _ = cards_for(sums, {ROOT: "RECORD_REVIEW_RESULT"}, debug_live=live)
            self.assertEqual((cards[0]["debug_now"], cards[0]["debug_since"]), ("", None))

    def test_the_board_reads_running_debug_commands_from_its_process_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, ROOT + ".json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(record(ROOT), handle)
            os.utime(path, (NOW - 10, NOW - 10))
            scan = board.TaskScan(tmp, step_reader=mock.Mock(
                task_step=lambda rec, read_child: "REPAIR_REVIEW"))
            procs = []
            made = board.Board(scan, process_source=lambda: procs, cli_source=lambda p: {},
                               host_source=lambda: {})
            self.assertEqual([c["debug_now"] for c in json.loads(made.refresh(NOW))["cards"]], [""])
            procs.append(mock.Mock(drive_task="", llmtool_run=(), job=(), debug_task=ROOT,
                                   role="llmtool CLI", elapsed="00:40"))
            # the same second, nothing else changed: the new command alone redraws the card
            self.assertEqual([(c["debug_now"], c["debug_since"])
                              for c in json.loads(made.refresh(NOW))["cards"]],
                             [(board.DEBUG_STARTING, NOW - 40)])
            procs.clear()
            self.assertEqual([c["debug_now"] for c in json.loads(made.refresh(NOW))["cards"]], [""])

    def test_the_board_reads_open_debug_worktrees_from_its_debug_source(self):
        d6 = "work-claude-42-20261205"
        with tempfile.TemporaryDirectory() as tmp:
            rec = record(ROOT, completion={"executor_task_id": d6})
            path = os.path.join(tmp, ROOT + ".json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(rec, handle)
            os.utime(path, (NOW - 10, NOW - 10))
            scan = board.TaskScan(tmp, step_reader=mock.Mock(
                task_step=lambda rec, read_child: "REPAIR_REVIEW"))
            answers = [{d6 + "-hd1-abc1234": ("ACTIVE", "claude-high-debug-claude-opus-5-5",
                                              NOW - 30, NOW - 30, "")}]

            def debug_source():
                if not answers:
                    raise OSError("registry")
                return answers.pop()
            b = board.Board(scan, process_source=lambda: [], cli_source=lambda procs: {},
                            host_source=lambda: {}, debug_source=debug_source)
            first = json.loads(b.refresh(NOW))
            self.assertEqual([(c["debug_now"], c["debug_since"]) for c in first["cards"]],
                             [("claude", NOW - 30)])
            second = json.loads(b.refresh(NOW + 1))
            self.assertEqual([c["debug_now"] for c in second["cards"]], [""])
            self.assertTrue(any(p.startswith("D6_REGISTRY_UNAVAILABLE") for p in second["problems"]))
            quiet = board.Board(scan, process_source=lambda: [])
            self.assertIsNone(quiet.debug_source)    # a board with its own process source reads no registry

    def test_split_roots_and_owner_notices_come_from_lineage_records(self):
        """#3617 batch 3: the consult room and the Owner notices."""
        def line(kind, state, owner, ago, **extra):
            return dict({"kind": kind, "state": state, "lineage_id": owner,
                         "recorded_at": stamp(ago), "reason": "synthetic reason"}, **extra)
        root = record(ROOT, ago=9000, published_pr={"pr": 77, "head_sha": "d" * 40},
                      lineage=line("root", "PARKED", ROOT, 600, splits=[{"children": [CHILD, OTHER]}]))
        child = record(CHILD, ago=500, lineage=line("child", "OPEN", ROOT, 500))
        ended = record(OTHER, ago=400, request="#55 synthetic child",
                       lineage=line("child", "FAILED_FINAL", ROOT, 300))
        sums = summaries(root, child, ended)
        self.assertEqual((sums[ROOT]["lineage_kind"], sums[ROOT]["lineage_state"], sums[ROOT]["split_ids"]),
                         ("root", "PARKED", [CHILD, OTHER]))
        consult, notices = board.lineage_items(sums, NOW)
        self.assertEqual([(i["room"], i["id"], i["ref"], i["state"], i["since"]) for i in consult],
                         [("consult", ROOT, "PR #77", "PARKED", NOW - 600)])
        self.assertIn("2 張子單", consult[0]["text"])
        self.assertIn("1 張還沒結束", consult[0]["text"])
        self.assertEqual([(i["room"], i["id"], i["ref"], i["state"]) for i in notices],
                         [("notice", OTHER, "#55", "FAILED_FINAL")])
        self.assertIn("synthetic reason", notices[0]["text"])
        # every child ended: the ROOT no longer waits; an old notice is not shown
        child["lineage"]["state"] = "CLOSED"
        ended["lineage"]["recorded_at"] = stamp(25 * 3600)
        self.assertEqual(board.lineage_items(summaries(root, child, ended), NOW), ([], []))
        self.assertEqual(board.lineage_items(summaries(record(ROOT)), NOW), ([], []))
        self.assertEqual(board.lineage_items({ROOT: {"id": ROOT, "unreadable": True}}, NOW), ([], []))

    def test_cleared_notices_stay_hidden_and_later_ones_show(self):
        """Owner 2026-12-06: the notices can be cleared; only a local time is saved."""
        def ended(task, ago):
            return record(task, ago=ago + 100, lineage={
                "kind": "child", "state": "STOPPED", "lineage_id": ROOT,
                "recorded_at": stamp(ago), "reason": "synthetic reason"})
        sums = summaries(ended(CHILD, 600), ended(OTHER, 200))

        def ids(seen):
            return [i["id"] for i in board.lineage_items(sums, NOW, seen=seen)[1]]
        self.assertEqual(ids(0.0), [OTHER, CHILD])
        self.assertEqual(ids(NOW - 400), [OTHER])       # raised after the clear
        self.assertEqual(ids(NOW - 200), [])            # the clear time itself is covered
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "state", "seen")
            self.assertEqual(board.read_notice_seen(path), 0.0)
            self.assertEqual(board.read_notice_seen(None), 0.0)
            b = board.Board(board.TaskScan(tmp), process_source=lambda: [],
                            cli_source=lambda procs: {}, host_source=lambda: {},
                            notice_seen_path=path)
            self.assertEqual(b.notice_seen, 0.0)
            b.clear_notices(NOW - 300)
            self.assertEqual(b.notice_seen, NOW - 300)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            self.assertEqual(board.read_notice_seen(path, NOW), NOW - 300)
            # a saved time later than now cannot hide later notices
            self.assertEqual(board.read_notice_seen(path, NOW - 1000), NOW - 1000)
            for text in ("", "soon", "nan", "inf", "-5"):
                with open(path, "w", encoding="ascii") as handle:
                    handle.write(text)
                self.assertEqual(board.read_notice_seen(path, NOW), 0.0, text)
            memory = board.Board(board.TaskScan(tmp), process_source=lambda: [])
            memory.clear_notices(NOW)                    # no path: kept in memory only
            self.assertEqual(memory.notice_seen, NOW)
            # The cut is the newest notice the page was showing, not the click
            # time: a notice raised after the page's last poll stays.
            shown = board.Board(board.TaskScan(tmp), process_source=lambda: [])
            shown.clear_notices(NOW, upto=NOW - 600)
            self.assertEqual(shown.notice_seen, NOW - 600)
            self.assertEqual(ids(shown.notice_seen), [OTHER])
            shown.clear_notices(NOW, upto=NOW - 900)     # never moves back
            self.assertEqual(shown.notice_seen, NOW - 600)
            shown.clear_notices(NOW, upto=NOW + 900)     # never later than now
            self.assertEqual(shown.notice_seen, NOW)
        for text, want in (("1765000000", 1765000000.0), ("1765000000.250", 1765000000.25),
                           (None, None), ("", None), ("-1", None), ("nan", None), ("inf", None),
                           ("1e9", None), ("1.", None), ("9" * 13, None), (" 5", None)):
            self.assertEqual(board.notice_cut(text), want, text)

    def test_lineage_end_states_match_the_program(self):
        policy = board.monitor._checkout_llmtool_module("repair_policy", "owner_notice")
        if policy is None:
            self.skipTest("llmtool.repair_policy cannot be loaded from this checkout")
        self.assertEqual(tuple(policy.TERMINAL_STATES), board.LINEAGE_END_STATES)
        self.assertEqual(tuple(policy.OWNER_NOTICE_STATES), board.OWNER_NOTICE_STATES)
        self.assertEqual(tuple(policy.KINDS), board.LINEAGE_KINDS)

    def test_independent_line_prs_are_read_as_advisor_items(self):
        def node(number, branch, when, key, fork=False):
            return {"number": number, "title": f"Synthetic PR {number}", key: stamp(when),
                    "headRefName": branch, "isCrossRepository": fork}
        payload = {"data": {"repository": {
            "open": {"nodes": [node(10, "owner/fix-a", 300, "createdAt"),
                               node(11, "llmtool/task-b", 200, "createdAt"),
                               node(12, "owner/fork", 100, "createdAt", fork=True),
                               node(13, "owner/fix-c", 100, "createdAt"), "junk"]},
            "merged": {"nodes": [node(7, "owner/old", 30 * 3600, "mergedAt"),
                                 node(8, "owner/new", 3600, "mergedAt")]}}}}
        items = board.owner_prs(payload)
        self.assertEqual([(i["id"], i["ref"], i["state"], i["since"]) for i in items],
                         [("pr-13", "PR #13", "OPEN", NOW - 100), ("pr-10", "PR #10", "OPEN", NOW - 300),
                          ("pr-8", "PR #8", "MERGED", NOW - 3600),
                          ("pr-7", "PR #7", "MERGED", NOW - 30 * 3600)])
        self.assertTrue(all(i["room"] == "advisor" for i in items))
        self.assertEqual([i["id"] for i in board.advisor_items(items, NOW)], ["pr-13", "pr-10", "pr-8"])
        self.assertIsNone(board.advisor_items(None, NOW))
        for bad in (None, {"errors": [1]}, {"data": {}}, {"data": {"repository": {"open": {"nodes": []}}}}):
            with self.assertRaises(ValueError):
                board.owner_prs(bad)

    def test_advisor_items_reach_the_payload_and_a_failed_read_is_unknown(self):
        item = {"room": "advisor", "id": "pr-10", "ref": "PR #10", "title": "t", "text": "x",
                "since": NOW - 60, "state": "OPEN"}
        answers = [[item], OSError("gh")]

        def read_advisor():
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        quiet = board.CiSource(read=lambda: {}, read_extra=lambda: (set(), [], 0))
        quiet.refresh()
        self.assertIsNone(quiet.advisor)        # a source with its own readers reads no PRs
        source = board.CiSource(read=lambda: {}, read_extra=lambda: (set(), [], 0),
                                read_advisor=read_advisor)
        with tempfile.TemporaryDirectory() as tmp:
            b = board.Board(board.TaskScan(tmp), process_source=lambda: [], ci=source,
                            cli_source=lambda procs: {}, host_source=lambda: {})
            source.refresh()
            first = json.loads(b.refresh(NOW))
            self.assertEqual((first["advisor"], first["consult"], first["notices"]), ([item], [], []))
            source.refresh()
            self.assertIn("GITHUB_OWNER_PRS_UNAVAILABLE", source.problem)
            self.assertIsNone(json.loads(b.refresh(NOW + 1))["advisor"])   # unknown, never "none"

    def test_reviewer_version_and_debug_count(self):
        rec = record(ROOT, published_pr={"pr": 77, "head_sha": "d" * 40},
                     review_dispatch_claim=[{"version": 1, "account": "claude3", "state": "UNKNOWN"},
                                            {"version": 4, "account_mode": "CODEX_CLI",
                                             "state": "COMPLETED"}],
                     high_debug=[{"status": "RCA_CONFIRMED"}])
        cards, _ = cards_for(summaries(rec), {ROOT: "RECORD_REVIEW_RESULT"})
        self.assertEqual((cards[0]["review_by"], cards[0]["review_version"], cards[0]["debugs"]),
                         ("codex", 4, 1))

    def _card(self, column, step="X", **extra):
        card = {"id": "t" + column, "column": column, "step": step, "step_text": "s", "wait": "",
                "running": "", "pr": 5, "last": NOW - 100}
        card.update(extra)
        return card

    def test_external_lane_and_ready_to_merge(self):
        cards = [self._card("merging", ci={"linux": "pass", "mac": "pass"}),
                 self._card("merging", ci={"linux": "pass", "mac": "skipped"}, id="m2"),
                 self._card("merging", ci={"docs": "pass", "linux": "skipped", "mac": "skipped"},
                            id="m3"),
                 self._card("testing", "RUN_REMOTE_TEST", running="drive"),
                 self._card("developing", quota=True, wait="等額度恢復（1am）"),
                 self._card("testing", "PUBLISH", id="t2")]
        counts = {"merging": 3, "testing": 2, "developing": 1}
        board.place_external(cards, counts, True)
        got = [(c["column"], c.get("stage"), c.get("ready", False), c["wait"]) for c in cards]
        self.assertEqual(got, [
            ("merging", None, True, "審查 PASS、CI 全綠，可合併"),
            (board.EXTERNAL, "merging", False, "等 CI：Mac"),
            ("merging", None, True, "審查 PASS、CI 全綠，可合併"),
            (board.EXTERNAL, "testing", False, "等 EC2 測試・drive 執行中"),
            (board.EXTERNAL, "developing", False, "等額度恢復（1am）"),
            ("testing", None, False, "")])
        self.assertEqual((counts["merging"], counts["testing"], counts["developing"],
                          counts[board.EXTERNAL]), (2, 1, 0, 3))

    def test_ec2_attempt_that_did_not_run_and_nobody_resends_waits_for_a_resend(self):
        # Owner 2026-12-04: such a card does not move by itself, so it is not 等外部.
        cards = [self._card("testing", "RUN_REMOTE_TEST", ec2_unsent="REMOTE_BUSY"),
                 self._card("testing", "RUN_REMOTE_TEST", ec2_unsent="REMOTE_BUSY",
                            running="drive", id="t2"),
                 self._card("testing", "RUN_REMOTE_TEST", ec2_unsent="", id="t3")]
        counts = {"testing": 3}
        board.place_external(cards, counts, True)
        self.assertEqual([(c["column"], c.get("resend", False)) for c in cards],
                         [("testing", True), (board.EXTERNAL, False), (board.EXTERNAL, False)])
        self.assertEqual(cards[0]["wait"], "等重送：EC2 上次沒跑成（REMOTE_BUSY），現在沒有程序在重送")
        self.assertEqual(cards[0]["step_text"], cards[0]["wait"])
        self.assertEqual((counts["testing"], counts[board.EXTERNAL]), (1, 2))

    def test_newest_ec2_attempt_decides_whether_it_ran(self):
        head = "d" * 40

        def unsent(outcomes, receipts=(), head_sha=head):
            rec = record(ROOT, remote_test_outcomes=list(outcomes),
                         remote_test_receipts=list(receipts),
                         published_pr={"pr": 5, "head_sha": head_sha, "recorded_at": stamp(900)})
            return board.summarize(rec, "RUN_REMOTE_TEST")["ec2_unsent"]

        busy = {"at": stamp(300), "result": "UNAVAILABLE", "code": "REMOTE_BUSY", "sha": head}
        self.assertEqual(unsent([busy]), "REMOTE_BUSY")
        # a later run that produced a result, or a later attempt of another kind, clears it
        self.assertEqual(unsent([busy], [{"ended_at": stamp(100), "result": "PASS"}]), "")
        self.assertEqual(unsent([busy, {"at": stamp(100), "result": "ADMISSION_DENIED",
                                        "code": "MODULE_NOT_ADMITTED", "sha": head}]), "")
        # an older result does not hide the newer attempt that did not run
        self.assertEqual(unsent([busy], [{"ended_at": stamp(600), "result": "FAIL"}]), "REMOTE_BUSY")
        # an attempt on another commit is not evidence about this head
        self.assertEqual(unsent([busy], head_sha="e" * 40), "")
        self.assertEqual(unsent([]), "")
        self.assertEqual(unsent([{"at": "not a time", "result": "UNAVAILABLE", "code": "X"}]), "")
        cards, _ = cards_for(summaries(record(ROOT, remote_test_outcomes=[busy])),
                             {ROOT: "RUN_REMOTE_TEST"})
        self.assertEqual(cards[0]["ec2_unsent"], "REMOTE_BUSY")

    def test_unknown_ci_moves_nothing(self):
        cards = [self._card("merging", ci=None)]
        counts = {"merging": 1}
        board.place_external(cards, counts, False)
        self.assertEqual((cards[0]["column"], cards[0].get("ready")), ("merging", None))

    def test_time_in_column(self):
        card = self._card("reviewing", id="a")
        since = board.column_since([card], {}, NOW)
        self.assertEqual((card["column_seconds"], card["since_known"], card["stuck"]),
                         (100, False, False))
        card = self._card("reviewing", id="a")
        since = board.column_since([card], since, NOW + 2000)
        self.assertEqual((card["column_seconds"], card["stuck"]), (2100, True))
        card = self._card("merging", id="a")
        since = board.column_since([card], since, NOW + 2100)
        self.assertEqual((card["column_seconds"], card["since_known"], card["stuck"]),
                         (0, True, False))
        done = self._card("done", id="b", last=NOW - 9000)
        board.column_since([done], {}, NOW)
        self.assertFalse(done["stuck"])

    def test_stale_undispatched_task_is_hidden_and_counted(self):
        old = record(ROOT, ago=3 * 86400, developer=False,
                     dispatch_audit=[{"at": stamp(60), "action": "X", "decision": "Y"}])
        cards, counts = cards_for(summaries(old), {ROOT: "QUEUED"})
        self.assertEqual((cards, counts["stale_queued"]), ([], 1))
        cards, _ = cards_for(summaries(old), {ROOT: "QUEUED"}, live={ROOT: "drive"})
        self.assertEqual(cards[0]["column"], "queued")

    def test_queued_duplicate_of_a_working_issue_says_so(self):
        working = record(ROOT, ago=600)
        extra = record(OTHER, ago=300, developer=False)
        cards, _ = cards_for(summaries(working, extra), {ROOT: "PUBLISH", OTHER: "QUEUED"})
        queued = next(c for c in cards if c["column"] == "queued")
        self.assertTrue(queued["duplicate"])
        self.assertIn("可能重複", queued["step_text"])

    def test_review_claim_without_session_names_it(self):
        rec = record(ROOT, ago=3600, published_pr={"pr": 88, "head_sha": "e" * 40},
                     review_dispatch_claim=[{"head_sha": "e" * 40, "state": "UNKNOWN", "version": 1,
                                             "account": "claude3"}])
        cards, _ = cards_for(summaries(rec), {ROOT: "REVIEW_CLAIM_REFUSED"})
        self.assertEqual(cards[0]["column"], "reviewing")
        self.assertIn("無 session", cards[0]["wait"])

    def test_pass_with_a_failed_check_is_blocked(self):
        cards = [self._card("merging", ci={"linux": "pass", "mac": "fail", "docs": "pass"})]
        counts = {"merging": 1}
        board.place_external(cards, counts, True)
        self.assertEqual((cards[0]["column"], cards[0]["step"], cards[0]["step_text"]),
                         (board.BLOCKED, "CI_FAILED", "審查 PASS，但 CI 失敗：Mac"))
        self.assertEqual((counts["merging"], counts[board.BLOCKED]), (0, 1))

    def test_text_lists_the_external_lane(self):
        payload = {"counts": {board.EXTERNAL: 1}, "cards": [
            {"short": "aaaa1111", "column": board.EXTERNAL, "step": "RUN_REMOTE_TEST",
             "wait": "等 EC2 測試", "pr": 5}]}
        text = board.render_text(payload)
        self.assertIn("等外部 1", text)
        self.assertIn("[等外部]", text)
        self.assertIn("等 EC2 測試", text)


class SnapshotTests(unittest.TestCase):
    """Owner 2026-12-04: the PM sweep reads the card list from a file."""

    def test_tsv_rows_and_atomic_write(self):
        payload = {"generated_at": "2026-12-04T01:00:00Z", "counts": {"queued": 1},
                   "problems": [], "cards": [
                       {"id": ROOT, "lead": OTHER, "root": ROOT, "column": "merging", "issue": 42,
                        "pr": 7, "step": "READY_FOR_INTEGRATION", "step_text": "審查 PASS\t可合併",
                        "route": "agy", "running": "", "column_seconds": 125,
                        "ci": {"linux": "pass"}, "ready": True},
                       {"id": "issue-9", "kind": "issue", "column": "issues", "issue": 9,
                        "step": "ISSUE_OPEN", "step_text": "Issue 開啟中", "merged_open": True,
                        "merged_part": "step 1"},
                       {"id": CHILD, "column": "done", "step": "MERGED"}]}
        text = board.render_tsv(payload)
        lines = text.splitlines()
        self.assertTrue(lines[0].startswith("# board generated_at 2026-12-04T01:00:00Z counts "))
        self.assertEqual(lines[1].split("\t"), list(board.TSV_FIELDS))
        self.assertEqual(len(lines), 4)
        row = lines[2].split("\t")
        self.assertEqual(len(row), len(board.TSV_FIELDS))
        self.assertEqual((row[0], row[2], row[3], row[5], row[7], row[10], row[12]),
                         ("merging", OTHER, ROOT, "7", "審查 PASS 可合併", "2", "可合併"))
        issue = lines[3].split("\t")
        self.assertEqual((issue[0], issue[2], issue[4], issue[12]),
                         ("issues", "", "9", "部分合併（step 1）"))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "latest.tsv")
        board.write_atomic(path, text)
        board.write_atomic(path, text + "x\n")
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), text + "x\n")
        self.assertEqual(os.listdir(tmp.name), ["latest.tsv"])


class TokenTests(unittest.TestCase):
    """Owner 2026-12-04: the page URL stays the same across restarts."""

    def test_token_is_saved_private_and_reused(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "tok")
        first = board.board_token(path)
        self.assertRegex(first, board.TOKEN_SHAPE)
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        self.assertEqual(board.board_token(path), first)
        renewed = board.board_token(path, renew=True)
        self.assertNotEqual(renewed, first)
        self.assertEqual(board.board_token(path), renewed)

    def test_readable_by_others_or_bad_shape_is_replaced(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "tok")
        with open(path, "w", encoding="ascii") as handle:
            handle.write("A" * 22 + "\n")
        os.chmod(path, 0o644)
        self.assertNotEqual(board.board_token(path), "A" * 22)
        with open(path, "w", encoding="ascii") as handle:
            handle.write("short\n")
        os.chmod(path, 0o600)
        self.assertNotEqual(board.board_token(path), "short")


class GroupTests(unittest.TestCase):
    def test_repair_task_folds_into_its_root_card(self):
        root = record(ROOT, ago=7200, published_pr={"pr": 77, "head_sha": "d" * 40},
                      review_repair_claims=[{"repair_task_id": CHILD, "attempt": 1,
                                             "claimed_at": stamp(600), "state": "DISPATCHED"}])
        child = record(CHILD, ago=500, request=f"REPAIR 1/5 of {ROOT}")
        cards, _ = cards_for(summaries(root, child), {ROOT: "REPAIR_REVIEW"})
        self.assertEqual(len(cards), 1)
        card = cards[0]
        self.assertEqual((card["id"], card["column"], card["repairs"], card["pr"], card["issue"]),
                         (ROOT, "repairing", 1, 77, 42))
        self.assertEqual(card["tasks"], 2)
        self.assertTrue(any(e["text"].startswith("修復 ") for e in card["events"]))

    def test_running_repair_moves_card_to_repairing(self):
        root = record(ROOT, ago=7200)
        child = record(CHILD, ago=100, request=f"REPAIR 2/5 of {ROOT}",
                       developer={"state": "DEVELOPER_DISPATCHING", "provider_profile": "agy",
                                  "model": "m1", "created_at": stamp(100)})
        cards, _ = cards_for(summaries(root, child), {ROOT: "PUBLISH"})
        self.assertEqual((cards[0]["column"], cards[0]["step"], cards[0]["repairs"]),
                         ("repairing", "WAITING_REPAIR", 2))

    def test_continuation_leads_the_card(self):
        old = record(ROOT, ago=9000)
        new = record(OTHER, ago=300, continues=ROOT, request="#43 continuation",
                     developer={"state": "DEVELOPER_PENDING", "provider_profile": "opencode",
                                "model": "m2", "created_at": stamp(300)})
        cards, _ = cards_for(summaries(old, new), {OTHER: "DEVELOPER_RUNNING"})
        self.assertEqual(len(cards), 1)
        self.assertEqual((cards[0]["id"], cards[0]["route"], cards[0]["column"]),
                         (ROOT, "opencode", "developing"))


class DoneAndAgeTests(unittest.TestCase):
    def test_only_merged_work_is_done_ended_work_is_counted(self):
        merged = record(ROOT, merge_attempt={"state": "MERGED", "merged_at": stamp(120)})
        gone = record(OTHER, abandonment={"abandoned_at": stamp(60), "reason": "x"})
        closed = record(CHILD, lineage={"kind": "root", "state": "CLOSED",
                                        "recorded_at": stamp(30)})
        cards, counts = cards_for(summaries(merged, gone, closed), {})
        self.assertEqual({c["id"]: c["step"] for c in cards}, {ROOT: "MERGED"})
        self.assertEqual((counts["done"], counts["ended"]), (1, 2))

    def test_parked_split_root_ends_its_card(self):
        lineage = {"kind": "root", "state": "PARKED", "recorded_at": stamp(60),
                   "splits": [{"children": [CHILD]}, {"children": [OTHER]}]}
        sums = summaries(record(ROOT, lineage=lineage))
        self.assertEqual(sums[ROOT]["finished"], "SPLIT")
        self.assertIn(f"{CHILD[:8]}、{OTHER[:8]}", sums[ROOT]["events"][-1][2])
        cards, counts = cards_for(sums, {ROOT: "REPAIR_REVIEW"})
        self.assertEqual((cards, counts["ended"]), ([], 1))
        psc = record(OTHER, ago=30, continues=ROOT, request="#42 PM_SPEC_CORRECTION")
        cards, counts = cards_for(summaries(record(ROOT, lineage=lineage), psc),
                                  {ROOT: "REPAIR_REVIEW", OTHER: "REPAIR_REVIEW"})
        self.assertEqual((cards, counts["ended"]), ([], 1))
        for state, splits in (("OPEN", [{"children": [CHILD]}]), ("PARKED", [])):
            lineage.update(state=state, splits=splits)
            cards, _ = cards_for(summaries(record(ROOT, lineage=lineage)), {ROOT: "REPAIR_REVIEW"})
            self.assertEqual(cards[0]["column"], "repairing", state)

    def test_old_work_is_hidden_unless_running(self):
        old = record(ROOT, ago=3 * 86400)
        cards, counts = cards_for(summaries(old), {ROOT: "PUBLISH"})
        self.assertEqual((cards, counts["hidden_old"]), ([], 1))
        cards, _ = cards_for(summaries(old), {ROOT: "PUBLISH"}, live={ROOT: "drive"})
        self.assertEqual(cards[0]["running"], "drive")

    def test_abandoning_part_of_old_work_does_not_show_it(self):
        root = record(ROOT, ago=5 * 86400)
        child = record(CHILD, ago=5 * 86400, request=f"REPAIR 1/5 of {ROOT}",
                       abandonment={"abandoned_at": stamp(30), "reason": "clean-up"})
        cards, counts = cards_for(summaries(root, child), {ROOT: "DEVELOPER_ATTENTION"})
        self.assertEqual((cards, counts["hidden_old"]), ([], 1))
        root["abandonment"] = {"abandoned_at": stamp(10), "reason": "clean-up"}
        cards, counts = cards_for(summaries(root, child), {})
        self.assertEqual((cards, counts["ended"]), ([], 1))

    def test_old_merge_is_hidden(self):
        merged = record(ROOT, ago=5 * 86400,
                        merge_attempt={"state": "MERGED", "merged_at": stamp(4 * 86400)})
        cards, counts = cards_for(summaries(merged), {})
        self.assertEqual((cards, counts["hidden_old"]), ([], 1))

    def test_step_is_read_only_for_shown_cards(self):
        calls = []
        old = record(ROOT, ago=5 * 86400)
        board.build_cards(summaries(old), {}, NOW, step_of=calls.append)
        self.assertEqual(calls, [])


class SummaryTests(unittest.TestCase):
    def test_display_text_goes_through_the_monitor_screen(self):
        with mock.patch.object(board.monitor, "_state_redact", return_value="[screened]") as screen:
            s = board.summarize(record(ROOT), "")
        self.assertEqual((s["title"], s["goal"]), ("[screened]", "[screened]"))
        self.assertTrue(screen.called)

    def test_unexpected_field_shapes_become_unknown_or_empty(self):
        rec = record(ROOT, developer={"state": "not a code", "provider_profile": "Bad Route!",
                                      "model": "x y", "created_at": "yesterday"},
                     published_pr={"pr": "77"}, dispatch_audit=[{"at": stamp(5),
                                                                  "worker_key": "../x",
                                                                  "action": 3}])
        s = board.summarize(rec, "")
        self.assertEqual((s["route"], s["model"], s["pr"], s["dev_state"]), ("", "", None, "UNKNOWN"))
        texts = " ".join(e[2] for e in s["events"])
        self.assertIn("UNKNOWN", texts)
        self.assertNotIn("../x", texts)

    def test_undispatched_task_shows_the_pm_assigned_route(self):
        s = board.summarize(record(ROOT, developer=False), "QUEUED")
        self.assertEqual((s["route"], s["model"]), ("claude", ""))
        rec = record(ROOT, developer=False)
        rec["pm_assignment"]["route"] = "Bad Route!"
        self.assertEqual(board.summarize(rec, "QUEUED")["route"], "")
        del rec["pm_assignment"]["route"]
        self.assertEqual(board.summarize(rec, "QUEUED")["route"], "")

    def test_no_artifact_or_prompt_is_kept(self):
        rec = record(ROOT, developer={"state": "DEVELOPER_RESPONDED", "provider_profile": "claude",
                                      "model": "m", "created_at": stamp(1),
                                      "artifact": "diff --git SYNTHETIC-ARTIFACT"},
                     response="SYNTHETIC-RESPONSE")
        blob = json.dumps(board.summarize(rec, ""), ensure_ascii=False)
        self.assertNotIn("SYNTHETIC-ARTIFACT", blob)
        self.assertNotIn("SYNTHETIC-RESPONSE", blob)


class RunPlaceAndCommandsTests(unittest.TestCase):
    """#3963, #4139: where a Developer run went and what it ran there."""

    def _dev(self, **extra):
        dev = {"state": "DEVELOPER_RESPONDED", "provider_profile": "claude",
               "model": "claude-sonnet-5-5", "created_at": stamp(60)}
        dev.update(extra)
        return dev

    def test_run_place_forms(self):
        cases = [({"where": "MAC"}, "MAC"), ({"where": "HOST", "position": 1}, "HOST #1"),
                 ({"where": "HOST", "alias": "ec2-1"}, "HOST ec2-1"),
                 ({"where": "HOST", "alias": "user@10.0.0.1"}, "HOST"),
                 ({"where": "ELSEWHERE"}, ""), ("HOST", ""), (None, "")]
        for place, want in cases:
            s = board.summarize(record(ROOT, developer=self._dev(run_place=place)), "")
            self.assertEqual(s["place"], want, place)

    def test_commands_are_counted_bounded_and_screened(self):
        commands = [{"command": f"ls dir{i}", "end": "SUCCEEDED"} for i in range(40)]
        commands[3]["end"] = "FAILED"
        commands.append({"command": "x" * 500, "end": "not a code"})
        commands.append("not a dict")
        s = board.summarize(record(ROOT, developer=self._dev(commands=commands)), "")
        self.assertEqual((s["commands_total"], s["commands_failed"]), (41, 1))
        self.assertEqual(len(s["commands"]), board.COMMANDS_SHOWN)
        last = s["commands"][-1]
        self.assertEqual(last["end"], "UNKNOWN")
        self.assertLessEqual(len(last["text"]), board.COMMAND_MAX)
        with mock.patch.object(board.monitor, "_state_redact", return_value="[screened]"):
            s = board.summarize(record(ROOT, developer=self._dev(commands=commands[:2])), "")
        self.assertEqual([c["text"] for c in s["commands"]], ["[screened]", "[screened]"])

    def test_no_commands_field_gives_an_empty_list(self):
        s = board.summarize(record(ROOT), "")
        self.assertEqual((s["commands"], s["commands_total"], s["commands_failed"], s["place"]),
                         ([], 0, 0, ""))

    def test_card_carries_place_and_commands_of_the_lead(self):
        dev = self._dev(run_place={"where": "HOST", "position": 2},
                        commands=[{"command": "ls", "end": "SUCCEEDED"}])
        sums = summaries(record(ROOT, developer=dev))
        cards, _ = cards_for(sums, {ROOT: "DEVELOPER_RUNNING"})
        card = cards[0]
        self.assertEqual((card["place"], card["commands_total"], card["commands_failed"]),
                         ("HOST #2", 1, 0))
        self.assertEqual(card["commands"], [{"text": "ls", "end": "SUCCEEDED"}])

    def test_formal_review_mode_is_strict(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = os.path.join(tmp_dir, "formal-review.json")
            self.assertEqual(board.formal_review_mode(path), "required")
            for text, want in (('{"formal_review": "not_required"}', "not_required"),
                               ('{"formal_review": "required"}', "required"),
                               ('{"formal_review": "not_required", "x": 1}', "required"),
                               ('{"formal_review": "off"}', "required"),
                               ('["not_required"]', "required"), ("not json", "required")):
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write(text)
                self.assertEqual(board.formal_review_mode(path), want, text)


class ScanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name

    def write(self, task_id, data):
        with open(os.path.join(self.dir, task_id + ".json"), "w", encoding="utf-8") as handle:
            handle.write(data if isinstance(data, str) else json.dumps(data))
        os.utime(os.path.join(self.dir, task_id + ".json"), (NOW - 10, NOW - 10))

    def test_unreadable_record_is_a_blocked_card(self):
        self.write(ROOT, "{not json")
        scan = board.TaskScan(self.dir, step_reader=None)
        cards, _ = board.build_cards(scan.scan(NOW), {}, NOW, step_of=scan.step)
        self.assertEqual((cards[0]["column"], cards[0]["step"]), (board.BLOCKED, "RECORD_UNREADABLE"))

    def test_non_value_parse_error_is_unreadable_and_board_still_builds(self):
        self.write(ROOT, "{}")
        self.write(OTHER, record(OTHER, developer=False))
        scan = board.TaskScan(self.dir, step_reader=mock.Mock(
            task_step=lambda rec, read_child: "PUBLISH"))
        real_read = scan._read

        def read_with_error(task_id):
            if task_id == ROOT:
                raise RecursionError("synthetic parse error")
            return real_read(task_id)

        b = board.Board(scan, process_source=lambda: [],
                        cli_source=lambda processes: {},
                        host_source=lambda: {"load": 1.0, "cores": 4, "disk": 50, "free_gb": 10.0})
        with mock.patch.object(scan, "_read", side_effect=read_with_error):
            payload = json.loads(b.refresh(NOW))
        self.assertFalse(payload.get("loading", False))
        by_id = {c["id"]: c for c in payload["cards"]}
        self.assertEqual((by_id[ROOT]["column"], by_id[ROOT]["step"]),
                         (board.BLOCKED, "RECORD_UNREADABLE"))
        self.assertEqual((by_id[OTHER]["column"], by_id[OTHER]["step"]),
                         ("queued", "QUEUED"))

    def test_unchanged_store_is_not_read_again(self):
        self.write(ROOT, record(ROOT))
        self.write(".hidden", "{}")
        scan = board.TaskScan(self.dir, step_reader=None)
        first = scan.scan(NOW)
        self.assertEqual(set(first), {ROOT})
        with mock.patch.object(scan, "_read", side_effect=AssertionError("read again")):
            self.assertIs(scan.scan(NOW + 1), first)
            scan.full_every = 0
            self.assertEqual(set(scan.scan(NOW + 2)), {ROOT})   # stat only, same file key

    def test_missing_store_is_reported(self):
        scan = board.TaskScan(os.path.join(self.dir, "gone"), step_reader=None)
        self.assertEqual(scan.scan(NOW), {})
        self.assertTrue(scan.problem.startswith("TASK_STORE_UNREADABLE"))

    def test_real_step_reader_on_a_running_developer(self):
        reader = board._load_step_reader()
        if reader is None:
            self.skipTest("llmtool.idle_route_reminder is not importable here")
        rec = record(ROOT, developer={"state": "DEVELOPER_PENDING", "provider_profile": "claude",
                                      "model": "m", "created_at": stamp(5),
                                      "timeout_seconds": 600})
        self.write(ROOT, rec)
        scan = board.TaskScan(self.dir, step_reader=reader)
        scan.scan(NOW)
        self.assertEqual(scan.step(ROOT), "DEVELOPER_RUNNING")


class StepBudgetTests(unittest.TestCase):
    """A rebuild starts next-step work only within its time; a card whose step
    is not worked out yet waits (or keeps its last step), it is never guessed."""

    def board(self, tmp, clock, cost, budget=4.0):
        def task_step(rec, read_child):
            clock[0] += cost    # each next-step read takes `cost` seconds
            return "REPAIR_REVIEW"
        scan = board.TaskScan(tmp, step_reader=mock.Mock(task_step=task_step))
        scan.clock = lambda: clock[0]
        return board.Board(scan, process_source=lambda: [], cli_source=lambda p: {},
                           host_source=lambda: {}, step_budget=budget)

    def write(self, tmp, task_id, ago=10):
        path = os.path.join(tmp, task_id + ".json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(record(task_id, request=f"#{int(task_id[0], 16)} work"), handle)
        os.utime(path, (NOW - ago, NOW - ago))

    def test_slow_steps_spread_over_rebuilds_and_then_stay_cached(self):
        clock = [1000.0]
        with tempfile.TemporaryDirectory() as tmp:
            for task_id in (ROOT, CHILD, OTHER):
                self.write(tmp, task_id)
            made = self.board(tmp, clock, cost=3.0)
            first = json.loads(made.refresh(NOW))
            # 3 s + 3 s pass the 4 s budget: the third card waits for the next rebuild
            self.assertEqual(len(first["cards"]), 2)
            self.assertTrue(any(p.startswith("STEPS_PENDING：1 ") for p in first["problems"]))
            second = json.loads(made.refresh(NOW))    # same second, nothing changed: it still goes on
            self.assertEqual(len(second["cards"]), 3)
            self.assertFalse(any(p.startswith("STEPS_PENDING") for p in second["problems"]))
            before = clock[0]
            third = json.loads(made.refresh(NOW + 40))
            self.assertEqual((len(third["cards"]), clock[0]), (3, before))    # all cached: no new work

    def test_a_changed_record_keeps_its_last_step_until_the_new_one_is_read(self):
        clock = [1000.0]
        with tempfile.TemporaryDirectory() as tmp:
            self.write(tmp, ROOT)
            made = self.board(tmp, clock, cost=0.0)
            self.assertEqual([c["step"] for c in json.loads(made.refresh(NOW))["cards"]],
                             ["REPAIR_REVIEW"])
            self.write(tmp, ROOT, ago=5)
            made.scan.steps[ROOT] = made.scan.steps[ROOT][:2] + ("PUBLISH",)
            made.step_budget = 0.0    # no time at all in this rebuild
            later = json.loads(made.refresh(NOW + 40))
            self.assertEqual([c["step"] for c in later["cards"]], ["PUBLISH"])    # the last step read
            self.assertTrue(any(p.startswith("STEPS_PENDING：1 ") for p in later["problems"]))
            made.step_budget = 4.0
            self.assertEqual([c["step"] for c in json.loads(made.refresh(NOW + 41))["cards"]],
                             ["REPAIR_REVIEW"])

    def test_without_a_budget_every_step_is_read_in_one_rebuild(self):
        clock = [1000.0]
        with tempfile.TemporaryDirectory() as tmp:
            for task_id in (ROOT, CHILD, OTHER):
                self.write(tmp, task_id)
            made = self.board(tmp, clock, cost=30.0, budget=None)
            data = json.loads(made.refresh(NOW))
            self.assertEqual(len(data["cards"]), 3)
            self.assertFalse(any(p.startswith("STEPS_PENDING") for p in data["problems"]))


class LiveTests(unittest.TestCase):
    def test_live_tasks_from_monitor_process_facts(self):
        procs = [mock.Mock(drive_task=ROOT, llmtool_run=(), job=()),
                 mock.Mock(drive_task="", llmtool_run=("delegate", CHILD), job=()),
                 mock.Mock(drive_task="", llmtool_run=(), job=("cli", OTHER[:8], "", ()))]
        self.assertEqual(board.live_tasks(procs),
                         {ROOT: "drive", CHILD: "developer", OTHER[:8]: "ec2"})


    def test_an_ec2_test_started_by_a_drive_is_found_through_its_ssh_child(self):
        """Owner 2026-12-07: the EC2 robot never showed work. A drive starts
        the EC2 test itself, so no `task remote-test` process exists; only the
        ssh below the drive shows it, and that command names no Task."""
        P = board.monitor.Process

        def proc(pid, ppid, **facts):
            return P(pid, ppid, pid, "00:10", "S", "x", **facts)
        # The command llmtool really starts (remote_test_part2._ssh_argv): the
        # two time limits come before the modules.
        sha = "abcdef0" + "1" * 33
        ssh = board.monitor._remote_test_job(" ".join([
            "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "user@host", "python3", "-",
            sha, sha, "/srv/repo", "/srv/venv/bin/python", "600", "3000", "test_alpha", "test_beta"]))
        self.assertEqual(ssh, ("ssh", "", "abcdef0", ("test_alpha", "test_beta")))
        procs = [proc(10, 1, drive_task=ROOT),
                 proc(11, 10), proc(12, 11, job=ssh),             # below a helper of the drive
                 proc(20, 1, llmtool_run=("repair", CHILD)), proc(21, 20, job=ssh),
                 proc(30, 1, drive_task=OTHER),                   # a drive with no test running
                 proc(40, 1, job=ssh),                            # an ssh with no llmtool above it
                 proc(50, 51, job=ssh), proc(51, 50)]             # a parent loop ends
        self.assertEqual(board.live_tasks(procs),
                         {ROOT: "ec2", CHILD: "ec2", OTHER: "drive"})


class TextTests(unittest.TestCase):
    PAYLOAD = {
        "generated_at": "2026-12-03T01:00:00Z",
        "counts": {"queued": 0, "developing": 1, "testing": 0, "reviewing": 0,
                   "repairing": 0, "merging": 0, "done": 1, "blocked": 1, "hidden_old": 7},
        "problems": ["PROCESS_TABLE_UNAVAILABLE (OSError)"],
        "cards": [
            {"short": "aaaa1111", "column": "developing", "step": "DEVELOPER_RUNNING",
             "running": "drive", "route": "agy", "model": "m1", "pr": None, "repairs": 0,
             "work_seconds": 125, "title": "x" * 80},
            {"short": "bbbb2222", "column": "blocked", "step": "REVIEW_OUTCOME_UNKNOWN",
             "running": "", "route": "claude", "model": None, "pr": 3279, "repairs": 2,
             "work_seconds": 7300, "waiting_seconds": None, "title": "#3210 blocked one"},
            {"short": "cccc3333", "column": "done", "step": "MERGED", "running": "",
             "route": "opencode", "model": "m2", "pr": 3266, "repairs": 0,
             "work_seconds": 60, "title": "done one"},
        ],
    }

    def test_blocked_first_done_counted_only(self):
        text = board.render_text(self.PAYLOAD)
        lines = text.splitlines()
        self.assertIn("阻塞 1", lines[1])
        self.assertIn("未顯示的舊工作 7", lines[1])
        self.assertIn("問題：PROCESS_TABLE_UNAVAILABLE (OSError)", text)
        self.assertLess(text.index("[阻塞]"), text.index("[開發中]"))
        self.assertNotIn("cccc3333", text)
        self.assertNotIn("[已完成]", text)

    def test_unknown_values_are_not_guessed(self):
        text = board.render_text(self.PAYLOAD)
        blocked = next(line for line in text.splitlines() if "bbbb2222" in line)
        self.assertIn("已等 UNKNOWN", blocked)
        self.assertIn("claude/UNKNOWN", blocked)
        self.assertIn("PR #3279", blocked)
        self.assertIn("修復 2", blocked)
        self.assertIn("工時 2h01m", blocked)

    def test_running_card_and_long_title(self):
        line = next(line for line in board.render_text(self.PAYLOAD).splitlines()
                    if "aaaa1111" in line)
        self.assertIn("執行中:drive", line)
        self.assertIn("PR -", line)
        self.assertIn("工時 2m", line)
        self.assertTrue(line.endswith("x" * 59 + "…"))

    def test_with_done_lists_finished_work(self):
        text = board.render_text(self.PAYLOAD, with_done=True)
        self.assertIn("[已完成]", text)
        self.assertIn("cccc3333", text)

    def test_empty_payload(self):
        text = board.render_text({})
        self.assertIn("UNKNOWN", text.splitlines()[0])
        self.assertIn("未顯示的舊工作 0", text)


class CiTests(unittest.TestCase):
    SHA = "a" * 40

    def head(self, required, runs):
        return board.monitor.HeadChecks(None if required is None else frozenset(required), runs)

    def test_states_from_exact_head_checks(self):
        checks = {
            (10, self.SHA): self.head({"linux", "mac"}, {
                "linux": ("completed", "success"), "docs": ("completed", "skipped")}),
            (11, self.SHA): self.head({"linux", "docs"}, {
                "linux": ("in_progress", ""), "docs": ("completed", "failure")}),
            (12, self.SHA): self.head(None, None),
            (13, self.SHA): self.head(None, {"mac": ("completed", "skipped")}),
        }
        self.assertEqual(board.ci_badges(checks), {
            10: {"linux": "pass", "mac": "waiting"},
            11: {"linux": "running", "docs": "fail"},
            12: {"all": board.UNKNOWN},
            13: {"mac": "skipped"},
        })

    def test_running_shard_jobs_make_a_skipped_or_missing_check_read_as_running(self):
        """PR #3747, 2026-12-07: the Mac shards ran for 21 minutes while the
        chip said 略過 (the skipped check of the run before the `mac-ci` label)."""
        head = board.monitor.HeadChecks
        mac = frozenset({"mac"})
        checks = {
            (20, self.SHA): head(frozenset({"linux", "mac"}), {
                "linux": ("completed", "success"), "mac": ("completed", "skipped")}, False, mac),
            (21, self.SHA): head(frozenset({"linux"}), {"linux": ("completed", "success")},
                                 False, mac),
            # a finished or running check of its own keeps its own state
            (22, self.SHA): head(frozenset({"mac"}), {"mac": ("completed", "failure")}, False, mac),
            (23, self.SHA): head(frozenset({"mac"}), {"mac": ("completed", "success")}, False, mac),
            (24, self.SHA): head(None, None, False, mac),
            (25, self.SHA): head(frozenset({"linux", "mac"}), {
                "linux": ("completed", "skipped"), "mac": ("completed", "skipped")}, False,
                frozenset({"linux"})),
        }
        self.assertEqual(board.ci_badges(checks), {
            20: {"linux": "pass", "mac": "running"},
            21: {"linux": "pass", "mac": "running"},
            22: {"mac": "fail"},
            23: {"mac": "pass"},
            24: {"all": board.UNKNOWN},
            25: {"linux": "running", "mac": "skipped"},
        })

    def test_the_ci_list_names_every_unfinished_run_with_or_without_a_task(self):
        """Owner 2026-12-07: the office lists what the TUI's hosted CI rows
        list: which PR, which jobs, how long, PRs without a Task and main too."""
        def run(run_id, name, status="COMPLETED", conclusion="SUCCESS", started=None):
            return {"__typename": "CheckRun", "name": name, "status": status,
                    "conclusion": conclusion, "databaseId": run_id, "startedAt": started}

        def commit(sha, runs):
            return {"oid": sha, "statusCheckRollup": {"contexts": {"totalCount": len(runs),
                                                                   "nodes": runs}}}

        def pull(number, sha, runs, fork=False):
            return {"number": number, "headRefOid": sha, "isDraft": False,
                    "isCrossRepository": fork, "files": {"totalCount": 0, "nodes": []},
                    "commits": {"nodes": [{"commit": commit(sha, runs)}]}}
        first, second, main = "a" * 40, "b" * 40, "c" * 40
        at = "2026-12-07T03:00:00Z"
        started = board.monitor._github_time(at)
        answer = {"data": {"repository": {
            "defaultBranchRef": {"target": commit(main, [
                run(1, "linux shard 1/3 (3.14)", "QUEUED", None)])},
            "pullRequests": {"nodes": [
                pull(47, first, [
                    run(10, "check (Linux 3.14)"),
                    run(11, "check (macOS 3.13)", conclusion="SKIPPED"),
                    run(12, "shards (2/3)", "IN_PROGRESS", None, at),
                    run(13, "shards (1/3)", "IN_PROGRESS", None, "2026-12-07T03:01:00Z"),
                    run(14, "shards (3/3)", "QUEUED", None),
                    run(15, "linux shard 1/3 (3.14)", "IN_PROGRESS", None, at),
                    run(16, "linux shard 1/3 (3.14)"),          # a newer run of the same job ended
                    run(17, "odd job", "IN_PROGRESS", None, "not a time"),
                    run(18, "bad\nname", "IN_PROGRESS", None, at), {"__typename": "StatusContext"}]),
                pull(48, second, [run(20, "check (Linux 3.14)")]),
                pull(49, second, [run(30, "shards (1/3)", "IN_PROGRESS", None, at)], fork=True),
                {"number": "x"}, None]}}}}
        found = board.ci_runs(answer)
        self.assertEqual(found, [
            {"ref": "PR #47", "pr": 47, "sha": "aaaaaaa", "workflow": "Mac CI",
             "jobs": "shards (1/3)、shards (2/3)、shards (3/3)", "running": 2, "queued": 1,
             "since": started},
            {"ref": "PR #47", "pr": 47, "sha": "aaaaaaa", "workflow": "CI", "jobs": "odd job",
             "running": 1, "queued": 0, "since": None},
            {"ref": "main", "pr": None, "sha": "ccccccc", "workflow": "Linux CI",
             "jobs": "linux shard 1/3 (3.14)", "running": 0, "queued": 1, "since": None},
        ])
        # the chips read the same answer as before
        self.assertEqual(board.ci_badges(board.monitor.pr_head_checks(answer))[47],
                         {"linux": "pass", "mac": "running"})
        with self.assertRaises(ValueError):
            board.ci_runs({"data": {"repository": {}}})
        # one GitHub read serves both; the query is the monitor's with two additions
        self.assertTrue(board.CI_RUNS_READABLE)
        self.assertEqual(board.CI_RUNS_QUERY.count("startedAt"), 2)
        self.assertIn("defaultBranchRef", board.CI_RUNS_QUERY)
        source = board.CiSource(read_extra=lambda: (set(), [], 0))
        asked = []
        source._graphql = lambda query: asked.append(query) or answer
        source.refresh()
        self.assertEqual((asked, source.ci_runs, source.badges[47]["mac"]),
                         ([board.CI_RUNS_QUERY], found, "running"))
        source._graphql = lambda query: {"data": {}}
        source.refresh()
        self.assertEqual((source.ci_runs, source.badges), (None, None))

    def test_only_unfinished_cards_with_an_open_pr_get_chips(self):
        cards = [{"pr": 10, "column": "reviewing"}, {"pr": 10, "column": "done"},
                 {"pr": 99, "column": "testing"}, {"pr": None, "column": "developing"}]
        board.attach_ci(cards, {10: {"linux": "pass"}})
        self.assertEqual([c.get("ci") for c in cards], [{"linux": "pass"}, None, None, None])
        board.attach_ci(cards, None)
        self.assertEqual(cards[2].get("ci"), None)

    def test_read_failure_is_a_problem_not_a_guess(self):
        ci = board.CiSource(read=mock.Mock(side_effect=RuntimeError("gh")),
                            read_extra=lambda: (set(), [], 0))
        ci.badges = {10: {"linux": "pass"}}
        ci.refresh()
        self.assertIsNone(ci.badges)
        self.assertIn("GITHUB_CI_UNAVAILABLE", ci.problem)

    def test_board_payload_carries_ci_and_rebuilds_when_it_changes(self):
        ci = board.CiSource(read=lambda: {(77, self.SHA): self.head(
            {"linux"}, {"linux": ("in_progress", "")})}, read_extra=lambda: (set(), [], 0))
        ci.refresh()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        directory = tmp.name
        path = os.path.join(directory, ROOT + ".json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(record(ROOT, published_pr={"pr": 77, "head_sha": "d" * 40}), handle)
        os.utime(path, (NOW - 10, NOW - 10))
        scan = board.TaskScan(directory, step_reader=mock.Mock(task_step=lambda rec, read_child: "DISPATCH_REVIEW"))
        b = board.Board(scan, process_source=lambda: [], ci=ci)
        card = json.loads(b.refresh(NOW))["cards"][0]
        self.assertEqual(card["ci"], {"linux": "running"})
        ci.read = lambda: {(77, self.SHA): self.head({"linux"}, {"linux": ("completed", "failure")})}
        ci.refresh()
        card = json.loads(b.refresh(NOW + 1))["cards"][0]
        self.assertEqual(card["ci"], {"linux": "fail"})

    def test_text_shows_ci_marks(self):
        payload = {"cards": [{"short": "aaaa1111", "column": "reviewing", "step": "DISPATCH_REVIEW",
                              "pr": 77, "ci": {"linux": "pass", "mac": "running"}}]}
        self.assertIn("CI Linux✓ Mac⏳", board.render_text(payload))


class GitHubExtraTests(unittest.TestCase):
    PAYLOAD = {"data": {"repository": {
        "pullRequests": {"nodes": [{"number": 70}, {"number": "x"}]},
        "issues": {"totalCount": 5, "nodes": [
            {"number": 42, "title": "worked on", "createdAt": "2026-12-01T00:00:00Z"},
            {"number": 43, "title": "nobody yet", "createdAt": "2026-12-02T00:00:00Z"},
            {"title": "no number"}]}}}}

    def test_merged_prs(self):
        answer = {"data": {"repository": {"merged": {"nodes": [
            {"number": 7, "mergedAt": "1970-01-01T00:01:00Z"}]}}}}
        self.assertEqual(board.github_merged(answer), {7: 60.0})
        for bad in (None, {}, self.PAYLOAD):
            with self.assertRaises(ValueError):
                board.github_merged(bad)

    def test_parse(self):
        closed, issues, total = board.github_extra(self.PAYLOAD)
        self.assertEqual((closed, [i["number"] for i in issues], total), ({70}, [42, 43], 5))
        for bad in ({}, {"errors": [{}], "data": {}}, {"data": {"repository": {}}}):
            with self.assertRaises(ValueError):
                board.github_extra(bad)

    def cards(self):
        return [{"id": "r1", "column": "reviewing", "pr": 70, "issue": 41},
                {"id": "r2", "column": "testing", "pr": 71, "issue": 42},
                {"id": "d1", "column": "done", "pr": 70, "issue": 43}]

    def test_closed_pr_card_leaves_and_open_issues_without_work_are_listed(self):
        counts = {"reviewing": 1, "testing": 1, "done": 1}
        _, issues, total = board.github_extra(self.PAYLOAD)
        out = board.apply_github(self.cards(), counts, {70}, issues, total, NOW)
        self.assertEqual([c["id"] for c in out], ["issue-43", "r2", "d1"])
        self.assertEqual((counts["reviewing"], counts["pr_closed"], counts["issues"],
                          counts["issues_unlisted"]), (0, 1, 1, 3))
        self.assertEqual((out[0]["column"], out[0]["kind"], out[0]["short"]),
                         ("issues", "issue", "#43"))

    def test_open_issue_with_merged_work_is_marked(self):
        counts = {"reviewing": 1, "testing": 1, "done": 1}
        _, issues, total = board.github_extra(self.PAYLOAD)
        merged = board.merged_issues({"a": {"finished": "MERGED", "issue": 43, "title": "#43 fix"},
                                      "b": {"finished": "CLOSED", "issue": 44},
                                      "c": {"unreadable": True}})
        self.assertEqual(merged, {43: ""})
        out = board.apply_github(self.cards(), counts, {70}, issues, total, NOW, merged=merged)
        self.assertEqual((out[0]["merged_open"], out[0]["merged_part"]), (True, ""))
        out = board.apply_github(self.cards(), dict(counts), {70}, issues, total, NOW)
        self.assertFalse(out[0]["merged_open"])
        out = board.apply_github(self.cards(), dict(counts), {70}, issues, total, NOW,
                                 merged=merged, umbrellas={43})
        self.assertFalse(out[0]["merged_open"])

    def test_partial_merge_names_the_newest_part(self):
        merged = board.merged_issues({
            "a": {"finished": "MERGED", "issue": 7, "title": "#7 step 1: x", "finished_at": 1},
            "b": {"finished": "MERGED", "issue": 7, "title": "#7 step 2: y", "finished_at": 2},
            "c": {"finished": "MERGED", "issue": 8, "title": "#8 child B replacement 2"},
            "d": {"finished": "MERGED", "issue": 9, "title": "#9 D3 REPLAN of child A"},
            "e": {"finished": "MERGED", "issue": 10, "title": "#10 P1-3: regression guard"},
            "f": {"finished": "MERGED", "issue": 11, "title": "#11: tests pin stepper"},
            "g": {"finished": "MERGED", "issue": 12, "title": "#12 P6: slim the guide"},
            "h": {"finished": "MERGED", "issue": 13, "title": "#13 fix the P0 crash"},
            "i": {"finished": "MERGED", "issue": 14, "title": "#14 P1-2b: the written rule"}})
        self.assertEqual(merged, {7: "step 2", 8: "child B", 9: "REPLAN", 10: "P1-3", 11: "",
                                  12: "P6", 13: "", 14: "P1-2b"})

    def test_umbrella_list_file(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "u.json")
        self.assertEqual(board.read_umbrellas(path), (set(), ""))
        for text, want in (("[1019, 683]", ({1019, 683}, "")),
                           ("{}", (set(), "UMBRELLA_LIST_UNREADABLE")),
                           ("[true]", (set(), "UMBRELLA_LIST_UNREADABLE")),
                           ("not json", (set(), "UMBRELLA_LIST_UNREADABLE"))):
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text)
            self.assertEqual(board.read_umbrellas(path), want, text)

    def test_unknown_github_changes_nothing(self):
        counts = {"reviewing": 1, "testing": 1, "done": 1}
        out = board.apply_github(self.cards(), counts, None, None, 0, NOW)
        self.assertEqual([c["id"] for c in out], ["r1", "r2", "d1"])
        self.assertEqual((counts["reviewing"], counts["pr_closed"]), (1, 0))

    def test_extra_read_failure_is_a_problem(self):
        ci = board.CiSource(read=lambda: {}, read_extra=mock.Mock(side_effect=OSError()))
        ci.closed_prs = {1}
        ci.refresh()
        self.assertEqual((ci.closed_prs, ci.issues, ci.badges), (None, None, {}))
        self.assertIn("GITHUB_ISSUES_UNAVAILABLE", ci.problem)

    def test_text_lists_issues(self):
        payload = {"cards": [{"short": "#43", "kind": "issue", "column": "issues",
                              "title": "nobody yet", "waiting_seconds": 7200}]}
        text = board.render_text(payload)
        self.assertIn("[待建任務]", text)
        self.assertIn("#43  已開 2h00m  nobody yet", text)


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.server, self.url = board.make_board_server(lambda: b'{"cards":[]}')
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_port
        self.token = self.url.rstrip("/").rsplit("/", 1)[1]

    def get(self, path, method="GET", host=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.putrequest(method, path, skip_host=True)
        conn.putheader("Host", host or f"127.0.0.1:{self.port}")
        for key, value in (headers or {}).items():
            conn.putheader(key, value)
        conn.endheaders()
        response = conn.getresponse()
        body = response.read()
        conn.close()
        return response.status, response.getheader("Content-Type"), body

    def test_notices_clear_is_same_origin_only(self):
        """Owner 2026-12-06: the one POST of the board pages; it calls the board, nothing else."""
        t, calls = self.token, []

        def post(headers=None, query="?upto=1765000000.5"):
            return self.get(f"/{t}/notices-clear{query}", method="POST",
                            headers=dict({"Content-Length": "0"}, **(headers or {})))
        origin = {"Origin": f"http://127.0.0.1:{self.port}"}
        self.assertEqual(post(origin)[0], 405)           # a server without the board gives none
        self.server.clear_notices = lambda upto: calls.append(upto)
        self.assertEqual(post()[0], 403)                 # no Origin
        self.assertEqual(post({"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(post({"Origin": f"http://127.0.0.1:{self.port + 1}"})[0], 403)
        self.assertEqual(self.get("/wrong-value/notices-clear", method="POST", headers=origin)[0], 404)
        self.assertEqual(self.get(f"/{t}/notices-clear")[0], 404)   # GET changes nothing
        # The request must name the newest notice the page was showing.
        for query in ("", "?upto=", "?upto=now", "?upto=-1", "?upto=1e9", "?other=1"):
            self.assertEqual(post(origin, query)[0], 400, query)
        self.assertEqual(calls, [])
        status, kind, body = post(origin)
        self.assertEqual((status, kind, json.loads(body)), (200, "application/json", {"ok": True}))
        self.assertEqual(calls, [1765000000.5])

        def fail(upto):
            raise OSError("disk")
        self.server.clear_notices = fail
        self.assertEqual(post(origin)[0], 500)
        self.server.mode = "terminal"                    # the terminal server has no board
        self.assertEqual(post(origin)[0], 405)

    def test_page_and_files_need_the_token(self):
        t = self.token
        # Owner 2026-12-04: the bare URL opens the home page; the board is at "board".
        self.assertEqual(self.get(f"/{t}/")[2], self.get(f"/{t}/home")[2])
        status, kind, body = self.get(f"/{t}/board")
        self.assertEqual((status, kind), (200, "text/html; charset=utf-8"))
        self.assertIn(b'src="board.js"', body)
        self.assertEqual(self.get(f"/{t}/board", method="POST")[0], 405)
        self.assertEqual(self.get(f"/{t}/board.json")[2], b'{"cards":[]}')
        self.assertIn("javascript", self.get(f"/{t}/board.js")[1])
        self.assertIn("css", self.get(f"/{t}/board.css")[1])
        # The office page (#3286) is the same read-only data, drawn differently.
        status, kind, body = self.get(f"/{t}/office")
        self.assertEqual((status, kind), (200, "text/html; charset=utf-8"))
        self.assertIn(b'src="office.js"', body)
        self.assertIn(b'id="full"', body)
        self.assertNotIn(b"style=", body)       # style-src 'self': no inline style
        self.assertIn("javascript", self.get(f"/{t}/office.js")[1])
        self.assertIn("css", self.get(f"/{t}/office.css")[1])
        self.assertEqual(self.get(f"/{t}/office", method="POST")[0], 405)
        self.assertIn(b'id="col-asks"', self.get(f"/{t}/board")[2])    # the asks sit in the 阻塞 lane
        self.assertEqual(self.get(f"/{t}/office.html")[0], 404)
        self.assertIn(b'href="office"', self.get(f"/{t}/board")[2])
        # The home page (#3286) is one more read-only view of the same data.
        status, kind, body = self.get(f"/{t}/home")
        self.assertEqual(status, 200)
        self.assertIn(b'src="home.js"', body)
        self.assertIn(b'id="full"', body)
        self.assertNotIn(b"style=", body)
        self.assertIn("javascript", self.get(f"/{t}/home.js")[1])
        self.assertIn("css", self.get(f"/{t}/home.css")[1])
        self.assertEqual(self.get(f"/{t}/home", method="POST")[0], 405)
        self.assertEqual(self.get(f"/{t}/home.html")[0], 404)
        for page in ("", "board", "office"):
            links = self.get(f"/{t}/{page}")[2]
            self.assertIn(b'<a href="./"', links, page)
            self.assertIn(b'<a href="board"', links, page)
            self.assertIn(b'<a href="terminal"', links, page)
        # #3286: the terminal is a page of its own (on its own server when the
        # board runs with --terminal-port), so it links to no other page.
        terminal = self.get(f"/{t}/terminal")[2]
        self.assertNotIn(b'<a href="./"', terminal)
        self.assertNotIn(b'<a href="board"', terminal)
        for path in ("/", "/board.json", f"/{t}x/board.json", f"/{t}/../llmtool_board.py",
                     f"/{t}/board.html/x", f"/{t}/llmtool_board.py"):
            self.assertEqual(self.get(path)[0], 404, path)

    def test_pages_load_the_field_table_and_shared_check_first(self):
        t = self.token
        for page, script in (("", "home.js"), ("home", "home.js"),
                             ("board", "board.js"), ("office", "office.js")):
            body = self.get(f"/{t}/{page}")[2]
            fields = body.index(b"board_fields.json")
            shared = body.index(b"board_check.js")
            own = body.index(f'src="{script}"'.encode())
            self.assertLess(fields, shared, page)
            self.assertLess(shared, own, page)
        status, kind, body = self.get(f"/{t}/board_fields.json")
        self.assertEqual(status, 200)
        self.assertIn("json", kind)
        self.assertIn(b'"sections"', body)
        status, kind, body = self.get(f"/{t}/board_check.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", kind)
        self.assertIn(b"BoardCheck", body)

    def test_board_offers_both_styles_and_shares_the_office_pixel_art(self):
        # #3867: office style by default, the plain style as an option; one board.js.
        t = self.token
        body = self.get(f"/{t}/board")[2]
        pixel = body.index(b'src="pixel.js"')
        view = body.index(b'src="board_view.js"')
        own = body.index(b'src="board.js"')
        self.assertLess(pixel, own)
        self.assertLess(view, own)
        self.assertEqual(body.count(b'src="board.js"'), 1)
        select = body[body.index(b'id="f-style"'):]
        select = select[:select.index(b"</select>")]
        self.assertLess(select.index(b'value="office"'), select.index(b'value="plain"'))
        for control in (b'id="f-running"', b'id="f-dense"', b'id="wall"', b'id="theme"'):
            self.assertIn(control, body)
        office = self.get(f"/{t}/office")[2]
        self.assertLess(office.index(b'src="pixel.js"'), office.index(b'src="office.js"'))
        for name in ("pixel.js", "board_view.js"):
            status, kind, js = self.get(f"/{t}/{name}")
            self.assertEqual(status, 200, name)
            self.assertIn("javascript", kind)
        self.assertIn(b"window.Pixel", self.get(f"/{t}/pixel.js")[2])
        self.assertIn(b"BoardView", self.get(f"/{t}/board_view.js")[2])

    def test_office_top_bar_folds_up_and_opens_on_hover_focus_tap_or_stale_data(self):
        # Owner 2026-12-09: the office's top bar folds up; the home page keeps its bar.
        css = self.get(f"/{self.token}/office.css")[2]
        page = b"body.office-page:not(.home-page) > .bar"
        for rule in (b":hover", b":focus-within", b".open", b":has(.beat.stale)"):
            self.assertIn(page + rule, css, rule)
        self.assertIn(b"translateY(calc(-100% + 8px))", css)
        js = self.get(f"/{self.token}/office.js")[2]
        self.assertIn(b'topBar.classList.toggle("open")', js)

    def test_office_has_the_pet_cat_and_the_board_does_not(self):
        # #3877: the cat is office decoration only; the board page has none.
        t = self.token
        office = self.get(f"/{t}/office")[2]
        self.assertLess(office.index(b'src="pixel.js"'), office.index(b'src="office_cat.js"'))
        self.assertLess(office.index(b'src="office_cat.js"'), office.index(b'src="office.js"'))
        self.assertNotIn(b"office_cat.js", self.get(f"/{t}/board")[2])
        status, kind, js = self.get(f"/{t}/office_cat.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", kind)
        self.assertIn(b"OfficeCat", js)
        # it reads and sends nothing
        for word in (b"fetch(", b"XMLHttpRequest", b"board.json", b"localStorage"):
            self.assertNotIn(word, js)

    def test_read_only_and_loopback_host(self):
        self.assertEqual(self.get(f"/{self.token}/board.json", method="POST")[0], 405)
        self.assertEqual(self.get(f"/{self.token}/board.json", host="example.test")[0], 403)

    def test_only_loopback_binds(self):
        with self.assertRaises(ValueError):
            board.monitor.StateServer(("0.0.0.0", 0), board.BoardRequestHandler)

    def test_term_list_and_term_close_are_same_origin_posts(self):
        # Owner 2026-12-08: a terminal outlives a lost connection, so the page
        # lists the terminals to attach again and ends one by name. Both are
        # POSTs: GET and HEAD get the answer of an unknown name, and a POST
        # without the page's own Origin never reaches the terminal host.
        same = {"Origin": f"http://127.0.0.1:{self.port}", "Sec-Fetch-Site": "same-origin"}
        with mock.patch.object(board.board_term.term, "ensure_host") as ensure_host, \
                mock.patch.object(board.board_term.term, "request") as request:
            request.return_value = {"ok": True, "sessions": []}
            for method in ("GET", "HEAD"):
                unknown = self.get(f"/{self.token}/term-nope", method=method, headers=same)
                for name in ("term-list", "term-close"):
                    self.assertEqual(self.get(f"/{self.token}/{name}", method=method,
                                              headers=same), unknown, (method, name))
            for name in ("term-list", "term-close"):
                self.assertEqual(self.get(f"/{self.token}/{name}", method="POST")[0], 403, name)
                self.assertEqual(self.get(f"/{self.token}/{name}", method="POST",
                                          headers={"Origin": "http://evil.example"})[0], 403, name)
            ensure_host.assert_not_called()
            request.assert_not_called()
            self.assertEqual(self.get(f"/{self.token}/term-list", method="POST", headers=same)[0], 200)
            self.assertEqual(request.call_args[0][0], {"op": "list"})
        self.assertEqual(board.board_term.POST_OPS,
                         {"term-new": "new", "term-rename": "rename",
                          "term-list": "list", "term-close": "close"})


class PhoneServerTests(unittest.TestCase):
    """Owner 2026-12-05: an opt-in, read-only listener for a phone."""

    def setUp(self):
        # The tests bind loopback; outside a test loopback is refused (below).
        import ipaddress
        nets = board.PHONE_NETWORKS + (ipaddress.ip_network("127.0.0.0/8"),)
        with mock.patch.object(board, "PHONE_NETWORKS", nets):
            self.server, self.url = board.make_phone_server(lambda: b'{"cards":[]}', "127.0.0.1", 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_port
        self.token = self.url.rstrip("/").rsplit("/", 1)[1]

    def get(self, path, method="GET", host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.putrequest(method, path, skip_host=True)
        conn.putheader("Host", host or f"127.0.0.1:{self.port}")
        conn.endheaders()
        response = conn.getresponse()
        body = response.read()
        conn.close()
        return response.status, response.getheader("Content-Type"), body

    def test_only_private_addresses_are_accepted(self):
        for good in ("192.168.1.20", "10.0.0.5", "172.16.3.4", "100.64.0.1", " 192.168.1.20 "):
            self.assertEqual(board.phone_host(good), good.strip())
        for bad in ("0.0.0.0", "127.0.0.1", "169.254.1.1", "8.8.8.8", "172.32.0.1", "100.128.0.1",
                    "localhost", "::", "::1", "fd00::1", "", "192.168.1.20:80", "192.168.1"):
            with self.assertRaises(ValueError, msg=bad) as caught:
                board.phone_host(bad)
            self.assertEqual(str(caught.exception), "PHONE_HOST_REFUSED")
        with self.assertRaises(ValueError):
            board.make_phone_server(lambda: b"{}", "0.0.0.0", 0)
        with self.assertRaises(ValueError):
            board.PhoneServer("192.168.1.20", 0, lambda: b"{}", "")

    def test_url_names_the_address_and_the_value(self):
        self.assertEqual(self.url, f"http://127.0.0.1:{self.port}/{self.token}/")
        self.assertRegex(self.token, board.TOKEN_SHAPE)

    def test_read_only_pages_are_served(self):
        t = self.token
        self.assertEqual(self.get(f"/{t}/")[2], self.get(f"/{t}/home")[2])
        for page, script in (("home", b'src="home.js"'), ("board", b'src="board.js"'),
                             ("office", b'src="office.js"')):
            status, kind, body = self.get(f"/{t}/{page}")
            self.assertEqual((status, kind), (200, "text/html; charset=utf-8"))
            self.assertIn(script, body)
        self.assertEqual(self.get(f"/{t}/board.json")[2], b'{"cards":[]}')
        self.assertIn("javascript", self.get(f"/{t}/board.js")[1])
        self.assertIn("css", self.get(f"/{t}/board.css")[1])
        self.assertEqual(self.get(f"/{t}/board", method="HEAD")[::2], (200, b""))

    def test_no_terminal_and_no_write(self):
        t = self.token
        for name in ("terminal", "terminal.js", "terminal.css", "term-list", "term-ws",
                     "term-new", "vendor/xterm.js", "board.html", "nope"):
            self.assertEqual(self.get(f"/{t}/{name}")[0], 404, name)
        for name in ("term-new", "term-rename", "term-close", "board", ""):
            self.assertEqual(self.get(f"/{t}/{name}", method="POST")[0], 405, name)
        for method in ("PUT", "PATCH", "DELETE", "OPTIONS"):
            self.assertEqual(self.get(f"/{t}/board", method=method)[0], 405, method)

    def test_value_and_host_are_checked(self):
        t = self.token
        self.assertEqual(self.get("/")[0], 404)
        self.assertEqual(self.get("/wrong-value/")[0], 404)
        self.assertEqual(self.get("/wrong-value/board.json")[0], 404)
        for host in (f"localhost:{self.port}", f"evil.example:{self.port}", "127.0.0.1",
                     f"127.0.0.1:{self.port + 1}"):
            self.assertEqual(self.get(f"/{t}/", host=host)[0], 403, host)
            self.assertEqual(self.get(f"/{t}/", method="POST", host=host)[0], 403, host)

    def test_a_silent_connection_is_closed(self):
        import socket
        self.assertEqual(board.PhoneRequestHandler.timeout, 30)
        with mock.patch.object(board.PhoneRequestHandler, "timeout", 0.3):
            with socket.create_connection(("127.0.0.1", self.port), timeout=5) as conn:
                self.assertEqual(conn.recv(1), b"")      # closed by the server, nothing sent
        self.assertEqual(self.get(f"/{self.token}/")[0], 200)

    def test_the_two_values_never_match(self):
        import ipaddress
        folder = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, folder, True)
        local, phone = os.path.join(folder, "local"), os.path.join(folder, "phone")
        same = "A" * 22
        for path in (local, phone):
            with open(path, "w", encoding="ascii") as handle:
                handle.write(same + "\n")
            os.chmod(path, 0o600)
        made = {}

        def fake_phone_server(get_bytes, host, port, token=None):
            made["token"] = token
            raise OSError("stop here")

        nets = board.PHONE_NETWORKS + (ipaddress.ip_network("127.0.0.0/8"),)
        real = board.board_token
        # main reads the loopback value through board_token's default path.
        with mock.patch.object(board, "board_token",
                               lambda path=local, renew=False: real(path, renew)), \
                mock.patch.object(board, "PHONE_TOKEN_FILE", phone), \
                mock.patch.object(board, "PHONE_NETWORKS", nets), \
                mock.patch.object(board, "make_phone_server", fake_phone_server), \
                mock.patch.object(board, "_load_step_reader", lambda: None), \
                mock.patch.object(board.monitor.StateServer, "serve_forever",
                                  side_effect=KeyboardInterrupt), \
                mock.patch.object(sys, "stderr"), mock.patch("builtins.print"):
            self.assertEqual(board.main(["--no-github", "--no-snapshot",
                                         "--phone-host", "127.0.0.1", "--phone-port", "0"]), 0)
        self.assertRegex(made["token"], board.TOKEN_SHAPE)
        self.assertNotEqual(made["token"], same)
        with open(phone, encoding="ascii") as handle:
            self.assertEqual(handle.read().strip(), made["token"])
        with open(local, encoding="ascii") as handle:
            self.assertEqual(handle.read().strip(), same)

    def test_loopback_server_is_unchanged(self):
        with self.assertRaises(ValueError) as caught:
            board.monitor.StateServer(("192.168.1.20", 0), board.BoardRequestHandler)
        self.assertEqual(str(caught.exception), "SERVE_HOST_REFUSED")

    def test_command_line_refuses_a_bad_address(self):
        for argv in (["--phone-host", "0.0.0.0"], ["--phone-host", "8.8.8.8"],
                     ["--phone-host", "192.168.1.20", "--once"],
                     ["--phone-host", "192.168.1.20", "--text"],
                     ["--phone-host", "192.168.1.20", "--terminal-only", "--port", "1"],
                     ["--phone-host", "192.168.1.20", "--phone-port", "-1"],
                     ["--phone-host", "192.168.1.20", "--phone-port", "70000"]):
            with mock.patch.object(sys, "stderr"), self.assertRaises(SystemExit) as caught:
                board.main(argv)
            self.assertEqual(caught.exception.code, 2, argv)


class PmStatusTests(unittest.TestCase):
    """The office page's PM figure: who owns the work, and is its CLI running."""

    def card(self, line, last, column="reviewing", kind=""):
        return {"line": line, "last": last, "column": column, "kind": kind}

    def test_line_is_the_pm_of_the_unfinished_card_that_moved_last(self):
        cards = [self.card("aaaaaaaa", 10), self.card("bbbbbbbb", 30), self.card("cccccccc", 99, "done"),
                 self.card("dddddddd", 200, "issues", "issue"), self.card(board.UNKNOWN, 500)]
        self.assertEqual(board.pm_status(cards, {"bbbbbbbb": "busy"}), {"line": "bbbbbbbb", "state": "busy"})
        self.assertEqual(board.pm_status(cards, {"aaaaaaaa": "idle"}), {"line": "bbbbbbbb", "state": "away"})

    def test_finished_cards_name_the_pm_only_when_nothing_is_open(self):
        cards = [self.card("cccccccc", 99, "done"), self.card("eeeeeeee", 5, "done")]
        self.assertEqual(board.pm_status(cards, {"cccccccc": "waiting"}),
                         {"line": "cccccccc", "state": "waiting"})

    def test_unknown_is_never_read_as_away(self):
        cards = [self.card("aaaaaaaa", 10)]
        self.assertEqual(board.pm_status(cards, None), {"line": "aaaaaaaa", "state": board.UNKNOWN})
        self.assertEqual(board.pm_status([], {"aaaaaaaa": "busy"}), {"line": "", "state": board.UNKNOWN})

    def test_host_status_reads_load_and_disk_and_payload_carries_it(self):
        host = board.host_status()
        self.assertEqual(sorted(host), ["cores", "disk", "free_gb", "load"])
        self.assertIsInstance(host["load"], float)
        self.assertTrue(0 <= host["disk"] <= 100)
        self.assertGreaterEqual(host["free_gb"], 0)
        with mock.patch.object(board.monitor, "_disk_volume_stats", side_effect=OSError("x")), \
                mock.patch.object(board.os, "getloadavg", side_effect=OSError("x")):
            unread = board.host_status()
        self.assertEqual((unread["load"], unread["disk"], unread["free_gb"]), (None, None, None))
        with mock.patch.object(board.monitor, "_disk_volume_stats", return_value=(1000, 100, 100, 4096)):
            self.assertEqual(board.host_status()["disk"], 90)
        folder = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, folder, True)
        b = board.Board(board.TaskScan(folder, step_reader=None), process_source=lambda: [],
                        host_source=lambda: {"load": 1.5, "cores": 8, "disk": 42, "free_gb": 9.0})
        self.assertEqual(json.loads(b.refresh(NOW))["host"]["disk"], 42)

    def test_daily_stats_query_and_answer(self):
        when = time.mktime((2026, 12, 4, 10, 0, 0, 0, 0, -1))
        query, labels = board.stats_query(when, days=3)
        self.assertEqual(labels, ["12/02", "12/03", "12/04"])
        self.assertIn("is:pr merged:2026-12-03T00:00:00", query)
        self.assertIn("opened0: search(", query)
        self.assertEqual(query.count("issueCount"), 9)
        data = {"repository": {"pullRequests": {"totalCount": 4}}}
        for i in range(3):
            for n, key in enumerate(("opened", "closed", "merged")):
                data[f"{key}{i}"] = {"issueCount": i * 10 + n}
        stats = board.github_stats({"data": data}, labels)
        self.assertEqual(stats["open_prs"], 4)
        self.assertEqual(stats["days"][2], {"day": "12/04", "opened": 20, "closed": 21, "merged": 22})
        del data["merged1"]
        with self.assertRaises(ValueError):
            board.github_stats({"data": data}, labels)
        with self.assertRaises(ValueError):
            board.github_stats({"errors": [1], "data": data}, labels)

    def test_stats_are_read_only_when_asked_and_a_failed_read_is_unknown(self):
        quiet = board.CiSource(read=lambda: {}, read_extra=lambda: (set(), [], 0))
        quiet.refresh()
        self.assertIsNone(quiet.stats)
        calls = []

        def read_stats():
            calls.append(1)
            if len(calls) > 1:
                raise OSError("gh")
            return {"open_prs": 1, "days": []}
        source = board.CiSource(read=lambda: {}, read_extra=lambda: (set(), [], 0), read_stats=read_stats)
        source.refresh()
        source.refresh()            # not due again yet
        self.assertEqual((len(calls), source.stats), (1, {"open_prs": 1, "days": []}))
        source.stats_due = 0.0
        source.refresh()
        self.assertIsNone(source.stats)
        self.assertIn("GITHUB_STATS_UNAVAILABLE", source.problem)
        folder = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, folder, True)
        source.stats = {"open_prs": 2, "days": []}
        b = board.Board(board.TaskScan(folder, step_reader=None), process_source=lambda: [], ci=source)
        payload = json.loads(b.refresh(NOW))
        self.assertEqual((payload["stats"], payload["issues_open"]), ({"open_prs": 2, "days": []}, 0))

    def test_open_owner_asks_reach_the_payload_and_a_failed_read_is_unknown(self):
        pending = [board.monitor.OwnerPending(NOW - 600, "#3447", "WAITING", "Need a decision",
                                              "waiting_owner", False),
                   board.monitor.OwnerPending(NOW - 60, "#12", "BLOCKED", "Other request", "repair_gate",
                                              False, ungated=True)]
        asks = board.owner_asks(pending, {"#3447": "Review of the GUI"})
        self.assertEqual([(a["ref"], a["title"], a["decide"], a["ungated"], a["since"]) for a in asks],
                         [("#3447", "Review of the GUI", True, False, NOW - 600),
                          ("#12", "", False, True, NOW - 60)])
        self.assertEqual(board.owner_asks(None, None), [])
        quiet = board.CiSource(read=lambda: {}, read_extra=lambda: (set(), [], 0))
        quiet.refresh()
        self.assertIsNone(quiet.asks)           # a source with its own readers reads no asks
        self.assertEqual(quiet.problem, "")
        answers = [asks, OSError("gh")]

        def read_asks():
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        source = board.CiSource(read=lambda: {}, read_extra=lambda: (set(), [], 0), read_asks=read_asks)
        source.refresh()
        folder = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, folder, True)
        b = board.Board(board.TaskScan(folder, step_reader=None), process_source=lambda: [], ci=source)
        self.assertEqual([a["ref"] for a in json.loads(b.refresh(NOW))["asks"]], ["#3447", "#12"])
        source.refresh()
        self.assertIn("GITHUB_ASKS_UNAVAILABLE", source.problem)
        self.assertIsNone(json.loads(b.refresh(NOW + 1))["asks"])   # unknown, never "none"

    def test_payload_carries_the_pm_and_a_failed_registry_read_is_unknown(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, folder, True)
        scan = board.TaskScan(folder, step_reader=None)
        b = board.Board(scan, process_source=lambda: [], cli_source=lambda processes: {"aaaaaaaa": "busy"})
        self.assertEqual(json.loads(b.refresh(NOW))["pm"], {"line": "", "state": board.UNKNOWN})

        def broken(processes):
            raise OSError("registry")
        b = board.Board(scan, process_source=lambda: [], cli_source=broken)
        payload = json.loads(b.refresh(NOW))
        self.assertEqual(payload["pm"]["state"], board.UNKNOWN)
        self.assertEqual(payload["cards"], [])


class AskSourceLeaseTests(unittest.TestCase):
    """Issue #3517: the board's asks read must never write the sub-PM leases."""

    def test_a_board_asks_refresh_never_writes_the_subpm_lease_file(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "subpm-leases.json")
        ran = []

        def save_lease(leases, path=None):
            with open(path or board.monitor.SUBPM_LEASE_FILE, "w", encoding="utf-8") as handle:
                handle.write("written by the monitor\n")

        def monitor_refresh(source, *args, **kwargs):
            # What the monitor's GitHubSource.refresh does: recompute the leases,
            # then persist them through the module function.
            ran.append(True)
            source.leases = {"synthetic": True}
            board.monitor._save_subpm_leases(source.leases)

        with mock.patch.object(board.monitor, "SUBPM_LEASE_FILE", path), \
                mock.patch.object(board.monitor, "_save_subpm_leases", save_lease), \
                mock.patch.object(board.monitor.GitHubSource, "refresh", monitor_refresh):
            source = board._AskSource(board.monitor.DEFAULT_GITHUB_REPO)
            source.refresh(force=True)
            self.assertEqual(len(ran), 1)
            self.assertFalse(os.path.exists(path))      # creates none

            with open(path, "wb") as handle:
                handle.write(b"the monitor owns this file\n")
            os.utime(path, (1_700_000_000, 1_700_000_000))
            before = os.stat(path)
            source.refresh(force=True)
            after = os.stat(path)
            self.assertEqual(len(ran), 2)
            self.assertEqual((after.st_mtime_ns, after.st_size),
                             (before.st_mtime_ns, before.st_size))
            with open(path, "rb") as handle:
                self.assertEqual(handle.read(), b"the monitor owns this file\n")
            self.assertIs(board.monitor._save_subpm_leases, save_lease)


class TerminalServerModeTests(unittest.TestCase):
    """#3286: the terminal on its own server, so a board restart ends no terminal."""

    def setUp(self):
        self.state = tempfile.mkdtemp(prefix="lt", dir="/tmp" if os.path.isdir("/tmp") else None)
        self.addCleanup(__import__("shutil").rmtree, self.state, True)

    def serve(self, **kw):
        server, url = board.make_board_server(lambda: b'{"cards":[]}', term_state_dir=self.state, **kw)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, url.rstrip("/").rsplit("/", 1)[1]

    def get(self, server, path, method="GET"):
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        conn.request(method, path, headers={"Origin": f"http://127.0.0.1:{server.server_port}"})
        response = conn.getresponse()
        body = response.read()
        conn.close()
        return response.status, response.getheader("Location"), body

    def test_mode_and_terminal_port_must_agree(self):
        for kw in ({"mode": "board"}, {"mode": "both", "terminal_port": 9}, {"mode": "other"},
                   {"mode": "terminal", "terminal_port": 9}):
            with self.assertRaises(ValueError, msg=kw):
                board.make_board_server(lambda: b"{}", term_state_dir=self.state, **kw)

    def test_board_mode_has_no_terminal_route_and_names_the_terminal_only_when_it_is_ours(self):
        port = 59999                      # nothing needs to listen: the lock decides
        server, value = self.serve(mode="board", terminal_port=port)
        for path in ("term-list", "terminal.js", "vendor/xterm.js"):
            self.assertEqual(self.get(server, f"/{value}/{path}")[0], 404, path)
        self.assertEqual(self.get(server, f"/{value}/term-new", "POST")[0], 405)
        self.assertEqual(self.get(server, f"/{value}/board.json")[0], 200)
        # No terminal server of this user holds the lock: no address is given out.
        status, location, _ = self.get(server, f"/{value}/terminal")
        self.assertEqual((status, location), (503, None))
        self.assertFalse(board.terminal_server_running(port, self.state))
        held = board._hold_terminal_lock(port, self.state)
        self.addCleanup(held.close)
        self.assertTrue(board.terminal_server_running(port, self.state))
        status, location, _ = self.get(server, f"/{value}/terminal")
        self.assertEqual(status, 302)
        self.assertEqual(location, f"http://127.0.0.1:{port}/{value}/terminal")
        held.close()
        self.assertEqual(self.get(server, f"/{value}/terminal")[0], 503)

    def test_a_second_holder_of_the_lock_is_refused_and_another_port_is_apart(self):
        first = board._hold_terminal_lock(59998, self.state)
        self.addCleanup(first.close)
        self.assertIsNone(board._hold_terminal_lock(59998, self.state))
        other = board._hold_terminal_lock(59997, self.state)
        self.addCleanup(other.close)
        self.assertIsNotNone(other)
        self.assertEqual(os.stat(self.state).st_mode & 0o077, 0)

    def test_terminal_mode_serves_the_terminal_page_and_no_board_data(self):
        server, value = self.serve(mode="terminal")
        status, _, body = self.get(server, f"/{value}/terminal")
        self.assertEqual(status, 200)
        self.assertIn(b"vendor/xterm.js", body)
        self.assertEqual(self.get(server, f"/{value}/vendor/xterm.js")[0], 200)
        self.assertEqual(self.get(server, f"/{value}/terminal.js")[0], 200)
        for path in ("", "home", "office", "board", "board.json", "board.js", "nav.js"):
            self.assertEqual(self.get(server, f"/{value}/{path}")[0], 404, path)
        self.assertEqual(self.get(server, "/wrong-value/terminal")[0], 404)

    def test_the_three_pages_load_the_terminal_link_script(self):
        server, value = self.serve()
        for path in ("", "office", "board"):
            self.assertIn(b'<script src="nav.js"></script>', self.get(server, f"/{value}/{path}")[2])
        self.assertEqual(self.get(server, f"/{value}/nav.js")[0], 200)


if __name__ == "__main__":
    unittest.main()
