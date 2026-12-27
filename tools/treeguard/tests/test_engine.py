"""TreeGuard end to end on real temporary Git repositories (issue #2787)."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from treeguard import cli, engine, filesystem, holders, registry_io  # noqa: E402
from treeguard.engine import LocalPolicy, TreeGuard, TreeGuardError  # noqa: E402
from treeguard.policy import Decision  # noqa: E402

GIT = "/usr/bin/git"
GIT_ENV = {
    "PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
}


def nobody(_path):
    return holders.HolderAnswer(holders.STATE_NONE)


SEAMS = {"find_holders": nobody, "filesystem_type": lambda _path: "ext4"}


class EngineCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(os.path.realpath(temp.name))
        self.main = self.tmp / "main"
        self.wt = self.tmp / "wt"
        self.main.mkdir()
        self.git(self.main, "init", "-q", "-b", "main")
        self.base = self.commit(self.main, "a.txt")
        self.guard = TreeGuard(self.main, **SEAMS)

    def git(self, cwd, *args):
        done = subprocess.run([GIT, *args], cwd=cwd, env=GIT_ENV, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def commit(self, cwd, name):
        (cwd / name).write_text(name, encoding="utf-8")
        self.git(cwd, "add", name)
        self.git(cwd, "commit", "-q", "-m", name)
        return self.git(cwd, "rev-parse", "HEAD")

    def create(self):
        return self.guard.create("one", str(self.wt), "feature", self.base)

    def refuses(self, reason, call, *args, **kwargs):
        with self.assertRaises(engine.REFUSALS) as caught:
            call(*args, **kwargs)
        self.assertEqual(caught.exception.reason, reason)
        return getattr(caught.exception, "reasons", [])

    def integrated_guard(self):
        policy = LocalPolicy(["refs/heads/main"])
        policy.guard = TreeGuard(self.main, policy, **SEAMS)
        return policy.guard


class CreateTests(EngineCase):
    def test_create_locks_records_and_verifies(self):
        record = self.create()
        self.assertEqual(record["state"], engine.ACTIVE)
        self.assertEqual(self.guard.verify("one"), [])
        self.assertIn("locked", self.git(self.main, "worktree", "list", "--porcelain"))
        self.assertEqual(self.guard.reconcile(), [])
        mode = os.stat(self.guard.registry_dir).st_mode & 0o777
        self.assertEqual(mode, 0o700)

    def test_repository_hooks_do_not_run(self):
        marker = self.tmp / "hook-ran"
        hook = self.main / ".git" / "hooks" / "post-checkout"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(f"#!/bin/sh\ntouch '{marker}'\n", encoding="utf-8")
        hook.chmod(0o755)
        self.create()
        self.assertFalse(marker.exists())

    def test_unsupported_repositories_are_refused_before_any_checkout(self):
        for key, reason in (("filter.x.smudge", "filter-driver"),
                            ("remote.o.promisor", "partial-clone"),
                            ("diff.x.textconv", "program-config")):
            with self.subTest(key=key):
                self.git(self.main, "config", key, "cat")
                self.assertEqual(self.refuses("UNSUPPORTED_REPOSITORY", self.create), [reason])
                self.git(self.main, "config", "--unset", key)
                self.assertFalse(self.wt.exists())
        self.base = self.commit(self.main, ".gitmodules")
        self.assertEqual(self.refuses("UNSUPPORTED_REPOSITORY", self.create), ["submodules"])

    def test_unsupported_filesystem_is_refused(self):
        guard = TreeGuard(self.main, find_holders=nobody, filesystem_type=lambda _p: "nfs")
        self.refuses("UNSUPPORTED_PLATFORM_OR_FILESYSTEM", guard.create,
                     "one", str(self.wt), "feature", self.base)
        self.assertFalse(self.wt.exists())

    def test_existing_or_nested_targets_are_refused(self):
        self.wt.mkdir()
        self.refuses("PATH_EXISTS", self.create)
        self.wt.rmdir()
        self.refuses("PATH_INSIDE_WORKTREE", self.guard.create,
                     "one", str(self.main / "in"), "feature", self.base)
        self.assertEqual(self.refuses("CREATE_REFUSED", self.guard.create, "one", str(self.wt),
                                      "main", self.base), ["branch-exists"])
        self.refuses("BASE_NOT_FOUND", self.guard.create, "one", str(self.wt), "feature", "0" * 40)
        self.refuses("INVALID_NAME", self.guard.create, "../x", str(self.wt), "feature", self.base)
        self.create()
        self.refuses("NAME_IN_USE", self.guard.create, "one", str(self.tmp / "b"), "b", self.base)

    def test_a_create_that_stopped_halfway_is_reported_and_finished(self):
        with mock.patch.object(TreeGuard, "_lock_worktree", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.create()
        self.assertEqual(self.guard.reconcile(),
                         [(str(self.wt), ["UNLOCKED", "CREATE_INCOMPLETE"])])
        self.refuses("STATE_CREATING", self.guard.lease_acquire, "one", "me", 60)
        self.assertEqual(self.guard.repair("one")["state"], engine.ACTIVE)
        self.assertEqual(self.guard.reconcile(), [])

    def test_a_worktree_without_a_record_is_reported(self):
        self.git(self.main, "worktree", "add", "-q", "-b", "x", str(self.wt))
        self.assertEqual(self.guard.reconcile(), [(str(self.wt), ["UNRECORDED_WORKTREE"])])


class IdentityTests(EngineCase):
    def test_changes_to_the_worktree_are_named(self):
        self.create()
        self.git(self.main, "worktree", "unlock", str(self.wt))
        self.assertEqual(self.guard.verify("one"), ["LOCK_MISSING"])
        self.git(self.wt, "checkout", "-q", "-b", "other")
        self.assertEqual(self.guard.verify("one"), ["BRANCH_CHANGED", "LOCK_MISSING"])
        self.refuses("IDENTITY_MISMATCH", self.guard.lease_acquire, "one", "me", 60)

    def test_an_edited_record_is_noticed(self):
        record = dict(self.create(), base="0" * 40)
        registry_io.write_record(self.guard.registry_dir, "one.json", record)
        self.assertEqual(self.guard.verify("one"), ["RECORD_CHANGED"])
        registry_io.write_record(self.guard.registry_dir, "one.json", {**record, "state": 1})
        self.refuses("RECORD_INVALID", self.guard.verify, "one")
        self.assertEqual(self.guard.list()["unreadable"], ["one"])

    def test_a_worktree_replaced_by_a_link_is_refused(self):
        self.create()
        moved = self.tmp / "moved"
        self.wt.rename(moved)
        self.refuses("WORKTREE_GONE", self.guard.verify, "one")
        self.wt.symlink_to(moved)
        self.refuses("WORKTREE_NOT_A_DIRECTORY", self.guard.verify, "one")

    def test_rebind_accepts_only_a_new_device(self):
        record = self.create()
        self.refuses("REBIND_REFUSED", self.guard.rebind, "one")
        self.guard._save(record, device=record["device"] + 1)
        self.assertEqual(self.guard.verify("one"), ["DEVICE_CHANGED"])
        rebound = self.guard.rebind("one")
        self.assertEqual(len(rebound["audit"]), 1)
        self.assertEqual(self.guard.verify("one"), [])
        self.guard._save(record, device=record["device"] + 1, inode=record["inode"] + 1)
        self.assertEqual(self.refuses("REBIND_REFUSED", self.guard.rebind, "one"), ["INODE_CHANGED"])

    def test_rebind_of_a_moved_computer_accepts_a_new_inode_only_with_a_new_device(self):
        record = self.create()
        # Same disk, other directory: a swap, refused also with the option.
        self.guard._save(record, inode=record["inode"] + 1)
        with self.assertRaises(TreeGuardError) as raised:
            self.guard.rebind("one", moved=True)
        self.assertEqual(list(raised.exception.reasons), ["REBIND_DEVICE_UNCHANGED"])
        self.guard._save(record, device=record["device"] + 1, inode=record["inode"] + 1)
        rebound = self.guard.rebind("one", moved=True)
        self.assertEqual((rebound["device"], rebound["inode"]), (record["device"], record["inode"]))
        self.assertIn("(moved computer)", rebound["audit"][-1])
        self.assertEqual(self.guard.verify("one"), [])
        self.guard._save(record, device=record["device"] + 1, inode=record["inode"] + 1,
                         mode=record["mode"] ^ 1)
        with self.assertRaises(TreeGuardError) as raised:
            self.guard.rebind("one", moved=True)
        self.assertEqual(list(raised.exception.reasons), ["MODE_CHANGED"])

    def test_rebind_keeps_unrecorded_commits(self):
        record = self.create()
        self.commit(self.wt, "b.txt")
        self.guard._save(record, device=record["device"] + 1)
        rebound = self.guard.rebind("one")
        self.assertEqual((rebound["device"], rebound["head"]), (record["device"], self.base))
        held = self.guard.lease_acquire("one", "me", 60)
        self.guard.record_result("one", held.owner, held.generation)
        self.assertEqual(self.guard.verify("one"), [])
        # A HEAD that left the recorded one is still refused.
        self.guard._save(self.guard._load("one"), device=record["device"] + 1)
        self.git(self.wt, "reset", "-q", "--hard", self.base)
        self.assertEqual(self.refuses("REBIND_REFUSED", self.guard.rebind, "one"), ["HEAD_MISMATCH"])

    def test_a_deleted_worktree_is_reported(self):
        self.create()
        shutil.rmtree(self.wt)
        self.assertEqual(self.guard.reconcile(), [(str(self.wt), ["WORKTREE_GONE"])])


class LeaseTests(EngineCase):
    def test_single_writer_records_a_result(self):
        self.create()
        held = self.guard.lease_acquire("one", "me", 600)
        self.refuses("LEASE_HELD", self.guard.lease_acquire, "one", "you", 600)
        head = self.commit(self.wt, "b.txt")
        self.assertEqual(self.refuses("RECORD_RESULT_REFUSED", self.guard.record_result, "one",
                                      "wrong", held.generation), ["LEASE_HOLDER_MISMATCH"])
        self.assertEqual(self.guard.record_result("one", held.owner, held.generation)["head"], head)
        self.assertNotIn(held.owner, json.dumps([self.guard.status("one"), self.guard.list()]))
        renewed = self.guard.lease_renew("one", held.owner, held.generation, 600)
        self.refuses("LEASE_STALE_GENERATION", self.guard.lease_release, "one", held.owner, held.generation)
        self.guard.lease_release("one", renewed.owner, renewed.generation)
        self.assertEqual(self.guard.status("one")["lease_state"], "none")

    def test_a_head_that_left_the_base_is_refused(self):
        self.commit(self.main, "b.txt")
        self.base = self.git(self.main, "rev-parse", "HEAD")
        self.create()
        held = self.guard.lease_acquire("one", "me", 600)
        self.git(self.wt, "reset", "-q", "--hard", "HEAD~1")
        self.assertEqual(self.refuses("RECORD_RESULT_REFUSED", self.guard.record_result, "one",
                                      held.owner, held.generation), ["NOT_DESCENDANT"])

    def test_an_expired_lease_is_never_taken_over_by_itself(self):
        self.create()
        held = self.guard.lease_acquire("one", "me", 600)
        self.refuses("LEASE_NOT_EXPIRED", self.guard.lease_recover, "one")
        with mock.patch("treeguard.lease.time.time", return_value=held.expires_at + 1):
            self.refuses("LEASE_EXPIRED", self.guard.lease_acquire, "one", "you", 600)
            self.refuses("LEASE_EXPIRED", self.guard.record_result, "one", held.owner, held.generation)
            self.refuses("LEASE_RECOVER_NOT_APPROVED", self.guard.lease_recover, "one")
            wrong = TreeGuard(self.main, LocalPolicy(recover=("me", held.generation + 1)), **SEAMS)
            self.refuses("LEASE_RECOVER_NOT_APPROVED", wrong.lease_recover, "one")
            busy = TreeGuard(self.main, LocalPolicy(recover=("me", held.generation)), **{
                **SEAMS, "find_holders": lambda _p: holders.HolderAnswer(holders.STATE_HOLDERS, (7,))})
            self.refuses("PROCESS_HOLDERS_PRESENT", busy.lease_recover, "one")
            right = TreeGuard(self.main, LocalPolicy(recover=("me", held.generation)), **SEAMS)
            right.lease_recover("one")
            self.guard.lease_acquire("one", "you", 600)

    def test_two_processes_cannot_both_acquire(self):
        self.create()
        env = {**os.environ, "PYTHONPATH": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1"}
        runs = [subprocess.Popen(
            [sys.executable, "-B", "-m", "treeguard", "--repo", str(self.main), "lease-acquire",
             "one", "--holder", f"h{index}", "--ttl", "600"],
            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True)
            for index in range(4)]
        codes = sorted(json.loads(run.communicate()[0])["code"] for run in runs)
        self.assertEqual(codes, ["LEASED", "LEASE_HELD", "LEASE_HELD", "LEASE_HELD"])


class RetireTests(EngineCase):
    def finished(self):
        """A worktree whose one commit is recorded and merged into main."""
        self.create()
        held = self.guard.lease_acquire("one", "me", 600)
        self.commit(self.wt, "b.txt")
        self.guard.record_result("one", held.owner, held.generation)
        self.git(self.main, "merge", "-q", "--ff-only", "feature")
        return held

    def test_retire_backs_up_removes_and_keeps_the_branch(self):
        held = self.finished()
        guard = self.integrated_guard()
        plan = guard.retire_plan("one", held.owner, held.generation)
        self.assertEqual(plan.reasons, [])
        self.assertTrue(self.wt.exists())
        guard.retire_execute("one", plan.digest, str(self.tmp / "bk"), held.owner, held.generation)
        self.assertFalse(self.wt.exists())
        self.assertTrue((self.tmp / "bk" / "repo.bundle").is_file())
        self.assertTrue(self.git(self.main, "rev-parse", "refs/heads/feature"))
        self.assertEqual(guard.status("one")["state"], engine.RETIRED)
        self.assertEqual(guard.status("one")["lease_state"], "none")
        self.assertEqual(guard.reconcile(), [])

    def test_every_reason_to_keep_the_worktree_is_named(self):
        held = self.finished()
        self.git(self.main, "reset", "-q", "--hard", self.base)
        (self.wt / ".gitignore").write_text("*.log\n", encoding="utf-8")
        (self.wt / "x.log").write_text("x", encoding="utf-8")
        policy = LocalPolicy(["refs/heads/main", "refs/heads/feature"])
        policy.guard = guard = TreeGuard(self.main, policy, **{
            **SEAMS, "find_holders": lambda _p: holders.HolderAnswer(
                holders.STATE_UNKNOWN, reason="LSOF_NOT_FOUND")})
        plan = guard.retire_plan("one")
        self.assertEqual(plan.reasons, [
            "LEASE_CONFLICT", "DIRTY_WORKTREE", "COMMITS_NOT_PUBLISHED",
            "PROCESS_HOLDERS_UNKNOWN", "IGNORED_FILES_WOULD_BE_LOST"])
        self.refuses("RETIRE_REFUSED", guard.retire_execute, "one", plan.digest,
                     str(self.tmp / "bk"), held.owner, held.generation)
        self.assertTrue((self.wt / "x.log").exists())
        self.assertFalse((self.tmp / "bk").exists())

    def test_hidden_changes_count_as_uncommitted(self):
        held = self.finished()
        self.git(self.wt, "update-index", "--assume-unchanged", "a.txt")
        (self.wt / "a.txt").write_text("changed", encoding="utf-8")
        plan = self.integrated_guard().retire_plan("one", held.owner, held.generation)
        self.assertEqual(plan.reasons, ["DIRTY_WORKTREE"])

    def test_default_policy_and_a_bare_true_are_not_evidence(self):
        held = self.finished()
        for policy in (None, lambda _context: True):
            guard = TreeGuard(self.main, policy, **SEAMS)
            plan = guard.retire_plan("one", held.owner, held.generation)
            self.assertEqual(plan.reasons, ["COMMITS_NOT_PUBLISHED"])

    def test_a_plan_made_before_a_new_commit_is_stale(self):
        held = self.finished()
        guard = TreeGuard(self.main, lambda _c: Decision(allowed=True, reason="YES"), **SEAMS)
        plan = guard.retire_plan("one", held.owner, held.generation)
        self.commit(self.wt, "c.txt")
        guard.record_result("one", held.owner, held.generation)
        self.assertEqual(
            self.refuses("RETIRE_REFUSED", guard.retire_execute, "one", plan.digest,
                         str(self.tmp / "bk"), held.owner, held.generation), ["STALE_PLAN"])
        self.assertTrue(self.wt.exists())

    def test_a_file_added_during_the_backup_stops_the_removal(self):
        held = self.finished()
        guard = self.integrated_guard()
        plan = guard.retire_plan("one", held.owner, held.generation)
        real = TreeGuard._backup

        def backup_then_write(this, *args):
            result = real(this, *args)
            (self.wt / "late.txt").write_text("late", encoding="utf-8")
            return result

        with mock.patch.object(TreeGuard, "_backup", backup_then_write):
            self.assertIn("DIRTY_WORKTREE", self.refuses(
                "RETIRE_REFUSED", guard.retire_execute, "one", plan.digest,
                str(self.tmp / "bk"), held.owner, held.generation))
        self.assertTrue((self.wt / "late.txt").exists())
        self.assertEqual(guard.status("one")["state"], engine.ACTIVE)

    def test_a_published_retire_writes_no_history(self):
        held = self.finished()
        guard = TreeGuard(self.main, lambda _c: Decision(allowed=True, reason="YES"), **SEAMS)
        plan = guard.retire_plan("one", held.owner, held.generation)
        self.assertEqual(plan.reasons, [])
        guard.retire_execute("one", plan.digest, str(self.tmp / "bk"),
                             held.owner, held.generation)
        self.assertFalse(self.wt.exists())
        self.assertFalse((self.tmp / "bk").exists())

    def test_a_publish_that_cannot_be_asked_keeps_the_full_backup(self):
        held = self.finished()

        def cannot_answer(context):
            if context.action == engine.ACTION_PUBLISHED:
                raise RuntimeError("no answer")
            return Decision(allowed=True, reason="YES")

        guard = TreeGuard(self.main, cannot_answer, **SEAMS)
        plan = guard.retire_plan("one", held.owner, held.generation)
        self.assertEqual(plan.reasons, [])
        guard.retire_execute("one", plan.digest, str(self.tmp / "bk"),
                             held.owner, held.generation)
        self.assertFalse(self.wt.exists())
        self.assertTrue((self.tmp / "bk" / "repo.bundle").is_file())

    def test_a_retire_that_stopped_halfway_is_reported_and_finished(self):
        held = self.finished()
        guard = self.integrated_guard()
        plan = guard.retire_plan("one", held.owner, held.generation)
        real = engine.run_git

        def stop_before_remove(cwd, args, **kwargs):
            if args[:2] == ["worktree", "remove"]:
                raise RuntimeError
            return real(cwd, args, **kwargs)

        with mock.patch.object(engine, "run_git", stop_before_remove):
            with self.assertRaises(RuntimeError):
                guard.retire_execute("one", plan.digest, str(self.tmp / "bk"),
                                     held.owner, held.generation)
        self.assertEqual(guard.reconcile(), [(str(self.wt), ["UNLOCKED", "RETIRE_INCOMPLETE"])])
        self.assertEqual(guard.repair("one")["state"], engine.ACTIVE)
        self.assertEqual(guard.verify("one"), [])


class BackupTests(EngineCase):
    def test_an_explicit_backup_still_holds_the_whole_history(self):
        self.create()
        held = self.guard.lease_acquire("one", "me", 600)
        self.commit(self.wt, "b.txt")
        self.guard.record_result("one", held.owner, held.generation)
        result = self.guard.backup("one", str(self.tmp / "bk"))
        restored = self.tmp / "restored"
        done = subprocess.run(
            [GIT, "clone", "-q", str(result.bundle_path), str(restored)],
            env=GIT_ENV, stdin=subprocess.DEVNULL, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.git(restored, "rev-list", "--count", "HEAD"), "2")
        self.assertEqual(self.git(restored, "rev-parse", "HEAD"),
                         self.git(self.wt, "rev-parse", "HEAD"))


class CommandLineTests(EngineCase):
    def run_cli(self, *argv, token=""):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {cli.TOKEN_VARIABLE: token}), redirect_stdout(out):
            status = cli.main(["--repo", str(self.main), *argv], **SEAMS)
        lines = out.getvalue().splitlines()
        self.assertEqual(len(lines), 1)
        return status, json.loads(lines[0])

    def test_one_worktree_from_create_to_retire(self):
        def ok(*argv, token=""):
            status, answer = self.run_cli(*argv, token=token)
            self.assertEqual((status, answer["kind"]), (0, "ok"), answer)
            return answer

        ok("create", "one", "--path", str(self.wt), "--branch", "feature", "--base", self.base)
        held = ok("lease-acquire", "one", "--holder", "me", "--ttl", "600")
        lease = ("--generation", str(held["generation"]))
        self.commit(self.wt, "b.txt")
        ok("record-result", "one", *lease, token=held["token"])
        ok("verify", "one")
        self.assertEqual(ok("status", "one")["lease_holder"], "me")
        self.assertEqual(ok("list")["count"], 1)
        ok("backup", "one", "--to", str(self.tmp / "bk1"))
        ok("reconcile")
        self.git(self.main, "merge", "-q", "--ff-only", "feature")
        ok("lease-release", "one", *lease, token=held["token"])
        into = ("--integrated-into", "refs/heads/main")
        plan = ok("retire-plan", "one", *into)
        ok("retire-execute", "one", *into, "--digest", plan["digest"], "--backup-to", str(self.tmp / "bk2"))
        self.assertFalse(self.wt.exists())

    def test_refusals_and_bad_usage_have_their_own_exit_status(self):
        status, answer = self.run_cli("status", "none")
        self.assertEqual((status, answer["code"]), (1, "RECORD_NOT_FOUND"))
        status, answer = self.run_cli("create", "one")
        self.assertEqual((status, answer["code"]), (3, "USAGE"))
        status, answer = self.run_cli("create", "one", "--path", "x", "--branch", "b", "--base", "c")
        self.assertEqual((status, answer["code"]), (1, "CREATE_REFUSED"))
        self.assertIn("path-relative", answer["reasons"])


class FilesystemTests(unittest.TestCase):
    MOUNTS = (
        "1 0 8:1 / / rw - ext4 /dev/sda1 rw\n"
        "2 1 0:9 / /mnt/my\\040share rw - nfs4 host:/x rw\n"
        "3 1 0:8 / /box rw shared:1 - overlay overlay rw\n"
    )

    def test_the_innermost_mount_names_the_type(self):
        for path, expected in (("/home", "ext4"), ("/mnt/my share/a", "nfs4"),
                               ("/box/x", "overlayfs"), ("/boxes", "ext4")):
            with self.subTest(path=path):
                self.assertEqual(filesystem.type_from_mountinfo(self.MOUNTS, path), expected)
        self.assertEqual(filesystem.type_from_mountinfo("", "/x"), "")

    def test_this_machine_has_an_answer(self):
        self.assertNotEqual(filesystem.filesystem_type(tempfile.gettempdir()), "")


if __name__ == "__main__":
    unittest.main()
