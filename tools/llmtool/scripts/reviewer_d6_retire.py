#!/usr/bin/env python3
"""Retire reviewer D6 worktrees whose reviewed PR is merged or closed.

This is a dry run by default.  It lists the active reviewer D6 records with
``d6_worktree_lifecycle.py``'s own registry reader and reviewer-record check,
then finds the review dispatch claim in the local TaskStore whose
``reviewer_task`` is the D6 task id.  That claim names the PR.  The PR state and
head are read from GitHub through the repository's verified AI ``gh``
environment.  A D6 is eligible only when its PR is MERGED or CLOSED.

The exact lifecycle evidence string ``TASK_ID=PR_NUMBER:HEAD_SHA`` is passed to
the lifecycle script's existing retire command.  The lifecycle script remains
the only removal gate.  A D6 is skipped, with a reason code, when no claim
names it, when claims name it with different PRs, when the PR is still open,
when a GitHub or TaskStore read is in doubt, or when a live process still uses
the D6 root.

``--execute`` is required to change anything.  ``--limit`` caps the number of
eligible D6s this run sends to the lifecycle retire path; the summary reports
the cap and whether it stopped before all registry records were examined.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from types import SimpleNamespace


SCRIPTS_DIR = Path(__file__).resolve().parent
PACKAGE_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.append(str(PACKAGE_ROOT))
import d6_worktree_lifecycle as lifecycle  # noqa: E402


SKIP_NO_CLAIM = "NO_REVIEW_DISPATCH_CLAIM"
SKIP_CONFLICTING_CLAIMS = "CONFLICTING_REVIEW_DISPATCH_CLAIMS"
SKIP_PR_OPEN = "PR_STILL_OPEN"
SKIP_PR_READ_UNKNOWN = "PR_READ_UNKNOWN"
SKIP_STORE_READ_UNKNOWN = "TASK_STORE_READ_UNKNOWN"
SKIP_LIVE_PROCESS = "LIVE_REVIEWER_PROCESS"
SKIP_LIVENESS_UNKNOWN = "LIVENESS_UNKNOWN"
SKIP_REGISTRY_READ_UNKNOWN = "REGISTRY_READ_UNKNOWN"
SKIP_LIFECYCLE_RESULT_UNKNOWN = "LIFECYCLE_RESULT_UNKNOWN"

ACTIVE_REVIEWER_STATES = frozenset(("ACTIVE", "REPAIR"))
ELIGIBLE_PR_STATES = frozenset(("MERGED", "CLOSED"))
PR_STATES = frozenset(("OPEN", "MERGED", "CLOSED"))
SHA40_RE = re.compile(r"[0-9a-f]{40}\Z")
SLUG_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
DEFAULT_LIMIT = 25
GH_TIMEOUT_SECONDS = 60
LIFECYCLE_TIMEOUT_SECONDS = 1800


class RetireError(Exception):
    """Stable, sanitized refusal for this command."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


class StoreReadError(Exception):
    """A TaskStore record needed to find the review dispatch claim is unknown."""


def _stop(code):
    raise RetireError(code)


def _package_store(task_store_root=None):
    """Construct the local TaskStore, importing the package beside this script."""
    try:
        from llmtool.task_store import TaskStore
    except ImportError:
        package_root = str(SCRIPTS_DIR.parent)
        if package_root not in sys.path:
            sys.path.append(package_root)
        from llmtool.task_store import TaskStore
    return TaskStore(task_store_root) if task_store_root is not None else TaskStore()


def _default_gh_runner(args):
    """Run ``gh`` under the verified AI identity, as the other gh readers do."""
    from llmtool.ai_github_exec import AiIdentityError, verified_ai_env

    command = ["gh", *args]
    try:
        env = verified_ai_env()
    except AiIdentityError as exc:
        return SimpleNamespace(returncode=2, stdout=b"", stderr=str(exc.code).encode())
    try:
        return subprocess.run(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, check=False, timeout=GH_TIMEOUT_SECONDS,
            env=env)
    except (OSError, subprocess.SubprocessError):
        return SimpleNamespace(returncode=2, stdout=b"", stderr=b"")


def _read_pr(gh_runner, slug, pr):
    """Return ``(state, head_sha)`` for one PR, or None on any doubt."""
    try:
        result = gh_runner(["pr", "view", str(pr), "--repo", slug,
                            "--json", "state,headRefOid"])
    except Exception:
        return None
    if getattr(result, "returncode", 1) != 0:
        return None
    stdout = getattr(result, "stdout", None)
    if isinstance(stdout, bytes):
        try:
            stdout = stdout.decode("utf-8")
        except UnicodeDecodeError:
            return None
    if type(stdout) is not str:
        return None
    try:
        payload = json.loads(stdout)
    except (TypeError, ValueError, RecursionError):
        return None
    if type(payload) is not dict:
        return None
    state = payload.get("state")
    head = payload.get("headRefOid")
    if type(state) is not str or state not in PR_STATES:
        return None
    if type(head) is not str or SHA40_RE.fullmatch(head) is None:
        return None
    return state, head


def _claims_by_reviewer(store):
    """Map reviewer D6 task id to the set of PR numbers named by review claims.

    Raises ``StoreReadError`` if any Task record, or a claim it holds, cannot be
    read or is not the shape the TaskStore writes.  A doubt is never treated as
    "no claim".
    """
    try:
        task_ids = list(store.task_ids())
    except Exception:
        raise StoreReadError() from None
    claims = {}
    for task_id in task_ids:
        try:
            record = store.get(task_id)
        except Exception:
            raise StoreReadError() from None
        if type(record) is not dict:
            raise StoreReadError()
        raw = record.get("review_dispatch_claim")
        if raw is None:
            continue
        if type(raw) is dict:
            items = [raw]
        elif type(raw) is list:
            items = raw
        else:
            raise StoreReadError()
        for item in items:
            if type(item) is not dict:
                raise StoreReadError()
            reviewer = item.get("reviewer_task")
            if reviewer is None:
                continue
            if type(reviewer) is not str:
                raise StoreReadError()
            pr = item.get("pr")
            if (type(pr) is not int or isinstance(pr, bool) or
                    not 1 <= pr <= 999999999):
                raise StoreReadError()
            claims.setdefault(reviewer, set()).add(pr)
    return claims


def _active_reviewer_records(registry):
    """Return ``(records, skipped)`` for the registry's active reviewer D6s.

    ``records`` holds ``(task_id, record)`` sorted by task id.  ``skipped``
    holds ``(task_id, reason)`` for a JSON record the lifecycle reader cannot
    read; an unreadable record is never silently ignored.
    """
    records = []
    skipped = []
    for path in sorted(Path(registry).glob("*.json")):
        task_id = path.stem
        if not lifecycle.TASK_ID_RE.fullmatch(task_id):
            continue
        try:
            record = lifecycle._read_registry_record(path)
        except lifecycle.LifecycleError:
            skipped.append((task_id, SKIP_REGISTRY_READ_UNKNOWN))
            continue
        if type(record) is not dict or record.get("task_id") != task_id:
            skipped.append((task_id, SKIP_REGISTRY_READ_UNKNOWN))
            continue
        if not lifecycle._is_reviewer_record(record):
            continue
        if record.get("state") not in ACTIVE_REVIEWER_STATES:
            continue
        records.append((task_id, record))
    return records, skipped


def _record_root(record, workspace_root, task_id):
    root = record.get("root_realpath")
    if type(root) is str and root.startswith("/"):
        return Path(root)
    return Path(workspace_root) / task_id


def _tree_bytes(root):
    """Bytes of the regular files and symlinks under ``root``, best effort."""
    total = 0
    for directory, dirnames, filenames in os.walk(str(root), followlinks=False):
        for name in filenames:
            try:
                total += os.lstat(os.path.join(directory, name)).st_size
            except OSError:
                pass
        for name in list(dirnames):
            path = os.path.join(directory, name)
            try:
                info = os.lstat(path)
            except OSError:
                continue
            if stat.S_ISLNK(info.st_mode):
                total += info.st_size
    return total


def evidence_string(task_id, pr_number, head_sha):
    """The exact lifecycle review evidence form ``TASK_ID=PR_NUMBER:HEAD_SHA``."""
    return str(task_id) + "=" + str(pr_number) + ":" + str(head_sha)


def lifecycle_command(repo_root, candidates, execute):
    """Build the lifecycle retire command for these ``(task_id, evidence)`` pairs."""
    argv = [sys.executable, "-B", str(SCRIPTS_DIR / "d6_worktree_lifecycle.py")]
    if repo_root is not None:
        argv.extend(("--repo-root", str(repo_root)))
    for task_id, evidence in candidates:
        argv.extend(("--retire-task-id", task_id,
                     "--reviewed-pr-evidence", evidence))
    if execute:
        argv.append("--execute-approved-retire")
    return argv


def _run_lifecycle(repo_root, candidates, execute, runner=None):
    """Run the lifecycle retire command read-only unless ``execute`` is true."""
    argv = lifecycle_command(repo_root, candidates, execute)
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


def _skip(skipped, reason):
    skipped[reason] = skipped.get(reason, 0) + 1


def _reason_from_lifecycle(item):
    reasons = item.get("reasons")
    if (type(reasons) is list and reasons and type(reasons[0]) is str and
            reasons[0]):
        return reasons[0]
    state = item.get("result")
    if type(state) is str and state:
        return "LIFECYCLE_" + state
    return SKIP_LIFECYCLE_RESULT_UNKNOWN


def run(*, execute=False, limit=DEFAULT_LIMIT, repo_root=None, workspace_root=None,
        store=None, gh_runner=None, lifecycle_call=None, trust=None, registry=None,
        task_store_root=None):
    """Plan or execute reviewer D6 retirement; return the summary mapping.

    ``registry`` and the injectable readers exist for tests; production passes
    none of them, so the lifecycle registry reader and the verified gh reader
    are used.  ``limit`` is the largest number of eligible D6s one run sends to
    the lifecycle retire path.
    """
    if type(limit) is not int or isinstance(limit, bool) or limit < 1:
        _stop("D6_RETIRE_LIMIT_INVALID")
    if trust is None:
        trust = lifecycle._load_trust()
    repo_root = Path(trust["canonical_root"] if repo_root is None else repo_root)
    workspace_root = Path(trust["tasks_root"]
                          if workspace_root is None else workspace_root)
    slug = trust.get("slug")
    if type(slug) is not str or SLUG_RE.fullmatch(slug) is None:
        _stop("D6_RETIRE_REPO_UNKNOWN")
    if registry is None:
        _canonical, _common, registry = lifecycle._lease_registry(repo_root, trust)
    if gh_runner is None:
        gh_runner = _default_gh_runner
    if store is None:
        store = _package_store(task_store_root)

    records, registry_skips = _active_reviewer_records(registry)
    total = len(records) + len(registry_skips)
    try:
        claims = _claims_by_reviewer(store)
        store_unknown = False
    except StoreReadError:
        claims = {}
        store_unknown = True

    skipped = {}
    results = []
    candidates = []
    bytes_before = {}
    visited = 0
    cap_reached = False

    def add_result(task_id, result, reason=None, evidence=None):
        item = {"task_id": task_id, "result": result}
        if reason is not None:
            item["reason"] = reason
        if evidence is not None:
            item["evidence"] = evidence
        results.append(item)

    for task_id, reason in registry_skips:
        visited += 1
        _skip(skipped, reason)
        add_result(task_id, "SKIPPED", reason)

    for task_id, record in records:
        if len(candidates) >= limit:
            cap_reached = True
            break
        visited += 1
        if store_unknown:
            _skip(skipped, SKIP_STORE_READ_UNKNOWN)
            add_result(task_id, "SKIPPED", SKIP_STORE_READ_UNKNOWN)
            continue
        prs = claims.get(task_id)
        if not prs:
            _skip(skipped, SKIP_NO_CLAIM)
            add_result(task_id, "SKIPPED", SKIP_NO_CLAIM)
            continue
        if len(prs) != 1:
            _skip(skipped, SKIP_CONFLICTING_CLAIMS)
            add_result(task_id, "SKIPPED", SKIP_CONFLICTING_CLAIMS)
            continue
        pr = next(iter(prs))
        pr_read = _read_pr(gh_runner, slug, pr)
        if pr_read is None:
            _skip(skipped, SKIP_PR_READ_UNKNOWN)
            add_result(task_id, "SKIPPED", SKIP_PR_READ_UNKNOWN)
            continue
        state, head = pr_read
        if state not in ELIGIBLE_PR_STATES:
            _skip(skipped, SKIP_PR_OPEN)
            add_result(task_id, "SKIPPED", SKIP_PR_OPEN)
            continue
        root = _record_root(record, workspace_root, task_id)
        live, liveness_error = lifecycle._worktree_holders(root)
        if live is None:
            _skip(skipped, SKIP_LIVENESS_UNKNOWN)
            add_result(task_id, "SKIPPED", SKIP_LIVENESS_UNKNOWN)
            continue
        if live:
            _skip(skipped, SKIP_LIVE_PROCESS)
            add_result(task_id, "SKIPPED", SKIP_LIVE_PROCESS)
            continue
        evidence = evidence_string(task_id, pr, head)
        candidate = (task_id, evidence)
        candidates.append(candidate)
        if execute:
            bytes_before[task_id] = _tree_bytes(root)

    retired = 0
    partially_retired = 0
    retire_ready = 0
    bytes_freed = 0
    if candidates:
        if lifecycle_call is None:
            completed = _run_lifecycle(repo_root, candidates, execute)
        else:
            completed = lifecycle_call(candidates, execute)
        lines = _lifecycle_results(completed)
        for task_id, evidence in candidates:
            item = lines.get(task_id)
            if item is None:
                _skip(skipped, SKIP_LIFECYCLE_RESULT_UNKNOWN)
                add_result(task_id, "SKIPPED", SKIP_LIFECYCLE_RESULT_UNKNOWN,
                           evidence)
                continue
            result = item.get("result")
            tree_removed = item.get("tree_removed") is True
            if execute and result == "REMOVED":
                retired += 1
                bytes_freed += bytes_before.get(task_id, 0)
                add_result(task_id, "RETIRED", evidence=evidence)
            elif execute and tree_removed:
                # The lifecycle removes the tree before its registry update; a
                # later registry failure reports BLOCKED with tree_removed=true.
                # The tree is gone, so report the partial removal and its bytes.
                partially_retired += 1
                bytes_freed += bytes_before.get(task_id, 0)
                add_result(task_id, "PARTIALLY_RETIRED",
                           reason=_reason_from_lifecycle(item), evidence=evidence)
            elif not execute and result == "RETIRE_READY":
                retire_ready += 1
                add_result(task_id, "WOULD_RETIRE", evidence=evidence)
            else:
                reason = _reason_from_lifecycle(item)
                _skip(skipped, reason)
                add_result(task_id, "SKIPPED", reason, evidence)

    summary = {
        "mode": "execute" if execute else "dry-run",
        "visited": visited,
        "retired": retired,
        "skipped": dict(sorted(skipped.items())),
        "cap": limit,
        "records": results,
    }
    if not execute:
        summary["retire_ready"] = retire_ready
    if execute:
        summary["partially_retired"] = partially_retired
        summary["bytes_freed"] = bytes_freed
    if cap_reached:
        summary["cap_reached"] = True
        summary["remaining"] = total - visited
    return summary


def _main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", "--execute-approved-retire", action="store_true",
                        dest="execute",
                        help="actually remove eligible reviewer worktrees; default is a dry run")
    parser.add_argument("--dry-run", action="store_true",
                        help="explicitly keep the default dry-run behaviour")
    parser.add_argument("--limit", "--max-retire", "--max", "--cap", type=int,
                        default=DEFAULT_LIMIT, dest="limit",
                        help="most eligible D6s this run sends to retire (default %d)"
                             % DEFAULT_LIMIT)
    parser.add_argument("--repo-root", default=None)
    parser.add_argument("--workspace-root", default=None)
    parser.add_argument("--task-store-root", default=None)
    args = parser.parse_args(argv)
    try:
        summary = run(execute=args.execute and not args.dry_run, limit=args.limit,
                      repo_root=args.repo_root, workspace_root=args.workspace_root,
                      task_store_root=args.task_store_root)
    except (lifecycle.LifecycleError, lifecycle.TrustError) as exc:
        print("STOP: reviewer D6 retire rejected (" + exc.code + ")", file=sys.stderr)
        return 1
    except RetireError as exc:
        print("STOP: reviewer D6 retire rejected (" + exc.code + ")", file=sys.stderr)
        return 1
    except (OSError, subprocess.SubprocessError):
        print("STOP: reviewer D6 retire rejected (D6_RETIRE_LIFECYCLE_UNAVAILABLE)",
              file=sys.stderr)
        return 1
    print(json.dumps(summary, sort_keys=True))
    return 0


main = _main


if __name__ == "__main__":
    raise SystemExit(_main())
