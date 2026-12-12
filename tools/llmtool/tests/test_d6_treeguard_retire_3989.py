"""#3989: the D6 lifecycle script removes a marked worktree through TreeGuard."""

from __future__ import annotations

import contextlib
import fcntl
import io
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import d6_worktree_lifecycle as lifecycle  # noqa: E402


ORIGIN = "git@github.com:davidcatcat/davidcattoolsproject.git"
TREEGUARD_SOURCE = Path(__file__).resolve().parents[2] / "treeguard"
DIGEST = "d" * 64


def _git(cwd, *args):
    return subprocess.run(["/usr/bin/git", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


def _answer(status, **fields):
    return subprocess.CompletedProcess(
        [], status, (json.dumps(fields) + "\n").encode("utf-8"), b"")


ALLOWED = _answer(0, kind="ok", code="RETIRE_ALLOWED", digest=DIGEST)
REFUSED = _answer(1, kind="refused", code="RETIRE_REFUSED", digest=DIGEST,
                  reasons=["LEASE_HELD", "PROCESS_HOLDERS_PRESENT"])
UNTRUSTED = subprocess.CompletedProcess([], 0, b"not an answer\n", b"")
TIMED_OUT = subprocess.TimeoutExpired(["treeguard"], 1)


class D6TreeGuardRetireTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.top = Path(self.temp.name).resolve()
        self.source = self.top / "repo"
        self.source.mkdir(mode=0o700)
        self.tasks = self.top / "tasks"
        self.tasks.mkdir(mode=0o700)
        _git(self.source, "init", "-b", "main")
        _git(self.source, "config", "user.name", "D6 test")
        _git(self.source, "config", "user.email", "d6@example.invalid")
        _git(self.source, "remote", "add", "origin", ORIGIN)
        (self.source / "README.md").write_text("base\n", encoding="utf-8")
        (self.source / ".gitignore").write_text(
            ".venv/\n.worktree-env.lock\n.d6-bootstrap-report.json\n"
            "*.egg-info/\n__pycache__/\nbuild/\n", encoding="utf-8")
        _git(self.source, "add", "README.md", ".gitignore")
        _git(self.source, "commit", "-m", "base")
        self.base = _git(self.source, "rev-parse", "HEAD")
        self.treeguard = self.source / "tools" / "treeguard"
        shutil.copytree(TREEGUARD_SOURCE, self.treeguard)
        self.registry = self.source / ".git" / "llmtool-worktrees"
        self.registry.mkdir(mode=0o700)
        self.registry.chmod(0o700)
        self.absent = self.top / "absent-setting.json"
        self.setting = self.top / "setting.json"
        self.setting.write_text(
            '{"schema_version":1,"operations":["create","retire"]}',
            encoding="utf-8")
        self.backups = self.top / "backups"
        trust = {
            "canonical_root": str(self.source), "workspace_root": str(self.top),
            "tasks_root": str(self.tasks), "origins": frozenset((ORIGIN,)),
            "sha256": "a" * 64, "binding_sha256": "b" * 64,
        }
        for patcher in (
                patch.object(lifecycle, "_load_trust", side_effect=lambda: dict(trust)),
                patch.object(lifecycle, "BACKUP_ROOT", self.backups),
                patch.object(lifecycle, "_bootstrap", side_effect=self._setup_content),
                patch.dict(os.environ, {"LLMTOOL_D6_TESTING": "1"})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _setup_content(self, root, _task_id):
        """Every registered setup path on disk, as a real bootstrap leaves it."""
        for relative in lifecycle.RETENTION_PATHS:
            path = root / relative
            if relative.endswith("/"):
                path = path / "content.txt"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("setup\n", encoding="utf-8")
        (root / "tools/llmtool/.venv/link").symlink_to(self.top)

    def _task(self, task_id, *, marked=True, publish=True):
        """One real worktree with one commit of work; returns (root, head)."""
        branch = "test/" + task_id
        with contextlib.redirect_stdout(io.StringIO()):
            root = lifecycle.create_worktree(
                canonical_root=self.source, workspace_root=self.tasks,
                task_id=task_id, agent_id="codex-developer-test",
                session_ref="live test session", lease_ref="live test lease",
                branch=branch, base_sha=self.base,
                treeguard_setting_path=self.setting if marked else self.absent)
        self.assertEqual(lifecycle.TREEGUARD_CREATED_FIELD in self._record(task_id),
                         marked)
        (root / "work.txt").write_text(task_id + "\n", encoding="utf-8")
        _git(root, "add", "work.txt")
        _git(root, "commit", "-m", "work")
        head = _git(root, "rev-parse", "HEAD")
        if publish:
            _git(self.source, "update-ref", "refs/remotes/origin/" + branch, head)
        return root, head

    def _record(self, task_id):
        return json.loads((self.registry / (task_id + ".json")).read_text())

    def _retire(self, task_id, *outcomes, execute=True, setting=None, live=(),
                discard=()):
        """Retire once; returns (result line, TreeGuard calls).

        Each TreeGuard call is ``(arguments, stdout)``. ``outcomes`` answer the
        first calls in order; any further call runs the real TreeGuard.
        """
        real_run = subprocess.run
        scripted = list(outcomes)
        calls = []

        def run(argv, *args, **kwargs):
            if not (isinstance(argv, list) and "treeguard" in argv):
                return real_run(argv, *args, **kwargs)
            arguments = argv[argv.index("--repo") + 2:]
            outcome = scripted.pop(0) if scripted else None
            if isinstance(outcome, BaseException):
                calls.append((arguments, None))
                raise outcome
            result = outcome or real_run(argv, *args, **kwargs)
            calls.append((arguments, result.stdout))
            return result

        output = io.StringIO()
        with patch.object(lifecycle.subprocess, "run", side_effect=run), \
                patch.object(lifecycle, "_live_pids", return_value=list(live)), \
                contextlib.redirect_stdout(output):
            ok = lifecycle.retire_worktrees(
                canonical_root=self.source, task_ids=[task_id], execute=execute,
                workspace_root=self.tasks, discard_uncommitted=discard,
                treeguard_setting_path=setting or self.setting)
        line = json.loads(output.getvalue())
        self.assertEqual(ok, line["result"] in ("REMOVED", "RETIRE_READY"))
        return line, calls

    def _commands(self, calls):
        return [arguments[0] for arguments, _stdout in calls]

    def _assert_kept(self, root, *, setup=True):
        self.assertTrue((root / "work.txt").is_file())
        for relative in lifecycle.RETENTION_PATHS:
            self.assertEqual((root / relative).exists(), setup, relative)
        self.assertIn("worktree " + str(root) + "\n", _git(
            self.source, "worktree", "list", "--porcelain"))

    def test_real_treeguard_removes_a_published_marked_worktree(self):
        # The Task has a real commit, as a Task that did any work has.
        root, head = self._task("marked")
        plain_root, _head = self._task("plain", marked=False)
        self._assert_kept(root)  # with the registered setup content on disk
        with patch.object(lifecycle, "_execute_retire") as unmarked:
            line, calls = self._retire("marked")
        unmarked.assert_not_called()
        self.assertEqual((line["result"], line.get("reasons")), ("REMOVED", None))
        self.assertFalse(os.path.lexists(root))
        self.assertNotIn(str(root), _git(self.source, "worktree", "list"))
        self.assertEqual(_git(self.source, "rev-parse", "refs/heads/test/marked"), head)

        # TreeGuard records the Task's commit, then gives a plan; the digest
        # handed to retire-execute is that plan's.
        self.assertEqual(self._commands(calls), [
            "retire-plan", "lease-acquire", "record-result", "lease-release",
            "retire-plan", "retire-execute"])
        execute = calls[5][0]
        self.assertEqual(execute[execute.index("--digest") + 1],
                         json.loads(calls[4][1])["digest"])

        plain_line, plain_calls = self._retire("plain")
        self.assertEqual((plain_line["result"], plain_calls), ("REMOVED", []))
        self.assertFalse(os.path.lexists(plain_root))
        marked, plain = self._record("marked"), self._record("plain")
        self.assertEqual((marked["state"], marked["lock_state"], marked["head_sha"]),
                         ("REMOVED", "UNLOCKED", head))
        self.assertEqual((plain["state"], plain["lock_state"]),
                         ("REMOVED", "UNLOCKED"))
        self.assertEqual(set(marked) - {lifecycle.TREEGUARD_CREATED_FIELD}, set(plain))

    def test_refusal_after_the_setup_content_is_cleared_says_so(self):
        root, _head = self._task("cleared")
        record = dict(self._record("cleared"), env2_pass_marker={"result": "PASS"})
        lifecycle._replace_record(self.registry / "cleared.json", record)
        # The real TreeGuard answers until the plan after the clearing.
        line, calls = self._retire("cleared", None, None, None, None, REFUSED)
        self.assertEqual(self._commands(calls), [
            "retire-plan", "lease-acquire", "record-result", "lease-release",
            "retire-plan"])
        self.assertEqual(line["reasons"], [
            lifecycle.TREEGUARD_RETIRE_REFUSED, "LEASE_HELD", "PROCESS_HOLDERS_PRESENT",
            lifecycle.TREEGUARD_RETIRE_SETUP_CLEARED])
        self.assertTrue(line["setup_content_removed"])
        self.assertIn("bootstrap", line["next_step"])
        self._assert_kept(root, setup=False)
        after = self._record("cleared")
        self.assertEqual((after["state"], after["lock_state"]), ("REPAIR", "LOCKED"))
        self.assertNotIn("env2_pass_marker", after)

    def test_other_ignored_file_keeps_the_tree_and_its_setup_content(self):
        root, _head = self._task("other")
        other = root / "__pycache__" / "other.pyc"
        other.parent.mkdir()
        other.write_text("cached\n", encoding="utf-8")
        before = self._record("other")
        line, calls = self._retire("other")
        self.assertIn(lifecycle.TREEGUARD_IGNORED_FILES, line["reasons"])
        self.assertEqual(self._commands(calls), ["retire-plan"])
        self.assertEqual(self._record("other"), before)
        self.assertTrue(other.is_file())
        self._assert_kept(root)

    def test_lifecycle_killed_during_retire_execute_still_records_the_removal(self):
        # The Task-end caller kills the script when its own time limit passes.
        root, head = self._task("killed")
        real_run = subprocess.run

        def run(argv, *args, **kwargs):
            if "retire-execute" in argv:
                kwargs.pop("check")
                kwargs.pop("timeout")
                subprocess.Popen(argv, *args, **kwargs)
                os.kill(os.getpid(), signal.SIGKILL)
            return real_run(argv, *args, **kwargs)

        script = os.fork()
        if script == 0:
            try:
                with patch.object(subprocess, "run", side_effect=run):
                    self._retire("killed")
            finally:
                os._exit(1)
        _pid, status = os.waitpid(script, 0)
        self.assertTrue(os.WIFSIGNALED(status), status)
        # The registry lock is free again only once the removal is settled.
        with open(self.registry / ".lifecycle.lock", "rb+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
        self.assertFalse(os.path.lexists(root))
        record = self._record("killed")
        self.assertEqual((record["state"], record["lock_state"], record["head_sha"]),
                         ("REMOVED", "UNLOCKED", head))

    def test_timeout_after_treeguard_removed_the_tree_records_the_removal(self):
        root, head = self._task("gone")
        real_run = subprocess.run

        def run(argv, *args, **kwargs):
            result = real_run(argv, *args, **kwargs)
            if "retire-execute" in argv:
                raise TIMED_OUT
            return result

        with patch.object(subprocess, "run", side_effect=run):
            line, _calls = self._retire("gone")
        self.assertEqual((line["reasons"], line["tree_removed"], line["registry_updated"]),
                         ([lifecycle.TREEGUARD_RETIRE_TIMEOUT], True, True))
        self.assertFalse(os.path.lexists(root))
        record = self._record("gone")
        self.assertEqual((record["state"], record["head_sha"]), ("REMOVED", head))

    def test_real_dry_run_then_failed_head_record_removes_nothing(self):
        root, _head = self._task("head")
        before = self._record("head")
        line, calls = self._retire("head", execute=False)
        self.assertEqual((line["result"], line.get("treeguard_head_unrecorded"),
                          line.get("setup_content_removed_first")),
                         ("RETIRE_READY", True, True))
        self._assert_kept(root)
        self.assertEqual(self._commands(calls), ["retire-plan"])

        # The real TreeGuard answers but for record-result (None: not scripted).
        for outcome, reason in ((UNTRUSTED, lifecycle.TREEGUARD_RETIRE_UNTRUSTED),
                                (TIMED_OUT, lifecycle.TREEGUARD_RETIRE_TIMEOUT)):
            with self.subTest(reason=reason):
                line, calls = self._retire("head", None, None, outcome)
                self.assertEqual((line["result"], line["reasons"]),
                                 ("BLOCKED", [reason]))
                # The lease is given back, and no second plan is asked for.
                self.assertEqual(self._commands(calls), [
                    "retire-plan", "lease-acquire", "record-result", "lease-release"])
                self.assertEqual(self._record("head"), before)
                self._assert_kept(root)

    def test_refused_untrusted_or_timed_out_treeguard_removes_nothing(self):
        root, _head = self._task("kept")
        before = self._record("kept")
        for label, outcome, reasons in (
                ("refused", REFUSED, [lifecycle.TREEGUARD_RETIRE_REFUSED,
                                      "LEASE_HELD", "PROCESS_HOLDERS_PRESENT"]),
                ("untrusted", UNTRUSTED, [lifecycle.TREEGUARD_RETIRE_UNTRUSTED]),
                ("timeout", TIMED_OUT, [lifecycle.TREEGUARD_RETIRE_TIMEOUT])):
            for outcomes, commands in (
                    ((outcome,), ["retire-plan"]),
                    ((ALLOWED, outcome), ["retire-plan", "retire-execute"])):
                with self.subTest(outcome=label, commands=commands), \
                        patch.object(lifecycle, "_execute_retire") as unmarked:
                    line, calls = self._retire("kept", *outcomes)
                    self.assertEqual((line["result"], line["reasons"]),
                                     ("BLOCKED", reasons))
                    self.assertEqual(self._commands(calls), commands)
                    unmarked.assert_not_called()
                    self.assertEqual(self._record("kept"), before)
                    self._assert_kept(root)

    def test_missing_treeguard_removes_nothing(self):
        root, _head = self._task("missing")
        before = self._record("missing")
        shutil.rmtree(self.treeguard)
        with patch.object(lifecycle, "_execute_retire") as unmarked:
            line, _calls = self._retire("missing")
        self.assertEqual(line["reasons"], [lifecycle.TREEGUARD_RETIRE_UNAVAILABLE])
        unmarked.assert_not_called()
        self.assertEqual(self._record("missing"), before)
        self._assert_kept(root)

    def test_llmtool_gates_keep_a_marked_worktree_without_asking_treeguard(self):
        def dirty(root):
            (root / "README.md").write_text("changed\n", encoding="utf-8")

        def unknown(root):
            (root / "notes.txt").write_text("new\n", encoding="utf-8")

        def other_disk(root):
            path = self.registry / (root.name + ".json")
            record = self._record(root.name)
            record["physical_identity"]["inode"] += 1
            lifecycle._replace_record(path, record)

        for task_id, change, options, reason in (
                ("unpublished", None, {}, "D6_RETIRE_UNPUBLISHED"),
                ("dirty", dirty, {}, "D6_RETIRE_DIRTY_TRACKED"),
                ("discard", dirty, {"discard": ("discard",)},
                 lifecycle.TREEGUARD_RETIRE_DISCARD_REFUSED),
                ("unknown", unknown, {}, "D6_RETIRE_UNKNOWN_LOCAL_STATE"),
                ("live", None, {"live": ("4242",)}, "D6_RETIRE_LIVE_PROCESS"),
                ("identity", other_disk, {}, "D6_RETIRE_ROOT_IDENTITY_MISMATCH")):
            with self.subTest(gate=task_id):
                root, _head = self._task(task_id, publish=task_id != "unpublished")
                if change is not None:
                    change(root)
                line, calls = self._retire(task_id, **options)
                self.assertEqual((line["reasons"], calls), ([reason], []))
                self._assert_kept(root)

    def test_llmtool_gates_are_checked_again_before_retire_execute(self):
        root, _head = self._task("late")
        real_command = lifecycle._treeguard_retire_command

        def command(*args, **kwargs):
            answered = real_command(*args, **kwargs)
            (root / "README.md").write_text("changed\n", encoding="utf-8")
            return answered

        with patch.object(lifecycle, "_treeguard_retire_command", side_effect=command):
            line, calls = self._retire("late", ALLOWED)
        self.assertEqual(line["reasons"], ["D6_RETIRE_DIRTY_TRACKED"])
        self.assertEqual(self._commands(calls), ["retire-plan"])
        self._assert_kept(root)

    def test_dry_run_changes_nothing_and_reports_the_treeguard_removal(self):
        root, _head = self._task("dry")
        before = self._record("dry")
        for outcome, result in ((ALLOWED, "RETIRE_READY"), (REFUSED, "BLOCKED")):
            with self.subTest(result=result):
                line, calls = self._retire("dry", outcome, execute=False)
                self.assertEqual((line["result"], line["removal"]), (result, "treeguard"))
                self.assertEqual(self._commands(calls), ["retire-plan"])
                self.assertEqual(self._record("dry"), before)
                self.assertFalse(self.backups.exists())
                self._assert_kept(root)

    def test_setting_off_runs_no_treeguard_command(self):
        root, _head = self._task("off")
        line, calls = self._retire("off", setting=self.absent)
        self.assertEqual((line["reasons"], calls),
                         ([lifecycle.TREEGUARD_RETIRE_UNAVAILABLE], []))
        self._assert_kept(root)


if __name__ == "__main__":
    unittest.main()
