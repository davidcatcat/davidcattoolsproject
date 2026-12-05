"""#3548: spec_preflight fails on missing companion read paths that task delegate refuses."""

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from llmtool import read_scope_advice  # noqa: E402
from llmtool import task_submission_cli  # noqa: E402
from llmtool.errors import LLMToolError  # noqa: E402

SCRIPT = ROOT / "scripts" / "spec_preflight.py"
_SPEC = importlib.util.spec_from_file_location("spec_preflight_companion_3548", SCRIPT)
spec_preflight = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(spec_preflight)

RULE_JSON = "tools/llmtool/policy.json"
COMPANION_SCRIPT = read_scope_advice.GUIDANCE_DRIFT_CHECK


def _git(root: Path, *args: str) -> None:
    env = dict(
        os.environ,
        GIT_AUTHOR_NAME="t",
        GIT_AUTHOR_EMAIL="t@example.invalid",
        GIT_COMMITTER_NAME="t",
        GIT_COMMITTER_EMAIL="t@example.invalid",
    )
    subprocess.run(
        ["git", "-C", str(root), "-c", "commit.gpgsign=false", *args],
        check=True,
        capture_output=True,
        env=env,
    )


def _base_spec(**extra) -> dict:
    spec = {
        "request": "Update policy rule configuration.",
        "summary": "Update policy rule configuration.",
        "goal": "Adjust rule value in tools/llmtool/policy.json.",
        "acceptance": ["Update tools/llmtool/policy.json."],
        "read": [RULE_JSON],
        "write": [RULE_JSON],
    }
    spec.update(extra)
    return spec


class SpecPreflightCompanionTests(unittest.TestCase):
    def _make_repo(self, *, with_git: bool = False) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        repo = Path(tmp.name)
        (repo / "tools" / "llmtool" / "scripts").mkdir(parents=True)
        (repo / RULE_JSON).write_text('{"schema_version": 1}\n', encoding="utf-8")
        (repo / COMPANION_SCRIPT).write_text("# schema check\n", encoding="utf-8")
        (repo / "CLAUDE.md").write_text("# guidance\n", encoding="utf-8")
        if with_git:
            subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
            _git(repo, "add", "-A")
            _git(repo, "commit", "-qm", "base")
        return repo

    def _run_main(self, spec: dict, repo: Path) -> tuple[int, str, str]:
        with tempfile.TemporaryDirectory() as tmp:
            spec_file = Path(tmp) / "spec.json"
            spec_file.write_text(json.dumps(spec), encoding="utf-8")
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                status = spec_preflight.main([str(spec_file), "--repo", str(repo)])
            return status, out.getvalue(), err.getvalue()

    def test_missing_companion_read_fails_with_delegate_refusal_filenames(self):
        repo = self._make_repo()
        spec = _base_spec()

        store = mock.Mock()
        store.get.return_value = {"pm_assignment": {"goal": spec["goal"]}}
        args = types.SimpleNamespace(
            task_id="1" * 32,
            acceptance=spec["acceptance"],
            repair_packet=None,
            reassign_from=None,
            high_debug_task=None,
            read_path=spec["read"],
            write_path=spec["write"],
            cwd=str(repo),
            provider="agy",
        )
        with self.assertRaises(LLMToolError) as ctx:
            task_submission_cli._delegate_with_scope_advice(args, store, lambda: 0)
        delegate_msg = str(ctx.exception)
        self.assertIn(task_submission_cli.DELEGATE_COMPANION_READ_MISSING, delegate_msg)
        self.assertIn(COMPANION_SCRIPT, delegate_msg)

        failures = spec_preflight.check_read_scope(spec, repo)
        self.assertEqual(failures, [f"companion_read_missing:{COMPANION_SCRIPT}"])

        status, out, _err = self._run_main(spec, repo)
        self.assertEqual(status, 1)
        self.assertEqual(out, f"SPEC_PREFLIGHT_FAIL:companion_read_missing:{COMPANION_SCRIPT}\n")
        self.assertIn(COMPANION_SCRIPT, out)

    def test_uses_same_blocking_companion_rule_as_delegate(self):
        repo = self._make_repo()
        spec = _base_spec(
            goal="Update plain spec without companion gap.",
            acceptance=["Return clean output."],
            read=[],
            write=[],
        )
        synthetic_path = "tools/llmtool/scripts/synthetic_companion.py"

        with mock.patch.object(
            read_scope_advice,
            "blocking_companion_read_paths",
            return_value=[synthetic_path],
        ) as patched:
            status, out, _err = self._run_main(spec, repo)

        patched.assert_called_once()
        self.assertEqual(status, 1)
        self.assertEqual(out, f"SPEC_PREFLIGHT_FAIL:companion_read_missing:{synthetic_path}\n")

    def test_non_blocking_advice_stays_advisory(self):
        repo = self._make_repo(with_git=True)
        (repo / "docs").mkdir(parents=True)
        (repo / "docs" / "extra.md").write_text("# extra\n", encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "add extra")

        # COMPANION_WRITE (CLAUDE.md without tools/llmtool/guidance-drift.json) is advice only.
        companion_write_spec = _base_spec(
            goal="Update CLAUDE.md.",
            acceptance=["Update CLAUDE.md."],
            read=["CLAUDE.md"],
            write=["CLAUDE.md"],
        )
        status, out, err = self._run_main(companion_write_spec, repo)
        self.assertEqual((status, out), (0, "SPEC_PREFLIGHT_OK\n"))
        self.assertIn(
            f"SPEC_PREFLIGHT_ADVICE:{read_scope_advice.COMPANION_WRITE} "
            f"{read_scope_advice.GUIDANCE_DRIFT_JSON}",
            err,
        )

        # READ_MISSING (goal mentions docs/extra.md not in read) is advice only.
        read_missing_spec = _base_spec(
            goal="Update CLAUDE.md using docs/extra.md.",
            acceptance=["Update CLAUDE.md."],
            read=["CLAUDE.md"],
            write=["CLAUDE.md", read_scope_advice.GUIDANCE_DRIFT_JSON],
        )
        status, out, err = self._run_main(read_missing_spec, repo)
        self.assertEqual((status, out), (0, "SPEC_PREFLIGHT_OK\n"))
        self.assertIn(f"SPEC_PREFLIGHT_ADVICE:{read_scope_advice.READ_MISSING} docs/extra.md", err)

    def test_clean_spec_and_adding_companion_to_read_or_write_pass(self):
        repo = self._make_repo()

        clean_spec = _base_spec(
            goal="Update CLAUDE.md.",
            acceptance=["Update CLAUDE.md."],
            read=["CLAUDE.md"],
            write=["CLAUDE.md", read_scope_advice.GUIDANCE_DRIFT_JSON],
        )
        self.assertEqual(self._run_main(clean_spec, repo), (0, "SPEC_PREFLIGHT_OK\n", ""))

        # Adding the named companion file to read makes the failing spec pass.
        with_read = _base_spec(read=[RULE_JSON, COMPANION_SCRIPT])
        self.assertEqual(spec_preflight.check_read_scope(with_read, repo), [])
        self.assertEqual(self._run_main(with_read, repo), (0, "SPEC_PREFLIGHT_OK\n", ""))

        # Adding the named companion file to write also makes the failing spec pass.
        # Writing a .py file under tools/ also requires a test module in read.
        dummy_test = "tools/llmtool/tests/test_dummy.py"
        (repo / "tools" / "llmtool" / "tests").mkdir(parents=True)
        (repo / dummy_test).write_text("# test\n", encoding="utf-8")
        with_write = _base_spec(
            read=[RULE_JSON, dummy_test],
            write=[RULE_JSON, COMPANION_SCRIPT],
        )
        self.assertEqual(spec_preflight.check_read_scope(with_write, repo), [])
        self.assertEqual(self._run_main(with_write, repo), (0, "SPEC_PREFLIGHT_OK\n", ""))

    def test_advice_computation_error_reports_no_companion_failure(self):
        repo = self._make_repo()
        spec = _base_spec()

        with mock.patch.object(
            read_scope_advice, "spec_advice_items", side_effect=RuntimeError("boom")
        ):
            self.assertEqual(spec_preflight.check_read_scope(spec, repo), [])
            self.assertEqual(self._run_main(spec, repo), (0, "SPEC_PREFLIGHT_OK\n", ""))

        with mock.patch.object(
            read_scope_advice, "blocking_companion_read_paths", side_effect=RuntimeError("boom")
        ):
            self.assertEqual(spec_preflight.check_read_scope(spec, repo), [])
            status, out, err = self._run_main(spec, repo)
            self.assertEqual((status, out), (0, "SPEC_PREFLIGHT_OK\n"))
            self.assertIn(
                f"SPEC_PREFLIGHT_ADVICE:{read_scope_advice.COMPANION_READ} {COMPANION_SCRIPT}",
                err,
            )


if __name__ == "__main__":
    unittest.main()
