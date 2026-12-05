"""Tests for the ``llmtool project list`` and ``project register`` commands.

Every test uses a temporary HOME only; no test reads the real home, prompts,
uses the network or needs Git.  The register apply tests replace the plan and
commit module steps, so they never write outside the fake home.  All fixture
values are synthetic.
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

from llmtool import cli, project_cli, project_register_commit
from llmtool import project_register_plan
from llmtool.trust import TrustError

ENTRYPOINT = Path(__file__).resolve().parents[1] / "llmtool.py"
DIGEST = "a" * 64
USAGE = "llmtool: invalid command or options; use --help\n"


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
        self.assertEqual(result.stderr, b"")

        result = self.run_cli("project", "list", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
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
            ["alpha OK legacy-migrated", "beta OK"],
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


class ProjectRegisterCLITests(unittest.TestCase):
    """The plan and apply forms of ``project register`` at the CLI seam."""

    def make_plan(self):
        plan = mock.Mock(name="plan")
        plan.project_id = "demo"
        plan.plan_digest = DIGEST
        plan.text = "project register plan\nplan_digest=" + DIGEST
        return plan

    def make_commit(self, durability):
        commit = mock.Mock(name="commit")
        commit.project_id = "demo"
        commit.durability = durability
        return commit

    def run_command(self, argv, build, commit):
        args = cli.parser_for_cli().parse_args(
            ["project", "register", *argv])
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(project_register_plan, "build_register_plan",
                               build), \
                mock.patch.object(project_register_commit,
                                  "commit_register_plan", commit), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = project_cli.run_project_register(
                args, home="/synthetic/home")
        return code, out.getvalue(), err.getvalue()

    def test_apply_registers_and_calls_commit_once_with_the_plan(self):
        plan = self.make_plan()
        build = mock.Mock(return_value=plan)
        commit = mock.Mock(return_value=self.make_commit(
            project_register_commit.DURABILITY_CONFIRMED))

        code, out, err = self.run_command(
            ("demo", "--apply", "--config", "/synthetic/config.json",
             "--plan-digest", DIGEST), build, commit)

        self.assertEqual(code, 0, err)
        self.assertEqual(err, "")
        self.assertIn("demo", out)
        self.assertIn("registered", out)
        self.assertNotIn("could not be confirmed", out)
        build.assert_called_once_with(
            "demo", "/synthetic/config.json", home="/synthetic/home")
        commit.assert_called_once_with(
            plan, DIGEST, "/synthetic/config.json", home="/synthetic/home")

    def test_apply_with_unknown_durability_reports_it_as_a_result(self):
        plan = self.make_plan()
        build = mock.Mock(return_value=plan)
        commit = mock.Mock(return_value=self.make_commit(
            project_register_commit.DURABILITY_UNKNOWN))

        code, out, err = self.run_command(
            ("demo", "--apply", "--config", "/synthetic/config.json",
             "--plan-digest", DIGEST), build, commit)

        self.assertEqual(code, 0, err)
        self.assertEqual(err, "")
        self.assertIn("demo", out)
        self.assertIn("registered", out)
        self.assertIn("durability could not be confirmed", out)
        # A result, not a retry: the commit step ran exactly once.
        commit.assert_called_once()

    def test_apply_refusal_before_the_commit_point_prints_its_code(self):
        build = mock.Mock(side_effect=TrustError("PLAN_CONFIG_INVALID"))
        commit = mock.Mock()

        code, out, err = self.run_command(
            ("demo", "--apply", "--config", "/synthetic/config.json",
             "--plan-digest", DIGEST), build, commit)

        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertEqual(err, "llmtool: PLAN_CONFIG_INVALID\n")
        commit.assert_not_called()

    def test_a_digest_of_another_plan_is_refused_by_the_commit_step(self):
        plan = self.make_plan()
        build = mock.Mock(return_value=plan)
        commit = mock.Mock(
            side_effect=project_register_commit.RegisterCommitError(
                "PROJECT_INPUT_REQUIRED"))

        code, out, err = self.run_command(
            ("demo", "--apply", "--config", "/synthetic/config.json",
             "--plan-digest", "b" * 64), build, commit)

        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertEqual(err, "llmtool: PROJECT_INPUT_REQUIRED\n")
        commit.assert_called_once_with(
            plan, "b" * 64, "/synthetic/config.json", home="/synthetic/home")

    def test_apply_needs_both_config_and_digest(self):
        for argv in (("demo", "--apply"),
                     ("demo", "--apply", "--config", "/synthetic/config.json"),
                     ("demo", "--apply", "--plan-digest", DIGEST)):
            with self.subTest(argv=argv):
                build, commit = mock.Mock(), mock.Mock()
                code, out, err = self.run_command(argv, build, commit)
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertEqual(err, USAGE)
                build.assert_not_called()
                commit.assert_not_called()

    def test_other_flag_combinations_are_usage_errors(self):
        for argv in (
                ("demo", "--plan", "--config", "/synthetic/config.json",
                 "--plan-digest", DIGEST),
                ("demo", "--config", "/synthetic/config.json"),
                ("demo", "--plan-digest", DIGEST),
        ):
            with self.subTest(argv=argv):
                build, commit = mock.Mock(), mock.Mock()
                code, out, err = self.run_command(argv, build, commit)
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertEqual(err, USAGE)
                build.assert_not_called()
                commit.assert_not_called()

    def test_plan_and_apply_together_are_a_parse_error(self):
        with contextlib.redirect_stderr(io.StringIO()), \
                self.assertRaises(SystemExit) as caught:
            cli.parser_for_cli().parse_args(
                ["project", "register", "demo", "--plan", "--apply"])
        self.assertEqual(caught.exception.code, 2)

    def test_no_flags_never_prompts_and_needs_input(self):
        build, commit = mock.Mock(), mock.Mock()
        code, out, err = self.run_command(("demo",), build, commit)
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertEqual(err, "llmtool: PROJECT_INPUT_REQUIRED\n")
        build.assert_not_called()
        commit.assert_not_called()

    def test_plan_keeps_printing_the_plan_and_never_commits(self):
        plan = self.make_plan()
        build = mock.Mock(return_value=plan)
        commit = mock.Mock()

        code, out, err = self.run_command(
            ("demo", "--plan", "--config", "/synthetic/config.json"),
            build, commit)

        self.assertEqual(code, 0, err)
        self.assertEqual(err, "")
        self.assertEqual(out, plan.text + "\n")
        commit.assert_not_called()

    def test_help_and_docstring_describe_the_apply_form(self):
        self.assertNotIn("not supported", project_cli.__doc__)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), \
                self.assertRaises(SystemExit) as caught:
            cli.parser_for_cli().parse_args(
                ["project", "register", "--help"])
        self.assertEqual(caught.exception.code, 0)
        help_text = out.getvalue()
        self.assertNotIn("not supported", help_text)
        self.assertIn("--apply", help_text)
        self.assertIn("--plan-digest", help_text)


if __name__ == "__main__":
    unittest.main()
