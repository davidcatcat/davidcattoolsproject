"""Tests for tools/llmtool/scripts/d6_inventory.py (Issue 3364 D-1)."""

from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import d6_inventory as inventory  # noqa: E402
import d6_worktree_lifecycle as lifecycle  # noqa: E402
from llmtool.errors import LLMToolError  # noqa: E402
from llmtool.task_store import TaskStore  # noqa: E402


def _git(cwd, *args, env=None):
    merged_env = dict(os.environ)
    if env:
        merged_env.update(env)
    return subprocess.run(
        ["/usr/bin/git", "-c", "user.name=D6 Inventory Test",
         "-c", "user.email=d6-inv@example.invalid", *args],
        cwd=cwd, env=merged_env, check=True, capture_output=True, text=True,
    ).stdout.strip()


class _FakeTaskStore:
    def __init__(self, records, *, errors=None):
        self._records = dict(records)
        self._errors = dict(errors or {})

    def task_ids(self):
        return sorted(set(self._records) | set(self._errors))

    def get(self, task_id):
        if task_id in self._errors:
            raise self._errors[task_id]
        return dict(self._records[task_id])


class D6InventoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.top = Path(self.temp.name).resolve()
        self.source = self.top / "repo"
        self.source.mkdir(mode=0o700)
        self.tasks = self.top / "tasks"
        self.tasks.mkdir(mode=0o700)

        _git(self.source, "init", "-b", "main")
        _git(self.source, "remote", "add", "origin",
             "git@github.com:example/example-repo.git")
        (self.source / ".gitignore").write_text(
            ".venv/\n*.lock\n*.log\n__pycache__/\n", encoding="utf-8")
        (self.source / "tools" / "llmtool").mkdir(parents=True)
        (self.source / "tools" / "llmtool" / "app.py").write_text(
            "x = 1\n", encoding="utf-8")
        _git(self.source, "add", ".")
        _git(self.source, "commit", "-m", "base")
        self.base = _git(self.source, "rev-parse", "HEAD")
        _git(self.source, "update-ref", "refs/remotes/origin/main", self.base)

        self.registry = self.source / ".git" / "llmtool-worktrees"
        self.registry.mkdir(mode=0o700)

        trust_home = self.top / "trust-home"
        trust_dir = trust_home / ".config" / "llmtool"
        trust_dir.mkdir(parents=True, mode=0o700)
        for directory in (trust_home, trust_home / ".config", trust_dir):
            directory.chmod(0o700)
        trust_path = trust_dir / "trust.json"
        trust_path.write_text(json.dumps({
            "schema_version": 1,
            "canonical_root": str(self.source),
            "workspace_root": str(self.top),
            "tasks_root": str(self.tasks),
            "repository": {
                "slug": "example/example-repo",
                "allowed_origins": ["git@github.com:example/example-repo.git"],
                "approval_refs": {},
            },
            "ci_trust": {},
            "tools": {},
        }), encoding="utf-8")
        trust_path.chmod(0o600)
        self.trust_path = trust_path

        original_load_trust = lifecycle._load_trust
        trust_patch = patch.object(
            lifecycle, "_load_trust",
            side_effect=lambda: original_load_trust(home=str(trust_home)),
        )
        trust_patch.start()
        self.addCleanup(trust_patch.stop)

    def _create_d6(self, d6_id, *, commits=0, publish_main=False,
                   tracked_dirty=False, untracked=False, unknown_ignored=False,
                   reviewer=False, commit_epoch=1700000000, stamp=True,
                   remove_dir=False):
        root = self.tasks / d6_id
        branch = ("review/" if reviewer else "task/") + d6_id
        _git(self.source, "worktree", "add", "-b", branch, str(root), self.base)
        os.chmod(root, 0o700)

        for idx in range(commits):
            (root / "tools" / "llmtool" / "app.py").write_text(
                f"{d6_id}: x = {idx + 2}\n", encoding="utf-8")
            ts = str(commit_epoch + idx * 60)
            _git(root, "commit", "-am", f"{d6_id} commit {idx + 1}",
                 env={"GIT_AUTHOR_DATE": f"{ts} +0000",
                      "GIT_COMMITTER_DATE": f"{ts} +0000"})

        head = _git(root, "rev-parse", "HEAD")
        if publish_main:
            _git(self.source, "update-ref", "refs/remotes/origin/main", head)

        if tracked_dirty:
            (root / "tools" / "llmtool" / "app.py").write_text(
                "x = 'dirty'\n", encoding="utf-8")
        if untracked:
            (root / "notes.txt").write_text("untracked\n", encoding="utf-8")
        if unknown_ignored:
            (root / "tools" / "llmtool" / "extra.log").write_text(
                "ignored\n", encoding="utf-8")

        info = root.lstat()
        record = {
            "schema_version": 1,
            "task_id": d6_id,
            "trusted_agent_id": "codex-reviewer" if reviewer else "test-agent",
            "session_ref": "synthetic-session",
            "lease_ref": "synthetic-lease",
            "root_realpath": str(root),
            "physical_identity": {
                "device": info.st_dev,
                "inode": info.st_ino,
                "uid": info.st_uid,
                "mode": "0o700",
            },
            "git_common_dir": str(self.source / ".git"),
            "branch": branch,
            "base_sha": self.base,
            "head_sha": head,
            "state": "ACTIVE",
            "last_verified_at": "2026-10-26T00:00:00Z",
            "evidence_refs": [],
            "retention_paths": [],
            "lock_state": "LOCKED",
            "disposition": "ACTIVE_TASK",
        }
        if stamp:
            trust = lifecycle._load_trust()
            record["trust_sha256"] = trust["sha256"]
            record["trust_binding_sha256"] = trust["binding_sha256"]
        lifecycle._atomic_record(self.registry / (d6_id + ".json"), record)
        _git(self.source, "worktree", "lock", str(root))

        if remove_dir:
            _git(self.source, "worktree", "unlock", str(root))
            _git(self.source, "worktree", "remove", "--force", str(root))
        return root, head

    def test_empty_registry_returns_zero_counts_and_creates_nothing(self):
        absent_store_root = self.top / "absent-task-store"
        store = TaskStore(absent_store_root)
        with patch.dict(os.environ, {"LLMTOOL_D6_TESTING": "1"}):
            report = inventory.collect_inventory(
                canonical_root=self.source,
                workspace_root=self.tasks,
                store=store,
            )
        self.assertEqual(report["total"], 0)
        self.assertEqual(report["d6s"], [])
        self.assertFalse(absent_store_root.exists())
        for task_cat in inventory.TASK_CATEGORIES:
            for work_cat in inventory.WORK_CATEGORIES:
                self.assertEqual(report["summary"][task_cat][work_cat], 0)

    def test_inventory_reports_per_d6_fields_and_category_summary(self):
        self._create_d6("d6-open-own", commits=2, commit_epoch=1700000000)
        self._create_d6("d6-term-main", commits=1, publish_main=True)
        self._create_d6("d6-notask-dirty", tracked_dirty=True, untracked=True)
        self._create_d6("d6-reviewer", reviewer=True, commits=1,
                        commit_epoch=1700000100)
        self._create_d6("d6-absent", remove_dir=True)

        fake_store = _FakeTaskStore({
            "0" * 31 + "1": {
                "task_id": "0" * 31 + "1",
                "state": "PM_PENDING",
                "developer": {"executor_task_id": "d6-open-own"},
            },
            "0" * 31 + "2": {
                "task_id": "0" * 31 + "2",
                "state": "PM_RESPONDED",
                "merge_attempt": {"state": "MERGED"},
                "completion": {"executor_task_id": "d6-term-main"},
            },
            "0" * 31 + "3": {
                "task_id": "0" * 31 + "3",
                "state": "PM_PENDING",
                "review_dispatch_claim": {
                    "executor_task": "d6-open-own",
                    "reviewer_task": "d6-reviewer",
                },
            },
        })

        now_epoch = 1700000600
        with patch.dict(os.environ, {"LLMTOOL_D6_TESTING": "1"}), \
                patch.object(lifecycle, "_process_cwds",
                             return_value=[("1", "/")]):
            report = inventory.collect_inventory(
                canonical_root=self.source,
                workspace_root=self.tasks,
                store=fake_store,
                now=now_epoch,
            )

        self.assertEqual(report["total"], 5)
        by_id = {item["d6_id"]: item for item in report["d6s"]}

        open_own = by_id["d6-open-own"]
        self.assertEqual(open_own["task_category"], "open")
        self.assertEqual(open_own["work_category"], "own_commits")
        self.assertEqual(open_own["branch"], "task/d6-open-own")
        self.assertFalse(open_own["on_origin_main"])
        self.assertEqual(open_own["own_commit_count"], 2)
        self.assertEqual(open_own["newest_own_commit_age_seconds"],
                         now_epoch - 1700000060)
        self.assertEqual(open_own["tracked_dirty_count"], 0)
        self.assertEqual(open_own["untracked_count"], 0)
        self.assertGreater(open_own["bytes_on_disk"], 0)
        self.assertEqual(
            open_own["bound_tasks"],
            [{"task_id": "0" * 31 + "1", "state": "RUNNING"},
             {"task_id": "0" * 31 + "3", "state": "RUNNING"}],
        )

        term_main = by_id["d6-term-main"]
        self.assertEqual(term_main["task_category"], "terminal")
        self.assertEqual(term_main["work_category"], "on_main")
        self.assertTrue(term_main["on_origin_main"])
        self.assertEqual(term_main["own_commit_count"], 0)
        self.assertIsNone(term_main["newest_own_commit_age_seconds"])
        self.assertEqual(
            term_main["bound_tasks"],
            [{"task_id": "0" * 31 + "2", "state": "COMPLETED"}],
        )

        notask_dirty = by_id["d6-notask-dirty"]
        self.assertEqual(notask_dirty["task_category"], "no_task")
        self.assertEqual(notask_dirty["work_category"], "dirty")
        self.assertEqual(notask_dirty["tracked_dirty_count"], 1)
        self.assertEqual(notask_dirty["untracked_count"], 1)
        self.assertEqual(notask_dirty["bound_tasks"], [])

        reviewer = by_id["d6-reviewer"]
        self.assertEqual(reviewer["task_category"], "open")
        self.assertEqual(reviewer["work_category"], "own_commits")
        self.assertEqual(reviewer["branch"], "review/d6-reviewer")
        self.assertEqual(
            reviewer["bound_tasks"],
            [{"task_id": "0" * 31 + "3", "state": "RUNNING"}],
        )

        absent = by_id["d6-absent"]
        self.assertFalse(absent["exists"])
        self.assertEqual(absent["bytes_on_disk"], 0)
        self.assertEqual(absent["work_category"], "unknown")

        summary = report["summary"]
        self.assertEqual(summary["open"]["own_commits"], 2)
        self.assertEqual(summary["terminal"]["on_main"], 1)
        self.assertEqual(summary["no_task"]["dirty"], 1)
        self.assertEqual(summary["no_task"]["unknown"], 1)

        summary_text = inventory.format_summary(report)
        self.assertIn("Total D6s: 5", summary_text)
        self.assertIn("open", summary_text)
        self.assertIn("terminal", summary_text)
        self.assertIn("no Task", summary_text)

        out = io.StringIO()
        with patch.dict(os.environ, {"LLMTOOL_D6_TESTING": "1"}), \
                patch.object(lifecycle, "_process_cwds",
                             return_value=[("1", "/")]), \
                patch.object(inventory, "TaskStore", return_value=fake_store), \
                contextlib.redirect_stdout(out):
            rc = inventory._main([
                "--repo-root", str(self.source),
                "--workspace-root", str(self.tasks),
            ])
        self.assertEqual(rc, 0)
        parsed = json.loads(out.getvalue())
        self.assertEqual(parsed["total"], 5)

    def test_agrees_with_lifecycle_retire_dry_run_classification(self):
        self._create_d6("d6-ready", commits=1, publish_main=True)
        self._create_d6("d6-dirty", commits=1, publish_main=True,
                        tracked_dirty=True)
        self._create_d6("d6-unpub", commits=1, publish_main=False)
        self._create_d6("d6-unknown", commits=1, publish_main=True,
                        unknown_ignored=True)
        task_ids = ["d6-ready", "d6-dirty", "d6-unpub", "d6-unknown"]

        retire_out = io.StringIO()
        with patch.dict(os.environ, {"LLMTOOL_D6_TESTING": "1"}), \
                patch.object(lifecycle, "_process_cwds",
                             return_value=[("1", "/")]), \
                contextlib.redirect_stdout(retire_out):
            lifecycle.retire_worktrees(
                canonical_root=self.source,
                task_ids=task_ids,
                execute=False,
                workspace_root=self.tasks,
            )
        retire_lines = {
            item["task_id"]: item
            for item in (json.loads(line)
                         for line in retire_out.getvalue().splitlines())
        }

        with patch.dict(os.environ, {"LLMTOOL_D6_TESTING": "1"}), \
                patch.object(lifecycle, "_process_cwds",
                             return_value=[("1", "/")]):
            report = inventory.collect_inventory(
                canonical_root=self.source,
                workspace_root=self.tasks,
                store=_FakeTaskStore({}),
            )
        inv_by_id = {item["d6_id"]: item for item in report["d6s"]}

        for tid in task_ids:
            self.assertEqual(
                inv_by_id[tid]["retire_classification"],
                retire_lines[tid]["result"],
                tid,
            )
            self.assertEqual(
                inv_by_id[tid]["retire_reasons"],
                retire_lines[tid].get("reasons", []),
                tid,
            )

    def test_read_only_no_fetch_and_uses_lifecycle_registry_reader(self):
        self._create_d6("d6-ro", commits=1, publish_main=False,
                        tracked_dirty=True)
        record_path = self.registry / "d6-ro.json"
        before_bytes = record_path.read_bytes()
        before_refs = _git(self.source, "show-ref")

        git_calls = []
        orig_run_git = lifecycle._run_git
        orig_reader = lifecycle._read_registry_record

        def spy_git(cwd, *args, **kwargs):
            git_calls.append(args)
            return orig_run_git(cwd, *args, **kwargs)

        with patch.dict(os.environ, {"LLMTOOL_D6_TESTING": "1"}), \
                patch.object(lifecycle, "_process_cwds",
                             return_value=[("1", "/")]), \
                patch.object(lifecycle, "_run_git", side_effect=spy_git), \
                patch.object(lifecycle, "_read_registry_record",
                             wraps=orig_reader) as spy_reader:
            inventory.collect_inventory(
                canonical_root=self.source,
                workspace_root=self.tasks,
                store=_FakeTaskStore({}),
            )

        spy_reader.assert_called_once_with(record_path)
        self.assertFalse(any(args and args[0] == "fetch" for args in git_calls))
        self.assertEqual(record_path.read_bytes(), before_bytes)
        self.assertEqual(_git(self.source, "show-ref"), before_refs)

    def test_failed_task_is_terminal_and_completion_reviewer_binds_d6(self):
        self._create_d6("d6-failed-own", commits=1, commit_epoch=1700000000)
        self._create_d6("d6-comp-reviewer", reviewer=True, commits=1,
                        commit_epoch=1700000000)
        fake_store = _FakeTaskStore({
            "0" * 31 + "4": {
                "task_id": "0" * 31 + "4",
                "state": "PM_RESPONSE_REJECTED",
                "developer": {"executor_task_id": "d6-failed-own"},
            },
            "0" * 31 + "5": {
                "task_id": "0" * 31 + "5",
                "state": "PM_PENDING",
                "completion": {
                    "state": "WAITING_REVIEW",
                    "reviewer_task_id": "d6-comp-reviewer",
                },
            },
        })

        with patch.dict(os.environ, {"LLMTOOL_D6_TESTING": "1"}), \
                patch.object(lifecycle, "_process_cwds",
                             return_value=[("1", "/")]):
            report = inventory.collect_inventory(
                canonical_root=self.source,
                workspace_root=self.tasks,
                store=fake_store,
                now=1700000600,
            )

        self.assertEqual(report["task_scan_errors"], [])
        by_id = {item["d6_id"]: item for item in report["d6s"]}

        failed_d6 = by_id["d6-failed-own"]
        self.assertEqual(failed_d6["task_category"], "terminal")
        self.assertEqual(
            failed_d6["bound_tasks"],
            [{"task_id": "0" * 31 + "4", "state": "FAILED"}],
        )

        comp_rev = by_id["d6-comp-reviewer"]
        self.assertEqual(comp_rev["task_category"], "open")
        self.assertEqual(
            comp_rev["bound_tasks"],
            [{"task_id": "0" * 31 + "5", "state": "RUNNING"}],
        )

        self.assertEqual(report["summary"]["terminal"]["own_commits"], 1)
        self.assertEqual(report["summary"]["open"]["own_commits"], 1)

    def test_task_scan_error_reports_error_and_marks_unmatched_d6_unknown(self):
        self._create_d6("d6-open", commits=1, commit_epoch=1700000000)
        self._create_d6("d6-unmatched", commits=0)
        corrupt_id = "0" * 31 + "6"
        fake_store = _FakeTaskStore(
            {
                "0" * 31 + "1": {
                    "task_id": "0" * 31 + "1",
                    "state": "PM_PENDING",
                    "developer": {"executor_task_id": "d6-open"},
                },
            },
            errors={corrupt_id: LLMToolError("TASK_STORE_INVALID")},
        )

        with patch.dict(os.environ, {"LLMTOOL_D6_TESTING": "1"}), \
                patch.object(lifecycle, "_process_cwds",
                             return_value=[("1", "/")]):
            report = inventory.collect_inventory(
                canonical_root=self.source,
                workspace_root=self.tasks,
                store=fake_store,
                now=1700000600,
            )

        self.assertEqual(
            report["task_scan_errors"],
            [{"task_id": corrupt_id, "error": "TASK_STORE_INVALID"}],
        )
        by_id = {item["d6_id"]: item for item in report["d6s"]}
        self.assertEqual(by_id["d6-open"]["task_category"], "open")
        self.assertEqual(by_id["d6-unmatched"]["task_category"], "unknown")
        self.assertEqual(report["summary"]["no_task"]["on_main"], 0)
        self.assertEqual(report["summary"]["unknown"]["on_main"], 1)
        summary_text = inventory.format_summary(report)
        self.assertIn("unknown", summary_text)
        self.assertIn("Task scan errors: 1", summary_text)


if __name__ == "__main__":
    unittest.main()
