"""D6 device changes and missing trees in disposable TreeGuard repositories."""

import contextlib
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_d6_treeguard_create_3989 import TreeGuardFixture, _git, lifecycle  # noqa: E402


class TreeGuardMaintenanceTests(TreeGuardFixture, unittest.TestCase):
    task = "device-test"

    def prepare(self, marked=True):
        self._write_setting('{"schema_version":1,"operations":["create","rebind","reconcile"]}')
        self.root = self._create(self.task, self.setting if marked else self.local_setting)[0]
        self.local = self.registry / (self.task + ".json")
        self.guard = self.source / ".git" / "treeguard" / self.local.name

    def change_device(self):
        old = self.root.stat().st_dev + 1
        record = self._record(self.task)
        record["physical_identity"]["device"] = old
        self.local.write_text(json.dumps(record))
        if self.guard.exists():
            # Model a valid pre-reboot record, including TreeGuard's content digest.
            guard = json.loads(self.guard.read_text())
            guard["device"] = old
            del guard["digest"]
            guard["digest"] = hashlib.sha256(json.dumps(guard, sort_keys=True).encode()).hexdigest()
            self.guard.write_text(json.dumps(guard))

    def rebind(self, execute=True):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            ok = lifecycle.rebind_device_tasks(
                canonical_root=self.source, task_ids=[self.task], execute=execute,
                treeguard_setting_path=self.setting)
        result = json.loads(output.getvalue())
        self.assertEqual(ok, result["result"] in ("READY", "REBOUND"))
        return result

    def reconcile(self, execute=True):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            lifecycle.reconcile_registry(canonical_root=self.source, execute=execute,
                                         treeguard_setting_path=self.setting)
        result, = json.loads(output.getvalue())["records"]
        self.assertEqual(result["task_id"], self.task)
        return result

    def remove_worktree(self):
        _git(self.source, "worktree", "unlock", str(self.root))
        _git(self.source, "worktree", "remove", str(self.root))

    def test_real_rebind_changes_both_records_only_on_execute(self):
        self.prepare()
        self.change_device()
        before = self.local.read_bytes(), self.guard.read_bytes()
        self.assertEqual(self.rebind(False)["result"], "READY")
        self.assertEqual((self.local.read_bytes(), self.guard.read_bytes()), before)
        result = self.rebind()
        self.assertEqual(result["result"], "REBOUND", result)
        device = self.root.stat().st_dev
        self.assertEqual(self._record(self.task)["physical_identity"]["device"], device)
        self.assertEqual(json.loads(self.guard.read_text())["device"], device)

    def test_rebind_failure_keeps_local_record(self):
        self.prepare()
        self.change_device()
        before = self.local.read_bytes()
        cases = (
            (subprocess.CompletedProcess([], 1, b'{"kind":"refused","code":"REBIND_REFUSED",'
                                         b'"reasons":["LOCK_MISSING","HEAD_MISMATCH"]}'),
             ["REBIND_REFUSED", "LOCK_MISSING", "HEAD_MISMATCH"]),
            (subprocess.CompletedProcess([], 0, b'{"kind":"ok","code":"REBOUND","extra":1}'),
             ["D6_TREEGUARD_REBIND_UNTRUSTED"]),
            (subprocess.TimeoutExpired(["treeguard"], 600), ["D6_TREEGUARD_REBIND_TIMEOUT"]),
        )
        for reply, reasons in cases:
            with self.subTest(reasons=reasons), patch.object(
                    subprocess, "run", side_effect=self._treeguard_runner(reply)):
                self.assertEqual(self.rebind()["reasons"], reasons)
                self.assertEqual(self.local.read_bytes(), before)

    def test_local_inode_check_precedes_treeguard(self):
        self.prepare()
        self.change_device()
        record = self._record(self.task)
        record["physical_identity"]["inode"] += 1
        self.local.write_text(json.dumps(record))
        with patch.object(lifecycle, "_treeguard_run") as run:
            self.assertEqual(self.rebind()["reasons"], ["D6_REBIND_INODE_MISMATCH"])
            run.assert_not_called()
        self.assertEqual(self._record(self.task), record)

    def test_real_dry_run_reports_deleted_but_still_listed_tree(self):
        self.prepare()
        shutil.rmtree(self.root)
        before = self.local.read_bytes(), self.guard.read_bytes()
        result = self.reconcile(False)
        self.assertEqual(result["treeguard_code"], "DISAGREEMENTS_FOUND")
        finding, = result["treeguard_findings"]
        self.assertEqual(finding["item"], str(self.root))
        self.assertIn("WORKTREE_GONE", finding["reasons"])
        self.assertEqual((self.local.read_bytes(), self.guard.read_bytes()), before)

    def test_each_tree_reads_only_its_own_findings(self):
        self.prepare()
        other = "other-test"
        self._create(other, self.setting)
        shutil.rmtree(self.root)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            lifecycle.reconcile_registry(canonical_root=self.source, execute=False,
                                         treeguard_setting_path=self.setting)
        results = {result["task_id"]: result for result in json.loads(output.getvalue())["records"]}
        self.assertEqual((results[other]["treeguard_code"], results[other]["treeguard_findings"]),
                         ("CONSISTENT", []))
        self.assertEqual(results[self.task]["treeguard_code"], "DISAGREEMENTS_FOUND")
        finding, = results[self.task]["treeguard_findings"]
        self.assertEqual(finding["item"], str(self.root))
        self.assertIn("WORKTREE_GONE", finding["reasons"])

    def test_execute_reports_without_locally_retiring_missing_tree(self):
        self.prepare()
        self.remove_worktree()
        before = self.local.read_bytes()
        result = self.reconcile()
        self.assertEqual(result["result"], "REPORTED", result)
        self.assertTrue(result["treeguard_findings"])
        self.assertEqual(self.local.read_bytes(), before)
        for reply, reason in (
                (subprocess.CompletedProcess([], 1, b'{"kind":"refused","code":"RECORD_INVALID"}'),
                 "RECORD_INVALID"),
                (subprocess.CompletedProcess([], 0, b'{"kind":"ok","code":"CONSISTENT",'
                                             b'"findings":["invalid"]}'),
                 "D6_TREEGUARD_RECONCILE_UNTRUSTED")):
            with self.subTest(reason=reason), patch.object(
                    subprocess, "run", side_effect=self._treeguard_runner(reply)):
                result = self.reconcile()
                self.assertEqual((result["result"], result["reason"]), ("BLOCKED", reason))
                self.assertEqual(self.local.read_bytes(), before)

    def test_default_rebinds_and_reconciles_marked_worktree(self):
        self.prepare()
        self.setting = self.absent_setting
        self.change_device()
        self.assertEqual(self.rebind()["result"], "REBOUND")
        self.assertEqual(json.loads(self.guard.read_text())["device"], self.root.stat().st_dev)
        self.remove_worktree()
        self.assertEqual(self.reconcile()["treeguard_code"], "DISAGREEMENTS_FOUND")

    def test_empty_setting_keeps_marked_record(self):
        self.prepare()
        self.change_device()
        before = self.local.read_bytes()
        self.setting = self.local_setting
        with patch.object(lifecycle, "_treeguard_run") as run:
            self.assertEqual(self.rebind()["reasons"], ["D6_TREEGUARD_REBIND_UNAVAILABLE"])
            self.remove_worktree()
            self.assertEqual(self.reconcile()["reason"], "D6_TREEGUARD_RECONCILE_UNAVAILABLE")
            run.assert_not_called()
        self.assertEqual(self.local.read_bytes(), before)

    def test_unmarked_stays_local_with_both_operations_enabled(self):
        self.prepare(marked=False)
        self.change_device()
        with patch.object(lifecycle, "_treeguard_run") as run:
            self.assertEqual(self.rebind()["result"], "REBOUND")
            self.remove_worktree()
            self.assertEqual(self.reconcile()["result"], "RETIRED_EXTERNALLY")
            run.assert_not_called()
        self.assertEqual(self._record(self.task)["state"], "RETIRED_EXTERNALLY")
