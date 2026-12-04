"""Synthetic tests for #3364 D6 cleanup of eligible worktrees.

Every identifier here is synthetic.  The inventory report is injected and the
lifecycle retire call is stubbed, so no real D6, Git worktree, provider or
network is used.  Temporary directories stand in for the repository and the
D6 workspace, in the manner of the reviewer D6 retire tests.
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
PACKAGE = Path(__file__).resolve().parents[1]
for _path in (str(SCRIPTS), str(PACKAGE)):
    if _path not in sys.path:
        sys.path.insert(0, _path)
import d6_cleanup as cleanup  # noqa: E402


def _d6(task_id, *, task_category="terminal", classification="RETIRE_READY",
        reasons=None, byte_count=0, root=None):
    return {
        "d6_id": task_id,
        "task_category": task_category,
        "retire_classification": classification,
        "retire_reasons": list(reasons or []),
        "bytes_on_disk": byte_count,
        "root": str(root) if root is not None else None,
    }


def _report(*items):
    return {"d6s": list(items)}


def _lifecycle_call(outcomes=None, *, errors=()):
    """Return ``(call, calls)``; outcomes map task id to a result or tuple."""
    calls = []

    def call(task_ids, execute):
        calls.append((list(task_ids), execute))
        task_id = task_ids[0]
        if task_id in errors:
            raise RuntimeError("synthetic lifecycle failure")
        spec = (outcomes or {}).get(task_id, "REMOVED")
        extra = {}
        if isinstance(spec, tuple):
            result = spec[0]
            reasons = list(spec[1])
            if len(spec) > 2:
                extra = dict(spec[2])
        else:
            result = spec
            reasons = []
        payload = {"task_id": task_id, "result": result}
        if reasons:
            payload["reasons"] = reasons
        payload.update(extra)
        return SimpleNamespace(
            returncode=0,
            stdout=(json.dumps(payload) + "\n").encode("utf-8"),
            stderr=b"")

    return call, calls


class D6CleanupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.top = Path(self.temp.name).resolve()
        self.repo = self.top / "repo"
        self.repo.mkdir(mode=0o700)
        self.workspace = self.top / "tasks"
        self.workspace.mkdir(mode=0o700)
        self.trust = {
            "canonical_root": str(self.repo),
            "workspace_root": str(self.top),
            "tasks_root": str(self.workspace),
        }

    def _run(self, report, *, execute=False, limit=cleanup.DEFAULT_LIMIT,
             lifecycle_call=None):
        if lifecycle_call is None:
            lifecycle_call, _calls = _lifecycle_call()
        return cleanup.run(
            execute=execute, limit=limit, repo_root=self.repo,
            workspace_root=self.workspace, trust=self.trust,
            inventory_report=report, lifecycle_call=lifecycle_call)

    def _root_with_bytes(self, task_id, content):
        root = self.workspace / task_id
        root.mkdir(mode=0o700)
        (root / "synthetic-file.txt").write_bytes(content)
        return root

    def test_dry_run_lists_ready_with_bytes_and_changes_nothing(self):
        content = b"synthetic content for byte accounting\n"
        root = self._root_with_bytes("d6-ready", content)
        report = _report(_d6("d6-ready", byte_count=len(content), root=root))
        call, calls = _lifecycle_call()

        summary = self._run(report, lifecycle_call=call)

        self.assertEqual(summary["mode"], "dry-run")
        self.assertEqual(summary["visited"], 1)
        self.assertEqual(summary["eligible"], 1)
        self.assertEqual(summary["would_retire"], 1)
        self.assertEqual(summary["bytes_to_free"], len(content))
        self.assertEqual(summary["retired"], 0)
        self.assertEqual(summary["exit_status"], cleanup.EXIT_DONE)
        self.assertEqual(calls, [])
        self.assertEqual(summary["records"][0]["result"], "WOULD_RETIRE")
        self.assertEqual(summary["records"][0]["bytes"], len(content))
        self.assertTrue(root.is_dir())
        self.assertEqual((root / "synthetic-file.txt").read_bytes(), content)

    def test_non_terminal_task_is_skipped_and_listed(self):
        report = _report(
            _d6("d6-open", task_category="open"),
            _d6("d6-no-task", task_category="no_task"),
            _d6("d6-terminal"),
        )
        call, calls = _lifecycle_call()

        summary = self._run(report, lifecycle_call=call)

        by_id = {item["task_id"]: item for item in summary["records"]}
        self.assertEqual(by_id["d6-open"]["result"], "SKIPPED")
        self.assertEqual(by_id["d6-open"]["reason"],
                         cleanup.SKIP_TASK_NOT_TERMINAL)
        self.assertEqual(by_id["d6-no-task"]["reason"],
                         cleanup.SKIP_TASK_NOT_TERMINAL)
        self.assertEqual(by_id["d6-terminal"]["result"], "WOULD_RETIRE")
        self.assertEqual(summary["eligible"], 1)
        self.assertEqual(summary["would_retire"], 1)
        self.assertEqual(calls, [])

    def test_lifecycle_refusals_are_listed_and_never_sent(self):
        codes = (
            "D6_RETIRE_UNPUBLISHED",
            "D6_RETIRE_DIRTY_TRACKED",
            "D6_RETIRE_UNKNOWN_LOCAL_STATE",
            "D6_RETIRE_LIVE_PROCESS",
            "D6_RETIRE_GIT_LOCKED",
        )
        report = _report(*[
            _d6("d6-refused-%d" % index, classification="BLOCKED",
                reasons=[code])
            for index, code in enumerate(codes)
        ])
        call, calls = _lifecycle_call()

        summary = self._run(report, lifecycle_call=call)

        self.assertEqual(calls, [])
        self.assertEqual(summary["eligible"], 0)
        self.assertEqual(summary["refused"], len(codes))
        self.assertEqual(summary["exit_status"], cleanup.EXIT_REFUSED)
        by_id = {item["task_id"]: item for item in summary["records"]}
        for index, code in enumerate(codes):
            record = by_id["d6-refused-%d" % index]
            self.assertEqual(record["result"], "SKIPPED")
            self.assertEqual(record["reason"], code)
            self.assertEqual(record["reasons"], [code])

    def test_execute_is_bounded_and_reports_bytes_and_refusals(self):
        report = _report(
            _d6("d6-a", byte_count=10),
            _d6("d6-b", byte_count=20),
            _d6("d6-c", byte_count=30),
        )
        call, calls = _lifecycle_call({
            "d6-a": "REMOVED",
            "d6-b": ("BLOCKED", ["D6_RETIRE_UNPUBLISHED"]),
        })

        summary = self._run(report, execute=True, limit=2,
                            lifecycle_call=call)

        self.assertEqual(summary["mode"], "execute")
        self.assertEqual(summary["eligible"], 2)
        self.assertEqual(summary["retired"], 1)
        self.assertEqual(summary["bytes_freed"], 10)
        self.assertEqual(summary["refused"], 1)
        self.assertTrue(summary["cap_reached"])
        self.assertEqual(summary["remaining"], 1)
        self.assertEqual(summary["exit_status"], cleanup.EXIT_REFUSED)
        self.assertEqual(calls, [(["d6-a"], True), (["d6-b"], True)])
        by_id = {item["task_id"]: item for item in summary["records"]}
        self.assertEqual(by_id["d6-a"]["result"], "RETIRED")
        self.assertEqual(by_id["d6-b"]["reason"],
                         "D6_RETIRE_UNPUBLISHED")
        self.assertEqual(by_id["d6-c"]["result"], "DEFERRED")
        self.assertEqual(by_id["d6-c"]["reason"], cleanup.SKIP_CAP)

    def test_one_failure_does_not_stop_the_others(self):
        report = _report(_d6("d6-a"), _d6("d6-b"))
        call, calls = _lifecycle_call(errors={"d6-a"})

        summary = self._run(report, execute=True, lifecycle_call=call)

        by_id = {item["task_id"]: item for item in summary["records"]}
        self.assertEqual(by_id["d6-a"]["result"], "SKIPPED")
        self.assertEqual(by_id["d6-a"]["reason"],
                         cleanup.SKIP_LIFECYCLE_RUN_FAILED)
        self.assertEqual(by_id["d6-b"]["result"], "RETIRED")
        self.assertEqual(summary["retired"], 1)
        self.assertEqual(summary["refused"], 1)
        self.assertEqual(len(calls), 2)
        self.assertEqual(summary["exit_status"], cleanup.EXIT_REFUSED)

    def test_partial_removal_is_reported_with_bytes_freed(self):
        report = _report(_d6("d6-a", byte_count=41))
        call, _calls = _lifecycle_call({
            "d6-a": ("BLOCKED", ["D6_RETIRE_REGISTRY_UNAVAILABLE"],
                     {"tree_removed": True}),
        })

        summary = self._run(report, execute=True, lifecycle_call=call)

        self.assertEqual(summary["retired"], 0)
        self.assertEqual(summary["partially_retired"], 1)
        self.assertEqual(summary["bytes_freed"], 41)
        self.assertEqual(summary["refused"], 1)
        self.assertEqual(summary["records"][0]["result"],
                         "PARTIALLY_RETIRED")
        self.assertEqual(summary["records"][0]["reason"],
                         "D6_RETIRE_REGISTRY_UNAVAILABLE")
        self.assertEqual(summary["exit_status"], cleanup.EXIT_REFUSED)

    def test_missing_lifecycle_result_is_a_refusal(self):
        report = _report(_d6("d6-a"))

        def lifecycle_call(_task_ids, _execute):
            return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

        summary = self._run(report, execute=True, lifecycle_call=lifecycle_call)

        self.assertEqual(summary["records"][0]["reason"],
                         cleanup.SKIP_LIFECYCLE_RESULT_UNKNOWN)
        self.assertEqual(summary["refused"], 1)
        self.assertEqual(summary["exit_status"], cleanup.EXIT_REFUSED)

    def test_exit_status_distinguishes_nothing_done_and_refused(self):
        self.assertEqual(
            len({cleanup.EXIT_DONE, cleanup.EXIT_REFUSED,
                 cleanup.EXIT_NOTHING_TO_DO}), 3)
        empty = self._run(_report())
        self.assertEqual(empty["exit_status"], cleanup.EXIT_NOTHING_TO_DO)
        self.assertEqual(empty["would_retire"], 0)

        call, _calls = _lifecycle_call({"d6-a": "REMOVED"})
        done = self._run(_report(_d6("d6-a")), execute=True,
                         lifecycle_call=call)
        self.assertEqual(done["exit_status"], cleanup.EXIT_DONE)

        call, _calls = _lifecycle_call(
            {"d6-a": ("BLOCKED", ["D6_RETIRE_DIRTY_TRACKED"])})
        refused = self._run(_report(_d6("d6-a")), execute=True,
                            lifecycle_call=call)
        self.assertEqual(refused["exit_status"], cleanup.EXIT_REFUSED)

    def test_invalid_limit_is_refused(self):
        with self.assertRaises(cleanup.CleanupError) as caught:
            self._run(_report(), limit=0)
        self.assertEqual(caught.exception.code, "D6_CLEANUP_LIMIT_INVALID")

    def test_lifecycle_command_uses_only_retire_flags(self):
        argv = cleanup.lifecycle_command(self.repo, ["d6-a"], False)
        self.assertEqual(argv[0], sys.executable)
        self.assertIn(
            str(cleanup.SCRIPTS_DIR / "d6_worktree_lifecycle.py"), argv)
        self.assertEqual(argv[argv.index("--retire-task-id") + 1], "d6-a")
        self.assertNotIn("--execute-approved-retire", argv)
        for forbidden in (
                "--discard-uncommitted", "--owner-approved-discard",
                "--retain-blocked-evidence", "--squash-evidence",
                "--train-evidence", "--reviewed-pr-evidence", "--force",
                "--force-remove"):
            self.assertNotIn(forbidden, argv)

        execute_argv = cleanup.lifecycle_command(self.repo, ["d6-a"], True)
        self.assertIn("--execute-approved-retire", execute_argv)

    def test_default_reader_is_the_d1_inventory(self):
        report = _report(_d6("d6-a"))
        call, _calls = _lifecycle_call()
        with patch.object(cleanup.inventory, "collect_inventory",
                          return_value=report) as collector:
            summary = cleanup.run(
                execute=False, limit=cleanup.DEFAULT_LIMIT,
                repo_root=self.repo, workspace_root=self.workspace,
                trust=self.trust, lifecycle_call=call)

        collector.assert_called_once_with(
            canonical_root=self.repo, workspace_root=self.workspace)
        self.assertEqual(summary["would_retire"], 1)

    def _run_with_disk(self, report, *, threshold, measure, execute=False,
                       limit=cleanup.DEFAULT_LIMIT, lifecycle_call=None):
        if lifecycle_call is None:
            lifecycle_call, _calls = _lifecycle_call()
        with patch.object(cleanup.repair_policy,
                          "disk_cleanup_used_percent",
                          return_value=threshold):
            return cleanup.run(
                execute=execute, limit=limit, repo_root=self.repo,
                workspace_root=self.workspace, trust=self.trust,
                inventory_report=report, lifecycle_call=lifecycle_call,
                check_disk=True, disk_measure=measure)

    def test_disk_no_threshold_lists_nothing_and_says_why(self):
        report = _report(_d6("d6-a"))
        call, calls = _lifecycle_call()

        summary = self._run_with_disk(
            report, threshold=None, measure=lambda _path: 99.0,
            lifecycle_call=call)

        self.assertEqual(summary["disk_used_percent"], 99.0)
        self.assertIsNone(summary["disk_threshold"])
        self.assertFalse(summary["disk_cleanup_due"])
        self.assertEqual(summary["disk_cleanup_reason"],
                         cleanup.DISK_THRESHOLD_NOT_CONFIGURED)
        self.assertEqual(summary["eligible"], 0)
        self.assertEqual(summary["retired"], 0)
        self.assertEqual(calls, [])
        self.assertNotIn("WOULD_RETIRE",
                         [item["result"] for item in summary["records"]])
        self.assertEqual(summary["exit_status"], cleanup.EXIT_NOTHING_TO_DO)

    def test_disk_below_threshold_lists_nothing_and_says_why(self):
        report = _report(_d6("d6-a"))
        call, calls = _lifecycle_call()

        summary = self._run_with_disk(
            report, threshold=80, measure=lambda _path: 50.0,
            lifecycle_call=call)

        self.assertFalse(summary["disk_cleanup_due"])
        self.assertEqual(summary["disk_cleanup_reason"],
                         cleanup.DISK_NOT_ABOVE_THRESHOLD)
        self.assertEqual(summary["eligible"], 0)
        self.assertEqual(calls, [])
        self.assertNotIn("WOULD_RETIRE",
                         [item["result"] for item in summary["records"]])

    def test_disk_equal_to_threshold_is_not_due(self):
        report = _report(_d6("d6-a"))
        call, calls = _lifecycle_call()

        summary = self._run_with_disk(
            report, threshold=80, measure=lambda _path: 80.0,
            lifecycle_call=call)

        self.assertEqual(summary["disk_used_percent"], 80.0)
        self.assertFalse(summary["disk_cleanup_due"])
        self.assertEqual(summary["disk_cleanup_reason"],
                         cleanup.DISK_NOT_ABOVE_THRESHOLD)
        self.assertEqual(summary["eligible"], 0)
        self.assertEqual(calls, [])

    def test_disk_above_threshold_runs_the_existing_dry_run(self):
        report = _report(_d6("d6-a", byte_count=7))
        call, calls = _lifecycle_call()

        summary = self._run_with_disk(
            report, threshold=80, measure=lambda _path: 80.5,
            lifecycle_call=call)

        self.assertEqual(summary["mode"], "dry-run")
        self.assertEqual(summary["disk_used_percent"], 80.5)
        self.assertEqual(summary["disk_threshold"], 80)
        self.assertTrue(summary["disk_cleanup_due"])
        self.assertIsNone(summary["disk_cleanup_reason"])
        self.assertEqual(summary["eligible"], 1)
        self.assertEqual(summary["would_retire"], 1)
        self.assertEqual(calls, [])
        self.assertEqual(summary["records"][0]["result"], "WOULD_RETIRE")

    def test_disk_above_threshold_execute_keeps_the_per_run_limit(self):
        report = _report(
            _d6("d6-a", byte_count=10),
            _d6("d6-b", byte_count=20),
        )
        call, calls = _lifecycle_call({"d6-a": "REMOVED", "d6-b": "REMOVED"})

        summary = self._run_with_disk(
            report, threshold=80, measure=lambda _path: 95.0,
            execute=True, limit=1, lifecycle_call=call)

        self.assertEqual(summary["mode"], "execute")
        self.assertTrue(summary["disk_cleanup_due"])
        self.assertEqual(summary["eligible"], 1)
        self.assertEqual(summary["retired"], 1)
        self.assertTrue(summary["cap_reached"])
        self.assertEqual(summary["remaining"], 1)
        self.assertEqual(calls, [(["d6-a"], True)])

    def test_disk_measurement_failure_is_not_due(self):
        report = _report(_d6("d6-a"))

        def measure(_path):
            raise RuntimeError("synthetic measurement failure")

        call, calls = _lifecycle_call()
        summary = self._run_with_disk(
            report, threshold=80, measure=measure, lifecycle_call=call)

        self.assertIsNone(summary["disk_used_percent"])
        self.assertEqual(summary["disk_threshold"], 80)
        self.assertFalse(summary["disk_cleanup_due"])
        self.assertEqual(summary["disk_cleanup_reason"],
                         cleanup.DISK_MEASUREMENT_UNAVAILABLE)
        self.assertEqual(summary["eligible"], 0)
        self.assertEqual(calls, [])

    def test_report_counts_d6s_skipped_because_task_not_terminal(self):
        report = _report(
            _d6("d6-open", task_category="open"),
            _d6("d6-no-task", task_category="no_task"),
            _d6("d6-terminal"),
        )
        call, calls = _lifecycle_call()

        summary = self._run_with_disk(
            report, threshold=None, measure=lambda _path: 10.0,
            lifecycle_call=call)

        self.assertEqual(summary["skipped_task_not_terminal"], 2)
        self.assertEqual(summary["skipped"][cleanup.SKIP_TASK_NOT_TERMINAL], 2)
        by_id = {item["task_id"]: item for item in summary["records"]}
        self.assertEqual(by_id["d6-open"]["reason"],
                         cleanup.SKIP_TASK_NOT_TERMINAL)
        self.assertEqual(by_id["d6-no-task"]["reason"],
                         cleanup.SKIP_TASK_NOT_TERMINAL)
        self.assertEqual(by_id["d6-terminal"]["reason"],
                         cleanup.SKIP_DISK_NOT_DUE)
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
