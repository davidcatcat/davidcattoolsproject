#!/usr/bin/env python3
"""Compare active D6 worktrees with TreeGuard's recorded identity facts.

Reads the owner-only D6 registry, keeps the live records (``ACTIVE`` or
``REPAIR``), and for each one asks TreeGuard's pure identity check
(:func:`treeguard.verify.verify_worktree_identity`) whether the live worktree
still matches the facts the D6 record holds.  The command is read-only: it
opens registry records for reading, stats the worktree and runs only
read-only Git queries.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import sys


_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
import d6_worktree_lifecycle as lifecycle  # noqa: E402

_TREEGUARD_ROOT = str(Path(__file__).resolve().parents[2] / "treeguard")
if _TREEGUARD_ROOT not in sys.path:
    sys.path.insert(0, _TREEGUARD_ROOT)
from treeguard import verify, worktree_list  # noqa: E402


ACTIVE_RECORD_STATES = frozenset(("ACTIVE", "REPAIR"))
DETACHED_BRANCH = "(detached)"


class _Uncomparable(Exception):
    """One worktree whose identity facts cannot be compared, with a reason."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def _record_digest(record):
    """Return a stable digest of one D6 record.

    D6 records carry no stored digest, so both sides of the TreeGuard
    comparison use a digest of the same record read for this run.
    """
    body = {key: value for key, value in record.items() if key != "digest"}
    return hashlib.sha256(
        json.dumps(body, sort_keys=True).encode("utf-8")
    ).hexdigest()


def _recorded_mode(identity):
    mode = identity.get("mode")
    if type(mode) is int:
        return mode
    if type(mode) is str:
        try:
            return int(mode, 8)
        except ValueError:
            pass
    raise _Uncomparable("INVALID_MODE")


def _recorded_facts(record):
    """Build TreeGuard recorded facts from one D6 registry record."""
    identity = record.get("physical_identity")
    if type(identity) is not dict:
        raise _Uncomparable("MISSING_PHYSICAL_IDENTITY")
    lock_state = record.get("lock_state")
    if lock_state not in ("LOCKED", "UNLOCKED"):
        raise _Uncomparable("MISSING_LOCK_STATE")
    try:
        return verify.WorktreeIdentityFacts(
            real_path=record.get("root_realpath"),
            device_id=identity.get("device"),
            inode=identity.get("inode"),
            owner_uid=identity.get("uid"),
            mode=_recorded_mode(identity),
            branch_name=record.get("branch"),
            head_commit=record.get("head_sha"),
            lock_present=lock_state == "LOCKED",
            record_digest=_record_digest(record),
        )
    except verify.VerifyError as exc:
        raise _Uncomparable(exc.reason)


def _worktree_entry(root):
    """Return the ``git worktree list`` entry for ``root``."""
    try:
        result = lifecycle._run_git(
            root, "worktree", "list", "--porcelain", "-z", check=False)
    except lifecycle.LifecycleError as exc:
        raise _Uncomparable(exc.code)
    if result.returncode != 0:
        raise _Uncomparable("WORKTREE_LIST_FAILED")
    try:
        entries = worktree_list.parse_worktree_list(result.stdout)
    except worktree_list.MalformedPorcelain as exc:
        raise _Uncomparable(exc.reason)
    wanted = os.path.realpath(root)
    for entry in entries:
        if os.path.realpath(entry.path) == wanted:
            return entry
    raise _Uncomparable("WORKTREE_NOT_LISTED")


def _observed_facts(record):
    """Build TreeGuard observed facts from the live worktree."""
    root = record.get("root_realpath")
    if type(root) is not str or not root:
        raise _Uncomparable("MISSING_ROOT")
    try:
        info = os.lstat(root)
    except OSError:
        raise _Uncomparable("WORKTREE_GONE")
    if not stat.S_ISDIR(info.st_mode):
        raise _Uncomparable("WORKTREE_NOT_A_DIRECTORY")
    entry = _worktree_entry(root)
    if entry.branch is None:
        branch_name = DETACHED_BRANCH
    elif entry.branch.startswith("refs/heads/"):
        branch_name = entry.branch[len("refs/heads/"):]
    else:
        branch_name = entry.branch
    try:
        return verify.WorktreeIdentityFacts(
            real_path=os.path.realpath(root),
            device_id=info.st_dev,
            inode=info.st_ino,
            owner_uid=info.st_uid,
            mode=stat.S_IMODE(info.st_mode),
            branch_name=branch_name,
            head_commit=entry.head,
            lock_present=entry.locked,
            record_digest=_record_digest(record),
        )
    except verify.VerifyError as exc:
        raise _Uncomparable(exc.reason)


def compare_record(record):
    """Return ``("agree"|"differ"|"uncomparable", reasons)`` for one record."""
    try:
        recorded = _recorded_facts(record)
        observed = _observed_facts(record)
    except _Uncomparable as exc:
        return "uncomparable", [exc.reason]
    result = verify.verify_worktree_identity(recorded, observed)
    if result.verified:
        return "agree", []
    return "differ", [mismatch.reason for mismatch in result.mismatches]


def collect_comparison(*, registry_dir):
    """Compare every live record under ``registry_dir``; changes nothing.

    An unreadable record is reported as uncomparable and does not stop the
    remaining records from being compared.
    """
    report = {
        "agree": 0,
        "differ": 0,
        "uncomparable": 0,
        "differences": [],
        "uncomparable_items": [],
    }
    for record_path in sorted(Path(registry_dir).glob("*.json")):
        fallback = record_path.stem
        try:
            record = lifecycle._read_registry_record(record_path)
        except lifecycle.LifecycleError as exc:
            report["uncomparable"] += 1
            report["uncomparable_items"].append({
                "task_id": fallback,
                "reasons": [exc.code],
            })
            continue
        if record.get("state") not in ACTIVE_RECORD_STATES:
            continue
        task_id = record.get("task_id")
        if type(task_id) is not str or not task_id:
            task_id = fallback
        outcome, reasons = compare_record(record)
        if outcome == "agree":
            report["agree"] += 1
        elif outcome == "differ":
            report["differ"] += 1
            report["differences"].append({
                "task_id": task_id,
                "reasons": reasons,
            })
        else:
            report["uncomparable"] += 1
            report["uncomparable_items"].append({
                "task_id": task_id,
                "reasons": reasons,
            })
    return report


def _registry_dir(canonical_root):
    result = lifecycle._run_git(
        canonical_root, "rev-parse", "--path-format=absolute",
        "--git-common-dir")
    return Path(result.stdout.strip()) / "llmtool-worktrees"


def _main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", default=None,
                        help="canonical repository root (defaults to trust.json)")
    args = parser.parse_args(argv)
    trust = lifecycle._load_trust()
    repo_root = args.repo_root if args.repo_root is not None else trust["canonical_root"]
    report = collect_comparison(registry_dir=_registry_dir(repo_root))
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
