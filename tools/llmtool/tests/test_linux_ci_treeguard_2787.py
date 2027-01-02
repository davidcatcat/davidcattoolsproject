"""Issue #2787: TreeGuard-only changes must run the required Linux check.

The llmtool merge gate requires ``check (Linux 3.14)`` for a TreeGuard-only
change, so the committed Linux CI workflow must trigger on ``tools/treeguard/``
and run its tests inside the ``shards`` job that feeds that check.

These tests read the committed workflow file; they do not run TreeGuard's own
suite and need no network or credentials.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

import yaml


TOOLS_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = TOOLS_ROOT.parent.parent
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "llmtool-linux-ci.yml"
TREEGUARD_TRIGGER = "tools/treeguard/**"
TREEGUARD_TESTS = "tools/treeguard/tests"
LINUX_CHECK = "check (Linux ${{ matrix.python }})"

sys.path.insert(0, str(TOOLS_ROOT / "scripts"))
import ci_path_classes  # noqa: E402


def _workflow_text() -> str:
    return WORKFLOW_PATH.read_text(encoding="utf-8")


def _parsed_workflow() -> dict:
    return yaml.safe_load(_workflow_text())


def _on_block(parsed: dict) -> dict:
    # PyYAML reads the YAML 1.1 key ``on`` as the boolean True.
    return parsed.get("on") if "on" in parsed else parsed.get(True)


class TreeGuardTriggerTests(unittest.TestCase):
    def test_push_and_pull_request_triggers_include_treeguard(self):
        on_block = _on_block(_parsed_workflow())
        for event in ("push", "pull_request"):
            with self.subTest(event=event):
                self.assertIn(TREEGUARD_TRIGGER, on_block[event]["paths"])

    def test_trigger_lists_keep_existing_entries_and_tail(self):
        on_block = _on_block(_parsed_workflow())
        for event in ("push", "pull_request"):
            with self.subTest(event=event):
                paths = on_block[event]["paths"]
                self.assertEqual(paths[-2:], ["**/*.md", "reports/**"])
                for entry in (
                    "tools/llmtool/**",
                    "!tools/llmtool/*.md",
                    "tools/api-agent-gateway/**",
                    "tools/ai-loop/**",
                    "scripts/**",
                    ".github/workflows/**",
                ):
                    self.assertIn(entry, paths)

    def test_treeguard_code_path_is_a_linux_code_change(self):
        for path in (
            "tools/treeguard/guard.py",
            "tools/treeguard/package/module.py",
            "tools/treeguard/tests/test_guard.py",
            "tools/treeguard/data.json",
        ):
            with self.subTest(path=path):
                code, docs, gateway, ai_loop = ci_path_classes.linux_flags(
                    path.encode() + b"\0"
                )
                self.assertTrue(code)
                self.assertFalse(docs)
                self.assertFalse(gateway)
                self.assertFalse(ai_loop)

    def test_non_treeguard_path_classes_are_unchanged(self):
        cases = (
            (b"docs/guide.md\0", (False, True, False, False)),
            (b"tools/api-agent-gateway/app.py\0", (True, False, False, False)),
            (b"tools/ai-loop/helper.py\0", (False, False, False, True)),
            (b"tools/llmtool/llmtool/app.py\0", (True, False, False, False)),
        )
        for paths, expected in cases:
            with self.subTest(paths=paths):
                self.assertEqual(ci_path_classes.linux_flags(paths), expected)


class TreeGuardWorkflowStepTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.parsed = _parsed_workflow()
        cls.jobs = cls.parsed["jobs"]
        cls.shards = cls.jobs["shards"]
        cls.treeguard_steps = [
            step for step in cls.shards["steps"]
            if "TreeGuard" in (step.get("name") or "")
        ]

    def test_shards_job_feeds_the_required_linux_check(self):
        check = self.jobs["check"]
        self.assertEqual(check.get("name"), LINUX_CHECK)
        needs = check.get("needs")
        if isinstance(needs, str):
            needs = [needs]
        self.assertIn("shards", needs)

    def test_one_treeguard_step_runs_in_the_shards_job(self):
        self.assertEqual(len(self.treeguard_steps), 1)
        step = self.treeguard_steps[0]
        self.assertEqual(step.get("shell"), "bash")
        self.assertEqual(
            step.get("env", {}).get("PYTHONDONTWRITEBYTECODE"), "1"
        )
        condition = step.get("if", "")
        self.assertIn("matrix.shard == 1", condition)
        # Both matrix Python versions must be able to run the step, including
        # the 3.9 pre-release dispatch; the step must not pin a single version.
        self.assertNotIn("matrix.python", condition)
        self.assertNotIn("3.9", condition)

    def test_treeguard_step_uses_no_new_action_or_secret(self):
        step = self.treeguard_steps[0]
        self.assertNotIn("uses", step)
        script = step.get("run", "")
        self.assertIn(
            '"$JOB_PYTHON" -B -m unittest discover -s ' + TREEGUARD_TESTS,
            script,
        )
        self.assertIn(TREEGUARD_TESTS, script)
        self.assertNotIn("secrets.", script)
        self.assertNotIn("pip install", script)
        self.assertNotIn("curl", script)
        self.assertNotIn("wget", script)


class TreeGuardStepBehaviourTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        parsed = _parsed_workflow()
        steps = [
            step for step in parsed["jobs"]["shards"]["steps"]
            if "TreeGuard" in (step.get("name") or "")
        ]
        if not steps:
            raise unittest.SkipTest("TreeGuard step is missing")
        cls.script = textwrap.dedent(steps[0]["run"])

    def setUp(self):
        if shutil.which("bash") is None:
            self.skipTest("bash is missing")

    def _run(self, workdir: Path, job_python: Path, extra_env=None):
        env = os.environ.copy()
        env["JOB_PYTHON"] = str(job_python)
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            ["bash", "-c", self.script],
            cwd=workdir,
            env=env,
            capture_output=True,
            text=True,
        )

    @staticmethod
    def _fake_python(path: Path) -> None:
        path.write_text(
            "#!/bin/sh\n"
            "echo \"$@\" >> \"$FAKE_PYTHON_LOG\"\n"
            "exit 0\n",
            encoding="utf-8",
        )
        path.chmod(0o755)

    def test_missing_tests_directory_is_tolerated_and_logged(self):
        with tempfile.TemporaryDirectory() as directory:
            workdir = Path(directory)
            fake_python = workdir / "fake_python"
            log = workdir / "python.log"
            self._fake_python(fake_python)
            proc = self._run(
                workdir, fake_python, {"FAKE_PYTHON_LOG": str(log)}
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            self.assertIn("no TreeGuard tests found", proc.stdout)
            self.assertFalse(log.exists())

    def test_present_tests_directory_runs_discovery(self):
        with tempfile.TemporaryDirectory() as directory:
            workdir = Path(directory)
            (workdir / TREEGUARD_TESTS).mkdir(parents=True)
            fake_python = workdir / "fake_python"
            log = workdir / "python.log"
            self._fake_python(fake_python)
            proc = self._run(
                workdir, fake_python, {"FAKE_PYTHON_LOG": str(log)}
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            self.assertNotIn("no TreeGuard tests found", proc.stdout)
            args = log.read_text(encoding="utf-8")
            self.assertIn("-B", args)
            self.assertIn("-m unittest discover", args)
            self.assertIn("-s " + TREEGUARD_TESTS, args)

    def test_real_passing_and_failing_tests_control_the_exit_code(self):
        with tempfile.TemporaryDirectory() as directory:
            workdir = Path(directory)
            tests_dir = workdir / TREEGUARD_TESTS
            tests_dir.mkdir(parents=True)
            sample = tests_dir / "test_sample.py"
            sample.write_text(
                "import unittest\n\n"
                "class SampleTest(unittest.TestCase):\n"
                "    def test_ok(self):\n"
                "        self.assertTrue(True)\n",
                encoding="utf-8",
            )
            passing = self._run(workdir, Path(sys.executable))
            self.assertEqual(
                passing.returncode, 0, msg=passing.stdout + passing.stderr
            )

            sample.write_text(
                "import unittest\n\n"
                "class SampleTest(unittest.TestCase):\n"
                "    def test_bad(self):\n"
                "        self.fail('boom')\n",
                encoding="utf-8",
            )
            failing = self._run(workdir, Path(sys.executable))
            self.assertNotEqual(failing.returncode, 0)


if __name__ == "__main__":
    unittest.main()
