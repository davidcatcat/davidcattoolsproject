"""Tests for the ``user-config`` plan and apply command (#3094 C-1c).

Unit tests use a temporary HOME and the command's ``env``/``home`` seam; the
end-to-end test runs a child process with a temporary HOME and no terminal.
No test reads or writes the real per-user configuration directory.  All
fixture values are synthetic; no credential-shaped value appears here.
"""

import argparse
import contextlib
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

from llmtool import cli, user_config_apply, user_config_cli, user_config_plan
from llmtool.user_config_apply import (
    AppliedFile,
    UserConfigApplyError,
    UserConfigApplyResult,
)
from llmtool.user_config_plan import UserConfigPlanError

ENTRYPOINT = Path(__file__).resolve().parents[1] / "llmtool.py"

REPOSITORY = {"slug": "example/synthetic", "dispatch_issue": 7,
              "dispatch_evidence_pr": 8}
EVIDENCE = "https://github.com/example/synthetic/issues/7"
DECIDED_AT = "2026-01-01"
AGY_MODEL = "gemini-synthetic-model"
AGY_MODEL_OTHER = "gemini-synthetic-other"
DIGEST = "a" * 64
USAGE = "llmtool: invalid command or options; use --help\n"


def plan_input(agy_model=AGY_MODEL):
    return {
        "schema_version": 1,
        "repository": dict(REPOSITORY),
        "policy": {"evidence_ref": EVIDENCE, "decided_at": DECIDED_AT},
        "developer_routes": {
            "agy": {"default_model": agy_model, "default_effort": "low"},
        },
    }


def encode(document):
    return json.dumps(document, sort_keys=True).encode("utf-8")


def routes_document(model=AGY_MODEL):
    return {
        "schema_version": 1,
        "routes": {"agy": {
            "executable": "agy",
            "default_model": model,
            "default_effort": "low",
            "denied_dirs": [".gemini"],
            "state_dirs": {"policy": "private-temp-only"},
        }},
    }


def snapshot(root):
    found = {}
    for path in sorted(Path(root).rglob("*")):
        info = path.lstat()
        relative = str(path.relative_to(root))
        if stat.S_ISLNK(info.st_mode):
            found[relative] = ("link", os.readlink(path))
        elif stat.S_ISDIR(info.st_mode):
            found[relative] = ("dir", stat.S_IMODE(info.st_mode))
        else:
            try:
                content = path.read_bytes()
            except OSError:
                content = None
            found[relative] = ("file", stat.S_IMODE(info.st_mode), content)
    return found


def digest_of(text):
    for line in text.splitlines():
        if line.startswith("plan_digest="):
            return line.partition("=")[2]
    raise AssertionError("no plan digest in output")


def apply_result(actions=None):
    actions = actions or (
        (user_config_plan.POLICY_FILE, "created"),
        (user_config_plan.ROUTES_FILE, "kept"),
    )
    return UserConfigApplyResult(
        tuple(AppliedFile(name, action) for name, action in actions), DIGEST)


class CommandTestBase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.mkdtemp(prefix="llmtool-user-config-cli-")
        self.addCleanup(shutil.rmtree, temp, True)
        # Resolve the macOS /var -> /private/var symlink for path comparisons.
        self.home = Path(temp).resolve()
        self.config_dir = self.home / ".config" / "llmtool"
        self.input_path = self.home / "input.json"
        self.input_path.write_bytes(encode(plan_input()))
        self.env = {}

    def run_cli(self, *argv, env=None, home=None, args=None):
        if args is None:
            args = cli.parser_for_cli().parse_args(
                [user_config_cli.COMMAND, *argv])
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = user_config_cli.run_user_config(
                args,
                env=self.env if env is None else env,
                home=str(self.home) if home is None else home,
            )
        return code, out.getvalue(), err.getvalue()


class PlanFormTest(CommandTestBase):
    def test_plan_prints_the_library_text_and_writes_nothing(self):
        raw = self.input_path.read_bytes()
        real_build = user_config_plan.build_user_config_plan
        with mock.patch.object(
                user_config_cli.user_config_plan, "build_user_config_plan",
                wraps=real_build) as build:
            code, out, err = self.run_cli(
                "--plan", "--file", str(self.input_path))

        self.assertEqual(code, 0, err)
        self.assertEqual(err, "")
        self.assertTrue(out.startswith(user_config_plan.COMMAND + "\n"))
        self.assertIn("plan_digest=", out)
        build.assert_called_once_with(
            raw, env=self.env, home=str(self.home))
        self.assertFalse(self.config_dir.exists())

    def test_env_and_home_reach_the_library_from_one_seam(self):
        env = {"XDG_CONFIG_HOME": str(self.home / "xdg")}
        raw = self.input_path.read_bytes()
        real_build = user_config_plan.build_user_config_plan
        with mock.patch.object(
                user_config_cli.user_config_plan, "build_user_config_plan",
                wraps=real_build) as build:
            code, out, err = self.run_cli(
                "--plan", "--file", str(self.input_path), env=env)

        self.assertEqual(code, 0, err)
        self.assertIn("config_dir_from=XDG_CONFIG_HOME", out)
        build.assert_called_once_with(raw, env=env, home=str(self.home))
        self.assertFalse((self.home / "xdg").exists())

    def test_a_plan_refusal_is_one_fixed_code(self):
        marker = b"SYNTHETIC_PLAN_INPUT_MARKER"
        self.input_path.write_bytes(b'{"marker": "' + marker + b'"}')
        with mock.patch.object(
                user_config_cli.user_config_plan, "build_user_config_plan",
                side_effect=UserConfigPlanError("ROUTE_CONFIG_INVALID")):
            code, out, err = self.run_cli(
                "--plan", "--file", str(self.input_path))

        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertEqual(err, "llmtool: ROUTE_CONFIG_INVALID\n")
        self.assertNotIn(marker, out.encode() + err.encode())


class ApplyFormTest(CommandTestBase):
    def test_apply_passes_the_file_and_confirmed_digest_to_the_library(self):
        raw = self.input_path.read_bytes()
        with mock.patch.object(
                user_config_cli.user_config_apply,
                "apply_user_config_plan", return_value=apply_result()) as apply:
            code, out, err = self.run_cli(
                "--apply", "--file", str(self.input_path),
                "--plan-digest", DIGEST)

        self.assertEqual(code, 0, err)
        self.assertEqual(err, "")
        self.assertEqual(
            out,
            "file=worker-dispatch.json written\n"
            "file=developer-routes.json kept\n",
        )
        apply.assert_called_once_with(
            raw, DIGEST, env=self.env, home=str(self.home))

    def test_a_library_refusal_is_one_fixed_code_and_no_content(self):
        marker = b"SYNTHETIC_INPUT_MARKER"
        existing_marker = b"SYNTHETIC_EXISTING_MARKER"
        self.input_path.write_bytes(b'{"marker": "' + marker + b'"}')
        self.config_dir.mkdir(parents=True)
        self.config_dir.chmod(0o700)
        (self.config_dir / user_config_plan.ROUTES_FILE).write_bytes(
            existing_marker)
        before = snapshot(self.home)

        with mock.patch.object(
                user_config_cli.user_config_apply,
                "apply_user_config_plan",
                side_effect=UserConfigApplyError(
                    "USER_CONFIG_APPLY_DIGEST_MISMATCH")):
            code, out, err = self.run_cli(
                "--apply", "--file", str(self.input_path),
                "--plan-digest", DIGEST)

        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertEqual(
            err, "llmtool: USER_CONFIG_APPLY_DIGEST_MISMATCH\n")
        self.assertNotIn(marker, out.encode() + err.encode())
        self.assertNotIn(existing_marker, out.encode() + err.encode())
        self.assertEqual(snapshot(self.home), before)

    def test_changed_state_between_plan_and_apply_gets_the_digest_refusal(self):
        code, out, err = self.run_cli(
            "--plan", "--file", str(self.input_path))
        self.assertEqual(code, 0, err)
        digest = digest_of(out)
        self.assertFalse(self.config_dir.exists())

        self.config_dir.mkdir(parents=True)
        self.config_dir.chmod(0o700)
        self.config_dir.parent.chmod(0o755)
        changed = self.config_dir / user_config_plan.ROUTES_FILE
        changed.write_bytes(json.dumps(
            routes_document(AGY_MODEL_OTHER), indent=4).encode("ascii"))
        changed.chmod(0o600)
        before = snapshot(self.home)

        code, out, err = self.run_cli(
            "--apply", "--file", str(self.input_path),
            "--plan-digest", digest)

        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertEqual(
            err, "llmtool: USER_CONFIG_APPLY_DIGEST_MISMATCH\n")
        self.assertEqual(snapshot(self.home), before)


class InputFileTest(CommandTestBase):
    def assert_refused_before_library(self, filename, expected_code, mode):
        argv = ["--plan", "--file", str(filename)]
        if mode == "apply":
            argv = ["--apply", "--file", str(filename),
                    "--plan-digest", DIGEST]
        build = mock.Mock(side_effect=AssertionError("library called"))
        apply = mock.Mock(side_effect=AssertionError("library called"))
        with mock.patch.object(
                user_config_cli.user_config_plan,
                "build_user_config_plan", build), \
                mock.patch.object(
                    user_config_cli.user_config_apply,
                    "apply_user_config_plan", apply):
            code, out, err = self.run_cli(*argv)

        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertEqual(err, "llmtool: " + expected_code + "\n")
        build.assert_not_called()
        apply.assert_not_called()

    def test_missing_directory_symlink_and_fifo_are_refused(self):
        directory = self.home / "directory"
        directory.mkdir()
        fifo = self.home / "fifo"
        os.mkfifo(fifo)
        link = self.home / "link.json"
        link.symlink_to(self.input_path)
        cases = (
            (self.home / "missing.json", "USER_CONFIG_CLI_INPUT_INVALID"),
            (directory, "USER_CONFIG_CLI_INPUT_INVALID"),
            (fifo, "USER_CONFIG_CLI_INPUT_INVALID"),
            (link, "USER_CONFIG_CLI_INPUT_INVALID"),
        )
        for filename, expected in cases:
            for mode in ("plan", "apply"):
                with self.subTest(filename=filename.name, mode=mode):
                    self.assert_refused_before_library(
                        filename, expected, mode)

    def test_unreadable_file_is_refused(self):
        if getattr(os, "geteuid", lambda: 1)() == 0:
            self.skipTest("root can read a mode-000 file")
        path = self.home / "unreadable.json"
        path.write_bytes(encode(plan_input()))
        path.chmod(0o000)
        self.addCleanup(path.chmod, 0o600)
        for mode in ("plan", "apply"):
            with self.subTest(mode=mode):
                self.assert_refused_before_library(
                    path, "USER_CONFIG_CLI_INPUT_INVALID", mode)

    def test_oversized_file_uses_the_plan_modules_own_bound(self):
        path = self.home / "oversized.json"
        path.write_bytes(
            b"{" + b" " * user_config_plan.MAX_INPUT_BYTES + b"}")
        self.assertGreater(path.stat().st_size, user_config_plan.MAX_INPUT_BYTES)
        for mode in ("plan", "apply"):
            with self.subTest(mode=mode):
                self.assert_refused_before_library(
                    path, user_config_plan.USER_CONFIG_PLAN_INPUT_TOO_LARGE,
                    mode)


class UsageTest(CommandTestBase):
    def args(self, **changes):
        values = {"plan": False, "apply": False, "file": None,
                  "plan_digest": None}
        values.update(changes)
        return argparse.Namespace(**values)

    def test_argument_errors_are_usage_refusals_without_a_library_call(self):
        path = str(self.input_path)
        cases = (
            self.args(),
            self.args(plan=True, apply=True, file=path),
            self.args(apply=True, file=path),
            self.args(apply=True, file=path, plan_digest=""),
            self.args(plan=True, file=path, plan_digest=DIGEST),
            self.args(plan=True),
            self.args(apply=True, plan_digest=DIGEST),
        )
        for args in cases:
            with self.subTest(args=vars(args)):
                with mock.patch.object(
                        user_config_cli.user_config_plan,
                        "build_user_config_plan",
                        side_effect=AssertionError("library called")) as build, \
                        mock.patch.object(
                            user_config_cli.user_config_apply,
                            "apply_user_config_plan",
                            side_effect=AssertionError("library called")) as apply:
                    code, out, err = self.run_cli(args=args)
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertEqual(err, USAGE)
                build.assert_not_called()
                apply.assert_not_called()

    def test_the_new_command_is_registered_with_both_forms(self):
        self.assertEqual(
            user_config_cli.COMMAND.replace("-", " ") + " plan",
            user_config_plan.COMMAND)
        parser = cli.parser_for_cli()
        group = parser._subparsers._group_actions[0]
        self.assertIn(user_config_cli.COMMAND, group.choices)
        text = group.choices[user_config_cli.COMMAND].format_help()
        for option in ("--plan", "--apply", "--file", "--plan-digest"):
            self.assertIn(option, text)


class EndToEndTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.mkdtemp(prefix="llmtool-user-config-e2e-")
        self.addCleanup(shutil.rmtree, temp, True)
        self.home = Path(temp).resolve()
        self.config_dir = self.home / ".config" / "llmtool"
        self.input_path = self.home / "input.json"
        self.input_path.write_bytes(encode(plan_input()))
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
            timeout=30, check=False,
        )

    def test_plan_apply_plan_and_stale_apply_without_a_terminal(self):
        plan = self.run_cli(
            user_config_cli.COMMAND, "--plan", "--file",
            str(self.input_path))
        self.assertEqual(plan.returncode, 0, plan.stderr)
        text = plan.stdout.decode("utf-8")
        self.assertTrue(text.startswith(user_config_plan.COMMAND + "\n"))
        digest = digest_of(text)
        self.assertFalse(self.config_dir.exists())

        applied = self.run_cli(
            user_config_cli.COMMAND, "--apply", "--file",
            str(self.input_path), "--plan-digest", digest)
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertEqual(
            applied.stdout.decode("utf-8"),
            "file=worker-dispatch.json written\n"
            "file=developer-routes.json written\n",
        )
        for name in user_config_plan.PLANNED_FILES:
            self.assertTrue((self.config_dir / name).is_file())

        before = {name: (self.config_dir / name).read_bytes()
                  for name in user_config_plan.PLANNED_FILES}
        again = self.run_cli(
            user_config_cli.COMMAND, "--plan", "--file",
            str(self.input_path))
        self.assertEqual(again.returncode, 0, again.stderr)
        for name in user_config_plan.PLANNED_FILES:
            self.assertIn(
                "file={} state=present action=keep".format(name),
                again.stdout.decode("utf-8"))
        self.assertEqual(
            {name: (self.config_dir / name).read_bytes()
             for name in user_config_plan.PLANNED_FILES}, before)

        stale = self.run_cli(
            user_config_cli.COMMAND, "--apply", "--file",
            str(self.input_path), "--plan-digest", digest)
        self.assertEqual(stale.returncode, 1)
        self.assertEqual(stale.stdout, b"")
        self.assertEqual(
            stale.stderr,
            b"llmtool: USER_CONFIG_APPLY_DIGEST_MISMATCH\n")
        self.assertEqual(
            {name: (self.config_dir / name).read_bytes()
             for name in user_config_plan.PLANNED_FILES}, before)


if __name__ == "__main__":
    unittest.main()
