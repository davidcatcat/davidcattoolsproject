"""Synthetic tests for #3364 package C reviewer D6 retirement.

Every identifier here is synthetic.  The registry records are ordinary
owner-only JSON files in a temporary directory, the TaskStore is a small
in-memory stub, the GitHub reader is a stub, and the lifecycle call is stubbed
so no worktree, provider or network is used.  The lifecycle script and its own
tests are not changed.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import d6_worktree_lifecycle as lifecycle  # noqa: E402
import reviewer_d6_retire as retire  # noqa: E402


SYNTHETIC_PR = 123
SYNTHETIC_HEAD = "b" * 40
SYNTHETIC_TASK_RECORD = "a" * 32


class _Store:
    """The two read-only TaskStore methods this command uses."""

    def __init__(self, records=None, *, error=False):
        self.records = records or {}
        self.error = error

    def task_ids(self):
        if self.error:
            raise RuntimeError("synthetic store read failure")
        return sorted(self.records)

    def get(self, task_id):
        if self.error:
            raise RuntimeError("synthetic store read failure")
        return self.records[task_id]


def _store_record(reviewer_task, prs):
    return {
        "task_id": SYNTHETIC_TASK_RECORD,
        "review_dispatch_claim": [
            {"reviewer_task": reviewer_task, "pr": pr} for pr in prs],
    }


def _gh_runner(state="MERGED", head=SYNTHETIC_HEAD, *, returncode=0, stdout=None):
    calls = []

    def runner(args):
        calls.append(args)
        if stdout is None:
            body = json.dumps({"state": state, "headRefOid": head})
        else:
            body = stdout
        return SimpleNamespace(returncode=returncode, stdout=body.encode("utf-8"))

    return runner, calls


def _lifecycle_call(outcomes=None):
    calls = []

    def call(candidates, execute):
        calls.append((list(candidates), execute))
        lines = []
        for task_id, _evidence in candidates:
            outcome = (outcomes or {}).get(task_id)
            if outcome is None:
                outcome = "REMOVED" if execute else "RETIRE_READY"
            line = {"task_id": task_id, "result": outcome}
            if outcome not in ("REMOVED", "RETIRE_READY"):
                line["reasons"] = [outcome]
            lines.append(json.dumps(line))
        return SimpleNamespace(returncode=0,
                               stdout=("\n".join(lines) + "\n").encode("utf-8"),
                               stderr=b"")

    return call, calls


class ReviewerRetireTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.top = Path(self.temp.name).resolve()
        self.repo = self.top / "repo"
        self.repo.mkdir(mode=0o700)
        self.workspace = self.top / "tasks"
        self.workspace.mkdir(mode=0o700)
        self.registry = self.top / "registry"
        self.registry.mkdir(mode=0o700)
        self.trust = {
            "canonical_root": str(self.repo),
            "workspace_root": str(self.top),
            "tasks_root": str(self.workspace),
            "slug": "synthetic-owner/synthetic-repo",
        }
        liveness = patch.object(lifecycle, "_worktree_holders",
                                return_value=([], None))
        liveness.start()
        self.addCleanup(liveness.stop)

    def _root(self, task_id, content=b"synthetic worktree content\n"):
        root = self.workspace / task_id
        root.mkdir(mode=0o700)
        (root / "synthetic-file.txt").write_bytes(content)
        return root

    def _record(self, task_id, *, state="ACTIVE", reviewer=True, branch=None,
                root=None):
        root = root or self._root(task_id)
        info = root.lstat()
        record = {
            "schema_version": 1,
            "task_id": task_id,
            "trusted_agent_id": "synthetic-reviewer" if reviewer else "synthetic-developer",
            "session_ref": "synthetic-session",
            "lease_ref": "synthetic-lease",
            "root_realpath": str(root),
            "physical_identity": {
                "device": info.st_dev, "inode": info.st_ino,
                "uid": info.st_uid, "mode": "0o700",
            },
            "git_common_dir": str(self.repo / ".git"),
            "branch": branch or (("review/" if reviewer else "task/") + task_id),
            "base_sha": "a" * 40,
            "head_sha": SYNTHETIC_HEAD,
            "state": state,
            "last_verified_at": "2026-12-03T00:00:00Z",
            "evidence_refs": [],
            "retention_paths": [],
            "lock_state": "LOCKED",
            "disposition": "ACTIVE_TASK",
        }
        path = self.registry / (task_id + ".json")
        path.write_text(json.dumps(record), encoding="utf-8")
        path.chmod(0o600)
        return path, root

    def _run(self, *, store=None, gh=None, lifecycle_call=None, execute=False,
             limit=retire.DEFAULT_LIMIT):
        return retire.run(
            execute=execute, limit=limit, repo_root=self.repo,
            workspace_root=self.workspace, registry=self.registry,
            trust=self.trust,
            store=_Store() if store is None else store,
            gh_runner=(_gh_runner()[0] if gh is None else gh),
            lifecycle_call=(_lifecycle_call()[0]
                            if lifecycle_call is None else lifecycle_call))

    def _one(self, task_id="review-one", *, prs=(SYNTHETIC_PR,), **record_options):
        path, root = self._record(task_id, **record_options)
        store = _Store({SYNTHETIC_TASK_RECORD: _store_record(task_id, list(prs))})
        return path, root, store

    def test_dry_run_changes_nothing(self):
        path, root, store = self._one()
        before = path.read_bytes()
        lifecycle_call, calls = _lifecycle_call()

        summary = self._run(store=store, lifecycle_call=lifecycle_call)

        self.assertEqual(summary["mode"], "dry-run")
        self.assertEqual(summary["visited"], 1)
        self.assertEqual(summary["retired"], 0)
        self.assertEqual(summary["retire_ready"], 1)
        self.assertNotIn("bytes_freed", summary)
        self.assertEqual(calls, [
            ([("review-one", "review-one=123:" + SYNTHETIC_HEAD)], False)])
        self.assertEqual(path.read_bytes(), before)
        self.assertTrue(root.is_dir())

    def test_open_pr_is_skipped(self):
        _path, _root, store = self._one()
        lifecycle_call, calls = _lifecycle_call()

        summary = self._run(store=store, gh=_gh_runner(state="OPEN")[0],
                            lifecycle_call=lifecycle_call)

        self.assertEqual(summary["skipped"], {retire.SKIP_PR_OPEN: 1})
        self.assertEqual(summary["retired"], 0)
        self.assertEqual(calls, [])

    def test_closed_pr_is_eligible(self):
        _path, _root, store = self._one()
        lifecycle_call, calls = _lifecycle_call()

        summary = self._run(store=store, gh=_gh_runner(state="CLOSED")[0],
                            lifecycle_call=lifecycle_call)

        self.assertEqual(summary["retire_ready"], 1)
        self.assertEqual(summary["retired"], 0)
        self.assertEqual(len(calls), 1)

    def test_no_review_dispatch_claim_is_skipped(self):
        self._record("review-one")
        store = _Store({SYNTHETIC_TASK_RECORD: {"task_id": SYNTHETIC_TASK_RECORD}})
        lifecycle_call, calls = _lifecycle_call()

        summary = self._run(store=store, lifecycle_call=lifecycle_call)

        self.assertEqual(summary["skipped"], {retire.SKIP_NO_CLAIM: 1})
        self.assertEqual(calls, [])

    def test_conflicting_pr_claims_are_skipped(self):
        _path, _root, store = self._one(prs=(SYNTHETIC_PR, SYNTHETIC_PR + 1))
        lifecycle_call, calls = _lifecycle_call()

        summary = self._run(store=store, lifecycle_call=lifecycle_call)

        self.assertEqual(summary["skipped"],
                         {retire.SKIP_CONFLICTING_CLAIMS: 1})
        self.assertEqual(calls, [])

    def test_github_read_unknown_is_skipped(self):
        _path, _root, store = self._one()
        lifecycle_call, calls = _lifecycle_call()
        gh, _gh_calls = _gh_runner(returncode=1)

        summary = self._run(store=store, gh=gh, lifecycle_call=lifecycle_call)

        self.assertEqual(summary["skipped"], {retire.SKIP_PR_READ_UNKNOWN: 1})
        self.assertEqual(calls, [])

    def test_task_store_read_unknown_is_skipped(self):
        self._record("review-one")
        lifecycle_call, calls = _lifecycle_call()

        summary = self._run(store=_Store(error=True),
                            lifecycle_call=lifecycle_call)

        self.assertEqual(summary["skipped"],
                         {retire.SKIP_STORE_READ_UNKNOWN: 1})
        self.assertEqual(calls, [])

    def test_live_reviewer_process_is_skipped(self):
        _path, _root, store = self._one()
        lifecycle_call, calls = _lifecycle_call()

        with patch.object(lifecycle, "_worktree_holders",
                          return_value=(["4242"], None)):
            summary = self._run(store=store, lifecycle_call=lifecycle_call)

        self.assertEqual(summary["skipped"], {retire.SKIP_LIVE_PROCESS: 1})
        self.assertEqual(calls, [])

    def test_liveness_unknown_is_skipped(self):
        _path, _root, store = self._one()
        lifecycle_call, calls = _lifecycle_call()

        with patch.object(lifecycle, "_worktree_holders",
                          return_value=(None, "LSOF_UNAVAILABLE")):
            summary = self._run(store=store, lifecycle_call=lifecycle_call)

        self.assertEqual(summary["skipped"], {retire.SKIP_LIVENESS_UNKNOWN: 1})
        self.assertEqual(calls, [])

    def test_registry_read_unknown_is_reported(self):
        path = self.registry / "review-bad.json"
        path.write_text("{not json", encoding="utf-8")
        path.chmod(0o600)
        lifecycle_call, calls = _lifecycle_call()

        summary = self._run(lifecycle_call=lifecycle_call)

        self.assertEqual(summary["visited"], 1)
        self.assertEqual(summary["skipped"],
                         {retire.SKIP_REGISTRY_READ_UNKNOWN: 1})
        self.assertEqual(calls, [])

    def test_evidence_string_has_exact_documented_form(self):
        _path, _root, store = self._one()
        lifecycle_call, calls = _lifecycle_call()

        self._run(store=store, lifecycle_call=lifecycle_call)

        evidence = retire.evidence_string("review-one", SYNTHETIC_PR, SYNTHETIC_HEAD)
        self.assertEqual(evidence, "review-one=123:" + SYNTHETIC_HEAD)
        self.assertEqual(calls[0][0], [("review-one", evidence)])

        with patch.object(retire.subprocess, "run",
                          return_value=SimpleNamespace(returncode=0,
                                                       stdout=b"", stderr=b"")) as run:
            retire._run_lifecycle(self.repo, [("review-one", evidence)], True)
        argv = run.call_args.args[0]
        self.assertEqual(argv[argv.index("--reviewed-pr-evidence") + 1], evidence)
        self.assertIn("--execute-approved-retire", argv)
        self.assertEqual(argv[argv.index("--retire-task-id") + 1], "review-one")

    def test_cap_is_honoured_and_reported(self):
        for index in range(3):
            task_id = "review-%d" % index
            self._record(task_id)
        store = _Store({
            ("a" * 31) + str(index): _store_record("review-%d" % index,
                                                  [SYNTHETIC_PR + index])
            for index in range(3)
        })
        lifecycle_call, calls = _lifecycle_call()

        summary = self._run(store=store, lifecycle_call=lifecycle_call,
                            execute=True, limit=2)

        self.assertEqual(summary["mode"], "execute")
        self.assertEqual(summary["cap"], 2)
        self.assertTrue(summary["cap_reached"])
        self.assertEqual(summary["remaining"], 1)
        self.assertEqual(summary["visited"], 2)
        self.assertEqual(summary["retired"], 2)
        self.assertGreater(summary["bytes_freed"], 0)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(calls[0][0]), 2)
        self.assertTrue(calls[0][1])

    def test_execute_reports_bytes_freed(self):
        content = b"synthetic content for byte accounting\n"
        _path, _root, store = self._one()
        lifecycle_call, calls = _lifecycle_call()

        # Recreate the root content with a known size after the record is read.
        root = self.workspace / "review-one"
        (root / "synthetic-file.txt").write_bytes(content)

        summary = self._run(store=store, lifecycle_call=lifecycle_call,
                            execute=True)

        self.assertEqual(summary["retired"], 1)
        self.assertEqual(summary["bytes_freed"], len(content))
        self.assertTrue(calls[0][1])

    def test_partial_removal_is_reported_with_bytes_freed(self):
        content = b"synthetic content for partial removal\n"
        _path, _root, store = self._one()

        def lifecycle_call(candidates, execute):
            self.assertTrue(execute)
            task_id = candidates[0][0]
            line = {"task_id": task_id, "result": "BLOCKED",
                    "reasons": ["D6_RETIRE_REGISTRY_UNAVAILABLE"],
                    "tree_removed": True}
            return SimpleNamespace(
                returncode=0,
                stdout=(json.dumps(line) + "\n").encode("utf-8"), stderr=b"")

        # Recreate the root content with a known size after the record is read.
        root = self.workspace / "review-one"
        (root / "synthetic-file.txt").write_bytes(content)

        summary = self._run(store=store, lifecycle_call=lifecycle_call,
                            execute=True)

        self.assertEqual(summary["retired"], 0)
        self.assertEqual(summary["partially_retired"], 1)
        self.assertEqual(summary["bytes_freed"], len(content))
        self.assertEqual(summary["skipped"], {})
        record = [item for item in summary["records"]
                  if item["task_id"] == "review-one"][0]
        self.assertEqual(record["result"], "PARTIALLY_RETIRED")
        self.assertEqual(record["reason"], "D6_RETIRE_REGISTRY_UNAVAILABLE")

    def test_lifecycle_refusal_reason_is_reported(self):
        _path, _root, store = self._one()
        lifecycle_call, _calls = _lifecycle_call(
            {"review-one": "BLOCKED"})

        summary = self._run(store=store, lifecycle_call=lifecycle_call)

        self.assertEqual(summary["skipped"], {"BLOCKED": 1})
        self.assertEqual(summary["retired"], 0)

    def test_missing_lifecycle_result_is_skipped(self):
        _path, _root, store = self._one()

        def lifecycle_call(_candidates, _execute):
            return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

        summary = self._run(store=store, lifecycle_call=lifecycle_call)

        self.assertEqual(summary["skipped"],
                         {retire.SKIP_LIFECYCLE_RESULT_UNKNOWN: 1})
        self.assertEqual(summary["retired"], 0)

    def test_non_reviewer_record_is_not_visited(self):
        self._record("developer-one", reviewer=False)
        store = _Store({SYNTHETIC_TASK_RECORD: _store_record(
            "developer-one", [SYNTHETIC_PR])})
        lifecycle_call, calls = _lifecycle_call()

        summary = self._run(store=store, lifecycle_call=lifecycle_call)

        self.assertEqual(summary["visited"], 0)
        self.assertEqual(summary["skipped"], {})
        self.assertEqual(calls, [])

    def test_inactive_reviewer_record_is_not_visited(self):
        self._record("review-gone", state="REMOVED")
        store = _Store({SYNTHETIC_TASK_RECORD: _store_record(
            "review-gone", [SYNTHETIC_PR])})
        lifecycle_call, calls = _lifecycle_call()

        summary = self._run(store=store, lifecycle_call=lifecycle_call)

        self.assertEqual(summary["visited"], 0)
        self.assertEqual(calls, [])

    def test_invalid_limit_is_refused(self):
        with self.assertRaises(retire.RetireError) as caught:
            self._run(limit=0)
        self.assertEqual(caught.exception.code, "D6_RETIRE_LIMIT_INVALID")


if __name__ == "__main__":
    unittest.main()
