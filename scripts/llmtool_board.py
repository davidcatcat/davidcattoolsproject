#!/usr/bin/env python3
"""llmtool automation task board: a read-only, live Kanban view of real Tasks.

Owner-named independent work (2026-12-03). Every card is one work item: a ROOT
Task together with its repair Tasks ("REPAIR n/m of <root>") and continuations.
Its column comes from the same next-step reading ``task advance`` uses
(``llmtool.idle_route_reminder.task_step``, #3195 child A), applied to the
stored Task record alone. Nothing here decides, dispatches, writes a Task
record or calls a provider: it reads the TaskStore files, the process table
and (for CI chips only) open PRs' checks, as the terminal monitor already does,
and serves the result on 127.0.0.1 through the monitor's loopback
``StateServer``. Columns never depend on GitHub.

Where a fact cannot be read, the card says UNKNOWN; no state is guessed.

    python3 scripts/llmtool_board.py            # prints the local URL
    python3 scripts/llmtool_board.py --once     # one JSON snapshot, then exit
    python3 scripts/llmtool_board.py --text     # one short text table (for the PM terminal)
    python3 scripts/llmtool_board.py --phone-host 192.168.1.20   # plus a phone URL (see PhoneServer)

CI chips: once a minute the board asks GitHub (through ``gh``, the monitor's
own read, one GraphQL call) for every open PR's exact-head checks;
``--no-github`` turns that off.
"""
from __future__ import annotations

import argparse
import http.server
import ipaddress
import json
import math
import os
import re
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import llmtool_monitor as monitor  # noqa: E402  (the shared monitor data source)
import llmtool_board_term as board_term  # noqa: E402  (Terminal page, #3416)
import llmtool_board_meeting as board_meeting  # noqa: E402  (advisor meeting room)

WEB_DIR = os.path.join(HERE, "llmtool_board_web")
TASKS_DIR = monitor.LLMTOOL_TASKS
SCHEMA_VERSION = 1

# Columns in board order. "blocked" is drawn as its own lane.
COLUMNS = (
    ("issues", "待建任務"),   # open Issues no unfinished card works on (GitHub)
    ("queued", "待派工"),
    ("developing", "開發中"),
    ("testing", "測試中"),
    ("reviewing", "審查中"),
    ("repairing", "修復中"),
    ("merging", "等待合併"),
    ("done", "已完成"),
)
BLOCKED = "blocked"
# Owner 2026-12-04: work that waits only on something outside the team (CI,
# the EC2 slot, an AI quota) gets its own lane, so one glance shows that
# nobody needs to act. ``stage`` keeps the column it would have had.
EXTERNAL = "external"
UNKNOWN = "UNKNOWN"
# The next step of a card was not worked out within this rebuild's time
# (TaskScan.deadline): the card waits for a later rebuild, it is not guessed.
STEP_PENDING = "STEP_PENDING"
# Seconds of next-step work a page rebuild may start. On 2026-12-07 one
# step took 5 to 30 s for a card before its review (the step reader searches
# the tests that pin the change), and a first rebuild 97 s; the other cards
# took under 0.1 s each.
STEP_BUDGET = 4.0
# A card in one column longer than this is marked (PM 2026-12-04).
STUCK_SECONDS = 30 * 60
# A Task created this long ago and never dispatched is left over, not queued
# work (PM check 2026-12-04: an 11-17 Task still showed in 待派工).
STALE_QUEUED_SECONDS = 24 * 3600

# Next-step codes (task_advance.decide / idle_route_reminder.task_step) that are
# normal progress. Every other code, including an unknown or future one, is a
# blocked card that shows its code: nothing is guessed.
STEP_COLUMN = {
    "DEVELOPER_RUNNING": "developing",
    "PUBLISH": "testing",
    "RUN_REMOTE_TEST": "testing",
    "DISPATCH_REVIEW": "reviewing",
    "REVIEW_REDISPATCH": "reviewing",
    "RECORD_REVIEW_RESULT": "reviewing",
    "REPAIR_REVIEW": "repairing",
    "WAITING_REPAIR": "repairing",
    "REPAIR_RETRY": "repairing",
    "RUN_TASK_COMPLETE": "merging",
    "READY_FOR_INTEGRATION": "merging",
}
STEP_TEXT = {
    "QUEUED": "已建立，尚未派工",
    "DEVELOPER_RUNNING": "Developer 執行中",
    "PUBLISH": "開發完成，待發布與 EC2 測試",
    "RUN_REMOTE_TEST": "待 EC2 測試",
    "DISPATCH_REVIEW": "待派審查",
    "REVIEW_REDISPATCH": "重新派審查",
    "RECORD_REVIEW_RESULT": "審查中或待記錄結果",
    "REPAIR_REVIEW": "審查 FAIL，待修復",
    "WAITING_REPAIR": "修復執行中",
    "REPAIR_RETRY": "修復待重試",
    "RUN_TASK_COMPLETE": "審查 PASS，待收尾",
    "READY_FOR_INTEGRATION": "審查 PASS，待合併",
    "DEVELOPER_ATTENTION": "Developer 未成功，等 PM 處理",
    "NEEDS_ATTENTION": "EC2 結果需 PM 判斷",
    "WAITING_OWNER": "等 Owner 決定",
    "REVIEWER_ATTENTION": "Reviewer 回報阻塞",
    "REVIEW_OUTCOME_UNKNOWN": "審查結果不明",
    "REVIEW_UNUSABLE_STOPPED": "審查無法使用，已停止",
    "REVIEW_NO_CODE_FINDING": "審查 FAIL 但無程式發現",
    "DEVELOPER_START_FAILED": "修復啟動失敗",
    "REPAIR_OUTCOME_UNKNOWN": "修復結果不明",
    "PR_MERGED_NO_REVIEW": "PR 已合併但無審查",
    "REVIEW_CLAIMS_AMBIGUOUS": "同一版本有多筆審查紀錄",
    "REVIEW_CLAIM_STATE_UNKNOWN": "審查紀錄狀態不明",
    "REVIEW_CLAIM_REFUSED": "審查未完成或被拒",
    "REPAIR_CLAIM_NOT_LIVE": "修復紀錄未在進行",
    "REPAIR_TASK_RECORD_UNAVAILABLE": "修復任務紀錄讀不到",
    "RECORD_UNREADABLE": "紀錄無法判讀",
    "CI_FAILED": "審查 PASS，但 CI 失敗",
    UNKNOWN: "狀態不明",
}
# Codes ``task_step`` gives when the record alone cannot tell, although drive
# may well be moving the work (Owner 2026-12-03: 阻塞 shows only work that a
# person must act on). Such a card stays in its stage and shows why it waits,
# from store fields only; ``wait_reason`` returns None (阻塞) for a refusal.
WAIT_STEPS = {
    "REVIEW_OUTCOME_UNKNOWN": "reviewing",
    "REVIEW_CLAIMS_AMBIGUOUS": "reviewing",
    "REVIEW_CLAIM_REFUSED": "reviewing",
    "REPAIR_CLAIM_NOT_LIVE": "repairing",
    "REPAIR_OUTCOME_UNKNOWN": "repairing",
}
QUOTA_CODE = re.compile(r"QUOTA|RATE_LIMIT|USAGE_LIMIT")
RESET_AT = re.compile(r"resets?\s+([0-9][^·\n]{0,40})", re.I)
DONE_TEXT = {"MERGED": "已合併", "CLOSED": "已結案", "ABANDONED": "已放棄",
             "SPLIT": "已拆分，由子任務接手"}

REPAIR_OF = re.compile(r"\bREPAIR\s+(\d+)/\d+\s+of\s+([0-9a-f]{32})\b")
ISSUE_REF = re.compile(r"(?<![\w/#])#(\d{1,6})\b")
HEX32 = re.compile(r"[0-9a-f]{32}")
ROUTE = re.compile(r"[a-z][a-z0-9-]{0,40}")
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/#:+-]{0,80}")
CODE = re.compile(r"[A-Z][A-Z0-9_]{1,63}")
SESSION = re.compile(r"pm-([0-9a-f]{8})")
TITLE_MAX = 140
GOAL_MAX = 600
EVENTS_MAX = 60
D6_NAME = re.compile(r"[A-Za-z0-9._+-]{1,128}")
# An AI Debug worktree is named <the Task's worktree>-hd<N>-<7 hex of the head>
# and bound to a codex-high-debug-... or claude-high-debug-... agent.
DEBUG_D6 = re.compile(r"(.+)-hd[0-9]+-[0-9a-fA-F]{7}")
DEBUG_AGENT = re.compile(r"(codex|claude)-high-debug(?:-|$)")
# Who diagnoses while `task high-debug` runs but no Debug worktree is
# registered yet (#3650): the AI is not known until the worktree is bound.
DEBUG_STARTING = "AI Debug"


def _ts(value) -> float | None:
    """UTC seconds of a stored ``...Z`` time (fractions allowed), else None."""
    if type(value) is not str or not value.endswith("Z"):
        return None
    text = value[:-1]
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            continue
    return None


def _code(value) -> str:
    return value if type(value) is str and CODE.fullmatch(value) else UNKNOWN


def _text(value, limit: int) -> str:
    """Display text: screened by the monitor's SECRETISH rule, one line, bounded."""
    if type(value) is not str:
        return ""
    text = " ".join(monitor._state_redact(value).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _list(record: dict, key: str) -> list:
    value = record.get(key)
    if isinstance(value, dict):
        return [value]
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


# ---------------------------------------------------------------------------
# One Task record -> a small summary (no artifact, prompt or diff is kept)
# ---------------------------------------------------------------------------

def _finished(record: dict) -> tuple[str, float | None] | None:
    """(MERGED | CLOSED | ABANDONED | SPLIT, time) for a finished Task, else None.

    SPLIT: a ROOT whose lineage is PARKED after a D3 split; its own work
    stopped and its split children (their own cards) carry the work on."""
    merge = record.get("merge_attempt")
    published = record.get("published_pr")
    if isinstance(merge, dict) and merge.get("state") == "MERGED":
        return "MERGED", max(filter(None, (_ts(v) for k, v in merge.items() if k.endswith("_at"))),
                             default=None)
    if isinstance(published, dict):
        for event in reversed(_list(record, "completion_events")):
            if (event.get("source") == "GITHUB" and event.get("marker_type") == "merge"
                    and event.get("marker_status") == "MERGED"
                    and event.get("issue_number") == published.get("pr")):
                return "MERGED", _ts(event.get("received_at"))
    abandonment = record.get("abandonment")
    if isinstance(abandonment, dict):
        return "ABANDONED", _ts(abandonment.get("abandoned_at"))
    lineage = record.get("lineage")
    if isinstance(lineage, dict) and lineage.get("state") in ("CLOSED", "DROPPED"):
        return "CLOSED", _ts(lineage.get("closed_at")) or _ts(lineage.get("recorded_at"))
    if (isinstance(lineage, dict) and lineage.get("state") == "PARKED"
            and lineage.get("kind") == "root" and _split_children(record)):
        return "SPLIT", _ts(lineage.get("recorded_at"))
    return None


def _split_children(record: dict) -> list[str]:
    """Short IDs of a ROOT's split children, from its lineage record."""
    lineage = record.get("lineage") if isinstance(record.get("lineage"), dict) else {}
    splits = lineage.get("splits") if type(lineage.get("splits")) is list else []
    return [child[:8] for split in splits if isinstance(split, dict)
            for child in (split.get("children") if type(split.get("children")) is list else [])
            if type(child) is str and HEX32.fullmatch(child)]


LINEAGE_KINDS = ("root", "child", "replan")
# End states of a lineage (llmtool.repair_policy_lineage.TERMINAL_STATES) and
# the ones that notify the Owner (OWNER_NOTICE_STATES, #1502 D4). A test
# compares both with the program's own constants.
LINEAGE_END_STATES = ("CLOSED", "DROPPED", "STOPPED", "FAILED_FINAL")
OWNER_NOTICE_STATES = ("DROPPED", "STOPPED", "FAILED_FINAL")
REASON_MAX = 160


def _lineage_facts(record: dict) -> dict:
    """The lineage record of a Task as display facts (#3617 batch 3)."""
    lineage = record.get("lineage") if isinstance(record.get("lineage"), dict) else {}
    kind, owner = lineage.get("kind"), lineage.get("lineage_id")
    splits = lineage.get("splits") if type(lineage.get("splits")) is list else []
    return {
        "lineage_kind": kind if kind in LINEAGE_KINDS else "",
        "lineage_state": _code(lineage.get("state")) if lineage else "",
        "lineage_id": owner if type(owner) is str and HEX32.fullmatch(owner) else "",
        "lineage_at": _ts(lineage.get("recorded_at")),
        "lineage_reason": _text(lineage.get("reason"), REASON_MAX),
        "split_ids": [child for split in splits if isinstance(split, dict)
                      for child in (split.get("children")
                                    if type(split.get("children")) is list else [])
                      if type(child) is str and HEX32.fullmatch(child)],
    }


def _events(record: dict, member: str) -> list[tuple[float, str, str]]:
    """(time, kind, text) work log entries, built from codes and numbers only."""
    out: list[tuple[float, str, str]] = []

    def add(when, kind, text):
        t = _ts(when)
        if t is not None:
            out.append((t, kind, f"{member}{text}"))

    add(record.get("created_at"), "created", "任務建立")
    for entry in _list(record, "dispatch_audit"):
        worker = entry.get("worker_key") if type(entry.get("worker_key")) is str else UNKNOWN
        add(entry.get("at"), "dispatch",
            f"派工 {_code(entry.get('action'))} → {worker if ROUTE.fullmatch(worker) else UNKNOWN}"
            f"（{_code(entry.get('decision'))}）")
    developer = record.get("developer")
    if isinstance(developer, dict):
        add(developer.get("created_at"), "developer",
            f"Developer 開始（{_code(developer.get('state'))}）")
    for entry in _list(record, "start_failures"):
        add(entry.get("at"), "fail", f"啟動失敗 {_code(entry.get('code'))}")
    published = record.get("published_pr")
    if isinstance(published, dict) and type(published.get("pr")) is int:
        add(published.get("recorded_at"), "publish", f"發布 PR #{published['pr']}")
    for entry in _list(record, "remote_test_outcomes"):
        add(entry.get("at"), "test",
            f"EC2 {_code(entry.get('result'))}（{_code(entry.get('code'))}）")
    for entry in _list(record, "remote_test_receipts"):
        add(entry.get("ended_at"), "test", f"EC2 結果 {_code(entry.get('result'))}")
    for claim in _list(record, "review_dispatch_claim"):
        add(claim.get("claimed_at"), "review",
            f"派審查 v{claim.get('version') if type(claim.get('version')) is int else '?'}")
        result = claim.get("review_result")
        verdict = result.get("verdict") if isinstance(result, dict) else None
        if verdict is not None or claim.get("state") not in ("CLAIMED", "DISPATCHED"):
            add(claim.get("updated_at"), "verdict",
                f"審查 {_code(verdict) if verdict else _code(claim.get('state'))}")
    for claim in _list(record, "review_repair_claims"):
        attempt = claim.get("attempt") if type(claim.get("attempt")) is int else "?"
        add(claim.get("claimed_at"), "repair", f"派修復 第 {attempt} 次（{_code(claim.get('state'))}）")
    for event in _list(record, "completion_events"):
        source = _code(event.get("source"))
        outcome = event.get("outcome")
        add(event.get("received_at"), "event",
            f"回報 {source}" + (f" {_code(outcome)}" if outcome else ""))
    done = _finished(record)
    if done and done[1] is not None:
        text = DONE_TEXT[done[0]]
        if done[0] == "SPLIT":
            text += "：" + "、".join(_split_children(record))
        out.append((done[1], "done", f"{member}{text}"))
    return out


def _latest_verdict(record: dict) -> str:
    claims = [c for c in _list(record, "review_dispatch_claim")
              if isinstance(c.get("review_result"), dict)]
    if not claims:
        return ""
    claim = max(claims, key=lambda c: (c.get("version") if type(c.get("version")) is int else 0,
                                       c.get("updated_at") or ""))
    verdict = claim["review_result"].get("verdict")
    return verdict if type(verdict) is str and CODE.fullmatch(verdict) else ""


def _review_by(record: dict) -> tuple[str, int]:
    """(who reviewed, version) of the newest review claim, or ("", 0)."""
    claims = _list(record, "review_dispatch_claim")
    if not claims:
        return "", 0
    claim = max(claims, key=lambda c: (c.get("version") if type(c.get("version")) is int else 0,
                                       c.get("updated_at") or ""))
    account = claim.get("account")
    if type(account) is str and ROUTE.fullmatch(account):
        who = account
    elif claim.get("account_mode") == "CODEX_CLI":
        who = "codex"
    else:
        who = UNKNOWN
    version = claim.get("version")
    return who, version if type(version) is int and version > 0 else 0


# A review run may last 60 minutes at most; an older unfinished claim is a run
# that died without a record, not a Reviewer at work.
REVIEW_RUN_SECONDS = 3600


def _review_live(record: dict, head) -> tuple[str, int, float] | None:
    """(who, version, since) of the review running on the published head, or None.

    A claim is CLAIMED exactly while its Reviewer runs. Security and formal
    reviews are numbered apart (91, 92, ... and 1, 2, ...), so the one that
    runs is found by its state, never by the highest number."""
    live = [(_ts(c.get("claimed_at")), c) for c in _list(record, "review_dispatch_claim")
            if head and c.get("head_sha") == head and c.get("state") == "CLAIMED"
            and c.get("failure_reason") is None]
    live = [(since, c) for since, c in live if since is not None]
    if not live:
        return None
    since, claim = max(live, key=lambda item: item[0])
    return (*_review_by({"review_dispatch_claim": [claim]}), since)


def _review_now(record: dict, head) -> str:
    """State of the newest review claim on the published head: RUNNING, PASS,
    FIX (any other verdict), DONE (no verdict), REFUSED, UNKNOWN, or "" when none."""
    claims = [c for c in _list(record, "review_dispatch_claim")
              if head and c.get("head_sha") == head]
    if not claims:
        return ""
    claim = max(claims, key=lambda c: (c.get("version") if type(c.get("version")) is int else 0,
                                       c.get("updated_at") or ""))
    if claim.get("failure_reason") is not None:
        return "REFUSED"
    state = claim.get("state")
    if state == "UNKNOWN" and not claim.get("native_session_id"):
        return "NO_SESSION"
    if state in ("CLAIMED", "DISPATCHED"):
        return "RUNNING"
    if state == "COMPLETED":
        result = claim.get("review_result")
        verdict = result.get("verdict") if isinstance(result, dict) else None
        if verdict == "PASS":
            return "PASS"
        return "FIX" if type(verdict) is str and verdict else "DONE"
    return "UNKNOWN"


def _ec2_unsent(record: dict, head) -> str:
    """The code of the newest EC2 attempt when that attempt did not run
    (``UNAVAILABLE``: runner busy, unreachable, ...), else "". An attempt on
    another commit than the published head is not evidence."""
    newest, code = None, ""
    for entry in _list(record, "remote_test_outcomes"):
        at = _ts(entry.get("at"))
        if at is None or (newest is not None and at < newest):
            continue
        same_head = not head or entry.get("sha") == head
        newest = at
        code = _code(entry.get("code")) if entry.get("result") == "UNAVAILABLE" and same_head else ""
    for entry in _list(record, "remote_test_receipts"):
        at = _ts(entry.get("ended_at"))
        if at is not None and (newest is None or at >= newest):
            newest, code = at, ""
    return code


def wait_reason(step: str, lead: dict, running: str):
    """(column, text) for a card that waits on an automatic step, else None."""
    if step == "DEVELOPER_ATTENTION" and QUOTA_CODE.search(lead.get("dev_error") or ""):
        text = "等額度恢復" + (f"（{lead['reset']}）" if lead.get("reset") else "")
        return ("repairing" if lead.get("repair_of") else "developing"), text
    column = WAIT_STEPS.get(step)
    if column is None:
        return None
    review = lead.get("review_now") or ""
    if review == "REFUSED":
        return None
    if column == "reviewing":
        if review == "PASS":
            column, text = "merging", "審查 PASS，等 drive 收尾合併"
        elif review == "FIX":
            column, text = "repairing", "審查未通過，等 drive 下一步"
        else:
            text = {"RUNNING": "審查進行中", "DONE": "審查已完成，等 drive 記錄結果",
                    "NO_SESSION": "審查員沒有啟動（無 session，常見原因是審查員額度用完）",
                    "UNKNOWN": "審查結果待確認，等 drive 處理"}.get(review, "狀態待確認")
    else:
        text = "修復紀錄待接續" if step == "REPAIR_CLAIM_NOT_LIVE" else "修復結果待確認"
    if running:
        text += f"・{running} 執行中"
    return column, text


COMMAND_MAX = 160
COMMANDS_SHOWN = 30
PLACE_ALIAS = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,62}")
FORMAL_REVIEW_FILE = os.path.join("~", ".config", "llmtool", "formal-review.json")


def _run_place(developer: dict) -> str:
    """Where the Developer run went (developer.run_place, #3963): "" when not recorded.

    "MAC", "HOST <alias>" or "HOST #<position>"; never an address or a user name.
    """
    place = developer.get("run_place")
    if not isinstance(place, dict):
        return ""
    where = place.get("where")
    if where == "MAC":
        return "MAC"
    if where != "HOST":
        return ""
    alias, position = place.get("alias"), place.get("position")
    if type(alias) is str and PLACE_ALIAS.fullmatch(alias):
        return "HOST " + alias
    if type(position) is int and 1 <= position <= 1024:
        return f"HOST #{position}"
    return "HOST"


def _commands(developer: dict) -> tuple[list, int, int]:
    """The commands a remote Developer run started (developer.commands, #4139).

    (the last COMMANDS_SHOWN as {text, end}, how many in all, how many FAILED).
    The record holds no command output; the text is screened and bounded again.
    """
    items = developer.get("commands")
    if type(items) is not list:
        return [], 0, 0
    rows = [(c.get("command"), c.get("end")) for c in items if isinstance(c, dict)]
    shown = [{"text": _text(text, COMMAND_MAX) or UNKNOWN, "end": _code(end)}
             for text, end in rows[-COMMANDS_SHOWN:]]
    return shown, len(rows), sum(1 for _, end in rows if end == "FAILED")


def formal_review_mode(path: str = FORMAL_REVIEW_FILE) -> str:
    """"not_required" only for the exact user-level setting (#4139); else "required".

    The same strict reading llmtool applies: a file that is absent, unreadable
    or of any other shape or value keeps the formal PASS required.
    """
    try:
        with open(os.path.expanduser(path), "rb") as handle:
            doc = json.loads(handle.read(4096).decode("utf-8"))
    except (OSError, ValueError):
        return "required"
    if type(doc) is dict and doc == {"formal_review": "not_required"}:
        return "not_required"
    return "required"


def summarize(record: dict, step: str) -> dict:
    """The card facts of one Task record. ``step`` is its next-step code."""
    developer = record.get("developer") if isinstance(record.get("developer"), dict) else {}
    request = record.get("request") if type(record.get("request")) is str else ""
    assignment = record.get("pm_assignment") if isinstance(record.get("pm_assignment"), dict) else {}
    goal = assignment.get("goal") if type(assignment.get("goal")) is str else ""
    repair = REPAIR_OF.search(request)
    issue = ISSUE_REF.search(request) or ISSUE_REF.search(goal)
    published = record.get("published_pr") if isinstance(record.get("published_pr"), dict) else {}
    profile = developer.get("provider_profile")
    if profile is None:
        # Not dispatched yet: the route the PM recorded in its assignment.
        profile = assignment.get("route")
    route = profile if type(profile) is str and ROUTE.fullmatch(profile) else ""
    model = developer.get("model")
    completion = record.get("completion") if isinstance(record.get("completion"), dict) else {}
    evidence = completion.get("evidence") if isinstance(completion.get("evidence"), dict) else {}
    common = evidence.get("common_dir")
    project = (os.path.basename(os.path.dirname(common.rstrip("/")))
               if type(common) is str and common.endswith(".git") else "")
    session = SESSION.match(record.get("pm_session_id") or "") if type(
        record.get("pm_session_id")) is str else None
    execution = developer.get("execution") if isinstance(developer.get("execution"), dict) else {}
    elapsed = execution.get("elapsed_ms")
    events = _events(record, "")
    times = [e[0] for e in events]
    done = _finished(record)
    reported = developer.get("reported") if isinstance(developer.get("reported"), dict) else {}
    reset = RESET_AT.search(reported.get("summary") or "") if type(
        reported.get("summary")) is str else None
    commands, commands_total, commands_failed = _commands(developer)
    return {
        "id": record.get("task_id") if HEX32.fullmatch(str(record.get("task_id"))) else "",
        "created": _ts(record.get("created_at")),
        "last": max(times) if times else None,
        # Work activity only: finishing a Task (merge, close, abandon) is not.
        "active_last": max((e[0] for e in events if e[1] != "done"), default=None),
        "step": step,
        "dev_state": _code(developer.get("state")) if developer else "",
        "title": _text(request, TITLE_MAX),
        "goal": _text(goal, GOAL_MAX),
        "issue": int(issue.group(1)) if issue else None,
        "pr": published.get("pr") if type(published.get("pr")) is int else None,
        "route": route,
        "model": model if type(model) is str and MODEL.fullmatch(model) else "",
        "place": _run_place(developer),
        "commands": commands,
        "commands_total": commands_total,
        "commands_failed": commands_failed,
        "repair_of": repair.group(2) if repair else "",
        "repair_no": int(repair.group(1)) if repair else 0,
        "repair_ids": [c.get("repair_task_id") for c in _list(record, "review_repair_claims")
                       if type(c.get("repair_task_id")) is str
                       and HEX32.fullmatch(c["repair_task_id"])],
        "continues": record.get("continues") if type(record.get("continues")) is str
        and HEX32.fullmatch(record["continues"]) else "",
        "project": project,
        "line": session.group(1) if session else "",
        "elapsed_ms": elapsed if type(elapsed) is int and elapsed >= 0 else 0,
        "verdict": _latest_verdict(record),
        "finished": done[0] if done else "",
        "finished_at": done[1] if done else None,
        "events": events,
        "dev_error": _code(developer.get("error_code")) if developer.get("error_code") else "",
        "reset": _text(reset.group(1).strip(), 40) if reset else "",
        "review_now": _review_now(record, published.get("head_sha")),
        "review_live": _review_live(record, published.get("head_sha")),
        "ec2_unsent": _ec2_unsent(record, published.get("head_sha")),
        "ec2_last": _ec2_last(record, getattr(monitor._checkout_llmtool_module(
            "selfdev_test_backend", "attempt_backend"), "attempt_backend", None)),
        "review_by": _review_by(record)[0],
        "review_version": _review_by(record)[1],
        "debugs": len(_list(record, "high_debug")),
        # AI Debug (#3617): whether a recorded Debug confirmed the cause, and
        # the names of the Debug worktrees this Task already has a result for.
        "rca": any(d.get("status") == "RCA_CONFIRMED" for d in _list(record, "high_debug")),
        "debug_d6": [d["d6"] for d in _list(record, "high_debug")
                     if type(d.get("d6")) is str and D6_NAME.fullmatch(d["d6"])],
        **_lineage_facts(record),
        "executor": completion.get("executor_task_id")
        if type(completion.get("executor_task_id")) is str else "",
    }


# ---------------------------------------------------------------------------
# Store scan with a per-file memo (only changed records are read again)
# ---------------------------------------------------------------------------

def _load_step_reader():
    """llmtool.idle_route_reminder from this checkout, or None (cards then show UNKNOWN)."""
    module = monitor._checkout_llmtool_module("idle_route_reminder", "task_step")
    return module


class TaskScan:
    """Summaries of the Task records modified within ``window`` seconds.

    A record is read again only when its file changed or a repair Task it names
    changed. Reads are bounded and read-only; nothing is written.
    """

    def __init__(self, directory: str = TASKS_DIR, window: float = 7 * 86400,
                 step_reader=None):
        self.directory = directory
        self.window = window
        self.step_reader = step_reader
        self.memo: dict[str, tuple] = {}   # task id -> (file key, summary)
        self.steps: dict[str, tuple] = {}  # task id -> (file key, child keys, step)
        self.problem = ""
        # TaskStore replaces a record atomically, so any write changes the
        # directory's mtime; an unchanged directory needs no per-file stat.
        self.stamp = None
        self.stamp_at = 0.0
        self.seen: dict[str, dict] = {}
        self.full_every = 60.0
        # time.monotonic() after which step() starts no new next-step work in
        # this rebuild (None: no limit), and how many steps it put off since.
        self.deadline = None
        self.deferred = 0
        self.clock = time.monotonic

    @staticmethod
    def _key(st) -> tuple:
        return (st.st_ino, st.st_size, st.st_mtime_ns)

    def _read(self, task_id: str):
        with open(os.path.join(self.directory, task_id + ".json"), "rb") as handle:
            return json.loads(handle.read(64 << 20))

    def _step(self, record: dict, child_keys: dict) -> str:
        reader = self.step_reader
        if reader is None:
            return UNKNOWN
        developer = record.get("developer")
        if developer is None:
            return "QUEUED"
        if not isinstance(developer, dict):
            return UNKNOWN

        def read_child(task_id):
            if type(task_id) is not str or not HEX32.fullmatch(task_id):
                raise ValueError("repair Task ID is not readable")
            try:
                child_keys[task_id] = self._key(
                    os.stat(os.path.join(self.directory, task_id + ".json")))
            except OSError:
                child_keys[task_id] = None
            return self._read(task_id)

        try:
            step = reader.task_step(record, read_child)
        except Exception:
            return UNKNOWN
        return step if type(step) is str and CODE.fullmatch(step) else UNKNOWN

    def _children_same(self, keys: dict) -> bool:
        for task_id, key in keys.items():
            try:
                now = self._key(os.stat(os.path.join(self.directory, task_id + ".json")))
            except OSError:
                now = None
            if now != key:
                return False
        return True

    def changed(self, now: float) -> bool:
        """Whether the store may have changed since the last scan."""
        try:
            st = os.stat(self.directory)
        except OSError:
            return True
        return ((st.st_ino, st.st_mtime_ns) != self.stamp
                or now - self.stamp_at >= self.full_every)

    def scan(self, now: float) -> dict[str, dict]:
        if not self.changed(now):
            return self.seen
        try:
            dir_st = os.stat(self.directory)
            names = os.listdir(self.directory)
        except OSError as exc:
            self.stamp = None
            self.problem = f"TASK_STORE_UNREADABLE ({type(exc).__name__})"
            return {}
        self.problem = ""
        seen: dict[str, dict] = {}
        kept: dict[str, tuple] = {}
        for name in names:
            if name.startswith(".") or not name.endswith(".json"):
                continue
            task_id = name[:-5]
            if not HEX32.fullmatch(task_id):
                continue
            try:
                st = os.stat(os.path.join(self.directory, name))
            except OSError:
                continue
            if now - st.st_mtime > self.window:
                continue
            key = self._key(st)
            cached = self.memo.get(task_id)
            if cached is not None and cached[0] == key:
                kept[task_id] = cached
                seen[task_id] = cached[1]
                continue
            try:
                record = self._read(task_id)
                if not isinstance(record, dict):
                    raise ValueError("record is not an object")
                summary = summarize(record, "")
                summary["id"] = task_id
            except Exception:
                summary = {"id": task_id, "unreadable": True, "step": "RECORD_UNREADABLE",
                           "last": st.st_mtime, "events": []}
            kept[task_id] = (key, summary)
            seen[task_id] = summary
        self.memo = kept
        self.steps = {k: v for k, v in self.steps.items() if k in kept}
        self.stamp, self.stamp_at, self.seen = (dir_st.st_ino, dir_st.st_mtime_ns), now, seen
        return seen

    def step(self, task_id: str) -> str:
        """The next-step code of one unfinished Task, read again only when it or
        a repair Task it names changed."""
        path = os.path.join(self.directory, task_id + ".json")
        try:
            key = self._key(os.stat(path))
        except OSError:
            return "RECORD_UNREADABLE"
        cached = self.steps.get(task_id)
        if cached is not None and cached[0] == key and self._children_same(cached[1]):
            return cached[2]
        if self.deadline is not None and self.clock() >= self.deadline:
            # Out of time for this rebuild: the step read before the record
            # changed stands in until a later rebuild works the new one out.
            self.deferred += 1
            return cached[2] if cached is not None else STEP_PENDING
        child_keys: dict = {}
        try:
            record = self._read(task_id)
            step = (self._step(record, child_keys) if isinstance(record, dict)
                    else "RECORD_UNREADABLE")
        except Exception:
            step = "RECORD_UNREADABLE"
        self.steps[task_id] = (key, child_keys, step)
        return step


# ---------------------------------------------------------------------------
# Summaries -> cards
# ---------------------------------------------------------------------------

def _root_of(task_id: str, parent: dict[str, str]) -> str:
    seen = set()
    while task_id in parent and task_id not in seen:
        seen.add(task_id)
        task_id = parent[task_id]
    return task_id


def debug_runs(details, recorded, now: float) -> dict[str, dict]:
    """{worktree name of the examined Task: {"by", "since"}} for AI Debug runs
    that look open: a Debug worktree the registry still holds as ACTIVE (the
    monitor's reader admits only locked, not removed records), bound to a
    Debug agent, verified within the monitor's D6 window, and with no result
    recorded on any Task yet. ``details`` is monitor.registry_details();
    ``recorded`` is every Debug worktree name a Task record already names.
    A run that died without a record shows until its window ends: the page
    says the result is not recorded yet, not that a process is running."""
    out: dict[str, dict] = {}
    for name, detail in (details or {}).items():
        found = DEBUG_D6.fullmatch(name) if type(name) is str else None
        if not found or name in recorded or type(detail) is not tuple or len(detail) < 3:
            continue
        agent = DEBUG_AGENT.match(detail[1]) if type(detail[1]) is str else None
        since = detail[2] if type(detail[2]) in (int, float) else 0
        if detail[0] != "ACTIVE" or not agent or not 0 <= now - since < monitor.D6_WINDOW:
            continue
        run = out.get(found.group(1))
        if run is None or since > run["since"]:
            out[found.group(1)] = {"by": agent.group(1), "since": since}
    return out


def build_cards(summaries: dict[str, dict], live: dict[str, str], now: float, *,
                active_hours: float = 12.0, done_hours: float = 24.0,
                step_of=None, closed_prs=None, debugging=None,
                debug_live=None, merged_prs=None) -> tuple[list, dict]:
    """(cards, counts). ``live`` maps Task ID (or 8-char prefix) to what runs it now;
    ``step_of(task_id)`` gives the next-step code of an unfinished lead Task (by
    default the summary's own ``step``). It is called only for cards shown."""
    if step_of is None:
        def step_of(task_id):
            return summaries[task_id].get("step") or UNKNOWN
    parent: dict[str, str] = {}
    repair_ids: set[str] = set()
    for task_id, s in summaries.items():
        if s.get("unreadable"):
            continue
        for child in s.get("repair_ids", ()):
            if child != task_id:
                parent.setdefault(child, task_id)
                repair_ids.add(child)
        if s.get("repair_of") and s["repair_of"] != task_id:
            parent.setdefault(task_id, s["repair_of"])
            repair_ids.add(task_id)
        if s.get("continues") and s["continues"] != task_id:
            parent.setdefault(task_id, s["continues"])
    groups: dict[str, list[str]] = {}
    for task_id in summaries:
        groups.setdefault(_root_of(task_id, parent), []).append(task_id)

    def live_of(task_id):
        return live.get(task_id) or live.get(task_id[:8]) or ""

    cards, hidden_old, ended, stale_queued = [], 0, 0, 0
    for root, members in groups.items():
        rows = [summaries[m] for m in members if m in summaries]
        readable = [r for r in rows if not r.get("unreadable")]
        repairs = [r for r in readable if r["id"] in repair_ids]
        repair_set = {r["id"] for r in repairs}
        leads = [r for r in readable if r["id"] not in repair_set] or readable or rows
        # Advisor 2026-12-03: the lead is the Task on the open PR. A newer Task
        # whose PR GitHub shows closed does not lead while another one can.
        if closed_prs:
            leads = [r for r in leads if r.get("pr") not in closed_prs] or leads
        lead = max(leads, key=lambda r: (r.get("created") or 0, r["id"]))
        # The lineage record sits on the ROOT: once it ends the work (split
        # or closed), the whole item follows it, whatever its newest Task.
        root_lineage = summaries.get(root) if root in members else None
        if (root_lineage and not root_lineage.get("unreadable")
                and root_lineage.get("finished") in ("SPLIT", "CLOSED")):
            lead = root_lineage
        # Owner 2026-12-10: a PR the independent line merged has no merge record
        # in its Task, so its ended Task stayed in 審查中. GitHub says it is merged;
        # a Task whose lineage is still open keeps its own next step.
        if (not lead.get("unreadable") and not lead.get("finished")
                and lead.get("pr") in (merged_prs or {})
                and lead.get("lineage_state") in LINEAGE_END_STATES):
            lead = dict(lead, finished="MERGED", finished_at=merged_prs[lead["pr"]])
        last = max((r.get("last") or 0 for r in rows), default=0) or None
        running = [live_of(r["id"]) for r in rows if live_of(r["id"])]
        wait = ""
        review_by, review_version = lead.get("review_by") or "", lead.get("review_version") or 0
        if lead.get("unreadable"):
            column, step = BLOCKED, "RECORD_UNREADABLE"
        elif lead.get("finished"):
            column, step = "done", lead["finished"]
            if not running and now - (lead.get("finished_at") or last or 0) > done_hours * 3600:
                hidden_old += 1
                continue
            if step != "MERGED":
                # Owner 2026-12-03: 已完成 shows only work merged to main.
                # Closed, abandoned or split work is counted, not drawn.
                ended += 1
                continue
        else:
            # Unfinished work is shown when it had real work recently. Another
            # Task of the item being closed or abandoned does not count, so a
            # clean-up of old work does not flash its card into 阻塞 first.
            active = max((r.get("active_last", r.get("last")) or 0 for r in rows),
                         default=0) or None
            if (not running and not (debug_live and any(r["id"] in debug_live for r in rows))
                    and (active is None or now - active > active_hours * 3600)):
                hidden_old += 1
                continue
            step = step_of(lead["id"])
            if step == STEP_PENDING:
                continue    # shown once a later rebuild works its next step out
            if (step == "DEVELOPER_RUNNING" and not running
                    and lead.get("lineage_state") in LINEAGE_END_STATES):
                # Owner 2026-12-14: work the PM ended while its record still
                # said the Developer was being started stayed in 開發中 with no
                # process behind it. Ended work is counted, not drawn.
                ended += 1
                continue
            if step == "QUEUED" and live_of(lead["id"]) == "developer":
                # The Developer process is running before its record is written.
                column, step = "developing", "DEVELOPER_RUNNING"
            elif step == "QUEUED":
                if (not running and lead.get("created")
                        and now - lead["created"] > STALE_QUEUED_SECONDS):
                    stale_queued += 1
                    continue
                column = "queued"
            else:
                column = STEP_COLUMN.get(step, BLOCKED)
            wait = ""
            if column == BLOCKED:
                found = wait_reason(step, lead, live_of(lead["id"]))
                if found:
                    column, wait = found
            # A repair Task that is running moves the work item to 修復中.
            if any(live_of(r["id"]) or r.get("dev_state") in ("DEVELOPER_PENDING",
                                                              "DEVELOPER_DISPATCHING")
                   for r in repairs if not r.get("finished")) and column in (
                    "testing", "repairing", BLOCKED):
                column, step, wait = "repairing", "WAITING_REPAIR", ""
            # A repair Task stopped by its AI quota waits for the reset.
            pending = [r for r in repairs if not r.get("finished")]
            newest = max(pending, key=lambda r: (r.get("created") or 0, r["id"])) if pending else None
            if newest and QUOTA_CODE.search(newest.get("dev_error") or ""):
                column, wait = "repairing", "修復等額度恢復" + (
                    f"（{newest['reset']}）" if newest.get("reset") else "")
            # Owner 2026-12-10: a Reviewer at work is always shown at work. The
            # next step alone misses it: it passes over a security review, and
            # beside that review's PASS a running formal one read as finished.
            reviewing = lead.get("review_live")
            if reviewing and 0 <= now - reviewing[2] <= REVIEW_RUN_SECONDS:
                review_by, review_version = reviewing[:2]
                column, wait = "reviewing", "審查進行中"
                if live_of(lead["id"]):
                    wait += f"・{live_of(lead['id'])} 執行中"
        root_row = summaries.get(root, lead)
        # Only a creation time that was read counts: with none, the start is
        # not known and the page shows unknown, not a work time of 0 (#3447).
        start = min((r["created"] for r in readable if r.get("created")), default=None)
        end = lead.get("finished_at") if column == "done" else None
        events = sorted((e for r in rows for e in (
            [(t, k, ("修復 " if r["id"] in repair_set else "") + x) for t, k, x in r.get("events", ())]
        )), key=lambda e: e[0])[-EVENTS_MAX:]
        debug = max((debugging[r["executor"]] for r in readable
                     if debugging and r.get("executor") in debugging),
                    key=lambda run: run["since"], default=None)
        if debug is None and debug_live:
            # #3650: `task high-debug` runs for this work, and its Debug
            # worktree is not registered yet (the first minutes of a Debug),
            # so which AI diagnoses is not known yet.
            started = [debug_live[r["id"]] for r in rows if r["id"] in debug_live]
            if started:
                known = [since for since in started if since is not None]
                debug = {"by": DEBUG_STARTING, "since": min(known) if known else None}
        title = root_row.get("title") or lead.get("title") or ""
        if REPAIR_OF.search(title or ""):
            title = lead.get("title") or title
        cards.append({
            "id": root,
            "short": lead["id"][:8] if lead.get("id") else root[:8],
            "root": root,
            "lead": lead.get("id") or root,
            "column": column,
            "step": step,
            "step_text": wait or STEP_TEXT.get(step, DONE_TEXT.get(step, STEP_TEXT[UNKNOWN])),
            "wait": wait,
            "blocked": column == BLOCKED,
            "title": title or UNKNOWN,
            "goal": root_row.get("goal") or lead.get("goal") or "",
            "issue": lead.get("issue") or root_row.get("issue"),
            "pr": lead.get("pr") or root_row.get("pr"),
            "route": lead.get("route") or UNKNOWN,
            "model": lead.get("model") or UNKNOWN,
            # Where the newest run went and what it ran there (#3963, #4139).
            "place": lead.get("place") or "",
            "commands": lead.get("commands") or [],
            "commands_total": lead.get("commands_total") or 0,
            "commands_failed": lead.get("commands_failed") or 0,
            "quota": wait.startswith(("等額度恢復", "修復等額度恢復")),
            "ec2_unsent": lead.get("ec2_unsent") or "",
            "review_by": review_by,
            "review_version": review_version,
            "debugs": sum(r.get("debugs") or 0 for r in readable),
            # An AI Debug whose worktree is open and whose result is not
            # recorded yet: who runs it ("" when none) and since when.
            "debug_now": debug["by"] if debug and column != "done" else "",
            "debug_since": debug["since"] if debug and column != "done" else None,
            "rca": any(r.get("rca") for r in readable),
            "repairs": max(len(repairs), max((r.get("repair_no") or 0 for r in repairs), default=0)),
            "verdict": lead.get("verdict") or "",
            "project": lead.get("project") or root_row.get("project") or UNKNOWN,
            "line": lead.get("line") or UNKNOWN,
            "started": start,
            "work_seconds": (max(0, (end or now) - start) if start else None),
            "dev_seconds": sum(r.get("elapsed_ms") or 0 for r in readable) // 1000,
            "last": last,
            "waiting_seconds": (max(0, now - last) if last else None),
            "running": running[0] if running else "",
            "tasks": len(rows),
            "events": [{"at": t, "kind": k, "text": x} for t, k, x in events],
        })
    order = {key: i for i, (key, _) in enumerate(COLUMNS)}
    order[BLOCKED] = -2
    order[EXTERNAL] = -1
    cards.sort(key=lambda c: (order.get(c["column"], 99), -(c["last"] or 0)))
    counts = {key: 0 for key, _ in COLUMNS}
    counts[BLOCKED] = 0
    counts[EXTERNAL] = 0
    for card in cards:
        counts[card["column"]] = counts.get(card["column"], 0) + 1
    counts["hidden_old"] = hidden_old
    counts["ended"] = ended
    counts["stale_queued"] = stale_queued
    # A queued Task whose Issue another unfinished card already carries is
    # most likely a duplicate; it stays, but says so.
    working = {card["issue"] for card in cards
               if card["issue"] and card["column"] not in ("queued", "done")}
    for card in cards:
        if card["column"] == "queued" and card["issue"] in working:
            card["duplicate"] = True
            card["step_text"] = "未派工；同一 Issue 已有其他任務在進行（可能重複）"
    return cards, counts


ITEMS_SHOWN = 30


def _item(room: str, key: str, ref: str, title: str, text: str, since, state: str) -> dict:
    return {"room": room, "id": key, "ref": ref, "title": title, "text": text,
            "since": since, "state": state}


def _work_ref(summary: dict) -> str:
    if summary.get("pr"):
        return f"PR #{summary['pr']}"
    if summary.get("issue"):
        return f"#{summary['issue']}"
    return (summary.get("id") or "")[:8] or UNKNOWN


def lineage_items(summaries: dict[str, dict], now: float, done_hours: float = 24.0,
                  active_hours: float = 12.0, seen: float = 0.0) -> tuple[list, list]:
    """(consult, notices) from the Tasks' lineage records, newest first.

    consult: a ROOT that was split (lineage PARKED with children) while at
    least one child or REPLAN Task of that lineage read here has not ended
    (not merged, closed or abandoned, lineage not in an end state) and, like
    a card, had real work within ``active_hours``.
    notices: a Task whose lineage ended in a state that notifies the Owner
    (D4: work that did not end successfully), within ``done_hours`` and newer
    than ``seen``, the time the Owner last cleared the notices on the page."""
    readable = [s for s in summaries.values() if not s.get("unreadable")]
    members: dict[str, list] = {}
    for s in readable:
        if s.get("lineage_kind") in ("child", "replan") and s.get("lineage_id"):
            members.setdefault(s["lineage_id"], []).append(s)
    consult, notices = [], []
    for s in readable:
        state = s.get("lineage_state") or ""
        if (s.get("lineage_kind") == "root" and state == "PARKED" and s.get("split_ids")):
            rows = members.get(s["id"], [])
            going = [r for r in rows if not r.get("finished")
                     and r.get("lineage_state") not in LINEAGE_END_STATES]
            if any(now - (r.get("active_last") or r.get("last") or 0) <= active_hours * 3600
                   for r in going):
                consult.append(_item(
                    "consult", s["id"], _work_ref(s), s.get("title") or UNKNOWN,
                    f"已拆成 {len(s['split_ids'])} 張子單，{len(going)} 張還沒結束", s.get("lineage_at"),
                    state))
        elif state in OWNER_NOTICE_STATES:
            at = s.get("lineage_at")
            if at is not None and at > seen and 0 <= now - at <= done_hours * 3600:
                notices.append(_item(
                    "notice", s["id"], _work_ref(s), s.get("title") or UNKNOWN,
                    f"沒有成功結束（{state}）" + (f"：{s['lineage_reason']}" if s.get("lineage_reason") else ""),
                    at, state))
    for rows in (consult, notices):
        rows.sort(key=lambda item: -(item["since"] or 0))
    return consult[:ITEMS_SHOWN], notices[:ITEMS_SHOWN]


# The independent development line works in owner worktrees on owner/...
# branches (AGENTS.md "Independent development line"; the independent-line
# skill's "Prepare the worktree"). Its PRs are the only record of that work.
OWNER_BRANCH = "owner/"
OWNER_PRS_QUERY = """
query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) {
    open: pullRequests(states: OPEN, first: 100, orderBy: {field: UPDATED_AT, direction: DESC}) {
      nodes { number title createdAt headRefName isCrossRepository }
    }
    merged: pullRequests(states: MERGED, first: 30, orderBy: {field: UPDATED_AT, direction: DESC}) {
      nodes { number title mergedAt headRefName isCrossRepository }
    }
  }
}
""".strip()


def owner_prs(payload) -> list:
    """PRs of the independent line (same-repository head on an owner/ branch)
    from one OWNER_PRS_QUERY answer, as office items: open ones, then merged
    ones, newest first. Raises ValueError on any other shape."""
    if type(payload) is not dict or payload.get("errors"):
        raise ValueError("GraphQL answer")
    data = payload.get("data")
    repository = data.get("repository") if type(data) is dict else None
    if type(repository) is not dict:
        raise ValueError("GraphQL repository")
    items = []
    for alias, state, when, text in (("open", "OPEN", "createdAt", "獨立開發線的 PR，開著"),
                                     ("merged", "MERGED", "mergedAt", "獨立開發線的 PR，已合併")):
        block = repository.get(alias)
        nodes = block.get("nodes") if type(block) is dict else None
        if type(nodes) is not list:
            raise ValueError("GraphQL pull requests")
        rows = []
        for node in nodes:
            if (type(node) is not dict or type(node.get("number")) is not int
                    or node.get("isCrossRepository") is not False
                    or type(node.get("headRefName")) is not str
                    or not node["headRefName"].startswith(OWNER_BRANCH)):
                continue
            rows.append(_item("advisor", f"pr-{node['number']}", f"PR #{node['number']}",
                              _text(node.get("title"), ISSUE_TITLE_MAX), text,
                              _ts(node.get(when)), state))
        rows.sort(key=lambda item: -(item["since"] or 0))
        items.extend(rows[:ITEMS_SHOWN])
    return items


def advisor_items(items, now: float, done_hours: float = 24.0):
    """The independent line's PRs for the page: every open one and the ones
    merged within ``done_hours``. None (not read) stays None."""
    if items is None:
        return None
    return [item for item in items if item.get("state") == "OPEN" or (
        item.get("since") is not None and 0 <= now - item["since"] <= done_hours * 3600)]


def live_tasks(processes) -> dict[str, str]:
    """Task ID (or its 8-char prefix) -> the kind of live llmtool process running it."""
    live: dict[str, str] = {}
    for proc in processes:
        if getattr(proc, "drive_task", ""):
            live.setdefault(proc.drive_task, "drive")
        run = getattr(proc, "llmtool_run", ())
        if run and run[1]:
            live[run[1]] = "developer"
        job = getattr(proc, "job", ())
        if job and len(job) > 1 and job[1]:
            live[job[1]] = "ec2"
    # An EC2 test started by `task drive` or `task advance` has no
    # `task remote-test` process: the only sign is the ssh the llmtool process
    # starts, whose command names the commit but not the Task. Its Task is the
    # one its nearest llmtool ancestor runs (Owner 2026-12-07: the EC2 robot
    # never showed work).
    by_pid = {getattr(proc, "pid", None): proc for proc in processes}
    for proc in processes:
        job = getattr(proc, "job", ())
        if not job or len(job) < 2 or job[0] != "ssh" or job[1]:
            continue
        parent = by_pid.get(getattr(proc, "ppid", None))
        for _ in range(8):
            if parent is None:
                break
            run, above = getattr(parent, "llmtool_run", ()), getattr(parent, "job", ())
            task = (getattr(parent, "drive_task", "") or (run[1] if run and len(run) > 1 else "")
                    or (above[1] if above and len(above) > 1 else ""))
            if task:
                live[task] = "ec2"
                break
            parent = by_pid.get(getattr(parent, "ppid", None))
    return live


def debug_tasks(processes, now: float) -> dict[str, float | None]:
    """{Task ID: start time or None} of the `llmtool task high-debug` commands
    that run now (#3650). The registry shows a Debug only once its worktree is
    built and bound, minutes after the command starts; the process shows it
    from the start. A zombie is not a run."""
    found: dict[str, float | None] = {}
    for proc in processes or ():
        task = getattr(proc, "debug_task", "")
        if type(task) is not str or not task or "zombie" in str(getattr(proc, "role", "")):
            continue
        ran = monitor._elapsed_seconds(getattr(proc, "elapsed", ""))
        since = now - ran if type(ran) in (int, float) and ran >= 0 else None
        held = found.get(task)
        found[task] = since if held is None else held if since is None else min(held, since)
    return found


# ---------------------------------------------------------------------------
# The PM: which session owns the work, and whether its CLI is running
# ---------------------------------------------------------------------------

LINE = re.compile(r"[0-9a-f]{8}")
CLI_STATE = {"busy": "busy", "idle": "idle", "waiting": "waiting"}


def running_clis(processes) -> dict[str, str] | None:
    """{first 8 hex of a session id: status word} of running Claude CLIs, from
    each CLI's own registry entry (the monitor's reader). None: no registry
    could be read, so nothing is said about any session."""
    found = monitor._claude_registered(monitor.claude_sessions(), processes)
    if found is None:
        return None
    out = {}
    for sid, entry in monitor._live_by_session(found).items():
        if type(sid) is str and LINE.fullmatch(sid[:8]):
            status = entry.get("status")
            out[sid[:8]] = status if type(status) is str and status in CLI_STATE else "running"
    return out


def host_status() -> dict:
    """This Mac for the office wall: 1-minute load average, CPU count and how
    full the home volume is (the monitor's own disk formula). A value that
    cannot be read is None, never a guess."""
    out = {"load": None, "cores": os.cpu_count(), "disk": None, "free_gb": None}
    try:
        out["load"] = round(os.getloadavg()[0], 2)
    except (OSError, AttributeError):
        pass
    try:
        blocks, free_blocks, available_blocks, block_size = monitor._disk_volume_stats(
            os.path.expanduser("~"))
        used = (blocks - free_blocks) * block_size
        available = available_blocks * block_size
        if used + available > 0:
            out["disk"] = max(0, min(100, math.ceil(used * 100 / (used + available))))
            out["free_gb"] = round(available / (1024 ** 3), 1)
    except Exception:
        pass
    return out


# ---------------------------------------------------------------------------
# Who cannot work now (Owner 2026-12-09): an AI that may not or cannot take
# work, and a test machine out of service, are drawn half transparent on the
# home page, the office and the board. Only recorded facts count; anything
# unreadable leaves the figure as it is and says so under problems.
# ---------------------------------------------------------------------------

# worker-dispatch.json keys of the figures the pages draw.
SERVICE_AI = ("claude-developer", "agy", "opencode-developer", "gw-agent",
              "codex-developer", "codex-reviewer", "claude-reviewer")
# An EC2 run that could not reach the runner (task_advance._UNREACHABLE_OUTCOME_CODES).
EC2_UNREACHABLE = frozenset(("SSH_UNAVAILABLE", "SSH_FAILED"))
CI_WORKFLOWS = (("linux", ".github/workflows/llmtool-linux-ci.yml"),
                ("mac", ".github/workflows/llmtool-mac-ci.yml"))
CI_SWITCH = "HOSTED_CI_ENABLED"
GW_HELD_SAY = {
    "WORKER_GW_AGENT_UNAVAILABLE": ("down", "連不上，已暫停"),
    "WORKER_GW_AGENT_RATE_LIMITED": ("down", "被限流，暫停中"),
    "WORKER_GW_AGENT_MODEL_PAUSED": ("down", "連續失敗，已暫停"),
    "WORKER_GW_AGENT_SECURITY_HOLD": ("paused", "安全暫停"),
    "WORKER_GW_AGENT_HOLD_UNRECORDED": ("down", "失敗後暫停中"),
}
BACKEND_SAY = {
    "github-hosted": "沒在用：測試改走 GitHub",
    "ci": "沒在用：測試改走 GitHub",
    "local": "沒在用：測試改走本機",
}


def _service(kind: str, key: str, why: str, text: str, until=None) -> dict:
    return {"kind": kind, "key": key, "why": why, "text": text,
            "until": until if type(until) is str else None}


def dispatch_switches(raw) -> dict | None:
    """{worker key: dispatch value} from worker-dispatch.json bytes, or None
    when the file is missing or not a valid version-1 policy."""
    if not raw:
        return None
    try:
        doc = json.loads(raw, object_pairs_hook=monitor._unique_keys)
    except (ValueError, RecursionError, UnicodeError):
        return None
    workers = doc.get("workers") if type(doc) is dict else None
    if type(doc.get("schema_version") if type(doc) is dict else None) is not int \
            or doc["schema_version"] != 1 or type(workers) is not dict:
        return None
    return {key: item["dispatch"] for key, item in workers.items()
            if type(item) is dict and item.get("dispatch") in monitor.DISPATCH_VALUES}


class _ObservationView:
    """A store stand-in that answers llmtool's availability readers from one read."""

    def __init__(self, view):
        self.view = view

    def get_worker_observations(self):
        return self.view


def ai_service(switches: dict | None, view, modules: dict) -> list:
    """The AIs that cannot take work, each with why: ``paused`` (the Owner's
    switch is PAUSED, or a security hold), ``down`` (the route paused itself
    after failures, or the home LLM gateway is held) or ``quota`` (a fresh
    quota FAIL; ``until`` is its recorded end). The availability rules are
    llmtool's own readers (``modules``), never a copy of them."""
    out = []
    store = _ObservationView(view) if view is not None else None
    avail, quota = modules.get("availability"), modules.get("quota")
    for key in SERVICE_AI:
        if switches is not None and switches.get(key) == "PAUSED":
            out.append(_service("ai", key, "paused", "已停止派工"))
            continue
        if store is None:
            continue
        try:
            if avail is not None and avail.route_pause_code(store, key):
                out.append(_service("ai", key, "down", "連續失敗，已暫停"))
                continue
            if avail is not None and key == "gw-agent":
                held = GW_HELD_SAY.get(avail.gw_agent_refusal(store))
                if held:
                    out.append(_service("ai", key, held[0], held[1]))
                    continue
            until = quota.quota_hold_until(store, key) if quota is not None else None
        except Exception:
            continue
        if until:
            out.append(_service("ai", key, "quota", "額度用完", until))
    return out


def machine_service(backend, ec2_last, workflows, ci_switch) -> list:
    """The test machines out of service. EC2: the test backend is set to
    something else, or its newest recorded run could not reach it (``ec2_last``
    is (time, code) of the newest EC2 attempt, code "" when it ran). Linux and
    Mac CI: the hosted CI switch is not "true", or the workflow is not active
    (``workflows``: path -> state). None means not read; nothing is shown."""
    out = []
    if type(backend) is str and backend not in ("ec2", "ssh"):
        out.append(_service("machine", "ec2", "stopped", BACKEND_SAY.get(backend, "沒在用")))
    elif ec2_last and ec2_last[1] in EC2_UNREACHABLE:
        out.append(_service("machine", "ec2", "down", "連不上（最近一次測試）",
                            datetime.fromtimestamp(ec2_last[0], timezone.utc).strftime(
                                "%Y-%m-%dT%H:%M:%SZ")))
    for key, path in CI_WORKFLOWS:
        if type(ci_switch) is str and ci_switch != "true":
            out.append(_service("machine", key, "stopped", "CI 總開關已關"))
        elif workflows is not None and workflows.get(path, "active") != "active":
            out.append(_service("machine", key, "stopped", "工作流程已停用"))
    return out


def newest_ec2(summaries: dict) -> tuple | None:
    """(time, code) of the newest EC2 attempt across the scanned Task records."""
    rows = [s["ec2_last"] for s in summaries.values()
            if type(s.get("ec2_last")) in (list, tuple) and len(s["ec2_last"]) == 2]
    return tuple(max(rows, key=lambda r: r[0])) if rows else None


def _ec2_last(record: dict, backend_of) -> list | None:
    """[time, code] of this record's newest EC2 attempt: code "" for a receipt
    (it ran), else the outcome's code. ``backend_of`` is llmtool's
    selfdev_test_backend.attempt_backend; without it nothing is read."""
    if backend_of is None:
        return None
    newest = None
    for key, stamp in (("remote_test_outcomes", "at"), ("remote_test_receipts", "ended_at")):
        for entry in _list(record, key):
            at = _ts(entry.get(stamp))
            try:
                ec2 = backend_of(entry) in ("ec2", "ssh")
            except Exception:
                ec2 = False
            if at is None or not ec2 or (newest is not None and at < newest[0]):
                continue
            newest = [at, _code(entry.get("code")) if key == "remote_test_outcomes" else ""]
    return newest


def service_modules() -> dict:
    """llmtool's availability readers from this checkout ({} when unavailable)."""
    found = {
        "availability": monitor._checkout_llmtool_module("worker_availability", "route_pause_code"),
        "quota": monitor._checkout_llmtool_module("worker_availability_quota", "quota_hold_until"),
        "store": monitor._checkout_llmtool_module("task_store", "TaskStore"),
        "backend": monitor._checkout_llmtool_module("selfdev_test_backend", "read_setting"),
    }
    return {k: v for k, v in found.items() if v is not None}


def read_service(summaries: dict, ci_state) -> tuple[list, list]:
    """(the service list for board.json, problems) from this Mac's records:
    the dispatch file of the canonical checkout, the worker availability
    record, the test backend setting and the scanned Task records; and from
    ``ci_state`` (workflows, ci_switch) that CiSource read from GitHub."""
    problems = []
    modules = service_modules()
    raw, _where = monitor.load_dispatch(monitor.canonical_root())
    switches = dispatch_switches(raw)
    if switches is None:
        problems.append("DISPATCH_FILE_UNREADABLE：哪些 AI 被停止派工暫時看不出來")
    view = None
    if "store" in modules:
        try:
            view = modules["store"].TaskStore().get_worker_observations()
        except Exception as exc:
            problems.append(f"WORKER_AVAILABILITY_UNREADABLE ({type(exc).__name__})："
                            "額度和連線狀態暫時看不出來")
    backend = None
    if "backend" in modules:
        try:
            backend = modules["backend"].read_setting()["backend"]
        except Exception:
            problems.append("TEST_BACKEND_SETTING_INVALID：EC2 是否在用暫時看不出來")
    workflows, ci_switch = ci_state if ci_state else (None, None)
    return (ai_service(switches, view, modules)
            + machine_service(backend, newest_ec2(summaries), workflows, ci_switch)), problems


def pm_status(cards: list, clis: dict | None) -> dict:
    """{"line", "state"} for the office page's PM figure.

    A Task records its PM as ``pm-<Claude session id>``. ``line`` is the PM of
    the unfinished card that moved last (else of the newest finished one), so a
    new PM shows once it owns a Task. ``state`` is that session's CLI status:
    busy, idle, waiting (for a person), running (other), away (no running CLI
    names the session) or UNKNOWN (no line, or the registry was unreadable)."""
    def newest(rows):
        rows = [c for c in rows if type(c.get("line")) is str and LINE.fullmatch(c["line"])]
        return max(rows, key=lambda c: c.get("last") or 0)["line"] if rows else ""
    tasks = [c for c in cards if c.get("kind") != "issue"]
    line = (newest([c for c in tasks if c.get("column") != "done"])
            or newest(tasks))
    if not line or clis is None:
        return {"line": line, "state": UNKNOWN}
    return {"line": line, "state": clis.get(line, "away")}


# ---------------------------------------------------------------------------
# CI chips: open PRs' exact-head checks, the monitor's own GitHub read
# ---------------------------------------------------------------------------

CI_REFRESH = 60.0   # seconds between GitHub reads (one GraphQL call for every open PR)
CI_KEYS = ("linux", "mac", "docs")


def ci_badges(checks) -> dict:
    """{PR number: {check: state}} from monitor.pr_head_checks().

    A check shows when the PR's changed paths require it or a run of it exists
    on the head. State: pass, fail, running, waiting (required, no run yet),
    skipped (a skipped check the PR does not need gets no chip); a PR whose
    check list could not be read is {"all": UNKNOWN}. A check whose shard jobs
    run on the head, while the check itself has no run yet or only a skipped
    one (the run before the `mac-ci` label), is running, not skipped."""
    out: dict = {}
    for key, head in (checks or {}).items():
        number = key[0] if type(key) is tuple and key else None
        if type(number) is not int:
            continue
        runs = getattr(head, "runs", None)
        if runs is None:
            out[number] = {"all": UNKNOWN}
            continue
        required = getattr(head, "required", None)
        parts = getattr(head, "parts_running", None)
        parts = parts if type(parts) in (set, frozenset) else ()
        wanted = set(runs) | set(required or ()) | set(parts)
        badge = {}
        for check in CI_KEYS:
            if check not in wanted:
                continue
            if check in parts and (check not in runs or runs[check] in (
                    ("completed", "skipped"), ("completed", "neutral"))):
                badge[check] = "running"
                continue
            if (required is not None and check not in required and check in runs
                    and runs[check] == ("completed", "skipped")):
                continue   # a check this PR does not need, skipped: no chip
            if check not in runs:
                badge[check] = "waiting"
                continue
            status, conclusion = runs[check]
            if status != "completed":
                badge[check] = "running"
            elif conclusion == "success":
                badge[check] = "pass"
            elif conclusion in ("skipped", "neutral"):
                badge[check] = "skipped"
            else:
                badge[check] = "fail"
        out[number] = badge
    return out


# The office's CI list (Owner 2026-12-07: the same content as the TUI's hosted
# CI rows, PRs without a Task included). The monitor's PR checks query, with
# each check run's start time and the main branch's head added, so one GitHub
# read serves the chips and the list. When the monitor's query no longer has
# the text these additions hang on, the plain query is sent and the list is
# unknown.
_RUN_FIELDS = "name status conclusion databaseId"
_REPO_OPEN = "repository(owner: $owner, name: $name) {"
CI_RUNS_QUERY = monitor.PR_CHECKS_QUERY.replace(
    _RUN_FIELDS, _RUN_FIELDS + " startedAt").replace(
    _REPO_OPEN, _REPO_OPEN + """
    defaultBranchRef { target { ... on Commit { oid statusCheckRollup {
      contexts(first: 100) { nodes { __typename ... on CheckRun {
        name status conclusion databaseId startedAt } } } } } } }""", 1)
CI_RUNS_READABLE = ("startedAt" in CI_RUNS_QUERY and "defaultBranchRef" in CI_RUNS_QUERY)
# Which workflow a job belongs to, by the start of its name (the two CI
# workflows' job names); any other job is listed under plain "CI".
CI_WORKFLOW_JOBS = (("shards (", "Mac CI"), ("check (macOS", "Mac CI"), ("select", "Mac CI"),
                    ("linux shard", "Linux CI"), ("check (Linux", "Linux CI"),
                    ("check (docs)", "Linux CI"), ("classify changed paths", "Linux CI"),
                    ("gateway tests", "Linux CI"), ("ai-loop helper tests", "Linux CI"))
CI_JOB_NAME = re.compile(r"[A-Za-z0-9 ()./_${}:,-]{1,80}")


def _open_jobs(commit, sha: str) -> dict:
    """{workflow: {job name: (database id, status, start or None)}} of the check
    runs on one commit that are not completed; the newest run of a name wins."""
    found: dict = {}
    oid = commit.get("oid") if type(commit) is dict else None
    if type(oid) is not str or oid.lower() != sha:
        return found
    rollup = commit.get("statusCheckRollup")
    contexts = rollup.get("contexts") if type(rollup) is dict else None
    runs = contexts.get("nodes") if type(contexts) is dict else None
    newest: dict = {}
    for run in runs if type(runs) is list else ():
        if type(run) is not dict:
            continue
        name, run_id, status = run.get("name"), run.get("databaseId"), run.get("status")
        if (type(name) is not str or not CI_JOB_NAME.fullmatch(name) or type(run_id) is not int
                or type(status) is not str):
            continue
        if name not in newest or run_id > newest[name][0]:
            try:
                started = monitor._github_time(run.get("startedAt")) or None
            except (OverflowError, OSError, ValueError, TypeError):
                started = None
            newest[name] = (run_id, status.lower(), started)
    for name, entry in newest.items():
        if entry[1] == "completed":
            continue
        workflow = next((flow for start, flow in CI_WORKFLOW_JOBS if name.startswith(start)), "CI")
        found.setdefault(workflow, {})[name] = entry
    return found


def ci_runs(payload) -> list:
    """The CI runs that are queued or in progress, from one CI_RUNS_QUERY
    answer: one entry per (PR or main, workflow) with the jobs not finished,
    how many of them run, how many wait, and the earliest start. Every open
    PR counts, with a Task or not; forks are left out as on the board. Raises
    ValueError on an answer without the pull request list."""
    data = payload.get("data") if type(payload) is dict else None
    repository = data.get("repository") if type(data) is dict else None
    pulls = repository.get("pullRequests") if type(repository) is dict else None
    nodes = pulls.get("nodes") if type(pulls) is dict else None
    if type(nodes) is not list:
        raise ValueError("GraphQL pull requests")
    heads = []
    branch = repository.get("defaultBranchRef")
    target = branch.get("target") if type(branch) is dict else None
    oid = target.get("oid") if type(target) is dict else None
    if type(oid) is str and monitor.HEX_SHA.fullmatch(oid.lower()):
        heads.append(("main", None, oid.lower(), target))
    for node in nodes:
        number = node.get("number") if type(node) is dict else None
        sha = node.get("headRefOid") if type(node) is dict else None
        sha = sha.lower() if type(sha) is str else ""
        if (type(number) is not int or number < 1 or not monitor.HEX_SHA.fullmatch(sha)
                or node.get("isCrossRepository") is not False):
            continue
        commits = node.get("commits")
        entries = commits.get("nodes") if type(commits) is dict else None
        for entry in entries if type(entries) is list else ():
            heads.append((f"PR #{number}", number, sha,
                          entry.get("commit") if type(entry) is dict else None))
    out = []
    for ref, number, sha, commit in heads:
        for workflow, jobs in sorted(_open_jobs(commit, sha).items()):
            running = sorted(name for name, entry in jobs.items() if entry[1] == "in_progress")
            waiting = sorted(name for name in jobs if name not in running)
            starts = [entry[2] for entry in jobs.values() if entry[2]]
            out.append({"ref": ref, "pr": number, "sha": sha[:7], "workflow": workflow,
                        "jobs": "、".join(running + waiting), "running": len(running),
                        "queued": len(waiting), "since": min(starts) if starts else None})
    out.sort(key=lambda run: (run["since"] is None, run["since"] or 0, run["ref"], run["workflow"]))
    return out


# Issue #3517: the monitor owns the sub-PM lease file. Its
# GitHubSource.refresh recomputes the leases and saves them through the module
# function ``_save_subpm_leases``; the board's asks read must never do that, so
# that one refresh runs with the save neutralised.
_LEASE_SAVE_LOCK = threading.Lock()


def _skip_subpm_lease_save(leases, path=None) -> None:
    return None


class _AskSource(monitor.GitHubSource):
    """The monitor's GitHub reader, kept to what the board needs from it: the
    comment and PR pages behind the open Owner asks. The board reads PR checks
    and CI by itself."""

    def refresh(self, *args, **kwargs):
        """Run the monitor's refresh without writing its sub-PM lease file."""
        with _LEASE_SAVE_LOCK:
            save = monitor._save_subpm_leases
            monitor._save_subpm_leases = _skip_subpm_lease_save
            try:
                return super().refresh(*args, **kwargs)
            finally:
                monitor._save_subpm_leases = save

    def refresh_pr_checks(self) -> None:
        self.pr_checks = None

    def refresh_ci(self) -> None:
        return None


ASKS_SHOWN = 20


def owner_asks(pending, titles) -> list:
    """Open Owner asks for the pages, oldest first: the monitor's ★ lines
    (monitor.owner_pending()), as short redacted text."""
    asks = []
    for item in list(pending or [])[-ASKS_SHOWN:]:
        asks.append({
            "ref": _text(item.reference, 16),
            "title": _text((titles or {}).get(item.reference) or "", 120),
            "text": _text(monitor._ask_text(item.summary), 200),
            "since": item.when,
            "decide": item.kind == "waiting_owner",
            "ungated": bool(item.ungated),
        })
    return asks


class CiSource:
    """Reads open PRs' checks on its own thread, so the board never waits on
    GitHub. ``badges`` is None until the first read and after a failed one."""

    def __init__(self, read=None, interval: float = CI_REFRESH, read_extra=None, read_stats=None,
                 read_asks=None, read_advisor=None, read_ci_state=None):
        # Whether hosted CI is switched on and its workflows are active (Owner
        # 2026-12-09: a stopped test machine shows half transparent). Like the
        # daily numbers, only the real source reads it unless a reader is given.
        self.read_ci_state = read_ci_state or (self._read_ci_state if read is None
                                               and read_extra is None else None)
        self.ci_state: tuple | None = None   # (workflows, switch); None: not read
        self.ci_state_due = 0.0
        # The independent line's PRs (#3617 batch 3). Like the asks, only the
        # real source reads them unless a reader is given.
        self.read_advisor = read_advisor or (self._read_advisor if read is None
                                             and read_extra is None else None)
        self.advisor: list | None = None    # None: not read, or the read failed
        # Open Owner asks (Owner 2026-12-04: a decision waiting for the Owner
        # shows on the pages). Like the daily numbers, only the real source
        # reads them unless a reader is given.
        self.read_asks = read_asks or (self._read_asks if read is None and read_extra is None
                                       else None)
        self.asks: list | None = None    # None: not read, or the read failed
        # Daily numbers for the home page are read from GitHub only by the real
        # source: a source given its own readers reads none unless told to.
        self.read_stats = read_stats or (self._read_stats if read is None and read_extra is None
                                         else None)
        self.stats: dict | None = None
        self.stats_due = 0.0
        self.read = read or self._read
        self.read_extra = read_extra or self._read_extra
        self.interval = interval
        self.github = None
        self.badges: dict | None = None
        self.ci_runs: list | None = None     # None: not read, or the read failed
        self.closed_prs: set | None = None   # closed, not merged
        self.merged_prs: dict | None = None  # {number: merge time}; None: not read
        self.issues: list | None = None
        self.issue_total = 0
        self.problem = ""

    def _graphql(self, query: str):
        if self.github is None:
            self.github = _AskSource(monitor.DEFAULT_GITHUB_REPO)
        owner, name = monitor.DEFAULT_GITHUB_REPO.split("/", 1)
        return self.github._graphql(query, owner=owner, name=name)

    def _read_extra(self):
        answer = self._graphql(GITHUB_EXTRA_QUERY)
        extra = github_extra(answer)
        self.merged_prs = github_merged(answer)
        return extra

    def _read(self):
        self.ci_runs = None
        answer = self._graphql(CI_RUNS_QUERY)
        checks = monitor.pr_head_checks(answer)
        if CI_RUNS_READABLE:
            try:
                self.ci_runs = ci_runs(answer)
            except Exception:
                self.ci_runs = None    # the office then says the list is unknown; chips are unaffected
        return checks

    def _read_asks(self):
        if self.github is None:
            self.github = _AskSource(monitor.DEFAULT_GITHUB_REPO)
        self.github.refresh(force=True)
        if self.github.read_failed or not self.github.successful_read:
            raise RuntimeError("owner asks")
        return owner_asks(self.github.pending, self.github.ask_titles)

    def _read_advisor(self):
        return owner_prs(self._graphql(OWNER_PRS_QUERY))

    def _read_ci_state(self):
        if self.github is None:
            self.github = _AskSource(monitor.DEFAULT_GITHUB_REPO)
        repo = monitor.DEFAULT_GITHUB_REPO
        return ci_state(self.github._get(f"repos/{repo}/actions/workflows?per_page=100"),
                        self.github._get(f"repos/{repo}/actions/variables/{CI_SWITCH}"))

    def _read_stats(self):
        query, days = stats_query(time.time())
        return github_stats(self._graphql(query), days)

    def refresh(self) -> None:
        problems = []
        try:
            self.badges = ci_badges(self.read())
        except Exception as exc:
            self.badges = None
            self.ci_runs = None
            problems.append(f"GITHUB_CI_UNAVAILABLE ({type(exc).__name__})：CI 標記暫不顯示")
        try:
            self.closed_prs, self.issues, self.issue_total = self.read_extra()
        except Exception as exc:
            self.closed_prs, self.issues, self.issue_total = None, None, 0
            self.merged_prs = None
            problems.append(f"GITHUB_ISSUES_UNAVAILABLE ({type(exc).__name__})："
                            "待建任務與已關閉 PR 暫不判斷")
        if self.read_asks is not None:
            try:
                self.asks = self.read_asks()
            except Exception as exc:
                self.asks = None     # the pages then say the asks are unknown, never "none"
                problems.append(f"GITHUB_ASKS_UNAVAILABLE ({type(exc).__name__})：等你決定的事暫時讀不到")
        if self.read_advisor is not None:
            try:
                self.advisor = self.read_advisor()
            except Exception as exc:
                self.advisor = None    # the office then says the room is unknown, never empty
                problems.append(f"GITHUB_OWNER_PRS_UNAVAILABLE ({type(exc).__name__})："
                                "顧問室的 PR 暫時讀不到")
        if self.read_stats is not None and time.monotonic() >= self.stats_due:
            self.stats_due = time.monotonic() + STATS_REFRESH
            try:
                self.stats = self.read_stats()
            except Exception as exc:
                self.stats = None    # the home page then shows UNKNOWN, never old numbers
                problems.append(f"GITHUB_STATS_UNAVAILABLE ({type(exc).__name__})：主頁的每日統計暫不顯示")
        if self.read_ci_state is not None and time.monotonic() >= self.ci_state_due:
            self.ci_state_due = time.monotonic() + SERVICE_REFRESH
            try:
                self.ci_state = self.read_ci_state()
            except Exception as exc:
                self.ci_state = None   # the test robots then show as they are
                problems.append(f"GITHUB_CI_STATE_UNAVAILABLE ({type(exc).__name__})："
                                "CI 是否停用暫時看不出來")
        self.problem = "；".join(problems)

    def snapshot(self) -> tuple:
        return (self.badges, self.closed_prs, self.issues, self.issue_total)

    def run_forever(self, stop: threading.Event) -> None:
        while not stop.is_set():
            self.refresh()
            stop.wait(self.interval)


SERVICE_REFRESH = 300.0   # seconds between reads of the CI switch and workflow states (two REST calls)


def ci_state(workflows, variable) -> tuple:
    """(workflow path -> state, the CI switch value) from the two REST answers."""
    states = {}
    listed = workflows.get("workflows") if type(workflows) is dict else None
    for item in listed if type(listed) is list else []:
        if type(item) is dict and type(item.get("path")) is str and type(item.get("state")) is str:
            states[item["path"]] = item["state"]
    if not states:
        raise ValueError("no workflows")
    value = variable.get("value") if type(variable) is dict else None
    if type(value) is not str:
        raise ValueError("no CI switch value")
    return states, value


STATS_REFRESH = 600.0   # seconds between reads of the home page's daily numbers (one GraphQL call)
STATS_DAYS = 7
STATS_KEYS = (("opened", "is:issue created"), ("closed", "is:issue closed"), ("merged", "is:pr merged"))


def stats_query(now: float, days: int = STATS_DAYS) -> tuple[str, list[str]]:
    """(GraphQL query, day labels oldest first) counting, for each of the last
    ``days`` local calendar days, Issues opened, Issues closed and PRs merged."""
    zone = time.strftime("%z", time.localtime(now)) or "+0000"
    zone = zone[:3] + ":" + zone[3:5]
    parts, labels = [], []
    for back in range(days - 1, -1, -1):
        day = time.localtime(now - back * 86400)
        date = time.strftime("%Y-%m-%d", day)
        labels.append(time.strftime("%m/%d", day))
        index = len(labels) - 1
        for key, what in STATS_KEYS:
            span = f"{date}T00:00:00{zone}..{date}T23:59:59{zone}"
            parts.append(f'  {key}{index}: search(query: "repo:{monitor.DEFAULT_GITHUB_REPO} {what}:{span}", '
                         "type: ISSUE, first: 1) { issueCount }")
    query = ("query($owner: String!, $name: String!) {\n"
             "  repository(owner: $owner, name: $name) { pullRequests(states: OPEN) { totalCount } }\n"
             + "\n".join(parts) + "\n}")
    return query, labels


def github_stats(payload, labels: list[str]) -> dict:
    """{"open_prs", "days": [{"day", "opened", "closed", "merged"}]} from one
    stats_query answer. Raises ValueError unless every count is there."""
    if type(payload) is not dict or payload.get("errors"):
        raise ValueError("GraphQL answer")
    data = payload.get("data")
    repository = data.get("repository") if type(data) is dict else None
    pulls = repository.get("pullRequests") if type(repository) is dict else None
    open_prs = pulls.get("totalCount") if type(pulls) is dict else None
    if type(open_prs) is not int or isinstance(open_prs, bool):
        raise ValueError("GraphQL open pull requests")
    days = []
    for index, label in enumerate(labels):
        row = {"day": label}
        for key, _ in STATS_KEYS:
            block = data.get(f"{key}{index}")
            count = block.get("issueCount") if type(block) is dict else None
            if type(count) is not int or isinstance(count, bool) or count < 0:
                raise ValueError("GraphQL daily count")
            row[key] = count
        days.append(row)
    return {"open_prs": open_prs, "days": days}


GITHUB_EXTRA_QUERY = """
query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: CLOSED, first: 100, orderBy: {field: UPDATED_AT, direction: DESC}) {
      nodes { number }
    }
    merged: pullRequests(states: MERGED, first: 100, orderBy: {field: UPDATED_AT, direction: DESC}) {
      nodes { number mergedAt }
    }
    issues(states: OPEN, first: 100, orderBy: {field: CREATED_AT, direction: DESC}) {
      totalCount
      nodes { number title createdAt }
    }
  }
}
""".strip()
ISSUE_TITLE_MAX = 120
PROJECT_NAME = monitor.DEFAULT_GITHUB_REPO.split("/", 1)[1]


def github_merged(payload) -> dict[int, float | None]:
    """{number: merge time} of the newest merged PRs in one GITHUB_EXTRA_QUERY
    answer. Raises ValueError on any other shape."""
    try:
        nodes = payload["data"]["repository"]["merged"]["nodes"]
        return {n["number"]: _ts(n.get("mergedAt")) for n in nodes if type(n["number"]) is int}
    except (AttributeError, KeyError, TypeError):
        raise ValueError("GraphQL merged pull requests") from None


def github_extra(payload) -> tuple[set, list, int]:
    """(closed-not-merged PR numbers, open Issues, open Issue total) from one
    GITHUB_EXTRA_QUERY answer. Issues are {"number", "title", "created"};
    titles pass the monitor's redaction. Raises ValueError on any other shape."""
    if type(payload) is not dict or payload.get("errors"):
        raise ValueError("GraphQL answer")
    data = payload.get("data")
    repository = data.get("repository") if type(data) is dict else None
    if type(repository) is not dict:
        raise ValueError("GraphQL repository")
    pulls = repository.get("pullRequests")
    nodes = pulls.get("nodes") if type(pulls) is dict else None
    if type(nodes) is not list:
        raise ValueError("GraphQL pull requests")
    closed = {n["number"] for n in nodes if type(n) is dict and type(n.get("number")) is int}
    issues_block = repository.get("issues")
    items = issues_block.get("nodes") if type(issues_block) is dict else None
    total = issues_block.get("totalCount") if type(issues_block) is dict else None
    if type(items) is not list or type(total) is not int:
        raise ValueError("GraphQL issues")
    issues = []
    for item in items:
        if type(item) is not dict or type(item.get("number")) is not int:
            continue
        issues.append({"number": item["number"], "title": _text(item.get("title"), ISSUE_TITLE_MAX),
                       "created": _ts(item.get("createdAt"))})
    return closed, issues, total


def attach_ci(cards: list, badges: dict | None) -> None:
    """Give every unfinished card with an open PR its CI chip data."""
    for card in cards:
        if badges is not None and card.get("column") != "done" and card.get("pr") in badges:
            card["ci"] = badges[card["pr"]]


def _ci_ready(ci) -> bool:
    """Every reported check passed or does not apply, and the Mac job passed
    unless the PR runs no code job (documentation only)."""
    if not ci or any(v not in ("pass", "skipped") for v in ci.values()):
        return False
    return ci.get("mac") == "pass" or ci.get("linux") != "pass"


CI_WAIT_NAME = {"linux": "Linux", "mac": "Mac", "docs": "Docs", "all": "CI"}


def place_external(cards: list, counts: dict, badges_known: bool) -> None:
    """Move cards that wait only on CI, the EC2 slot or an AI quota to EXTERNAL.

    A 等待合併 card whose CI is all green stays and is marked ``ready``. Unknown
    CI data moves nothing. A card whose last EC2 attempt did not run and that
    no process is sending again stays in 測試中 and is marked ``resend``: it
    does not move by itself (Owner 2026-12-04)."""
    for card in cards:
        column = card.get("column")
        reason = ""
        if card.get("quota"):
            reason = card.get("wait") or "等額度恢復"
        elif column == "testing" and card.get("step") == "RUN_REMOTE_TEST":
            if card.get("ec2_unsent") and not card.get("running"):
                card["resend"] = True
                card["wait"] = card["step_text"] = (
                    f"等重送：EC2 上次沒跑成（{card['ec2_unsent']}），現在沒有程序在重送")
                continue
            reason = "等 EC2 測試"
        elif column == "merging" and badges_known and card.get("pr"):
            ci = card.get("ci")
            failed = [CI_WAIT_NAME.get(k, k) for k, v in (ci or {}).items() if v == "fail"]
            if failed:
                # PASS but a check failed: someone must rerun or fix it.
                counts[column] = counts.get(column, 0) - 1
                counts[BLOCKED] = counts.get(BLOCKED, 0) + 1
                card["column"], card["blocked"], card["step"] = BLOCKED, True, "CI_FAILED"
                card["step_text"] = "審查 PASS，但 CI 失敗：" + "、".join(failed)
                card["wait"] = ""
                continue
            if _ci_ready(ci):
                card["ready"] = True
                card["step_text"] = card["wait"] = "審查 PASS、CI 全綠，可合併"
            else:
                names = [CI_WAIT_NAME.get(k, k) for k, v in (ci or {}).items() if v != "pass"]
                reason = "等 CI" + ("：" + "、".join(names) if names else "")
        if reason:
            counts[column] = counts.get(column, 0) - 1
            counts[EXTERNAL] = counts.get(EXTERNAL, 0) + 1
            card["stage"] = column
            card["column"] = EXTERNAL
            card["wait"] = card["step_text"] = reason + (
                f"・{card['running']} 執行中" if card.get("running") and "執行中" not in reason else "")


# A merged Task titled "#N step 2", "#N child B", "#N P1-3" or "#N ... REPLAN"
# did one part of a multi-part Issue (PM 2026-12-04).
# A title opening "#N P6:" names one phase of a phased plan (PM 2026-12-04).
PARTIAL_TITLE = re.compile(r"\b(step\s*\d+|child\s+[A-Za-z0-9]+|P\d+-\d+[a-z]?|REPLAN)\b"
                           r"|^#\d+\s*:?\s*(P\d+)\b(?!-)", re.I)
# Umbrella or tracking Issues that stay open on purpose: a JSON array of Issue
# numbers the PM keeps. Missing file: nothing is excluded.
UMBRELLA_FILE = os.path.join(os.path.expanduser("~"), ".local", "state", "llmtool",
                             "board-umbrella-issues.json")


def merged_issues(summaries: dict) -> dict:
    """{Issue: "" when merged work carries the whole Issue, else the newest
    partial label such as "step 2" or "P6"} for Tasks merged to main (scan window)."""
    out: dict = {}
    newest: dict = {}
    for s in summaries.values():
        if s.get("unreadable") or s.get("finished") != "MERGED" or not s.get("issue"):
            continue
        issue = s["issue"]
        part = PARTIAL_TITLE.search((s.get("title") or "")[:80])
        if part:
            at = s.get("finished_at") or 0
            if issue not in newest or at >= newest[issue]:
                newest[issue] = at
                out[issue] = part.group(1) or part.group(2)
        else:
            out.setdefault(issue, "")
    return out


def read_umbrellas(path: str = UMBRELLA_FILE) -> tuple[set, str]:
    """(Issue numbers, problem). Absent file: (set(), "")."""
    try:
        with open(path, "rb") as handle:
            value = json.loads(handle.read(1 << 16))
    except FileNotFoundError:
        return set(), ""
    except (OSError, ValueError):
        return set(), "UMBRELLA_LIST_UNREADABLE"
    if type(value) is not list or not all(type(n) is int and not isinstance(n, bool) for n in value):
        return set(), "UMBRELLA_LIST_UNREADABLE"
    return set(value), ""


def apply_github(cards: list, counts: dict, closed_prs: set | None, issues: list | None,
                 issue_total: int, now: float, merged: dict | None = None,
                 umbrellas: set | None = None) -> list:
    """Owner 2026-12-03: an unfinished card whose PR GitHub shows closed (not
    merged) leaves the board and is only counted; open Issues that no
    unfinished card works on fill 待建任務. Unknown GitHub data changes nothing."""
    out = []
    closed_count = 0
    for card in cards:
        if (closed_prs is not None and card.get("column") != "done"
                and card.get("pr") in closed_prs):
            counts[card["column"]] = counts.get(card["column"], 0) - 1
            closed_count += 1
            continue
        out.append(card)
    counts["pr_closed"] = closed_count
    if issues is None:
        counts["issues_unlisted"] = 0
        return out
    working = {card.get("issue") for card in out if card.get("column") != "done"}
    issue_cards = []
    for issue in issues:
        number = issue["number"]
        if number in working:
            continue
        created = issue.get("created")
        issue_cards.append({
            "id": f"issue-{number}", "short": f"#{number}", "kind": "issue",
            "column": "issues", "step": "ISSUE_OPEN", "step_text": "Issue 開啟中，尚無任務",
            # Owner 2026-12-04: work already merged for an Issue still open is
            # marked, so the PM checks whether to close it.
            "merged_open": bool(merged and number in merged
                                and number not in (umbrellas or ())),
            "merged_part": (merged or {}).get(number) or "",
            "blocked": False, "title": issue.get("title") or "", "goal": "", "issue": number,
            "pr": None, "route": "", "model": "", "repairs": 0, "verdict": "",
            "project": PROJECT_NAME, "line": "", "started": created,
            "work_seconds": (max(0, now - created) if created else None), "dev_seconds": None,
            "last": created, "waiting_seconds": (max(0, now - created) if created else None),
            "running": "", "tasks": 0, "events": [],
        })
    counts["issues"] = len(issue_cards)
    counts["issues_unlisted"] = max(0, issue_total - len(issues))
    return issue_cards + out


def column_since(cards: list, since: dict, now: float) -> dict:
    """Give each card ``column_seconds``: time in its current column.

    Kept in memory: a card first seen counts from its last recorded activity
    (``since_known`` False), a column change counts from now."""
    out = {}
    for card in cards:
        key = card["id"]
        old = since.get(key)
        if old and old[0] == card["column"]:
            start, known = old[1], old[2]
        elif old:
            start, known = now, True
        else:
            start, known = (card.get("last") or now), False
        out[key] = (card["column"], start, known)
        card["column_seconds"] = max(0, now - start)
        card["since_known"] = known
        card["stuck"] = (card["column"] not in ("done", "issues")
                         and card["column_seconds"] >= STUCK_SECONDS)
    return out


NOTICE_SEEN_FILE = os.path.join(os.path.expanduser("~"), ".local", "state", "llmtool",
                                "gui-board-notices-seen")


def read_notice_seen(path: str | None, now: float | None = None) -> float:
    """The saved time the notices were last cleared; 0 when there is none.
    A time later than now is read as now, so it cannot hide later notices."""
    if not path:
        return 0.0
    try:
        with open(path, encoding="ascii") as handle:
            value = float(handle.read(64).strip())
    except (OSError, ValueError):
        return 0.0
    if not 0 <= value < float("inf"):
        return 0.0
    return min(value, time.time() if now is None else now)


def notice_cut(text) -> float | None:
    """The time a ``notices-clear`` request names, or None when it names none."""
    if type(text) is not str or not re.fullmatch(r"[0-9]{1,12}(\.[0-9]{1,6})?", text):
        return None
    return float(text)


def write_private(path: str, text: str) -> None:
    """Replace ``path`` with ``text`` in one step, mode 0600."""
    directory = os.path.dirname(path)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".gui-board-", dir=directory)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------------------
# Board state (shared by the HTTP page and --once)
# ---------------------------------------------------------------------------

class Board:
    def __init__(self, scan: TaskScan, interval: float = 3.0, active_hours: float = 12.0,
                 done_hours: float = 24.0, process_source=None, ci: CiSource | None = None,
                 snapshot_path: str | None = None, cli_source=None, host_source=None,
                 debug_source=None, notice_seen_path: str | None = None,
                 step_budget: float | None = None, service_source=None):
        self.scan = scan
        # Who cannot work now (Owner 2026-12-09). A board built with its own
        # process source (a test) reads none of this Mac's records unless given one.
        self.service_source = service_source or (read_service if process_source is None
                                                 else (lambda summaries, ci: ([], [])))
        # Seconds of next-step work one rebuild may start (None: no limit, as
        # --once and --text need a whole answer), and whether the last rebuild
        # put some off, so the next one goes on even when nothing else changed.
        self.step_budget = step_budget
        self.steps_deferred = False
        # When the Owner last cleared the notices (page button, Owner
        # 2026-12-06 「通知可以清掉了」). One local time; no Task record changes.
        self.notice_seen_path = notice_seen_path
        self.notice_seen = read_notice_seen(notice_seen_path)
        # The D6 registry's view of AI Debug worktrees (#3617). A board built
        # with its own process source (a test) reads none unless given one.
        self.debug_source = debug_source or (self._debug_details if process_source is None
                                             else None)
        self.cli_source = cli_source or running_clis
        self.host_source = host_source or host_status
        self.ci = ci
        self.interval = interval
        self.active_hours = active_hours
        self.done_hours = done_hours
        self.process_source = process_source or self._processes
        self.table = None
        self.inputs = None
        self.built_at = 0.0
        self.since: dict[str, tuple] = {}
        self.snapshot_path = snapshot_path
        self.snapshot_text = None
        self.lock = threading.Lock()
        self.payload = json.dumps({"schema_version": SCHEMA_VERSION, "loading": True,
                                   "columns": [{"key": k, "title": t} for k, t in COLUMNS],
                                   "cards": []}).encode()

    def _processes(self):
        if self.table is None:
            self.table = monitor.ProcessTable()
        return monitor.collect(table=self.table).processes

    @staticmethod
    def _debug_details():
        return monitor.registry_details(monitor.canonical_root())

    def refresh(self, now: float | None = None) -> bytes:
        now = time.time() if now is None else now
        problems = []
        try:
            processes = self.process_source()
            live = live_tasks(processes)
            debug_live = debug_tasks(processes, now)
        except Exception as exc:
            processes, live, debug_live = None, {}, {}
            problems.append(f"PROCESS_TABLE_UNAVAILABLE ({type(exc).__name__})")
        try:
            clis = self.cli_source(processes) if processes is not None else None
        except Exception:
            clis = None    # the PM figure then shows UNKNOWN; cards are unaffected
        badges, closed_prs, issues, issue_total = (
            self.ci.snapshot() if self.ci is not None else (None, None, None, 0))
        if self.ci is not None and self.ci.problem:
            problems.append(self.ci.problem)
        merged_prs = getattr(self.ci, "merged_prs", None)
        asks = getattr(self.ci, "asks", None)
        advisor = advisor_items(getattr(self.ci, "advisor", None), now, self.done_hours)
        try:
            details = self.debug_source() if self.debug_source is not None else {}
            open_debug = {name: detail for name, detail in details.items()
                          if type(name) is str and DEBUG_D6.fullmatch(name)}
        except Exception as exc:
            open_debug = {}
            problems.append(f"D6_REGISTRY_UNAVAILABLE ({type(exc).__name__})：正在 Debug 的單暫不顯示")
        store_changed = self.scan.changed(now)
        inputs = (tuple(sorted(live.items())), tuple(sorted(debug_live)), tuple(problems),
                  tuple(sorted((clis or {}).items())),
                  clis is None, tuple(sorted((k, v[0]) for k, v in open_debug.items()
                                             if type(v) is tuple and v)),
                  json.dumps([badges, sorted(closed_prs or ()), issues, issue_total, asks, advisor,
                              sorted(merged_prs or ())],
                             sort_keys=True, default=str))
        if (not store_changed and inputs == self.inputs and now - self.built_at < 30
                and self.built_at and not self.steps_deferred):
            return self.get_bytes()
        summaries = self.scan.scan(now)
        self.inputs, self.built_at = inputs, now
        if self.scan.problem:
            problems.append(self.scan.problem)
        if self.scan.step_reader is None:
            problems.append("STEP_READER_UNAVAILABLE: every column is UNKNOWN")
        self.scan.deferred = 0
        self.scan.deadline = (None if self.step_budget is None
                              else self.scan.clock() + self.step_budget)
        cards, counts = build_cards(summaries, live, now, active_hours=self.active_hours,
                                    done_hours=self.done_hours, step_of=self.scan.step,
                                    closed_prs=closed_prs, merged_prs=merged_prs,
                                    debugging=debug_runs(
                                        open_debug,
                                        {name for s in summaries.values()
                                         for name in s.get("debug_d6", ())}, now),
                                    debug_live=debug_live)
        self.steps_deferred = self.scan.deferred > 0
        if self.steps_deferred:
            problems.append(f"STEPS_PENDING：{self.scan.deferred} 張卡的下一步還在計算，"
                            "算好前先不顯示或顯示上一次的結果")
        attach_ci(cards, badges)
        umbrellas, umbrella_problem = read_umbrellas()
        if umbrella_problem:
            problems.append(umbrella_problem)
        cards = apply_github(cards, counts, closed_prs, issues, issue_total, now,
                             merged=merged_issues(summaries), umbrellas=umbrellas)
        place_external(cards, counts, badges is not None)
        self.since = column_since(cards, self.since, now)
        consult, notices = lineage_items(summaries, now, self.done_hours, self.active_hours,
                                         self.notice_seen)
        try:
            service, service_problems = self.service_source(
                summaries, getattr(self.ci, "ci_state", None))
            problems.extend(service_problems)
        except Exception as exc:
            service = []
            problems.append(f"SERVICE_UNREADABLE ({type(exc).__name__})：誰停止服務暫時看不出來")
        payload = {
            "schema_version": SCHEMA_VERSION,
            "generated_at": datetime.fromtimestamp(now, timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ"),
            "now": now,
            "interval": self.interval,
            "active_hours": self.active_hours,
            "done_hours": self.done_hours,
            "columns": [{"key": k, "title": t} for k, t in COLUMNS],
            "counts": counts,
            "problems": problems,
            "pm": pm_status(cards, clis),
            "host": self.host_source(),
            "stats": getattr(self.ci, "stats", None),
            "asks": asks,
            # Every CI run queued or in progress, PRs without a Task included
            # (None: not read).
            "ci_runs": getattr(self.ci, "ci_runs", None),
            # The office's rooms that are not board columns (#3617 batch 3).
            "consult": consult,
            "notices": notices,
            "advisor": advisor,
            "issues_open": issue_total if issues is not None else None,
            # AIs and test machines that cannot work now: drawn half transparent.
            "service": service,
            # Whether a formal review PASS is needed on this machine (#4139).
            "formal_review": formal_review_mode(),
            "cards": cards,
        }
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        with self.lock:
            self.payload = data
        if self.snapshot_path:
            text = render_tsv(payload)
            # Each rebuild (a change, or every 30 s at most) refreshes the
            # header time too, so the PM can tell a live board from a stopped one.
            if text != self.snapshot_text:
                try:
                    write_atomic(self.snapshot_path, text)
                    self.snapshot_text = text
                except OSError:
                    pass   # the page still works; the next change tries again
        return data

    def get_bytes(self) -> bytes:
        with self.lock:
            return self.payload

    def clear_notices(self, now: float | None = None, upto: float | None = None) -> None:
        """Hide the notices raised up to ``upto``, the newest one the page was
        showing; later ones show as before. Without ``upto`` the cut is now.
        The cut is never later than now and never moves back."""
        now = time.time() if now is None else now
        cut = max(self.notice_seen, now if upto is None else min(upto, now))
        if self.notice_seen_path:
            write_private(self.notice_seen_path, f"{cut:.3f}\n")
        self.notice_seen = cut

    def run_forever(self, stop: threading.Event) -> None:
        while not stop.is_set():
            started = time.monotonic()
            try:
                self.refresh()
            except Exception:   # keep the last good board; the page shows its age
                pass
            stop.wait(max(0.5, self.interval - (time.monotonic() - started)))


# ---------------------------------------------------------------------------
# Text snapshot: the same board as a short table, for a terminal reader (PM)
# ---------------------------------------------------------------------------

def _span(seconds) -> str:
    if not isinstance(seconds, (int, float)):
        return UNKNOWN
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"{minutes}m"
    hours, minutes = divmod(minutes, 60)
    if hours < 48:
        return f"{hours}h{minutes:02d}m"
    return f"{hours // 24}d{hours % 24:02d}h"


CI_LABEL = {"linux": "Linux", "mac": "Mac", "docs": "Docs", "all": ""}
CI_MARK = {"pass": "✓", "fail": "✗", "running": "⏳", "waiting": "…", "skipped": "–",
           UNKNOWN: "?"}


def render_text(payload: dict, *, with_done: bool = False) -> str:
    """One line per card, blocked first, then the columns in board order.

    Finished cards are only counted unless ``with_done``. Every value comes
    from the JSON payload; a missing one prints as UNKNOWN or "-".
    """
    titles = dict(COLUMNS)
    titles[BLOCKED] = "阻塞"
    titles[EXTERNAL] = "等外部"
    counts = payload.get("counts") or {}
    lines = [f"llmtool 任務白板（唯讀快照）{payload.get('generated_at', UNKNOWN)}"]
    order = [BLOCKED, EXTERNAL] + [key for key, _ in COLUMNS]
    lines.append(" · ".join(f"{titles[key]} {counts.get(key, 0)}" for key in order)
                 + f" · 結案或放棄（不顯示）{counts.get('ended', 0)}"
                 + f" · PR 已關閉、待結案（不顯示）{counts.get('pr_closed', 0)}"
                 + f" · 未顯示的舊工作 {counts.get('hidden_old', 0)}")
    for problem in payload.get("problems") or []:
        lines.append(f"問題：{problem}")
    cards = payload.get("cards") or []
    for key in order:
        if key == "done" and not with_done:
            continue
        shown = [card for card in cards if card.get("column") == key]
        if not shown:
            continue
        lines.append("")
        lines.append(f"[{titles[key]}]")
        for card in shown:
            if card.get("kind") == "issue":
                title = str(card.get("title") or "")
                lines.append(f"  {card.get('short')}  已開 {_span(card.get('waiting_seconds'))}  "
                             + (title if len(title) <= 60 else title[:59] + "…"))
                continue
            parts = [str(card.get("short") or UNKNOWN), str(card.get("step") or UNKNOWN)]
            if key == BLOCKED:
                parts.append(f"已等 {_span(card.get('waiting_seconds'))}")
            if card.get("wait"):
                parts.append(str(card["wait"]))
            if card.get("running"):
                parts.append(f"執行中:{card['running']}")
            parts.append(f"{card.get('route') or UNKNOWN}/{card.get('model') or UNKNOWN}")
            parts.append(f"PR #{card['pr']}" if card.get("pr") else "PR -")
            if card.get("ci"):
                parts.append("CI " + " ".join(f"{CI_LABEL.get(k, k)}{CI_MARK.get(v, '?')}"
                                              for k, v in card["ci"].items()))
            if card.get("repairs"):
                parts.append(f"修復 {card['repairs']}")
            parts.append(f"工時 {_span(card.get('work_seconds'))}")
            title = str(card.get("title") or "")
            parts.append(title if len(title) <= 60 else title[:59] + "…")
            lines.append("  " + "  ".join(parts))
    return "\n".join(lines) + "\n"


# Owner 2026-12-04: the PM's 5-minute sweep reads the board. The served board
# writes its card list here on each change, so the PM needs no page token.
SNAPSHOT_FILE = os.path.join(os.path.expanduser("~"), ".local", "state", "llmtool",
                             "gui-board-latest.tsv")
TSV_FIELDS = ("column", "stage", "lead_task", "root_task", "issue", "pr", "step_code", "reason",
              "route", "running", "in_column_min", "ci", "chip")


def _cell(value) -> str:
    return " ".join(str(value).split()) if value not in (None, "") else ""


def render_tsv(payload: dict) -> str:
    """Header line, column names, then one row per unfinished or Issue card."""
    lines = [f"# board generated_at {payload.get('generated_at', UNKNOWN)} counts "
             + json.dumps(payload.get("counts") or {}, sort_keys=True)
             + (" problems " + "；".join(payload["problems"]) if payload.get("problems") else ""),
             "\t".join(TSV_FIELDS)]
    for card in payload.get("cards") or []:
        if card.get("column") == "done":
            continue
        issue_card = card.get("kind") == "issue"
        chip = ""
        if issue_card and card.get("merged_open"):
            chip = (f"部分合併（{card['merged_part']}）" if card.get("merged_part")
                    else "已有合併，Issue 未關閉")
        elif card.get("ready"):
            chip = "可合併"
        elif card.get("duplicate"):
            chip = "可能重複"
        row = (card.get("column"), card.get("stage"),
               "" if issue_card else card.get("lead") or card.get("id"),
               "" if issue_card else card.get("root") or card.get("id"),
               card.get("issue"), card.get("pr"), card.get("step"), card.get("step_text"),
               card.get("route"), card.get("running"),
               int(card["column_seconds"] // 60) if isinstance(card.get("column_seconds"),
                                                              (int, float)) else "",
               json.dumps(card["ci"], sort_keys=True) if card.get("ci") else "", chip)
        lines.append("\t".join(_cell(v) for v in row))
    return "\n".join(lines) + "\n"


def write_atomic(path: str, text: str) -> None:
    """Write via a temporary file in the same directory, then rename."""
    directory = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(prefix=".gui-board-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------------------
# HTTP: the monitor's loopback StateServer, with the board's static files
# ---------------------------------------------------------------------------

STATIC = {
    "board_fields.json": "application/json; charset=utf-8",
    "board_check.js": "text/javascript; charset=utf-8",
    "board.js": "text/javascript; charset=utf-8",
    "board.css": "text/css; charset=utf-8",
    "home.js": "text/javascript; charset=utf-8",
    "home.css": "text/css; charset=utf-8",
    "terminal.js": "text/javascript; charset=utf-8",
    "terminal.css": "text/css; charset=utf-8",
    "office.js": "text/javascript; charset=utf-8",
    "office.css": "text/css; charset=utf-8",
    "nav.js": "text/javascript; charset=utf-8",
    "pixel.js": "text/javascript; charset=utf-8",
    "board_view.js": "text/javascript; charset=utf-8",
    "office_cat.js": "text/javascript; charset=utf-8",
    "meeting.js": "text/javascript; charset=utf-8",
    "meeting.css": "text/css; charset=utf-8",
}
# The monitor's policy, except that a page of this same server may frame the board.
BOARD_CSP = ("default-src 'none'; frame-ancestors 'none'; form-action 'none'; "
             "script-src 'self'; style-src 'self'; connect-src 'self'")
# Owner 2026-12-04: the terminal is apart from the other pages. A server is
# "both" (one process serves everything, the earlier arrangement), "board"
# (no terminal route; the 終端機 link is sent to the terminal server) or
# "terminal" (the terminal page and its routes only), so a board restart ends
# no terminal.
TERMINAL_STATIC = ("terminal.js", "terminal.css", "board.css")
TERMINAL_PORT = 8764
# xterm.js, vendored unchanged (#3416; see vendor/README.txt).
VENDOR = {
    "xterm.js": "text/javascript; charset=utf-8",
    "xterm.css": "text/css; charset=utf-8",
    "addon-fit.js": "text/javascript; charset=utf-8",
    "addon-unicode11.js": "text/javascript; charset=utf-8",
}


def _static(name: str) -> bytes:
    with open(os.path.join(WEB_DIR, name), "rb") as handle:
        return handle.read()


class BoardRequestHandler(monitor.StateRequestHandler):
    """Same host check, headers and token rule as the monitor's state server.

    The board itself is read-only towards Task records and GitHub. The
    Terminal page (#3416, Owner 2026-12-04) is the one interactive part; its
    routes are in llmtool_board_term. ``notices-clear`` (Owner 2026-12-06)
    only saves the time the Owner cleared the notices, in a local file."""

    def _route(self, send_body: bool = True):
        """(name under the token, query) or None after answering 404."""
        parts = self.requestline.split(" ")
        raw = parts[1] if len(parts) == 3 else ""
        path, _, query = raw.partition("?")
        pieces = path.split("/")
        # "/<token>/", "/<token>/<file>" or "/<token>/vendor/<file>"
        ok = (len(pieces) in (3, 4) and pieces[0] == ""
              and monitor.hmac.compare_digest(pieces[1].encode("utf-8"),
                                              self.server.token.encode("utf-8")))
        if ok and len(pieces) == 4 and (pieces[2] != "vendor" or pieces[3] not in VENDOR):
            ok = False
        if not ok:
            self._send_reply(404, b"Not Found\n", send_body=send_body)
            return None
        from urllib.parse import parse_qsl
        return "/".join(pieces[2:]), dict(parse_qsl(query, keep_blank_values=True))

    def _meetings(self):
        """The advisor meeting room, or None where this server has none."""
        return None if self.server.mode == "terminal" else getattr(self.server, "meetings", None)

    def _send_terminal_page(self, send_body: bool) -> None:
        self._send_page("terminal.html", board_term.page_csp(self.server.server_port), send_body)

    def _send_page(self, name: str, csp: str, send_body: bool) -> None:
        body = _static(name)
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", csp)
        self.end_headers()
        if send_body:
            self.wfile.write(body)

    def do_POST(self) -> None:
        if not self._check_host(send_body=True):
            return
        route = self._route()
        if route is None:
            return
        name = route[0]
        if name in board_term.POST_OPS and self.server.mode != "board":
            board_term.post(self, name, self.server.term_state_dir)
        elif name in board_meeting.POST_OPS and self._meetings() is not None:
            board_meeting.post(self, name, self._meetings())
        elif name == "notices-clear" and self.server.mode != "terminal" and self.server.clear_notices:
            # Same-origin only, like the terminal POST routes; the body is not read.
            if not board_term.same_origin(self):
                self._send_reply(403, b"Forbidden\n")
                return
            # The page names the newest notice it was showing, so a notice
            # raised after its last poll is never cleared unseen.
            upto = notice_cut(route[1].get("upto"))
            if upto is None:
                self._send_reply(400, b'{"ok":false}\n', "application/json")
                return
            try:
                self.server.clear_notices(upto=upto)
            except OSError:
                self._send_reply(500, b'{"ok":false}\n', "application/json")
                return
            self._send_reply(200, b'{"ok":true}\n', "application/json")
        else:
            self._send_reply(405, b"Method Not Allowed\n", extra_headers={"Allow": "GET, HEAD"})

    def _handle_get_or_head(self, send_body: bool) -> None:
        if not self._check_host(send_body=send_body):
            return
        route = self._route(send_body)
        if route is None:
            return
        name, query = route
        mode = self.server.mode
        if mode == "board" and name == "terminal":
            # The terminal lives on its own server; the page's nav script opens
            # this in the terminal's own browser tab.
            # The address carries the page access value, so it is given out
            # only while this user's own terminal server holds its lock: some
            # other program listening on that port never receives it.
            if terminal_server_running(self.server.terminal_port, self.server.term_state_dir):
                self._send_reply(302, b"", extra_headers={"Location": self.server.terminal_url})
            else:
                self._send_reply(503, "終端機服務沒有在跑。\n".encode("utf-8"),
                                 "text/plain; charset=utf-8", send_body=send_body)
        elif mode == "board" and (name.startswith(("vendor/", "term-")) or name == "terminal.js"):
            self._send_reply(404, b"Not Found\n", send_body=send_body)
        elif mode == "terminal" and not (name.startswith(("vendor/", "term-")) or name == "terminal"
                                         or name in TERMINAL_STATIC):
            self._send_reply(404, b"Not Found\n", send_body=send_body)
        elif name.startswith("vendor/"):
            file = name.split("/", 1)[1]
            self._send_reply(200, _static(os.path.join("vendor", file)), VENDOR[file],
                             send_body=send_body)
        elif name == "terminal":
            self._send_terminal_page(send_body)
        elif name == "term-ws" and send_body:
            board_term.websocket(self, query, self.server.term_state_dir)
        elif name == "board":
            # The Terminal page shows the board in a same-origin frame, so
            # switching pages never unloads the terminals (#3416).
            self._send_page("board.html", BOARD_CSP, send_body)
        elif name == "office":
            # The same read-only data drawn as an office (#3286); it reads board.json.
            self._send_page("office.html", BOARD_CSP, send_body)
        elif name in ("", "home"):
            # The lobby (#3286): the day's numbers from the same board.json.
            # It is the page the bare URL opens (Owner 2026-12-04).
            self._send_page("home.html", BOARD_CSP, send_body)
        elif name == "board.json":
            self._send_reply(200, self.server.get_bytes(), "application/json",
                             send_body=send_body)
        elif name in ("meeting", "meeting.json") and self._meetings() is None:
            self._send_reply(404, b"Not Found\n", send_body=send_body)
        elif name == "meeting":
            # The advisor meeting room (Owner 2026-12-14); its routes are in
            # llmtool_board_meeting.
            self._send_page("meeting.html", BOARD_CSP, send_body)
        elif name == "meeting.json":
            board_meeting.state(self, query, self._meetings(), send_body)
        elif name in STATIC:
            self._send_reply(200, _static(name), STATIC[name], send_body=send_body)
        else:
            self._send_reply(404, b"Not Found\n", send_body=send_body)


# Owner 2026-12-04: the page URL stays the same across restarts. The token is
# kept in a file only this user can read; --new-token replaces it.
TOKEN_FILE = os.path.join(os.path.expanduser("~"), ".local", "state", "llmtool",
                          "gui-board-token")
TOKEN_SHAPE = re.compile(r"[A-Za-z0-9_-]{22,64}")


def board_token(path: str = TOKEN_FILE, renew: bool = False) -> str:
    """The saved page token, or a new one saved with mode 0600."""
    if not renew:
        try:
            st = os.stat(path)
            with open(path, encoding="ascii") as handle:
                token = handle.read(128).strip()
            if (st.st_mode & 0o077) == 0 and st.st_uid == os.getuid() and TOKEN_SHAPE.fullmatch(token):
                return token
        except (OSError, ValueError):
            pass
    token = monitor.secrets.token_urlsafe(16)
    directory = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(prefix=".gui-board-token-", dir=directory)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as handle:
            handle.write(token + "\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return token


def make_board_server(get_bytes, port: int = 0, token: str | None = None,
                      term_state_dir: str | None = None, mode: str = "both",
                      terminal_port: int = 0, clear_notices=None, meetings=None):
    """``mode`` "board" needs ``terminal_port``: where the terminal server listens."""
    if mode not in ("both", "board", "terminal") or (mode == "board") != bool(terminal_port):
        raise ValueError("mode")
    token = token or monitor.secrets.token_urlsafe(16)
    server = monitor.StateServer(("127.0.0.1", port), BoardRequestHandler,
                                 get_bytes=get_bytes, token=token)
    server.term_state_dir = term_state_dir or board_term.term.STATE_DIR
    server.mode = mode
    server.clear_notices = clear_notices
    server.meetings = meetings
    server.terminal_port = terminal_port
    server.terminal_url = f"http://127.0.0.1:{terminal_port}/{token}/terminal" if terminal_port else ""
    return server, f"http://127.0.0.1:{server.server_port}/{token}/"


# ---------------------------------------------------------------------------
# Phone view (Owner 2026-12-05, chat: 「那弄個手機url吧」). Off unless
# --phone-host names one private address of this machine. It is a second
# listener with its own access value, and it serves the read-only pages only:
# no terminal page, no terminal route, no POST. The loopback server above is
# unchanged. The page is plain HTTP, so anyone who can read the traffic of
# that network can read the access value and the board.
# ---------------------------------------------------------------------------

PHONE_PORT = 8765
PHONE_TOKEN_FILE = os.path.join(os.path.expanduser("~"), ".local", "state", "llmtool",
                                "gui-board-phone-token")
# Home or office networks and the carrier-grade range private overlays use.
PHONE_NETWORKS = tuple(ipaddress.ip_network(net) for net in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10"))
PHONE_PAGES = {"": "home.html", "home": "home.html", "board": "board.html",
               "office": "office.html"}
PHONE_STATIC = tuple(name for name in STATIC if not name.startswith(("terminal", "meeting")))


def phone_host(text: str) -> str:
    """``text`` as one private IPv4 address, or ValueError("PHONE_HOST_REFUSED").

    A name, every-address binds (0.0.0.0), loopback, link-local and public
    addresses are refused: the listener is on one named private address."""
    try:
        address = ipaddress.IPv4Address(str(text).strip())
    except ValueError:
        raise ValueError("PHONE_HOST_REFUSED") from None
    if not any(address in net for net in PHONE_NETWORKS):
        raise ValueError("PHONE_HOST_REFUSED")
    return str(address)


class PhoneRequestHandler(BoardRequestHandler):
    """The read-only pages for a phone on the same private network."""

    # Other devices reach this listener: a connection that sends nothing is
    # closed instead of holding its thread for as long as the board runs.
    timeout = 30

    def _check_host(self, send_body: bool = True) -> bool:
        host_header = self.headers.get("Host")
        allowed = f"{self.server.phone_host}:{self.server.server_port}"
        if not host_header or host_header.strip().lower() != allowed:
            self._send_reply(403, b"Forbidden\n", send_body=send_body)
            return False
        return True

    def do_POST(self) -> None:
        if not self._check_host(send_body=True):
            return
        self._send_reply(405, b"Method Not Allowed\n", extra_headers={"Allow": "GET, HEAD"})

    def _handle_get_or_head(self, send_body: bool) -> None:
        if not self._check_host(send_body=send_body):
            return
        route = self._route(send_body)
        if route is None:
            return
        name = route[0]
        if name in PHONE_PAGES:
            self._send_page(PHONE_PAGES[name], BOARD_CSP, send_body)
        elif name == "board.json":
            self._send_reply(200, self.server.get_bytes(), "application/json",
                             send_body=send_body)
        elif name in PHONE_STATIC:
            self._send_reply(200, _static(name), STATIC[name], send_body=send_body)
        else:
            self._send_reply(404, b"Not Found\n", send_body=send_body)


class PhoneServer(monitor.StateServer):
    """A StateServer on one private address instead of loopback. The monitor's
    own StateServer still refuses every host but 127.0.0.1."""

    def __init__(self, host: str, port: int, get_bytes, token: str):
        if not TOKEN_SHAPE.fullmatch(token or ""):
            raise ValueError("PHONE_TOKEN_REFUSED")
        self.phone_host = phone_host(host)
        self.get_bytes = get_bytes
        self.token = token
        http.server.ThreadingHTTPServer.__init__(self, (self.phone_host, port),
                                                 PhoneRequestHandler)
        self.server_port = int(self.server_address[1])
        self.mode = "phone"


def make_phone_server(get_bytes, host: str, port: int = PHONE_PORT, token: str | None = None):
    """(server, URL). ``token`` must not be the loopback server's access value."""
    token = token or monitor.secrets.token_urlsafe(16)
    server = PhoneServer(host, port, get_bytes, token)
    return server, f"http://{server.phone_host}:{server.server_port}/{token}/"


TERMINAL_LOG = os.path.join(os.path.expanduser("~"), ".local", "state", "llmtool",
                            "gui-terminal-server.log")


def _terminal_lock_path(port: int, state_dir: str | None = None) -> str:
    return os.path.join(state_dir or board_term.term.STATE_DIR, f"server-{int(port)}.lock")


def _hold_terminal_lock(port: int, state_dir: str | None = None):
    """The open lock file when this process now holds the terminal server's
    lock for ``port``, else None (another process holds it)."""
    import fcntl
    board_term.term._private_dir(state_dir or board_term.term.STATE_DIR)
    handle = open(_terminal_lock_path(port, state_dir), "a")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def terminal_server_running(port: int, state_dir: str | None = None) -> bool:
    """True while a terminal server of this user holds the lock for ``port``.

    The lock file is in the terminal's private directory, which only this user
    can open, and the server takes the lock only after it has bound the port.
    So "the lock is held" means "the listener on that port is ours"; a port
    that merely answers is not trusted."""
    try:
        handle = _hold_terminal_lock(port, state_dir)
    except OSError:
        return False
    if handle is None:
        return True
    handle.close()                       # nobody held it: no terminal server of ours
    return False


def ensure_terminal_server(port: int, log_path: str = TERMINAL_LOG,
                           state_dir: str | None = None, wait: float = 10.0) -> bool:
    """Start the terminal server as its own process unless one of this user's
    already runs on ``port``. It is not a child of this board: it keeps
    running, and keeps its terminals, when the board stops. True when it runs."""
    if terminal_server_running(port, state_dir):
        return True
    import subprocess
    os.makedirs(os.path.dirname(log_path), mode=0o700, exist_ok=True)
    command = [sys.executable, os.path.abspath(__file__), "--terminal-only", "--port", str(port)]
    with open(log_path, "ab") as log:
        subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                         start_new_session=True, close_fds=True)
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if terminal_server_running(port, state_dir):
            return True
        time.sleep(0.2)
    return False


def serve_terminal(port: int, state_dir: str | None = None) -> int:
    """The terminal server alone: no Task record is read. It binds the port
    first and then takes its lock; without the lock it does not serve."""
    server, url = make_board_server(lambda: b"{}", port, token=board_token(), mode="terminal",
                                    term_state_dir=state_dir)
    lock = _hold_terminal_lock(server.server_port, state_dir)
    if lock is None:
        server.server_close()
        print(f"另一個終端機服務已經在跑（port {server.server_port}）。", file=sys.stderr, flush=True)
        return 1
    print(f"llmtool 終端機（只開在本機）：port {server.server_port}", flush=True)
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        lock.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=0, help="loopback port (default: any free)")
    parser.add_argument("--interval", type=float, default=3.0,
                        help="seconds between board rebuilds (2-60, default 3)")
    parser.add_argument("--active-hours", type=float, default=12.0,
                        help="show unfinished work active within this many hours (default 12)")
    parser.add_argument("--done-hours", type=float, default=24.0,
                        help="show finished work for this many hours (default 24)")
    parser.add_argument("--once", action="store_true", help="print one JSON snapshot and exit")
    parser.add_argument("--text", action="store_true",
                        help="print one short text table and exit (finished work counted only)")
    parser.add_argument("--all", action="store_true", help="with --text, also list finished work")
    parser.add_argument("--no-github", action="store_true",
                        help="do not read GitHub: no CI chips")
    parser.add_argument("--open", action="store_true", help="open the page in the browser")
    parser.add_argument("--new-token", action="store_true",
                        help="replace the saved page token (the URL changes)")
    parser.add_argument("--no-snapshot", action="store_true",
                        help="do not write the card list to " + SNAPSHOT_FILE)
    parser.add_argument("--terminal-port", type=int, default=0,
                        help="serve the terminal from its own process on this loopback port "
                             f"(suggested {TERMINAL_PORT}); it is started if not running and "
                             "outlives this board. Default 0: this process serves it")
    parser.add_argument("--terminal-only", action="store_true",
                        help="serve only the terminal page on --port (started by --terminal-port)")
    parser.add_argument("--phone-host", default="",
                        help="also serve the read-only pages (no terminal) on this private "
                             "address of this machine, for a phone on the same network; "
                             "plain HTTP with its own access value. Default: off")
    parser.add_argument("--no-meeting", action="store_true",
                        help="do not serve the advisor meeting room")
    parser.add_argument("--meeting-claude-home", default="",
                        help="Claude account directory the meeting room's Claude advisor uses "
                             "(default: this process's own)")
    parser.add_argument("--meeting-codex-home", default="",
                        help="Codex account directory the meeting room's Codex advisor uses "
                             "(default: this process's own)")
    parser.add_argument("--phone-port", type=int, default=PHONE_PORT,
                        help=f"port of the phone view (default {PHONE_PORT})")
    args = parser.parse_args(argv)
    if args.phone_host:
        try:
            args.phone_host = phone_host(args.phone_host)
        except ValueError:
            parser.error("--phone-host must be one private IPv4 address of this machine "
                         "(10.x, 172.16-31.x, 192.168.x or 100.64-127.x)")
        if args.terminal_only or args.once or args.text:
            parser.error("--phone-host goes with the running board only")
        if not 0 <= args.phone_port <= 65535:
            parser.error("--phone-port must be between 0 and 65535")
    if args.terminal_only:
        if not args.port:
            parser.error("--terminal-only needs --port")
        return serve_terminal(args.port)
    if not 2 <= args.interval <= 60:
        parser.error("--interval must be between 2 and 60 seconds")
    window = max(args.active_hours, args.done_hours) * 3600 + 86400
    ci = None if args.no_github else CiSource()
    board = Board(TaskScan(window=window, step_reader=_load_step_reader()),
                  interval=args.interval, active_hours=args.active_hours,
                  done_hours=args.done_hours, ci=ci,
                  snapshot_path=None if (args.no_snapshot or args.once or args.text) else SNAPSHOT_FILE,
                  notice_seen_path=NOTICE_SEEN_FILE,
                  step_budget=None if (args.once or args.text) else STEP_BUDGET)
    if ci is not None and (args.once or args.text):
        ci.refresh()
    if args.once:
        sys.stdout.write(board.refresh().decode("utf-8") + "\n")
        return 0
    if args.text:
        sys.stdout.write(render_text(json.loads(board.refresh()), with_done=args.all))
        return 0
    token = board_token(renew=args.new_token)
    if args.terminal_port and not ensure_terminal_server(args.terminal_port):
        print(f"終端機服務沒有起來（port {args.terminal_port}）；白板照常，終端機連結暫時打不開。",
              file=sys.stderr, flush=True)
    server, url = make_board_server(board.get_bytes, args.port, token=token,
                                    mode="board" if args.terminal_port else "both",
                                    terminal_port=args.terminal_port,
                                    clear_notices=board.clear_notices,
                                    meetings=None if args.no_meeting else
                                    board_meeting.advisor_meeting.MeetingRoom(
                                        claude_home=args.meeting_claude_home or None,
                                        codex_home=args.meeting_codex_home or None))
    stop = threading.Event()
    threading.Thread(target=board.run_forever, args=(stop,), daemon=True).start()
    if ci is not None:
        threading.Thread(target=ci.run_forever, args=(stop,), daemon=True).start()
    print(f"llmtool 任務白板（唯讀，只開在本機）：{url}", flush=True)
    phone = None
    if args.phone_host:
        try:
            phone_token = board_token(PHONE_TOKEN_FILE, renew=args.new_token)
            if monitor.hmac.compare_digest(phone_token.encode("utf-8"), token.encode("utf-8")):
                # The two listeners never share a value: this one crosses the network in clear.
                phone_token = board_token(PHONE_TOKEN_FILE, renew=True)
            phone, phone_url = make_phone_server(
                board.get_bytes, args.phone_host, args.phone_port, token=phone_token)
        except OSError as exc:
            print(f"手機網址沒有開起來（{args.phone_host}:{args.phone_port}：{exc.strerror or exc}）；"
                  "本機白板照常。", file=sys.stderr, flush=True)
        else:
            threading.Thread(target=phone.serve_forever, kwargs={"poll_interval": 0.5},
                             daemon=True).start()
            print(f"手機網址（唯讀，沒有終端機；同一個網路上的裝置拿到這個網址就能看）：{phone_url}",
                  flush=True)
    if args.open:
        import webbrowser
        webbrowser.open(url)
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        if phone is not None:
            phone.shutdown()
            phone.server_close()
        server.server_close()
    print("白板已停止；沒有修改任何任務。")
    return 0


if __name__ == "__main__":
    monitor.switch_to_checkout_venv(script=os.path.abspath(__file__))
    raise SystemExit(main())
