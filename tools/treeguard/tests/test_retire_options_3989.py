"""TreeGuard retire options: named ignored paths, approved HEAD, removal wait (#3989)."""

from __future__ import annotations

import io
import json
import os
import sys
import tarfile
import unittest
import venv
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent
for entry in (str(HERE), str(HERE.parent)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import test_engine as base  # noqa: E402
from treeguard import cli, engine, git_run  # noqa: E402
from treeguard.engine import TreeGuard, normalize_regenerable  # noqa: E402
from treeguard.policy import Decision  # noqa: E402

NAMED = [".cache/", "x.log"]


class OptionsCase(base.EngineCase):
    def prepared(self):
        """A worktree with one commit since creation and three ignored files."""
        self.create()
        (self.wt / ".gitignore").write_text("*.log\n.cache/\n", encoding="utf-8")
        self.git(self.wt, "add", ".gitignore")
        self.git(self.wt, "commit", "-q", "-m", "ignore")
        (self.wt / ".cache").mkdir()
        for name in (".cache/a.bin", ".cache/b.bin", "x.log"):
            (self.wt / name).write_text(name, encoding="utf-8")
        return self.git(self.wt, "rev-parse", "HEAD")

    def published(self):
        return TreeGuard(self.main, lambda _c: Decision(allowed=True, reason="YES"), **base.SEAMS)


class NamedIgnoredPathTests(OptionsCase):
    def test_named_paths_are_planned_removed_and_counted(self):
        head = self.prepared()
        guard = self.published()
        plan = guard.retire_plan("one", regenerable=NAMED, expected_head=head)
        self.assertEqual(plan.reasons, [])
        # The named paths are part of what the digest covers.
        fewer = guard.retire_plan("one", regenerable=[".cache/"], expected_head=head)
        self.assertNotEqual(plan.digest, fewer.digest)
        done = guard.retire_execute("one", plan.digest, str(self.tmp / "bk"),
                                    regenerable=NAMED, expected_head=head)
        self.assertEqual(done["ignored_removed"], 3)
        self.assertFalse(self.wt.exists())
        self.assertEqual(guard.status("one")["state"], engine.RETIRED)

    def test_an_unnamed_ignored_file_still_refuses_and_nothing_goes(self):
        head = self.prepared()
        guard = self.published()
        plan = guard.retire_plan("one", regenerable=[".cache/"], expected_head=head)
        self.assertEqual(plan.reasons, ["IGNORED_FILES_WOULD_BE_LOST"])
        self.refuses("RETIRE_REFUSED", guard.retire_execute, "one", plan.digest,
                     str(self.tmp / "bk"), regenerable=[".cache/"], expected_head=head)
        for name in (".cache/a.bin", ".cache/b.bin", "x.log"):
            self.assertTrue((self.wt / name).exists())

    def test_naming_cannot_hide_an_unignored_or_tracked_file(self):
        head = self.prepared()
        guard = self.published()
        (self.wt / "u.txt").write_text("u", encoding="utf-8")
        plan = guard.retire_plan("one", regenerable=NAMED + ["u.txt"], expected_head=head)
        self.assertEqual(plan.reasons, ["DIRTY_WORKTREE"])
        (self.wt / "u.txt").unlink()
        (self.wt / "a.txt").write_text("changed", encoding="utf-8")
        plan = guard.retire_plan("one", regenerable=NAMED + ["a.txt"], expected_head=head)
        self.assertEqual(plan.reasons, ["DIRTY_WORKTREE"])

    def test_a_bad_named_path_is_bad_input(self):
        for bad in ("/abs", "", "a//b", "./a", "a/./b", "a/../b", "..", ".git/x", "a/.git", "a//"):
            with self.subTest(path=bad):
                self.refuses("REGENERABLE_INVALID", normalize_regenerable, [bad])
        self.assertEqual(normalize_regenerable([".cache/", "x.log", "x.log"]), (".cache/", "x.log"))
        out = io.StringIO()
        with redirect_stdout(out):
            status = cli.main(["--repo", str(self.main), "retire-plan", "one",
                               "--regenerable", "../x"], **base.SEAMS)
        answer = json.loads(out.getvalue())
        self.assertEqual((status, answer["kind"], answer["code"]),
                         (3, "invalid_input", "REGENERABLE_INVALID"))


class ApprovedHeadTests(OptionsCase):
    def test_a_head_that_descends_from_the_recorded_one_goes_on(self):
        head = self.prepared()
        guard = self.published()
        self.assertEqual(guard.retire_plan("one", regenerable=NAMED).reasons, ["HEAD_MISMATCH"])
        plan = guard.retire_plan("one", regenerable=NAMED, expected_head=head)
        self.assertEqual(plan.reasons, [])
        guard.retire_execute("one", plan.digest, str(self.tmp / "bk"),
                             regenerable=NAMED, expected_head=head)
        self.assertEqual(guard.status("one")["head"], head)

    def test_a_head_that_does_not_descend_or_is_not_the_worktrees_refuses(self):
        self.create()
        guard = self.published()
        # The worktree goes to a commit with no parent: it does not descend from the base.
        orphan = self.git(self.main, "commit-tree", "HEAD^{tree}", "-m", "orphan")
        self.git(self.wt, "reset", "-q", "--hard", orphan)
        self.assertEqual(guard.retire_plan("one", expected_head=orphan).reasons, ["HEAD_MISMATCH"])
        # An approved HEAD that is not the worktree's HEAD refuses too.
        self.assertEqual(guard.retire_plan("one", expected_head=self.base).reasons, ["HEAD_MISMATCH"])
        self.assertEqual(guard.retire_plan("one", expected_head="1" * 40).reasons, ["HEAD_MISMATCH"])


class RemovalWaitTests(OptionsCase):
    def calls_of(self, wait):
        head = self.prepared()
        guard = self.published()
        plan = guard.retire_plan("one", regenerable=NAMED, expected_head=head)
        real, calls = engine.run_git, []

        def spy(cwd, args, **kwargs):
            calls.append((list(args[:2]), kwargs))
            return real(cwd, args, **kwargs)

        with mock.patch.object(engine, "run_git", spy):
            guard.retire_execute("one", plan.digest, str(self.tmp / "bk"), regenerable=NAMED,
                                 expected_head=head, remove_seconds=wait)
        return calls

    def test_a_stated_wait_reaches_only_the_removal(self):
        calls = self.calls_of(300)
        removals = [kwargs for args, kwargs in calls if args == ["worktree", "remove"]]
        others = [kwargs for args, kwargs in calls if args != ["worktree", "remove"]]
        self.assertEqual(removals, [{"timeout": 300.0}])
        self.assertTrue(others)
        self.assertEqual([kwargs for kwargs in others if kwargs.get("timeout") is not None], [])

    def test_without_a_stated_wait_every_call_keeps_its_own(self):
        calls = self.calls_of(None)
        self.assertTrue(any(args == ["worktree", "remove"] for args, _ in calls))
        self.assertEqual([kwargs for _, kwargs in calls if "timeout" in kwargs], [])

    def test_run_git_waits_the_given_seconds_else_its_fixed_wait(self):
        done = SimpleNamespace(returncode=0, stdout=b"")
        probe = ["rev-parse", "--verify", "--quiet", "HEAD^{commit}"]
        with mock.patch.object(git_run.subprocess, "run", return_value=done) as run:
            git_run.run_git(str(self.main), probe)
            git_run.run_git(str(self.main), probe, timeout=7.0)
        self.assertEqual([call.kwargs["timeout"] for call in run.call_args_list],
                         [git_run.TIMEOUT_SECONDS, 7.0])

    def test_a_bad_wait_is_bad_input(self):
        for bad in (0, -1, 1.5, True, "5"):
            with self.subTest(wait=bad):
                self.refuses("REMOVE_SECONDS_INVALID", engine.check_remove_seconds, bad)


class PlanMatchTests(OptionsCase):
    def test_an_execute_naming_other_options_than_the_plan_is_refused(self):
        head = self.prepared()
        guard = self.published()
        plan = guard.retire_plan("one", regenerable=NAMED, expected_head=head)
        backup = str(self.tmp / "bk")
        for other in ({"regenerable": NAMED + ["extra.log"], "expected_head": head},
                      {"regenerable": [".cache/"], "expected_head": head},
                      {"regenerable": NAMED}):
            with self.subTest(other=other):
                self.assertIn("STALE_PLAN", self.refuses(
                    "RETIRE_REFUSED", guard.retire_execute, "one", plan.digest, backup, **other))
                self.assertTrue(self.wt.exists())


class CredentialNameTests(OptionsCase):
    """A retirement that needs a backup judges credential names as its backup does."""

    # The name pip's bundled public certificate list has; the content is a
    # synthetic placeholder, never a certificate or key.
    BUNDLE = "lib/site-packages/pip/_vendor/certifi/cacert.pem"

    def venv_worktree(self):
        """A worktree with a real ignored virtual environment, merged into main."""
        self.create()
        (self.wt / ".gitignore").write_text(".venv/\n", encoding="utf-8")
        self.git(self.wt, "add", ".gitignore")
        self.git(self.wt, "commit", "-q", "-m", "ignore")
        venv.create(self.wt / ".venv", with_pip=False)
        bundle = self.wt / ".venv" / self.BUNDLE
        bundle.parent.mkdir(parents=True, exist_ok=True)
        bundle.write_text("synthetic placeholder\n", encoding="utf-8")
        self.git(self.main, "merge", "-q", "--ff-only", "feature")
        return self.git(self.wt, "rev-parse", "HEAD")

    def test_a_named_virtual_environment_is_retired_and_not_backed_up(self):
        head = self.venv_worktree()
        guard = self.integrated_guard()  # publication is not proved: a backup is needed
        plan = guard.retire_plan("one", regenerable=[".venv/"], expected_head=head)
        self.assertEqual(plan.reasons, [])
        done = guard.retire_execute("one", plan.digest, str(self.tmp / "bk"),
                                    regenerable=[".venv/"], expected_head=head)
        self.assertFalse(self.wt.exists())
        self.assertEqual((done["state"], guard.status("one")["state"]), (engine.RETIRED,) * 2)
        with tarfile.open(self.tmp / "bk" / "untracked.tar") as archive:
            self.assertEqual([m for m in archive.getnames() if m.startswith(".venv/")], [])
        self.assertTrue((self.tmp / "bk" / "repo.bundle").is_file())

    def assert_refused_alike(self, guard, regenerable, head):
        """The plan and the execute both refuse for the credential name; nothing goes."""
        plan = guard.retire_plan("one", regenerable=regenerable, expected_head=head)
        self.assertIn("CREDENTIAL_PATH", plan.reasons)
        reasons = self.refuses("RETIRE_REFUSED", guard.retire_execute, "one", plan.digest,
                               str(self.tmp / "bk"), regenerable=regenerable, expected_head=head)
        self.assertIn("CREDENTIAL_PATH", reasons)
        self.assertTrue(self.wt.exists())
        self.assertFalse((self.tmp / "bk").exists())
        self.assertEqual(guard.status("one")["state"], engine.ACTIVE)
        return plan

    def test_a_tracked_credential_name_is_refused_by_the_plan_as_by_the_execute(self):
        self.create()
        self.commit(self.wt, "server.pem")
        head = self.git(self.wt, "rev-parse", "HEAD")
        self.git(self.main, "merge", "-q", "--ff-only", "feature")
        # Before the change this plan was allowed and the execute's backup refused.
        plan = self.assert_refused_alike(self.integrated_guard(), [], head)
        self.assertEqual(plan.reasons, ["CREDENTIAL_PATH"])
        # Proved published: no backup is made, so the name does not refuse.
        self.assertEqual(self.published().retire_plan("one", expected_head=head).reasons, [])

    def test_an_ignored_or_untracked_credential_name_outside_the_named_paths_refuses(self):
        self.venv_worktree()
        guard = self.integrated_guard()
        (self.wt / ".gitignore").write_text(".venv/\n*.key\n", encoding="utf-8")
        self.git(self.wt, "commit", "-q", "-am", "ignore keys")
        head = self.git(self.wt, "rev-parse", "HEAD")
        self.git(self.main, "merge", "-q", "--ff-only", "feature")
        (self.wt / "server.key").write_text("synthetic placeholder\n", encoding="utf-8")
        self.assert_refused_alike(guard, [".venv/"], head)
        (self.wt / "server.key").unlink()
        (self.wt / "server.pem").write_text("synthetic placeholder\n", encoding="utf-8")
        # Naming an untracked file does not hide it from the rule.
        self.assert_refused_alike(guard, [".venv/", "server.pem"], head)


class CommandLineOptionTests(OptionsCase):
    def run_cli(self, *argv):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {cli.TOKEN_VARIABLE: ""}), redirect_stdout(out):
            status = cli.main(["--repo", str(self.main), *argv], **base.SEAMS)
        return status, json.loads(out.getvalue())

    def test_the_options_reach_the_engine_and_the_answer_counts_the_files(self):
        head = self.prepared()
        self.git(self.main, "merge", "-q", "--ff-only", "feature")
        options = ["--integrated-into", "refs/heads/main", "--expected-head", head,
                   "--regenerable", ".cache/", "--regenerable", "x.log"]
        status, plan = self.run_cli("retire-plan", "one", *options)
        self.assertEqual((status, plan["code"]), (0, "RETIRE_ALLOWED"), plan)
        status, answer = self.run_cli("retire-execute", "one", *options, "--digest", plan["digest"],
                                      "--backup-to", str(self.tmp / "bk"), "--remove-seconds", "300")
        self.assertEqual((status, answer["code"], answer["ignored_removed"]), (0, "RETIRED", 3), answer)
        self.assertFalse(self.wt.exists())


if __name__ == "__main__":
    unittest.main()
