#!/usr/bin/env python3
"""Read-only inventory of all registered D6 worktrees.

Reads the D6 registry through d6_worktree_lifecycle._read_registry_record,
correlates each D6 with bound Tasks in TaskStore, inspects local Git and
filesystem state without mutating anything or fetching from remotes, and
reports per-D6 details plus a Task-category x work-category summary.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import stat
import sys
import time


_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
import d6_worktree_lifecycle as lifecycle  # noqa: E402

try:
    from llmtool.errors import LLMToolError
    from llmtool.task_status import derive_state
    from llmtool.task_store import TaskStore
except ImportError:
    _PACKAGE_ROOT = str(Path(__file__).resolve().parents[1])
    if _PACKAGE_ROOT not in sys.path:
        sys.path.append(_PACKAGE_ROOT)
    from llmtool.errors import LLMToolError
    from llmtool.task_status import derive_state
    from llmtool.task_store import TaskStore


TERMINAL_TASK_STATES = frozenset(("COMPLETED", "ABANDONED", "FAILED"))
TASK_CATEGORIES = ("open", "terminal", "no_task")
WORK_CATEGORIES = ("on_main", "own_commits", "dirty")


def _bound_d6_ids(record):
    """Return every D6 identifier referenced by one Task record."""
    ids = set(TaskStore._d6_named_ids(record))
    completion = record.get("completion")
    if type(completion) is dict:
        reviewer_task_id = completion.get("reviewer_task_id")
        if type(reviewer_task_id) is str and reviewer_task_id:
            ids.add(reviewer_task_id)
    claim = record.get("review_dispatch_claim")
    claims = [claim] if type(claim) is dict else claim if type(claim) is list else []
    for item in claims:
        if type(item) is dict:
            for key in ("reviewer_task", "executor_task"):
                value = item.get(key)
                if type(value) is str and value:
                    ids.add(value)
    debug_entries = record.get("high_debug")
    if type(debug_entries) is list:
        for entry in debug_entries:
            if type(entry) is dict:
                value = entry.get("d6")
                if type(value) is str and value:
                    ids.add(value)
    return ids


def _scan_task_bindings(store):
    """Map D6 task_id -> sorted list of {task_id, state} from TaskStore."""
    bindings = {}
    scan_errors = []
    try:
        task_ids = store.task_ids()
    except LLMToolError as exc:
        scan_errors.append({
            "task_id": None,
            "error": getattr(exc, "code", None) or str(exc),
        })
        return bindings, scan_errors
    for task_id in task_ids:
        try:
            record = store.get(task_id)
        except LLMToolError as exc:
            scan_errors.append({
                "task_id": task_id,
                "error": getattr(exc, "code", None) or str(exc),
            })
            continue
        state = derive_state(record)
        for d6_id in _bound_d6_ids(record):
            bindings.setdefault(d6_id, []).append({
                "task_id": task_id,
                "state": state,
            })
    for items in bindings.values():
        items.sort(key=lambda item: item["task_id"])
    return bindings, scan_errors


def _directory_bytes(root):
    """Sum st_size of entries under root without following symlinks."""
    total = 0
    stack = [str(root)]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        stack.append(entry.path)
                    else:
                        total += info.st_size
        except OSError:
            continue
    return total


def _git_metrics(root, now):
    """Collect local read-only Git metrics for one existing D6 worktree."""
    head_res = lifecycle._run_git(root, "rev-parse", "--verify", "HEAD", check=False)
    if head_res.returncode != 0:
        return {
            "branch": None,
            "head_sha": None,
            "on_origin_main": None,
            "own_commit_count": None,
            "newest_own_commit_age_seconds": None,
            "tracked_dirty_count": 0,
            "untracked_count": 0,
        }
    head_sha = head_res.stdout.strip()
    branch_res = lifecycle._run_git(root, "branch", "--show-current", check=False)
    current_branch = branch_res.stdout.strip() if branch_res.returncode == 0 else ""

    origin_main = "refs/remotes/origin/main"
    has_origin_main = (
        lifecycle._run_git(
            root, "rev-parse", "--verify", "--quiet",
            origin_main + "^{commit}", check=False,
        ).returncode == 0
    )
    if has_origin_main:
        on_origin_main = (
            lifecycle._run_git(
                root, "merge-base", "--is-ancestor", head_sha, origin_main,
                check=False,
            ).returncode == 0
        )
        count_res = lifecycle._run_git(
            root, "rev-list", "--count", origin_main + ".." + head_sha,
            check=False,
        )
        own_commit_count = (
            int(count_res.stdout.strip())
            if count_res.returncode == 0 and count_res.stdout.strip().isdigit()
            else None
        )
        if own_commit_count and own_commit_count > 0:
            ts_res = lifecycle._run_git(
                root, "log", "-1", "--format=%ct",
                origin_main + ".." + head_sha, check=False,
            )
            ts_text = ts_res.stdout.strip()
            if ts_res.returncode == 0 and ts_text.isdigit():
                newest_age = max(0, int(now) - int(ts_text))
            else:
                newest_age = None
        else:
            newest_age = None
    else:
        on_origin_main = None
        own_commit_count = None
        newest_age = None

    tracked_dirty_count = len(lifecycle._tracked_changes(root))
    untracked_raw = lifecycle._run_git(
        root, "ls-files", "--others", "--exclude-standard", "-z", check=False,
    ).stdout
    untracked_count = len([p for p in untracked_raw.split("\0") if p])

    return {
        "branch": current_branch or None,
        "head_sha": head_sha,
        "on_origin_main": on_origin_main,
        "own_commit_count": own_commit_count,
        "newest_own_commit_age_seconds": newest_age,
        "tracked_dirty_count": tracked_dirty_count,
        "untracked_count": untracked_count,
    }


def _task_category(bound_tasks, *, has_scan_errors=False):
    if not bound_tasks:
        return "unknown" if has_scan_errors else "no_task"
    if all(item["state"] in TERMINAL_TASK_STATES for item in bound_tasks):
        return "unknown" if has_scan_errors else "terminal"
    return "open"


def _work_category(exists, metrics):
    if not exists:
        return "unknown"
    if metrics["tracked_dirty_count"] > 0 or metrics["untracked_count"] > 0:
        return "dirty"
    if metrics["own_commit_count"] is not None and metrics["own_commit_count"] > 0:
        return "own_commits"
    if metrics["on_origin_main"] is True:
        return "on_main"
    if metrics["on_origin_main"] is False:
        return "own_commits"
    return "unknown"


def _retire_dry_run_classification(d6_id, record, *, canonical_root, common_dir,
                                   workspace_root, trust):
    """Mirror d6_worktree_lifecycle.retire_worktrees dry-run classification."""
    try:
        plan = lifecycle._retire_plan(
            d6_id, record,
            canonical_root=canonical_root,
            common_dir=common_dir,
            workspace_root=workspace_root,
            squash=None,
            trust=trust,
        )
    except lifecycle.LifecycleError as exc:
        return "BLOCKED", [exc.code]
    reasons = list(plan["reasons"])
    if not reasons:
        return "RETIRE_READY", []
    trust_rotated = plan.get("trust_rotated") is True and record is not None
    retain_blocked = (
        (plan["content_block"] and record is not None and
         set(reasons) <= lifecycle.CONTENT_REASONS) or
        trust_rotated
    )
    return ("RETAIN_BLOCKED" if retain_blocked else "BLOCKED"), reasons


def collect_inventory(*, canonical_root, workspace_root=None, store=None, now=None):
    """Collect a read-only inventory of every registered D6 worktree."""
    trust = lifecycle._load_trust()
    workspace_root = Path(
        trust["tasks_root"] if workspace_root is None else workspace_root
    )
    if (workspace_root != Path(trust["tasks_root"]) and
            not os.environ.get("LLMTOOL_D6_TESTING")):
        lifecycle._stop("D6_WORKSPACE_ROOT_INVALID")
    workspace_root = Path(os.path.realpath(workspace_root))
    canonical_root = Path(canonical_root).resolve(strict=True)
    if (lifecycle._run_git(
            canonical_root, "rev-parse", "--show-toplevel").stdout.strip() !=
            str(canonical_root)):
        lifecycle._stop("D6_REPOSITORY_INVALID")
    common_dir = Path(
        lifecycle._run_git(
            canonical_root, "rev-parse", "--path-format=absolute",
            "--git-common-dir",
        ).stdout.strip()
    )
    if (not common_dir.is_absolute() or common_dir.name != ".git" or
            Path(os.path.realpath(common_dir)) != common_dir):
        lifecycle._stop("D6_COMMON_DIR_INVALID")
    if (lifecycle._run_git(
            canonical_root, "remote", "get-url", "origin").stdout.strip()
            not in trust["origins"]):
        lifecycle._stop("D6_ORIGIN_INVALID")

    registry = common_dir / "llmtool-worktrees"
    lifecycle._safe_dir(registry, mode=0o700, uid=os.getuid())

    store = TaskStore() if store is None else store
    task_bindings, task_scan_errors = _scan_task_bindings(store)
    has_scan_errors = bool(task_scan_errors)
    now_epoch = time.time() if now is None else now

    summary = {
        task_cat: {work_cat: 0 for work_cat in WORK_CATEGORIES}
        for task_cat in TASK_CATEGORIES
    }
    unknown_task_row = {work_cat: 0 for work_cat in WORK_CATEGORIES}
    unknown_work_counts = {task_cat: 0 for task_cat in (*TASK_CATEGORIES, "unknown")}
    d6s = []

    for record_path in sorted(registry.glob("*.json")):
        d6_id = record_path.stem
        try:
            record = lifecycle._read_registry_record(record_path)
        except lifecycle.LifecycleError as exc:
            bound_tasks = task_bindings.get(d6_id, [])
            task_cat = _task_category(bound_tasks, has_scan_errors=has_scan_errors)
            unknown_work_counts[task_cat] += 1
            d6s.append({
                "d6_id": d6_id,
                "registry_state": None,
                "record_error": exc.code,
                "root": str(workspace_root / d6_id),
                "exists": False,
                "bound_tasks": bound_tasks,
                "task_category": task_cat,
                "work_category": "unknown",
                "branch": None,
                "head_sha": None,
                "on_origin_main": None,
                "own_commit_count": None,
                "newest_own_commit_age_seconds": None,
                "tracked_dirty_count": 0,
                "untracked_count": 0,
                "bytes_on_disk": 0,
                "retire_classification": "BLOCKED",
                "retire_reasons": [exc.code],
            })
            continue

        record_task_id = record.get("task_id")
        if type(record_task_id) is str and record_task_id:
            d6_id = record_task_id

        trust_status = lifecycle._trust_binding_status(record, trust)
        root = workspace_root / d6_id
        if trust_status == "rotated":
            recorded_root = lifecycle._rotated_record_root(
                record, d6_id, canonical_root, common_dir,
            )
            if recorded_root is not None:
                root = recorded_root

        try:
            root_info = root.lstat()
            exists = stat.S_ISDIR(root_info.st_mode)
        except OSError:
            exists = False

        if exists:
            metrics = _git_metrics(root, now_epoch)
            bytes_on_disk = _directory_bytes(root)
        else:
            metrics = {
                "branch": None,
                "head_sha": None,
                "on_origin_main": None,
                "own_commit_count": None,
                "newest_own_commit_age_seconds": None,
                "tracked_dirty_count": 0,
                "untracked_count": 0,
            }
            bytes_on_disk = 0

        branch = metrics["branch"] or (
            record.get("branch") if type(record.get("branch")) is str else None
        )
        bound_tasks = task_bindings.get(d6_id, [])
        task_cat = _task_category(bound_tasks, has_scan_errors=has_scan_errors)
        work_cat = _work_category(exists, metrics)

        if work_cat in WORK_CATEGORIES:
            target_row = unknown_task_row if task_cat == "unknown" else summary[task_cat]
            target_row[work_cat] += 1
        else:
            unknown_work_counts[task_cat] += 1

        retire_cls, retire_reasons = _retire_dry_run_classification(
            d6_id, record,
            canonical_root=canonical_root,
            common_dir=common_dir,
            workspace_root=workspace_root,
            trust=trust,
        )

        d6s.append({
            "d6_id": d6_id,
            "registry_state": record.get("state"),
            "root": str(root),
            "exists": exists,
            "bound_tasks": bound_tasks,
            "task_category": task_cat,
            "work_category": work_cat,
            "branch": branch,
            "head_sha": metrics["head_sha"],
            "on_origin_main": metrics["on_origin_main"],
            "own_commit_count": metrics["own_commit_count"],
            "newest_own_commit_age_seconds": metrics["newest_own_commit_age_seconds"],
            "tracked_dirty_count": metrics["tracked_dirty_count"],
            "untracked_count": metrics["untracked_count"],
            "bytes_on_disk": bytes_on_disk,
            "retire_classification": retire_cls,
            "retire_reasons": retire_reasons,
        })

    if any(unknown_task_row.values()) or unknown_work_counts["unknown"] > 0:
        summary["unknown"] = unknown_task_row
    if any(unknown_work_counts.values()):
        for task_cat in summary:
            summary[task_cat]["unknown"] = unknown_work_counts[task_cat]

    return {
        "canonical_root": str(canonical_root),
        "workspace_root": str(workspace_root),
        "total": len(d6s),
        "task_scan_errors": task_scan_errors,
        "summary": summary,
        "d6s": d6s,
    }


def format_summary(report):
    """Format the Task-category x work-category count matrix."""
    summary = report["summary"]
    task_rows = list(TASK_CATEGORIES) + (["unknown"] if "unknown" in summary else [])
    has_unknown = any("unknown" in summary[t] for t in task_rows)
    cols = list(WORK_CATEGORIES) + (["unknown"] if has_unknown else [])
    labels = {
        "open": "open",
        "terminal": "terminal",
        "no_task": "no Task",
        "on_main": "on main",
        "own_commits": "own commits",
        "dirty": "dirty",
        "unknown": "unknown",
    }
    header = f"{'Task \\ Work':<12}" + "".join(f"{labels[c]:>13}" for c in cols)
    lines = [header, "-" * len(header)]
    for task_cat in task_rows:
        row = f"{labels[task_cat]:<12}" + "".join(
            f"{summary[task_cat].get(c, 0):>13}" for c in cols
        )
        lines.append(row)
    lines.append(f"Total D6s: {report['total']}")
    scan_errors = report.get("task_scan_errors") or []
    if scan_errors:
        lines.append(f"Task scan errors: {len(scan_errors)}")
    return "\n".join(lines)


def _main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", default=None,
                        help="canonical repository root (defaults to trust.json)")
    parser.add_argument("--workspace-root", default=None,
                        help="D6 workspace root (defaults to trust.json)")
    parser.add_argument("--summary-only", action="store_true",
                        help="print only the category summary table")
    args = parser.parse_args(argv)

    trust = lifecycle._load_trust()
    repo_root = args.repo_root if args.repo_root is not None else trust["canonical_root"]
    report = collect_inventory(
        canonical_root=repo_root,
        workspace_root=args.workspace_root,
    )
    if args.summary_only:
        print(format_summary(report))
    else:
        print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
