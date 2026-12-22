"""#2793: the D6 lifecycle script makes worktrees of a registered project.

The project is registered in a temporary home and its repository is a
made-up local Git repository. TreeGuard runs for real, from llmtool's own
checkout; no environment step may start.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import d6_worktree_lifecycle as lifecycle  # noqa: E402
from llmtool import worker_dispatch  # noqa: E402
from test_trust import TrustFixture  # noqa: E402

PROJECT_ORIGIN = "https://github.com/example/alpha.git"
OTHER_ORIGIN = "https://github.com/example/other.git"
# Run when a TreeGuard copy inside the project's repository is imported.
DECOY = "import pathlib\npathlib.Path({!r}).touch()\n"
# The real reader of llmtool's own trust file; setUp replaces it.
READ_OWN_TRUST = lifecycle._load_trust


def _git(cwd, *args):
    return subprocess.run(["/usr/bin/git", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


class ProjectWorktreeTests(TrustFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        if self.allow_root:
            self.skipTest("the D6 lifecycle refuses to run as root")
        self.base = self.home.parent
        self.repo = self.base / "alpha"
        self.repo.mkdir(mode=0o700)
        _git(self.repo, "init", "-q", "-b", "main")
        _git(self.repo, "config", "user.name", "D6 test")
        _git(self.repo, "config", "user.email", "d6@example.invalid")
        _git(self.repo, "remote", "add", "origin", PROJECT_ORIGIN)
        (self.repo / "README.md").write_text("project\n", encoding="utf-8")
        _git(self.repo, "add", "README.md")
        _git(self.repo, "commit", "-q", "-m", "base")
        self.head = _git(self.repo, "rev-parse", "HEAD")
        work = self.base / "alpha-work"
        work.mkdir(mode=0o700)
        self.project_tasks = work / "tasks"
        self.project_tasks.mkdir(mode=0o700)
        self.registered = {}
        self.register("alpha", "example/alpha", [PROJECT_ORIGIN])
        own = {"canonical_root": str(self.canonical), "workspace_root": str(self.workspace),
               "tasks_root": str(self.tasks), "slug": "example/project",
               "origins": frozenset(self.data["repository"]["allowed_origins"]),
               "sha256": "a" * 64, "binding_sha256": "b" * 64}
        # The temporary directory may lie inside llmtool's own checkout (as on
        # the remote test host), where the project would rightly be refused as
        # llmtool's own repository; stand in a separate checkout root. The
        # refusal for a project inside the checkout is pinned below.
        self.checkout = self.base / "llmtool-checkout"
        self.checkout.mkdir(mode=0o700)
        for patcher in (
                patch.object(lifecycle, "OWN_CHECKOUT_ROOT", self.checkout),
                patch.object(lifecycle, "_load_trust", side_effect=lambda: own),
                patch.object(lifecycle.pwd, "getpwuid",
                             return_value=SimpleNamespace(pw_dir=str(self.home))),
                patch.dict(os.environ, {"HOME": str(self.home)}),
                patch.object(lifecycle, "_live_pids", return_value=[])):
            patcher.start()
            self.addCleanup(patcher.stop)
        os.environ.pop("XDG_CONFIG_HOME", None)
        os.environ.pop("XDG_STATE_HOME", None)
        os.environ.pop("LLMTOOL_D6_TESTING", None)
        os.environ.pop("LLMTOOL_PROJECT", None)

    def register(self, key, slug, origins):
        document = dict(
            self.data, project_id=key, canonical_root=str(self.repo),
            workspace_root=str(self.project_tasks.parent),
            tasks_root=str(self.project_tasks),
            repository={"slug": slug, "allowed_origins": origins},
            repository_identity={"host": "github.com", "repository_id": 12},
            root_identity={name: {"device": 1, "inode": 2}
                           for name in ("canonical_root", "git_dir")},
            target_branch="main", github_identity={"login": "example", "user_id": 3},
            permissions={name: False for name in (
                "worktree_write", "branch_push", "pull_request_write",
                "issue_write", "merge")},
            checks=[], ci_trust=None)
        folder = self.trust_dir / "projects" / key
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        (self.trust_dir / "projects").chmod(0o700)
        raw = json.dumps(document).encode()
        (folder / "trust.json").write_bytes(raw)
        (folder / "trust.json").chmod(0o600)
        self.registered[key] = {"trust_sha256": hashlib.sha256(raw).hexdigest()}
        registry = self.trust_dir / "registry.json"
        registry.write_text(json.dumps(dict(schema_version=1, projects=self.registered,
                                            legacy_migration=None)), encoding="utf-8")
        registry.chmod(0o600)

    def main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = lifecycle._main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def create_argv(self, task_id, project="alpha"):
        return ("--project", project, "--task-id", task_id,
                "--agent-id", "codex-developer-test", "--session-ref", "live test session",
                "--lease-ref", "live test lease", "--branch", "test/" + task_id,
                "--base-sha", self.head)

    def create(self, task_id):
        """Create through the script; return the TreeGuard subprocess calls."""
        real_run = subprocess.run
        calls = []

        def run(argv, *args, **kwargs):
            if isinstance(argv, list) and argv[2:4] == ["-m", "treeguard"]:
                calls.append(kwargs)
            return real_run(argv, *args, **kwargs)

        with patch.object(lifecycle.subprocess, "run", side_effect=run), \
                patch.object(lifecycle, "_bootstrap") as bootstrap, \
                patch.object(lifecycle, "_trusted_dispatcher_git") as dispatcher:
            code, out, err = self.main(*self.create_argv(task_id))
        self.assertEqual((code, err), (0, ""))
        self.assertIn("D6_PROJECT_WORKTREE_READY task_id=" + task_id + " project=alpha", out)
        bootstrap.assert_not_called()
        dispatcher.assert_not_called()
        return calls

    def record(self, task_id):
        path = self.repo / ".git" / "llmtool-worktrees" / (task_id + ".json")
        return json.loads(path.read_text(encoding="utf-8"))

    def worktree_files(self, root):
        return sorted(str(path.relative_to(root)) for path in root.rglob("*")
                      if ".git" not in path.relative_to(root).parts)

    def test_create_locks_registers_and_uses_only_llmtool_treeguard(self):
        self.assertFalse((self.repo / "tools").exists())
        for task_id, decoys in (("project-plain", False), ("project-decoy", True)):
            with self.subTest(decoys=decoys):
                if decoys:
                    for package in (self.repo / "tools" / "treeguard" / "treeguard",
                                    self.repo / "treeguard"):
                        package.mkdir(parents=True)
                        (package / "__init__.py").write_text("", encoding="utf-8")
                        (package / "__main__.py").write_text(
                            DECOY.format(str(self.base / "decoy-ran")), encoding="utf-8")
                calls = self.create(task_id)
                own = str(lifecycle.OWN_TREEGUARD_ROOT)
                self.assertEqual([(call["cwd"], call["env"]["PYTHONPATH"]) for call in calls],
                                 [(own, own)])
                self.assertFalse((self.base / "decoy-ran").exists())
                self.assertTrue((self.repo / ".git" / "treeguard" / (task_id + ".json")).is_file())
                root = self.project_tasks / task_id
                self.assertIn("locked", lifecycle._worktree_listing(self.repo, root))
                self.assertEqual(self.worktree_files(root), ["README.md"])
                self.assertEqual(_git(root, "status", "--porcelain", "--ignored"), "")
                record = self.record(task_id)
                self.assertEqual(record["project_id"], "alpha")
                self.assertEqual(record[lifecycle.PROJECT_ENVIRONMENT_FIELD],
                                 lifecycle.PROJECT_NO_ENVIRONMENT)
                self.assertNotIn("PASS", record[lifecycle.PROJECT_ENVIRONMENT_FIELD])
                self.assertNotIn("env2_pass_marker", record)
                self.assertEqual((record["state"], record["lock_state"], record["root_realpath"],
                                  record["retention_paths"], record["trust_sha256"]),
                                 ("ACTIVE", "LOCKED", str(root), [],
                                  self.registered["alpha"]["trust_sha256"]))

    def test_refusals_come_before_anything_is_created(self):
        other = self.base / "other"
        other.mkdir(mode=0o700)
        _git(other, "init", "-q", "-b", "main")
        _git(other, "remote", "add", "origin", PROJECT_ORIGIN)
        self.register("own", "example/project",
                      list(self.data["repository"]["allowed_origins"][:1]))
        cases = (
            ("unregistered", self.create_argv("refused", "missing"), None,
             "PROJECT_NOT_REGISTERED", self.checkout),
            ("root differs", self.create_argv("refused") + ("--repo-root", str(other)),
             None, "D6_REPOSITORY_INVALID", self.checkout),
            ("origin differs", self.create_argv("refused"),
             ("set-url", "--push", "origin", OTHER_ORIGIN), "D6_ORIGIN_INVALID",
             self.checkout),
            ("own repository", self.create_argv("refused", "own"), None,
             lifecycle.D6_PROJECT_IS_OWN_REPOSITORY, self.checkout),
            ("inside own checkout", self.create_argv("refused"), None,
             lifecycle.D6_PROJECT_IS_OWN_REPOSITORY, self.base),
            ("environment step", ("--project", "alpha", "--resume-task-id", "refused",
                                  "--resume-root", str(self.project_tasks / "refused")),
             None, "ENV_BOOTSTRAP_EXTERNAL_UNSUPPORTED", self.checkout),
        )
        for label, argv, remote_change, code, checkout in cases:
            with self.subTest(refusal=label):
                if remote_change:
                    _git(self.repo, "remote", *remote_change)
                with patch.object(lifecycle, "OWN_CHECKOUT_ROOT", checkout), \
                        patch.object(lifecycle, "_treeguard_run") as treeguard, \
                        patch.object(lifecycle, "_bootstrap") as bootstrap, \
                        patch.object(lifecycle, "_trusted_dispatcher_git") as dispatcher:
                    result = self.main(*argv)
                self.assertEqual(result, (1, "", "STOP: D6 lifecycle rejected (" + code + ")\n"))
                for mock in (treeguard, bootstrap, dispatcher):
                    mock.assert_not_called()
                self.assertEqual(list(self.project_tasks.iterdir()), [])
                self.assertFalse((self.repo / ".git" / "llmtool-worktrees").exists())
                self.assertEqual(_git(self.repo, "branch", "--list", "test/*"), "")
                if remote_change:
                    _git(self.repo, "remote", "set-url", "--delete", "--push", "origin",
                         OTHER_ORIGIN)

    def test_retire_removes_an_unused_project_worktree(self):
        self.create("project-retire")
        root = self.project_tasks / "project-retire"
        # The made-up repository's main is what origin/main would show.
        _git(self.repo, "update-ref", "refs/remotes/origin/main", self.head)
        code, out, err = self.main("--project", "alpha", "--retire-task-id", "project-retire",
                                   "--execute-approved-retire")
        self.assertEqual((code, err), (0, ""), out)
        result = json.loads(out)
        self.assertEqual((result["result"], result["registry_updated"]), ("REMOVED", True))
        self.assertFalse(root.exists())
        self.assertIsNone(lifecycle._worktree_listing(self.repo, root))
        record = self.record("project-retire")
        self.assertEqual((record["state"], record["lock_state"]), ("REMOVED", "UNLOCKED"))

    def test_retire_discard_approval_uses_project_repository(self):
        self.create("project-discard")
        root = self.project_tasks / "project-discard"
        (root / "notes.txt").write_text("unpublished\n", encoding="utf-8")
        _git(root, "add", "notes.txt")
        _git(root, "commit", "-q", "-m", "unpublished")

        backup_root = self.base / "backups"
        backup_root.mkdir(mode=0o700)
        bundle = backup_root / "project-discard.bundle"
        _git(self.repo, "bundle", "create", str(bundle), "test/project-discard")
        bundle.chmod(0o600)
        digest = hashlib.sha256(bundle.read_bytes()).hexdigest()

        own_url = "https://github.com/example/project/issues/1#issuecomment-1"
        llmtool_url = (
            "https://github.com/davidcatcat/davidcattoolsproject/issues/1"
            "#issuecomment-1"
        )
        project_url = "https://github.com/example/alpha/issues/1#issuecomment-1"

        with patch.object(lifecycle, "BACKUP_ROOT", backup_root):
            for bad_url in (own_url, llmtool_url):
                with self.subTest(bad_url=bad_url):
                    result = self.main(
                        "--project", "alpha",
                        "--retire-task-id", "project-discard",
                        "--owner-approved-discard",
                        f"project-discard={bad_url},{bundle},{digest}",
                    )
                    self.assertEqual(
                        result,
                        (1, "", "STOP: D6 lifecycle rejected (D6_TASK_INPUT_INVALID)\n"),
                    )

            code, out, err = self.main(
                "--project", "alpha",
                "--retire-task-id", "project-discard",
                "--owner-approved-discard",
                f"project-discard={project_url},{bundle},{digest}",
            )
        self.assertEqual(err, "")
        self.assertEqual(code, 1)
        payload = json.loads(out)
        self.assertEqual(payload["publication"], "owner_approved_discard")
        self.assertEqual(self.record("project-discard")["state"], "ACTIVE")

    def test_no_git_command_starts_a_filter_named_by_the_project(self):
        """F1: create and retire refuse a filter in the project's settings before
        any Git command could start it; a control status shows it would run."""
        mark = self.base / "filter-ran"
        script = self.repo / "mark.sh"
        script.write_text("touch '{}'\ncat\n".format(mark), encoding="utf-8")
        command = "sh '{}'".format(script)
        stop = "STOP: D6 lifecycle rejected (" + lifecycle.D6_PROJECT_GIT_PROGRAM + ")\n"

        _git(self.repo, "config", "filter.mark.clean", command)
        with patch.object(lifecycle, "_treeguard_run") as treeguard, \
                patch.object(lifecycle, "_bootstrap") as bootstrap:
            self.assertEqual(self.main(*self.create_argv("project-filter")), (1, "", stop))
        treeguard.assert_not_called()
        bootstrap.assert_not_called()
        self.assertEqual(list(self.project_tasks.iterdir()), [])
        self.assertFalse((self.repo / ".git" / "llmtool-worktrees").exists())
        _git(self.repo, "config", "--unset", "filter.mark.clean")

        self.create("project-filter")
        root = self.project_tasks / "project-filter"
        _git(self.repo, "update-ref", "refs/remotes/origin/main", self.head)
        (root / ".gitattributes").write_text("README.md filter=mark\n", encoding="utf-8")
        # Same size, so Git must read the file through the filter to compare it.
        (root / "README.md").write_text("PROJECT\n", encoding="utf-8")
        retire = ("--project", "alpha", "--retire-task-id", "project-filter")

        # The repository's own settings: the whole retire step refuses.
        _git(self.repo, "config", "filter.mark.clean", command)
        self.assertEqual(self.main(*retire), (1, "", stop))
        _git(self.repo, "config", "--unset", "filter.mark.clean")
        # The worktree's own settings: that task is refused in its plan.
        _git(root, "config", "extensions.worktreeConfig", "true")
        _git(root, "config", "--worktree", "filter.mark.clean", command)
        code, out, err = self.main(*retire)
        self.assertEqual((code, err), (1, ""))
        self.assertEqual(json.loads(out)["reasons"], [lifecycle.D6_PROJECT_GIT_PROGRAM])
        self.assertFalse(mark.exists())
        self.assertTrue(root.is_dir())
        self.assertEqual(self.record("project-filter")["state"], "ACTIVE")
        # Control: the status the plan would have run does start the filter.
        lifecycle._task_git(root, "status", "--porcelain=v1", "-z", "--untracked-files=no")
        self.assertTrue(mark.exists())

    def use_real_own_trust(self):
        """Read llmtool's own trust file from the temporary home, which has none."""
        patcher = patch.object(lifecycle, "_load_trust", READ_OWN_TRUST)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.assertFalse((self.trust_dir / "trust.json").exists())

    @contextlib.contextmanager
    def installed_copy(self):
        """worker_dispatch's own rule finds the running llmtool installed: its
        package folder lies directly under the interpreter's purelib."""
        packages = Path(worker_dispatch.__file__).resolve().parents[1]
        with patch.object(worker_dispatch, "sysconfig",
                          SimpleNamespace(get_path=lambda _name: str(packages))), \
                patch.object(lifecycle, "__file__",
                             str(packages / "scripts" / "d6_worktree_lifecycle.py")):
            yield

    def assert_refused(self, code, *argv):
        with patch.object(lifecycle, "_treeguard_run") as treeguard:
            result = self.main(*argv)
        self.assertEqual(result, (1, "", "STOP: D6 lifecycle rejected (" + code + ")\n"))
        treeguard.assert_not_called()
        self.assertEqual(list(self.project_tasks.iterdir()), [])
        self.assertFalse((self.repo / ".git" / "llmtool-worktrees").exists())

    def test_installed_copy_without_own_trust_file_runs_every_project_mode(self):
        self.use_real_own_trust()
        task_id = "project-installed"
        root = self.project_tasks / task_id
        _git(self.repo, "update-ref", "refs/remotes/origin/main", self.head)
        with self.installed_copy():
            self.create(task_id)
            self.assertTrue(root.is_dir())
            for argv in (("--bind-native-session-task-id", task_id,
                          "--native-session-id", "ses_ProjectRun1"),
                         ("--record-result-task-id", task_id),
                         ("--retire-task-id", task_id, "--execute-approved-retire")):
                with self.subTest(mode=argv[0]):
                    code, out, err = self.main("--project", "alpha", *argv)
                    self.assertEqual((code, err), (0, ""), out)
        self.assertFalse(root.exists())
        record = self.record(task_id)
        self.assertEqual((record["state"], record["native_session_id"]),
                         ("REMOVED", "ses_ProjectRun1"))

    def test_installed_copy_refusals(self):
        self.use_real_own_trust()
        argv = self.create_argv("refused")
        with self.installed_copy():
            with self.subTest(refusal="project inside the running llmtool's folder"), \
                    patch.object(lifecycle, "OWN_CHECKOUT_ROOT", self.base):
                self.assert_refused(lifecycle.D6_PROJECT_IS_OWN_REPOSITORY, *argv)
            with self.subTest(refusal="no project named"):
                self.assert_refused("TRUST_MISSING", *argv[2:])
            with self.subTest(refusal="caller saw a trust file that is gone"):
                self.assert_refused("TRUST_CHANGED_DURING_RUN", *argv,
                                    "--trust-sha256", "a" * 64)
            for label, written, code in (
                    ("malformed", {"raw": b"{"}, "TRUST_MALFORMED"),
                    ("unsafe", {"mode": 0o644}, "TRUST_FILE_NOT_PRIVATE")):
                with self.subTest(refusal=label):
                    self._write(**written)
                    self.assert_refused(code, *argv)

    def test_source_checkout_without_own_trust_file_refuses(self):
        self.use_real_own_trust()
        argv = self.create_argv("refused")
        with self.subTest(layout="source checkout"):
            self.assert_refused("TRUST_MISSING", *argv)
        with self.subTest(layout="undecidable"), self.installed_copy(), \
                patch.object(worker_dispatch.sysconfig, "get_path", side_effect=OSError):
            self.assert_refused("TRUST_MISSING", *argv)
        # The checkout's script may import an llmtool installed elsewhere.
        installed = self.base / "site-packages" / "llmtool"
        installed.mkdir(parents=True)
        (installed / "worker_dispatch.py").touch()
        with self.subTest(layout="source checkout beside an installed llmtool"), \
                patch.object(worker_dispatch, "__file__",
                             str(installed / "worker_dispatch.py")), \
                patch.object(worker_dispatch, "sysconfig",
                             SimpleNamespace(get_path=lambda _name: str(installed.parent))):
            self.assertTrue(worker_dispatch._installed_layout())
            self.assert_refused("TRUST_MISSING", *argv)


if __name__ == "__main__":
    unittest.main()
