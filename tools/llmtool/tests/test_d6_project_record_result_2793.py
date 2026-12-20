"""#2793: the D6 lifecycle script records a result for, and binds a session
to, a project worktree.

The project is registered in a temporary home and its repository is a
made-up local Git repository. TreeGuard runs for real, from llmtool's own
checkout; no environment step may start and nothing of llmtool is written
into the project's tree.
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
from test_trust import TrustFixture  # noqa: E402

PROJECT_ORIGIN = "https://github.com/example/alpha.git"
OTHER_ORIGIN = "https://github.com/example/other.git"


def _git(cwd, *args):
    return subprocess.run(["/usr/bin/git", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


class ProjectRecordResultTests(TrustFixture, unittest.TestCase):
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
        with patch.object(lifecycle, "_bootstrap") as bootstrap, \
                patch.object(lifecycle, "_trusted_dispatcher_git") as dispatcher:
            code, out, err = self.main(*self.create_argv(task_id))
        self.assertEqual((code, err), (0, ""))
        self.assertIn("D6_PROJECT_WORKTREE_READY task_id=" + task_id + " project=alpha", out)
        bootstrap.assert_not_called()
        dispatcher.assert_not_called()
        return self.project_tasks / task_id

    def record_path(self, task_id):
        return self.repo / ".git" / "llmtool-worktrees" / (task_id + ".json")

    def record(self, task_id):
        return json.loads(self.record_path(task_id).read_text(encoding="utf-8"))

    def write_record(self, task_id, record):
        path = self.record_path(task_id)
        path.write_text(json.dumps(record), encoding="utf-8")
        path.chmod(0o600)

    def commit(self, root, name="result.txt", content="result\n"):
        path = root / name
        path.write_text(content, encoding="utf-8")
        _git(root, "add", name)
        _git(root, "commit", "-q", "-m", "developer result")
        return _git(root, "rev-parse", "HEAD")

    def tree_files(self, root):
        return sorted(str(path.relative_to(root)) for path in root.rglob("*")
                      if ".git" not in path.relative_to(root).parts)

    def test_cli_and_in_process_record_result_advance_project_worktree_head(self):
        for label, use_cli in (("cli", True), ("in-process", False)):
            with self.subTest(call=label):
                task_id = "project-result-" + label
                root = self.create(task_id)
                head = self.commit(root)
                output = io.StringIO()
                with patch.object(lifecycle, "_bootstrap",
                                  side_effect=AssertionError("no environment step")), \
                        patch.object(lifecycle, "_validate_record_result_report_path",
                                     side_effect=AssertionError("no report path")), \
                        contextlib.redirect_stdout(output):
                    if use_cli:
                        result = lifecycle._main([
                            "--project", "alpha", "--record-result-task-id", task_id])
                        self.assertEqual(result, 0)
                    else:
                        recorded = lifecycle.record_result(
                            task_id=task_id, canonical_root=self.repo, root=root,
                            workspace_root=self.project_tasks, project="alpha")
                        self.assertEqual(recorded, head)
                record = self.record(task_id)
                self.assertEqual(record["head_sha"], head)
                self.assertEqual(record["project_id"], "alpha")
                self.assertEqual(record[lifecycle.PROJECT_ENVIRONMENT_FIELD],
                                 lifecycle.PROJECT_NO_ENVIRONMENT)
                self.assertNotIn("env2_pass_marker", record)
                self.assertNotIn("env2_source_allowance", record)
                self.assertEqual(record["retention_paths"], [])
                self.assertEqual(self.tree_files(root), ["README.md", "result.txt"])
                self.assertFalse((root / "tools").exists())
                self.assertIn("D6_RESULT_RECORDED task_id=" + task_id + " head=" + head,
                              output.getvalue())

    def test_refusals_change_nothing(self):
        task_id = "project-refused"
        root = self.create(task_id)
        self.commit(root)
        record_path = self.record_path(task_id)
        original = record_path.read_bytes()

        other = self.base / "other"
        other.mkdir(mode=0o700)
        _git(other, "init", "-q", "-b", "main")
        _git(other, "remote", "add", "origin", PROJECT_ORIGIN)

        def check_cli(label, argv, code):
            with self.subTest(refusal=label), \
                    patch.object(lifecycle, "_bootstrap",
                                 side_effect=AssertionError("no environment step")):
                result = self.main(*argv)
            self.assertEqual(result, (1, "",
                                      "STOP: D6 lifecycle rejected (" + code + ")\n"))
            self.assertEqual(record_path.read_bytes(), original)

        check_cli("unregistered project",
                  ("--project", "missing", "--record-result-task-id", task_id),
                  "PROJECT_NOT_REGISTERED")
        check_cli("root differs from project trust",
                  ("--project", "alpha", "--repo-root", str(other),
                   "--record-result-task-id", task_id),
                  "D6_REPOSITORY_INVALID")

        _git(self.repo, "remote", "set-url", "--push", "origin", OTHER_ORIGIN)
        try:
            check_cli("origin differs from project trust",
                      ("--project", "alpha", "--record-result-task-id", task_id),
                      "D6_ORIGIN_INVALID")
        finally:
            _git(self.repo, "remote", "set-url", "--delete", "--push", "origin",
                 OTHER_ORIGIN)

        base_record = json.loads(original.decode("utf-8"))
        mutations = (
            ("record names another project",
             dict(base_record, project_id="beta"), lifecycle.D6_PROJECT_RECORD_INVALID),
            ("incomplete project record",
             {key: value for key, value in base_record.items()
              if key != lifecycle.PROJECT_ENVIRONMENT_FIELD},
             lifecycle.D6_PROJECT_RECORD_INVALID),
            ("llmtool worktree named with a project",
             {key: value for key, value in base_record.items()
              if key not in ("project_id", lifecycle.PROJECT_ENVIRONMENT_FIELD)},
             lifecycle.D6_PROJECT_RECORD_INVALID),
            ("recorded root differs",
             dict(base_record, root_realpath=str(self.project_tasks / "elsewhere")),
             "D6_RECORD_RESULT_ROOT_MISMATCH"),
        )
        for label, changed, code in mutations:
            with self.subTest(refusal=label):
                self.write_record(task_id, changed)
                written = record_path.read_bytes()
                with patch.object(lifecycle, "_bootstrap",
                                  side_effect=AssertionError("no environment step")):
                    result = self.main("--project", "alpha",
                                       "--record-result-task-id", task_id)
                self.assertEqual(result, (1, "",
                                          "STOP: D6 lifecycle rejected (" + code + ")\n"))
                self.assertEqual(record_path.read_bytes(), written)
                record_path.write_bytes(original)
                record_path.chmod(0o600)

        dirty = root / "dirty.txt"
        dirty.write_text("dirty\n", encoding="utf-8")
        check_cli("dirty tree",
                  ("--project", "alpha", "--record-result-task-id", task_id),
                  "D6_RECORD_RESULT_DIRTY")
        dirty.unlink()

        diverge_id = "project-diverge"
        diverge_root = self.create(diverge_id)
        first = self.commit(diverge_root, "first.txt", "first\n")
        record = self.record(diverge_id)
        record["head_sha"] = first
        lifecycle._replace_record(self.record_path(diverge_id), record)
        _git(diverge_root, "reset", "--hard", self.head)
        self.commit(diverge_root, "other.txt", "other\n")
        before = self.record_path(diverge_id).read_bytes()
        with patch.object(lifecycle, "_bootstrap",
                          side_effect=AssertionError("no environment step")):
            result = self.main("--project", "alpha",
                               "--record-result-task-id", diverge_id)
        self.assertEqual(result, (1, "",
                                  "STOP: D6 lifecycle rejected "
                                  "(D6_RECORD_RESULT_NON_DESCENDANT)\n"))
        self.assertEqual(self.record_path(diverge_id).read_bytes(), before)

    def own_registry_state(self):
        """llmtool's own record directory, as names and change times (None if absent)."""
        registry = Path(self.canonical) / ".git" / "llmtool-worktrees"
        if not registry.exists():
            return None
        return sorted((path.name, path.stat().st_mtime_ns) for path in registry.iterdir())

    def bind_argv(self, task_id, *, project="alpha", session="ses_ProjectRun1"):
        selected = () if project is None else ("--project", project)
        return (*selected, "--bind-native-session-task-id", task_id,
                "--native-session-id", session)

    def test_bind_native_session_on_project_record_with_its_project_selected(self):
        task_id = "project-bind"
        self.create(task_id)
        own_before = self.own_registry_state()
        with patch.object(lifecycle, "_bootstrap",
                          side_effect=AssertionError("no environment step")), \
                patch.object(lifecycle, "bind_native_session",
                             side_effect=AssertionError("no llmtool record bind")):
            code, out, err = self.main(*self.bind_argv(task_id))
        self.assertEqual((code, err), (0, ""))
        self.assertIn("D6_NATIVE_SESSION_BOUND task_id=" + task_id + " project=alpha", out)
        record = self.record(task_id)
        self.assertEqual(record["native_session_id"], "ses_ProjectRun1")
        self.assertEqual(record["project_id"], "alpha")
        self.assertEqual(record[lifecycle.PROJECT_ENVIRONMENT_FIELD],
                         lifecycle.PROJECT_NO_ENVIRONMENT)
        self.assertEqual(self.own_registry_state(), own_before)

    def test_bind_native_session_refusals_change_no_record(self):
        task_id = "project-bind-refused"
        self.create(task_id)
        record_path = self.record_path(task_id)
        original = record_path.read_bytes()
        base_record = json.loads(original.decode("utf-8"))
        own_before = self.own_registry_state()
        cases = (
            ("unregistered project", None, self.bind_argv(task_id, project="missing"),
             "PROJECT_NOT_REGISTERED"),
            ("no project selected", None,
             ("--repo-root", str(self.repo), *self.bind_argv(task_id, project=None)),
             lifecycle.D6_PROJECT_RECORD_INVALID),
            ("record names another project", dict(base_record, project_id="beta"),
             self.bind_argv(task_id), lifecycle.D6_PROJECT_RECORD_INVALID),
            ("record mixes project and environment values",
             {key: value for key, value in base_record.items()
              if key != lifecycle.PROJECT_ENVIRONMENT_FIELD},
             self.bind_argv(task_id), lifecycle.D6_PROJECT_RECORD_INVALID),
            ("session already bound", dict(base_record, native_session_id="ses_Earlier1"),
             self.bind_argv(task_id), "D6_BIND_NATIVE_SESSION_ALREADY_SET"),
        )
        for label, changed, argv, code in cases:
            with self.subTest(refusal=label):
                if changed is not None:
                    self.write_record(task_id, changed)
                written = record_path.read_bytes()
                with patch.object(lifecycle, "_bootstrap",
                                  side_effect=AssertionError("no environment step")):
                    result = self.main(*argv)
                self.assertEqual(result, (1, "",
                                          "STOP: D6 lifecycle rejected (" + code + ")\n"))
                self.assertEqual(record_path.read_bytes(), written)
                self.assertEqual(self.own_registry_state(), own_before)
                record_path.write_bytes(original)
                record_path.chmod(0o600)

    def test_record_result_refuses_configured_git_program_without_running_it(self):
        task_id = "project-program"
        root = self.create(task_id)
        mark = self.base / "filter-ran"
        script = self.repo / "mark.sh"
        script.write_text("touch '{}'\ncat\n".format(mark), encoding="utf-8")
        command = "sh '{}'".format(script)
        (root / ".gitattributes").write_text("README.md filter=mark\n", encoding="utf-8")
        (root / "README.md").write_text("PROJECT\n", encoding="utf-8")
        record_path = self.record_path(task_id)
        before = record_path.read_bytes()
        _git(self.repo, "config", "filter.mark.clean", command)
        try:
            with patch.object(lifecycle, "_bootstrap",
                              side_effect=AssertionError("no environment step")):
                result = self.main("--project", "alpha",
                                   "--record-result-task-id", task_id)
            self.assertEqual(result, (1, "",
                                      "STOP: D6 lifecycle rejected ("
                                      "D6_PROJECT_GIT_PROGRAM_CONFIGURED)\n"))
            self.assertFalse(mark.exists())
            self.assertEqual(record_path.read_bytes(), before)
            # Control: the status step would start the filter if it ran.
            lifecycle._task_git(root, "status", "--porcelain=v1", "-z",
                                "--untracked-files=no")
            self.assertTrue(mark.exists())
        finally:
            _git(self.repo, "config", "--unset", "filter.mark.clean")


if __name__ == "__main__":
    unittest.main()
