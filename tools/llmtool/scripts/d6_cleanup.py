#!/usr/bin/env python3
"""List and retire eligible D6 worktrees through the D6 lifecycle.

This is a dry run by default.  It reads the read-only D-1 inventory
(``d6_inventory.py``), which classifies each registered D6 with the lifecycle
script's own retire plan.  A D6 is a retirement candidate only when the
inventory says its bound Task is in a terminal state and the lifecycle plan
says ``RETIRE_READY``.

The cleanup script never removes anything itself and adds no removal rule of
its own.  Execution runs ``d6_worktree_lifecycle.py`` with only
``--retire-task-id`` (and ``--execute-approved-retire`` when executing); it
never passes a discard, force or unknown-path evidence flag.  The lifecycle
script remains the only removal gate.

Selection rule: a D6 whose Task is not terminal (including a D6 with no bound
Task) is skipped with ``TASK_NOT_TERMINAL``.  Retiring such a D6 would race a
Task the PM may still be using, so a terminal Task is required before the
lifecycle plan is asked to remove anything.

The per-run ``--limit`` caps how many candidates one run sends to the
lifecycle.  A refusal on one D6 is reported and the run continues with the
next D6.  Exit status distinguishes nothing to do (3), done (0) and some
refused (1).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys


SCRIPTS_DIR = Path(__file__).resolve().parent
PACKAGE_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.append(str(PACKAGE_ROOT))
import d6_inventory as inventory  # noqa: E402
import d6_worktree_lifecycle as lifecycle  # noqa: E402


SKIP_TASK_NOT_TERMINAL = "TASK_NOT_TERMINAL"
SKIP_CAP = "PER_RUN_LIMIT_REACHED"
SKIP_LIFECYCLE_RESULT_UNKNOWN = "LIFECYCLE_RESULT_UNKNOWN"
SKIP_LIFECYCLE_RUN_FAILED = "D6_CLEANUP_LIFECYCLE_UNAVAILABLE"
TERMINAL_TASK_CATEGORY = "terminal"
ELIGIBLE_CLASSIFICATION = "RETIRE_READY"
DEFAULT_LIMIT = 25
LIFECYCLE_TIMEOUT_SECONDS = 1800

EXIT_DONE = 0
EXIT_REFUSED = 1
EXIT_NOTHING_TO_DO = 3


class CleanupError(Exception):
    """Stable, sanitized refusal for this command."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _stop(code):
    raise CleanupError(code)


def lifecycle_command(repo_root, task_ids, execute):
    """Build a lifecycle retire command using only the sanctioned retire flags."""
    argv = [sys.executable, "-B", str(SCRIPTS_DIR / "d6_worktree_lifecycle.py")]
    if repo_root is not None:
        argv.extend(("--repo-root", str(repo_root)))
    for task_id in task_ids:
        argv.extend(("--retire-task-id", task_id))
    if execute:
        argv.append("--execute-approved-retire")
    return argv


def _run_lifecycle(repo_root, task_ids, execute, runner=None):
    """Run the lifecycle retire command read-only unless ``execute`` is true."""
    argv = lifecycle_command(repo_root, task_ids, execute)
    if runner is None:
        runner = subprocess.run
    return runner(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                  stderr=subprocess.PIPE, check=False, text=True,
                  timeout=LIFECYCLE_TIMEOUT_SECONDS)


def _lifecycle_results(completed):
    """Parse the lifecycle one-JSON-line-per-task output; malformed lines ignored."""
    stdout = getattr(completed, "stdout", b"")
    if isinstance(stdout, bytes):
        try:
            stdout = stdout.decode("utf-8")
        except UnicodeDecodeError:
            return {}
    if type(stdout) is not str:
        return {}
    results = {}
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except (TypeError, ValueError, RecursionError):
            continue
        if type(item) is dict and type(item.get("task_id")) is str:
            results[item["task_id"]] = item
    return results


def _reason_from_lifecycle(item):
    reasons = item.get("reasons")
    if (type(reasons) is list and reasons and type(reasons[0]) is str and
            reasons[0]):
        return reasons[0]
    state = item.get("result")
    if type(state) is str and state:
        return "LIFECYCLE_" + state
    return SKIP_LIFECYCLE_RESULT_UNKNOWN


def _item_bytes(item):
    value = item.get("bytes_on_disk")
    if type(value) is not int or value < 0:
        return 0
    return value


def _entry(item, *, result=None, reason=None, reasons=None):
    entry = {
        "task_id": item.get("d6_id"),
        "bytes": _item_bytes(item),
        "task_category": item.get("task_category"),
        "retire_classification": item.get("retire_classification"),
    }
    if result is not None:
        entry["result"] = result
    if reason is not None:
        entry["reason"] = reason
    if reasons is not None:
        entry["reasons"] = list(reasons)
    return entry


def _inventory_reason(item):
    reasons = item.get("retire_reasons")
    if type(reasons) is list and reasons and type(reasons[0]) is str and reasons[0]:
        return reasons[0]
    classification = item.get("retire_classification")
    if type(classification) is str and classification:
        return "LIFECYCLE_" + classification
    return SKIP_LIFECYCLE_RESULT_UNKNOWN


def run(*, execute=False, limit=DEFAULT_LIMIT, repo_root=None, workspace_root=None,
        trust=None, inventory_reader=None, inventory_report=None,
        lifecycle_call=None):
    """Plan or execute cleanup of eligible D6 worktrees; return the summary.

    ``inventory_reader``, ``inventory_report`` and ``lifecycle_call`` exist for
    tests.  Production passes none of them, so the D-1 inventory and the
    lifecycle subprocess are used.
    """
    if type(limit) is not int or isinstance(limit, bool) or limit < 1:
        _stop("D6_CLEANUP_LIMIT_INVALID")
    if trust is None:
        trust = lifecycle._load_trust()
    repo_root = Path(trust["canonical_root"] if repo_root is None else repo_root)
    if workspace_root is None:
        workspace_root = trust["tasks_root"]

    if inventory_report is not None:
        report = inventory_report
    elif inventory_reader is not None:
        report = inventory_reader(canonical_root=repo_root,
                                  workspace_root=workspace_root)
    else:
        report = inventory.collect_inventory(canonical_root=repo_root,
                                             workspace_root=workspace_root)

    entries = []
    candidates = []
    refused = 0
    deferred = 0
    cap_reached = False
    skipped = {}
    report_items = [item for item in (report.get("d6s") or [])
                    if type(item) is dict]
    for item in sorted(report_items,
                       key=lambda item: str(item.get("d6_id") or "")):
        task_id = item.get("d6_id")
        if type(task_id) is not str or not task_id:
            continue
        if item.get("task_category") != TERMINAL_TASK_CATEGORY:
            # Selection rule: only a terminal Task may be retired.  A Task that
            # is open or absent is skipped, never sent to the lifecycle.
            entries.append(_entry(item, result="SKIPPED",
                                  reason=SKIP_TASK_NOT_TERMINAL))
            skipped[SKIP_TASK_NOT_TERMINAL] = skipped.get(
                SKIP_TASK_NOT_TERMINAL, 0) + 1
            continue
        if item.get("retire_classification") != ELIGIBLE_CLASSIFICATION:
            reason = _inventory_reason(item)
            entries.append(_entry(item, result="SKIPPED", reason=reason,
                                  reasons=item.get("retire_reasons") or []))
            refused += 1
            skipped[reason] = skipped.get(reason, 0) + 1
            continue
        if len(candidates) >= limit:
            cap_reached = True
            deferred += 1
            entries.append(_entry(item, result="DEFERRED", reason=SKIP_CAP))
            skipped[SKIP_CAP] = skipped.get(SKIP_CAP, 0) + 1
            continue
        entry = _entry(item)
        candidates.append(entry)
        entries.append(entry)

    retired = 0
    partially_retired = 0
    bytes_freed = 0
    if execute and candidates:
        for entry in candidates:
            task_id = entry["task_id"]
            try:
                if lifecycle_call is None:
                    completed = _run_lifecycle(repo_root, [task_id], True)
                else:
                    completed = lifecycle_call([task_id], True)
            except Exception:
                entry.update(result="SKIPPED", reason=SKIP_LIFECYCLE_RUN_FAILED)
                refused += 1
                skipped[SKIP_LIFECYCLE_RUN_FAILED] = skipped.get(
                    SKIP_LIFECYCLE_RUN_FAILED, 0) + 1
                continue
            parsed = _lifecycle_results(completed)
            item = parsed.get(task_id)
            if item is None:
                entry.update(result="SKIPPED",
                             reason=SKIP_LIFECYCLE_RESULT_UNKNOWN)
                refused += 1
                skipped[SKIP_LIFECYCLE_RESULT_UNKNOWN] = skipped.get(
                    SKIP_LIFECYCLE_RESULT_UNKNOWN, 0) + 1
                continue
            result = item.get("result")
            if result == "REMOVED":
                retired += 1
                bytes_freed += entry["bytes"]
                entry["result"] = "RETIRED"
            elif item.get("tree_removed") is True:
                # The lifecycle removed the tree before a later registry
                # failure; the tree is gone, so report the partial removal.
                partially_retired += 1
                bytes_freed += entry["bytes"]
                reason = _reason_from_lifecycle(item)
                entry.update(result="PARTIALLY_RETIRED", reason=reason,
                             reasons=item.get("reasons") or [])
                refused += 1
                skipped[reason] = skipped.get(reason, 0) + 1
            else:
                reason = _reason_from_lifecycle(item)
                entry.update(result="SKIPPED", reason=reason,
                             reasons=item.get("reasons") or [])
                refused += 1
                skipped[reason] = skipped.get(reason, 0) + 1
    elif candidates:
        for entry in candidates:
            entry.update(result="WOULD_RETIRE", bytes=entry["bytes"])
        bytes_freed = sum(entry["bytes"] for entry in candidates)

    if refused:
        exit_status = EXIT_REFUSED
    elif candidates:
        exit_status = EXIT_DONE
    else:
        exit_status = EXIT_NOTHING_TO_DO

    summary = {
        "mode": "execute" if execute else "dry-run",
        "visited": len(entries),
        "eligible": len(candidates),
        "retired": retired,
        "refused": refused,
        "skipped": dict(sorted(skipped.items())),
        "cap": limit,
        "bytes": bytes_freed,
        "records": entries,
        "exit_status": exit_status,
    }
    if execute:
        summary["partially_retired"] = partially_retired
        summary["bytes_freed"] = bytes_freed
    else:
        summary["would_retire"] = len(candidates)
        summary["bytes_to_free"] = bytes_freed
    if cap_reached:
        summary["cap_reached"] = True
        summary["remaining"] = deferred
    return summary


def _main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", "--execute-approved-retire",
                        action="store_true", dest="execute",
                        help="retire eligible D6 worktrees; default is a dry run")
    parser.add_argument("--dry-run", action="store_true",
                        help="explicitly keep the default dry-run behaviour")
    parser.add_argument("--limit", "--max-retire", "--max", "--cap", type=int,
                        default=DEFAULT_LIMIT, dest="limit",
                        help="most eligible D6s one run retires (default %d)"
                             % DEFAULT_LIMIT)
    parser.add_argument("--repo-root", default=None)
    parser.add_argument("--workspace-root", default=None)
    args = parser.parse_args(argv)
    try:
        summary = run(execute=args.execute and not args.dry_run,
                      limit=args.limit, repo_root=args.repo_root,
                      workspace_root=args.workspace_root)
    except (lifecycle.LifecycleError, lifecycle.TrustError, CleanupError) as exc:
        print("STOP: D6 cleanup rejected (" + exc.code + ")", file=sys.stderr)
        return EXIT_REFUSED
    except (OSError, subprocess.SubprocessError):
        print("STOP: D6 cleanup rejected (D6_CLEANUP_UNAVAILABLE)",
              file=sys.stderr)
        return EXIT_REFUSED
    print(json.dumps(summary, sort_keys=True))
    return summary["exit_status"]


main = _main


if __name__ == "__main__":
    raise SystemExit(_main())
