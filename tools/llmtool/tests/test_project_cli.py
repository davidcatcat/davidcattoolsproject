"""Tests for the offline ``llmtool project`` commands.

Every test uses a temporary HOME only; no test reads the real home, prompts,
uses the network or needs Git.  All fixture values are synthetic.
"""

import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import site
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from llmtool import (cli, project_atomic_write, project_cli,
                     project_register_commit, project_register_plan,
                     project_settings_update, project_unregister)
from llmtool.project_active_selection import load_selected
from llmtool.task_store import TaskStore, default_root, new_id
from llmtool.trust import PROJECT_ENV, TrustError
from test_store_scan_one_pass_3353 import _record as _task_record
from test_trust import TrustFixture

ENTRYPOINT = Path(__file__).resolve().parents[1] / "llmtool.py"
DIGEST = "a" * 64


def _trust(project_id, slug, target_branch):
    return {
        "schema_version": 1,
        "project_id": project_id,
        "repository_identity": {"host": "github.com", "repository_id": 1},
        "root_identity": {
            "canonical_root": {"device": 1, "inode": 1},
            "git_dir": {"device": 1, "inode": 2},
        },
        "canonical_root": "/synthetic/%s/canonical" % project_id,
        "workspace_root": "/synthetic/%s/workspace" % project_id,
        "tasks_root": "/synthetic/%s/workspace/tasks" % project_id,
        "repository": {
            "slug": slug,
            "allowed_origins": ["https://github.com/%s.git" % slug],
        },
        "target_branch": target_branch,
        "github_identity": {"login": "synthetic-user", "user_id": 1},
        "permissions": {
            "worktree_write": False,
            "branch_push": False,
            "pull_request_write": False,
            "issue_write": False,
            "merge": False,
        },
        "ci_trust": None,
        "checks": [],
        "tools": {"git": None, "gh_path": None, "lsof": None},
    }


def _raw(document):
    return json.dumps(document, sort_keys=True).encode("utf-8")


def _entry(raw):
    return {"trust_sha256": hashlib.sha256(raw).hexdigest()}


def _registry(projects, legacy=None):
    return {
        "schema_version": 1,
        "projects": projects,
        "legacy_migration": legacy,
    }


def _snapshot(root):
    found = {}
    for path in sorted(root.rglob("*")):
        info = path.lstat()
        relative = str(path.relative_to(root))
        if stat.S_ISLNK(info.st_mode):
            found[relative] = ("link", os.readlink(path))
        elif stat.S_ISDIR(info.st_mode):
            found[relative] = ("dir", stat.S_IMODE(info.st_mode))
        else:
            found[relative] = ("file", stat.S_IMODE(info.st_mode),
                               path.read_bytes())
    return found


class ProjectListCLITests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.mkdtemp(prefix="llmtool-project-cli-")
        self.addCleanup(shutil.rmtree, self._temp, True)
        # Resolve the macOS /var -> /private/var symlink: the readers refuse
        # every symlink on their ancestor walk.
        self.home = Path(self._temp).resolve()
        self.root = self.home / ".config" / "llmtool"
        self.env = {
            "PYTHONUSERBASE": site.getuserbase(),
            "HOME": str(self.home),
            "PATH": os.environ.get("PATH", ""),
            "PYTHONIOENCODING": "utf-8",
            "PYTHONDONTWRITEBYTECODE": "1",
        }

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(ENTRYPOINT), *args],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, cwd=str(self.home), env=self.env,
            timeout=20, check=False,
        )

    def make_root(self):
        self.root.mkdir(parents=True, exist_ok=True)
        self.root.parent.chmod(0o755)
        self.root.chmod(0o700)
        return self.root

    def make_projects(self):
        projects = self.make_root() / "projects"
        projects.mkdir(exist_ok=True)
        projects.chmod(0o700)
        return projects

    def write_registry(self, document):
        path = self.make_root() / "registry.json"
        path.write_bytes(document)
        path.chmod(0o600)
        return path

    def write_trust(self, key, raw):
        project = self.make_projects() / key
        project.mkdir(exist_ok=True)
        project.chmod(0o700)
        path = project / "trust.json"
        path.write_bytes(raw)
        path.chmod(0o600)
        return path

    def test_no_registry_and_no_projects_directory_lists_empty(self):
        result = self.run_cli("project", "list")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, b"")
        self.assertEqual(result.stderr, b"llmtool: no project is registered\n")

        result = self.run_cli("project", "list", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, b"")
        self.assertEqual(
            json.loads(result.stdout),
            {"schema_version": 1, "projects": []},
        )

    def test_no_registry_and_empty_projects_directory_lists_empty(self):
        self.make_projects()
        result = self.run_cli("project", "list", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count(b"project_id"), 0)
        self.assertEqual(
            json.loads(result.stdout),
            {"schema_version": 1, "projects": []},
        )

    def test_no_registry_and_non_empty_projects_directory_refuses(self):
        project = self.make_projects() / "demo"
        project.mkdir()
        project.chmod(0o700)
        result = self.run_cli("project", "list")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, b"")
        self.assertEqual(result.stderr, b"llmtool: PROJECT_REGISTRY_MISSING\n")

    def test_symlinked_projects_directory_is_refused(self):
        self.make_root()
        real = self.home / "real-projects"
        real.mkdir()
        real.chmod(0o700)
        (self.root / "projects").symlink_to(real, target_is_directory=True)
        result = self.run_cli("project", "list")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, b"")
        self.assertEqual(result.stderr, b"llmtool: TRUST_ANCESTOR_INVALID\n")

    def test_bad_rows_keep_their_codes_and_other_rows_still_list(self):
        alpha_raw = _raw(_trust("alpha", "example/alpha", "main"))
        malformed = b"{"
        delta_raw = _raw(_trust("delta", "example/delta", "main"))
        registry = _registry({
            "alpha": _entry(alpha_raw),
            "beta": _entry(b"missing trust bytes"),
            "gamma": _entry(malformed),
            "delta": _entry(b"different registered bytes"),
        })
        self.write_registry(
            json.dumps(registry, sort_keys=True).encode("utf-8"))
        self.write_trust("alpha", alpha_raw)
        self.write_trust("gamma", malformed)
        self.write_trust("delta", delta_raw)

        result = self.run_cli("project", "list", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, b"")
        rows = {row["project_id"]: row
                for row in json.loads(result.stdout)["projects"]}
        self.assertEqual(
            list(rows), ["alpha", "beta", "delta", "gamma"])
        self.assertEqual(rows["alpha"], {
            "project_id": "alpha",
            "repository": "example/alpha",
            "target_branch": "main",
            "status": "OK",
            "legacy_migrated": False,
            "data_class": None,
            "allowed_providers": [],
        })
        self.assertEqual(rows["beta"]["status"], "TRUST_MISSING")
        self.assertEqual(rows["gamma"]["status"], "TRUST_MALFORMED")
        self.assertEqual(
            rows["delta"]["status"], "PROJECT_TRUST_DIGEST_MISMATCH")
        for key in ("beta", "gamma", "delta"):
            self.assertIsNone(rows[key]["repository"])
            self.assertIsNone(rows[key]["target_branch"])

    def test_text_is_sorted_and_marks_the_legacy_migration(self):
        alpha_raw = _raw(_trust("alpha", "example/alpha", "main"))
        beta_raw = _raw(_trust("beta", "example/beta", "release-1"))
        registry = _registry(
            {"beta": _entry(beta_raw), "alpha": _entry(alpha_raw)},
            legacy={"project_id": "alpha", "legacy_trust_sha256": DIGEST},
        )
        self.write_registry(
            json.dumps(registry, sort_keys=True).encode("utf-8"))
        self.write_trust("alpha", alpha_raw)
        self.write_trust("beta", beta_raw)

        result = self.run_cli("project", "list")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, b"")
        self.assertEqual(
            result.stdout.decode("utf-8").splitlines(),
            ["alpha OK legacy-migrated undeclared", "beta OK undeclared"],
        )

        result = self.run_cli("project", "list", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = json.loads(result.stdout)["projects"]
        self.assertEqual(
            [(row["project_id"], row["legacy_migrated"]) for row in rows],
            [("alpha", True), ("beta", False)],
        )

    def test_usage_errors_exit_2_and_take_no_key(self):
        for args in (("project", "list", "extra"),
                     ("project", "list", "--unknown")):
            with self.subTest(args=args):
                result = self.run_cli(*args)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, b"")
                self.assertTrue(result.stderr.startswith(b"llmtool:"))

    def test_list_writes_nothing_and_takes_no_lock(self):
        alpha_raw = _raw(_trust("alpha", "example/alpha", "main"))
        self.write_registry(json.dumps(
            _registry({"alpha": _entry(alpha_raw)}),
            sort_keys=True).encode("utf-8"))
        self.write_trust("alpha", alpha_raw)
        # Warm any platform-level housekeeping that an interpreter start may
        # place in a fresh HOME (for example macOS user preferences), so the
        # measured run below is judged on its own writes only.
        self.run_cli("project", "list", "--help")
        before = _snapshot(self.home)

        result = self.run_cli("project", "list", "--json")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(_snapshot(self.home), before)
        self.assertFalse((self.root / "registry.lock").exists())


class ProjectRegisterApplyTests(unittest.TestCase):
    """The apply form rebuilds the plan and commits it with the given digest."""

    def setUp(self):
        self._temp = tempfile.mkdtemp(prefix="llmtool-project-apply-")
        self.addCleanup(shutil.rmtree, self._temp, True)
        self.home = Path(self._temp).resolve()
        self.config = self.home / "config.json"
        self.config.write_bytes(b"{}")
        self.config.chmod(0o600)

    def make_plan(self):
        return project_register_plan.RegisterPlan(
            project_id="demo",
            document={"project_id": "demo"},
            plan_digest=DIGEST,
            text="project register plan\n",
        )

    def run_register(self, *argv):
        args = cli.parser_for_cli().parse_args(
            ["project", "register", *argv])
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = project_cli.run_project_register(
                args, home=str(self.home))
        return code, out.getvalue(), err.getvalue()

    def apply_argv(self, digest=None):
        return ("demo", "--apply", "--config", str(self.config),
                "--plan-digest", DIGEST if digest is None else digest)

    def test_a_confirmed_apply_calls_commit_once_with_the_built_plan(self):
        plan = self.make_plan()
        commit = project_register_commit.RegisterCommit(
            project_id="demo",
            trust_sha256="b" * 64,
            registry_sha256="c" * 64,
            durability=project_register_commit.DURABILITY_CONFIRMED,
        )
        with mock.patch.object(
                project_register_plan, "build_register_plan",
                return_value=plan) as build, mock.patch.object(
                project_register_commit, "commit_register_plan",
                return_value=commit) as commit_step:
            code, out, err = self.run_register(*self.apply_argv())

        self.assertEqual(code, 0, err)
        self.assertEqual(err, "")
        self.assertEqual(out, "project demo registered\n")
        build.assert_called_once_with(
            "demo", str(self.config), home=str(self.home))
        commit_step.assert_called_once_with(
            plan, DIGEST, str(self.config), home=str(self.home))

    def test_unknown_durability_is_a_result_not_a_refusal(self):
        plan = self.make_plan()
        commit = project_register_commit.RegisterCommit(
            project_id="demo",
            trust_sha256="b" * 64,
            registry_sha256="c" * 64,
            durability=project_register_commit.DURABILITY_UNKNOWN,
        )
        with mock.patch.object(
                project_register_plan, "build_register_plan",
                return_value=plan), mock.patch.object(
                project_register_commit, "commit_register_plan",
                return_value=commit) as commit_step:
            code, out, err = self.run_register(*self.apply_argv())

        self.assertEqual(code, 0, err)
        self.assertEqual(err, "")
        self.assertEqual(
            out,
            "project demo registered; durability could not be confirmed\n")
        commit_step.assert_called_once()

    def test_a_plan_refusal_prints_one_code_and_writes_nothing(self):
        before = _snapshot(self.home)
        with mock.patch.object(
                project_register_plan, "build_register_plan",
                side_effect=TrustError("PLAN_CONFIG_INVALID")), \
                mock.patch.object(
                    project_register_commit, "commit_register_plan") as step:
            code, out, err = self.run_register(*self.apply_argv())

        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertEqual(err, "llmtool: PLAN_CONFIG_INVALID\n")
        step.assert_not_called()
        self.assertEqual(_snapshot(self.home), before)

    def test_a_commit_refusal_prints_one_code_and_writes_nothing(self):
        before = _snapshot(self.home)
        with mock.patch.object(
                project_register_plan, "build_register_plan",
                return_value=self.make_plan()), mock.patch.object(
                project_register_commit, "commit_register_plan",
                side_effect=project_register_commit.RegisterCommitError(
                    "TRUST_CHANGED_DURING_RUN")):
            code, out, err = self.run_register(*self.apply_argv())

        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertEqual(err, "llmtool: TRUST_CHANGED_DURING_RUN\n")
        self.assertEqual(_snapshot(self.home), before)

    def test_a_digest_that_is_not_the_plans_digest_is_refused(self):
        before = _snapshot(self.home)
        with mock.patch.object(
                project_register_plan, "build_register_plan",
                return_value=self.make_plan()):
            code, out, err = self.run_register(
                *self.apply_argv(digest="b" * 64))

        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertEqual(err, "llmtool: PROJECT_INPUT_REQUIRED\n")
        self.assertEqual(_snapshot(self.home), before)

    def test_apply_and_mode_flag_combinations_follow_the_cli_table(self):
        for argv in (
                ("demo", "--apply"),
                ("--apply",),
                ("demo", "--apply", "--config", str(self.config)),
                ("demo", "--apply", "--plan-digest", DIGEST),
                ("demo", "--config", str(self.config)),
                ("demo", "--plan-digest", DIGEST)):
            with self.subTest(argv=argv):
                code, out, err = self.run_register(*argv)
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertEqual(
                    err,
                    "llmtool: invalid command or options; use --help\n")

    def test_no_flags_still_refuses_project_input_required(self):
        code, out, err = self.run_register("demo")
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertEqual(err, "llmtool: PROJECT_INPUT_REQUIRED\n")


class ProjectUpdateTests(TrustFixture, unittest.TestCase):
    """``project update`` through ``cli.main`` with a throwaway HOME."""

    CHANGES = {
        "checks": [{"name": "unit", "mode": "local",
                    "command": ["make", "test"]}],
        "data_class": "PUBLIC",
        "allowed_providers": ["claude", "codex"],
    }

    def setUp(self):
        super().setUp()
        environ = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        environ.start()
        self.addCleanup(environ.stop)
        os.environ.pop("XDG_CONFIG_HOME", None)
        os.environ.pop("XDG_STATE_HOME", None)

        document = _trust("demo", "example/demo", "main")
        document.update(
            canonical_root=str(self.canonical),
            workspace_root=str(self.workspace), tasks_root=str(self.tasks),
            data_class="INTERNAL", allowed_providers=["claude"])
        raw = _raw(document)
        folder = self.trust_dir / "projects" / "demo"
        folder.parent.mkdir(mode=0o700)
        folder.mkdir(mode=0o700)
        self.write(folder / "trust.json", raw)
        self.write(self.trust_dir / "registry.json",
                   _raw(_registry({"demo": _entry(raw)})))
        self.config_file = self.home / "update.json"
        self.write(self.config_file, _raw(self.CHANGES))

    def write(self, path, raw):
        path.write_bytes(raw)
        path.chmod(0o600)

    def run_update(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["project", "update", *argv])
        return code, out.getvalue(), err.getvalue()

    def plan(self):
        """Run the plan form; return the digest it printed."""
        code, out, err = self.run_update(
            "demo", "--plan", "--config", str(self.config_file))
        self.assertEqual((code, err), (0, ""))
        name, _, digest = out.splitlines()[-1].partition("=")
        self.assertEqual(name, "plan_digest")
        return digest

    def apply(self, digest):
        return self.run_update("demo", "--apply", "--config",
                               str(self.config_file), "--plan-digest", digest)

    def select(self):
        return load_selected("demo", str(self.home), os.geteuid())

    def fail_registry_write(self, *, replaced):
        real = project_settings_update.write_project_file

        def write(path, raw):
            if Path(path).name != "registry.json":
                return real(path, raw)
            if replaced:
                real(path, raw)
            raise project_atomic_write.ProjectWriteError(
                "PROJECT_WRITE_FAILED", replaced=replaced)

        return mock.patch.object(project_settings_update,
                                 "write_project_file", side_effect=write)

    def test_plan_prints_the_library_text_and_writes_nothing(self):
        before = _snapshot(self.home)
        expected = project_settings_update.build_settings_update_plan(
            "demo", str(self.config_file), home=str(self.home))
        code, out, err = self.run_update(
            "demo", "--plan", "--config", str(self.config_file))
        self.assertEqual((code, out, err), (0, expected.text + "\n", ""))
        self.assertEqual(_snapshot(self.home), before)

    def test_apply_commits_the_confirmed_plan(self):
        self.assertEqual(self.apply(self.plan()),
                         (0, "project demo updated\n", ""))
        selected = self.select()
        self.assertEqual(selected.checks[0]["command"], ("make", "test"))
        self.assertEqual(selected.data_class, "PUBLIC")
        self.assertEqual(selected.allowed_providers, ("claude", "codex"))

    def test_another_digest_is_refused_and_nothing_is_written(self):
        before = _snapshot(self.home)
        self.assertEqual(self.apply("0" * 64),
                         (1, "", "llmtool: PROJECT_INPUT_REQUIRED\n"))
        self.assertEqual(_snapshot(self.home), before)

    def test_a_refused_value_is_not_printed(self):
        self.write(self.config_file, _raw({"data_class": "SYNTHETIC-VALUE"}))
        self.assertEqual(
            self.run_update("demo", "--plan", "--config",
                            str(self.config_file)),
            (1, "", "llmtool: TRUST_SCHEMA_INVALID\n"))

    def assert_both_forms_refused(self, digest, code):
        """Plan and apply print only ``code`` and write nothing."""
        before = _snapshot(self.home)
        expected = (1, "", "llmtool: " + code + "\n")
        self.assertEqual(
            self.run_update("demo", "--plan", "--config",
                            str(self.config_file)), expected)
        self.assertEqual(self.apply(digest), expected)
        self.assertEqual(_snapshot(self.home), before)

    def test_a_config_that_names_another_field_is_refused(self):
        digest = self.plan()
        self.write(self.config_file,
                   _raw({**self.CHANGES, "target_branch": "other"}))
        self.assert_both_forms_refused(digest, "PLAN_CONFIG_INVALID")

    def test_a_settings_file_edited_by_hand_is_refused(self):
        digest = self.plan()
        settings = self.trust_dir / "projects" / "demo" / "trust.json"
        self.write(settings, _raw({**json.loads(settings.read_bytes()),
                                   "data_class": "PUBLIC"}))
        self.assert_both_forms_refused(
            digest, "PROJECT_TRUST_DIGEST_MISMATCH")

    def test_an_incomplete_update_says_how_to_complete_it(self):
        digest = self.plan()
        with self.fail_registry_write(replaced=False):
            result = self.apply(digest)
        self.assertEqual(result, (
            1, "",
            "llmtool: PROJECT_SETTINGS_UPDATE_INCOMPLETE\n"
            "llmtool: plan and confirm the same update again; every command "
            "refuses this project until then\n"))
        with self.assertRaises(TrustError):
            self.select()
        # The advice works: the same update, confirmed again, completes it.
        self.assertEqual(self.apply(self.plan())[0], 0)
        self.assertEqual(self.select().data_class, "PUBLIC")

    def test_an_unconfirmed_sync_is_a_result_not_a_refusal(self):
        digest = self.plan()
        with self.fail_registry_write(replaced=True):
            result = self.apply(digest)
        self.assertEqual(result, (
            0, "project demo updated; durability could not be confirmed\n",
            ""))
        self.assertEqual(self.select().data_class, "PUBLIC")

    def test_other_option_combinations_are_refused(self):
        config = ("--config", str(self.config_file))
        digest = ("--plan-digest", DIGEST)
        before = _snapshot(self.home)
        for argv in (("--plan",), ("--plan", *config, *digest),
                     ("--plan", *digest), ("--apply",), ("--apply", *config),
                     ("--apply", *digest), config, digest,
                     (*config, *digest)):
            with self.subTest(argv=argv):
                self.assertEqual(self.run_update("demo", *argv), (
                    2, "",
                    "llmtool: invalid command or options; use --help\n"))
        self.assertEqual(self.run_update("demo"),
                         (1, "", "llmtool: PROJECT_INPUT_REQUIRED\n"))
        self.assertEqual(_snapshot(self.home), before)


class ProjectUnregisterTests(TrustFixture, unittest.TestCase):
    """``project unregister`` through ``cli.main`` with a throwaway HOME."""

    def setUp(self):
        super().setUp()
        environ = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        environ.start()
        self.addCleanup(environ.stop)
        for name in ("XDG_CONFIG_HOME", "XDG_STATE_HOME", PROJECT_ENV):
            os.environ.pop(name, None)

        (self.trust_dir / "projects").mkdir(mode=0o700)
        entries = {}
        for key in ("demo", "other"):
            document = _trust(key, "example/" + key, "main")
            document.update(
                canonical_root=str(self.canonical),
                workspace_root=str(self.workspace),
                tasks_root=str(self.tasks))
            raw = _raw(document)
            self.settings(key).parent.mkdir(mode=0o700)
            self.write(self.settings(key), raw)
            entries[key] = _entry(raw)
        self.write(self.trust_dir / "registry.json", _raw(_registry(entries)))

    def settings(self, key):
        return self.trust_dir / "projects" / key / "trust.json"

    def write(self, path, raw):
        path.write_bytes(raw)
        path.chmod(0o600)

    def add_task(self, project, *, ended):
        """Store one real Task record of ``project`` (None: names none)."""
        store = TaskStore(default_root())
        record = _task_record("pm-" + new_id())
        if project is not None:
            record.update(project_id=project, trust_binding_sha256="1" * 64,
                          trust_sha256="2" * 64)
        record = store.create(record)
        if ended:
            store.abandon(record["task_id"], reason="Synthetic end",
                          pm_session_id=record["pm_session_id"])
        return default_root() / (record["task_id"] + ".json")

    def damage(self, path, **changes):
        """Change the stored record without the store; None drops a field."""
        record = {**json.loads(path.read_bytes()), **changes}
        self.write(path, _raw({name: value for name, value in record.items()
                               if name not in changes or value is not None}))

    def run_unregister(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["project", "unregister", *argv])
        return code, out.getvalue(), err.getvalue()

    def plan(self):
        """Run the plan form, which writes nothing; return its digest."""
        before = _snapshot(self.home)
        code, out, err = self.run_unregister("demo", "--plan")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(_snapshot(self.home), before)
        name, _, digest = out.splitlines()[-1].partition("=")
        self.assertEqual(name, "plan_digest")
        return digest

    def apply(self, digest):
        return self.run_unregister("demo", "--apply", "--plan-digest", digest)

    def assert_both_forms_refused(self, digest, line):
        """Plan and apply print only ``line`` and write no project data."""
        before = _snapshot(self.home)
        expected = (1, "", "llmtool: " + line + "\n")
        self.assertEqual(self.run_unregister("demo", "--plan"), expected)
        self.assertEqual(self.apply(digest), expected)
        self.assertEqual(_snapshot(self.home), before)

    def assert_taken_off(self, digest):
        """Apply removes the registry entry and changes nothing else."""
        before = _snapshot(self.home)
        self.assertEqual(self.apply(digest),
                         (0, "project demo unregistered\n", ""))
        after = _snapshot(self.home)
        registry = ".config/llmtool/registry.json"
        old, new = (json.loads(found.pop(registry)[2])
                    for found in (before, after))
        after.pop(".config/llmtool/registry.lock")
        self.assertEqual(after, before)
        del old["projects"]["demo"]
        self.assertEqual(new, old)
        with self.assertRaises(TrustError):
            load_selected("demo", str(self.home), os.geteuid())

    def test_plan_prints_the_library_text(self):
        # No Task folder exists yet: that means no Tasks.
        expected = project_unregister.build_unregister_plan(
            "demo", home=str(self.home), scan_records=lambda: [])
        self.assertEqual(self.run_unregister("demo", "--plan"),
                         (0, expected.text + "\n", ""))
        self.assertEqual(self.plan(), expected.plan_digest)

    def test_apply_commits_the_confirmed_plan_and_keeps_the_rest(self):
        self.add_task("demo", ended=True)
        self.assertIn("ended_tasks=1\n",
                      self.run_unregister("demo", "--plan")[1])
        self.assert_taken_off(self.plan())

    def test_another_digest_is_refused_and_nothing_is_written(self):
        before = _snapshot(self.home)
        self.assertEqual(self.apply("0" * 64),
                         (1, "", "llmtool: PROJECT_INPUT_REQUIRED\n"))
        self.assertEqual(_snapshot(self.home), before)

    def test_missing_settings_and_any_selection_do_not_matter(self):
        self.add_task("demo", ended=True)
        self.settings("demo").unlink()
        digest = self.plan()
        for selected in ("other", "demo", "absent"):
            with self.subTest(selected=selected), mock.patch.dict(
                    os.environ, {PROJECT_ENV: selected}):
                self.assertEqual(self.plan(), digest)
        with mock.patch.dict(os.environ, {PROJECT_ENV: "other"}):
            self.assert_taken_off(digest)

    def test_settings_edited_by_hand_do_not_matter(self):
        self.write(self.settings("demo"), b"edited by hand")
        self.assert_taken_off(self.plan())

    def test_unfinished_and_unreadable_records_are_refused_with_the_number(self):
        digest = self.plan()
        self.add_task("demo", ended=False)
        self.assert_both_forms_refused(
            digest, "PROJECT_TASKS_UNFINISHED unfinished_tasks=1")
        self.write(default_root() / (new_id() + ".json"), b"{")
        # Records whose project cannot be told.
        self.damage(self.add_task("demo", ended=True), project_id="Not a key")
        self.damage(self.add_task("demo", ended=True), project_id=None)
        self.damage(self.add_task("demo", ended=True), project_id=None,
                    trust_binding_sha256=None, trust_sha256=None)
        for selected in (None, "other"):
            with self.subTest(selected=selected), mock.patch.dict(
                    os.environ,
                    {} if selected is None else {PROJECT_ENV: selected}):
                self.assert_both_forms_refused(
                    digest, "PROJECT_TASKS_UNFINISHED unfinished_tasks=5")

    def test_records_of_another_project_or_of_none_do_not_block(self):
        digest = self.plan()
        self.add_task("other", ended=False)
        self.add_task(None, ended=False)
        self.assertEqual(self.plan(), digest)
        self.assert_taken_off(digest)

    def test_a_task_folder_that_cannot_be_listed_is_refused(self):
        digest = self.plan()
        self.add_task("demo", ended=True)
        default_root().chmod(0o755)  # the store refuses such a folder
        self.assert_both_forms_refused(digest, "PROJECT_TASKS_UNREADABLE")

    def test_an_unconfirmed_sync_is_a_result_not_a_refusal(self):
        digest = self.plan()
        real = project_unregister.write_project_file

        def write(path, raw):
            real(path, raw)
            raise project_atomic_write.ProjectWriteError(
                "PROJECT_WRITE_FAILED", replaced=True)

        with mock.patch.object(project_unregister, "write_project_file",
                               side_effect=write):
            result = self.apply(digest)
        self.assertEqual(result, (
            0,
            "project demo unregistered; durability could not be confirmed\n",
            ""))
        with self.assertRaises(TrustError):
            load_selected("demo", str(self.home), os.geteuid())

    def test_other_option_combinations_are_refused(self):
        digest = ("--plan-digest", DIGEST)
        usage = "llmtool: invalid command or options; use --help\n"
        before = _snapshot(self.home)
        for argv in (("--plan", *digest), ("--apply",), digest):
            with self.subTest(argv=argv):
                self.assertEqual(self.run_unregister("demo", *argv),
                                 (2, "", usage))
        err = io.StringIO()
        with contextlib.redirect_stderr(err), \
                self.assertRaises(SystemExit) as caught:
            cli.main(["project", "unregister", "demo", "--plan",
                      "--config", "x"])
        self.assertEqual((caught.exception.code, err.getvalue()), (2, usage))
        self.assertEqual(self.run_unregister("demo"),
                         (1, "", "llmtool: PROJECT_INPUT_REQUIRED\n"))
        self.assertEqual(_snapshot(self.home), before)


if __name__ == "__main__":
    unittest.main()
