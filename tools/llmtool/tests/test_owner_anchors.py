"""Tests for llmtool.owner_anchors (A13.0 owner-anchors.json reader and preflight)."""

import ast
import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

from llmtool import owner_anchors


_STDLIB_FALLBACK = frozenset({
    "__future__", "argparse", "dataclasses", "hashlib", "json", "os", "pwd",
    "re", "stat", "sys", "typing",
})


def _valid_payload(**overrides):
    data = {
        "schema_version": 1,
        "github_logins": {
            "owner": "example-owner",
            "ai": "example-ai-bot",
        },
        "gw_agent_policy": {
            "issue": 120,
            "comment_id": 6760670167,
        },
        "retain_release_issues": [289, 529],
    }
    data.update(overrides)
    return data


class OwnerAnchorsTests(unittest.TestCase):
    def setUp(self):
        self._raw_tmp = tempfile.mkdtemp(prefix="llmtool-anchors-test-")
        self.home = os.path.realpath(self._raw_tmp)
        os.chmod(self.home, 0o700)
        self.config_root = Path(self.home) / ".config"
        self.llmtool_dir = self.config_root / "llmtool"
        self.config_root.mkdir(mode=0o700)
        self.llmtool_dir.mkdir(mode=0o700)
        os.chmod(self.config_root, 0o700)
        os.chmod(self.llmtool_dir, 0o700)
        self.anchors_path = self.llmtool_dir / "owner-anchors.json"

    def tearDown(self):
        for root, dirs, files in os.walk(self.home, topdown=False):
            for name in files:
                path = Path(root) / name
                if not path.is_symlink():
                    try:
                        os.chmod(path, 0o600)
                    except OSError:
                        pass
            for name in dirs:
                path = Path(root) / name
                if not path.is_symlink():
                    try:
                        os.chmod(path, 0o700)
                    except OSError:
                        pass
        shutil.rmtree(self.home, ignore_errors=True)

    def _write_raw(self, raw_bytes: bytes, mode: int = 0o600):
        if os.path.lexists(self.anchors_path):
            if not self.anchors_path.is_symlink():
                os.chmod(self.anchors_path, 0o600)
            else:
                self.anchors_path.unlink()
        self.anchors_path.write_bytes(raw_bytes)
        os.chmod(self.anchors_path, mode)

    def _write_json(self, payload, mode: int = 0o600):
        raw = json.dumps(payload).encode("utf-8")
        self._write_raw(raw, mode=mode)
        return raw

    def _assert_error(self, expected_code: str, home: str = None):
        with self.assertRaises(owner_anchors.OwnerAnchorsError) as caught:
            owner_anchors.load_owner_anchors(home=self.home if home is None else home)
        self.assertEqual(caught.exception.code, expected_code)

    # -- Valid cases -----------------------------------------------------

    def test_valid_file_reads_all_values(self):
        raw = self._write_json(_valid_payload())
        loaded = owner_anchors.load_owner_anchors(home=self.home)
        self.assertEqual(loaded.schema_version, 1)
        self.assertEqual(loaded.github_logins.owner, "example-owner")
        self.assertEqual(loaded.github_logins.ai, "example-ai-bot")
        self.assertEqual(loaded.gw_agent_policy.issue, 120)
        self.assertEqual(loaded.gw_agent_policy.comment_id, 6760670167)
        self.assertEqual(loaded.retain_release_issues, (289, 529))
        self.assertEqual(loaded.sha256, hashlib.sha256(raw).hexdigest())

    def test_valid_file_with_optional_fields_omitted(self):
        payload = _valid_payload()
        del payload["retain_release_issues"]
        payload["gw_agent_policy"] = {"issue": 120}
        self._write_json(payload)
        loaded = owner_anchors.load_owner_anchors(home=self.home)
        self.assertIsNone(loaded.gw_agent_policy.comment_id)
        self.assertIsNone(loaded.retain_release_issues)

    def test_file_with_logins_only_accepted_by_loader_and_preflight(self):
        self._write_json({
            "schema_version": 1,
            "github_logins": {
                "owner": "example-owner",
                "ai": "example-ai-bot",
            },
        })
        loaded = owner_anchors.load_owner_anchors(home=self.home)
        self.assertEqual(loaded.schema_version, 1)
        self.assertEqual(loaded.github_logins, owner_anchors.GitHubLogins("example-owner", "example-ai-bot"))
        self.assertIsNone(loaded.gw_agent_policy)
        self.assertIsNone(loaded.retain_release_issues)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = owner_anchors.main(["--home", self.home])
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue(), "OK\n")
        self.assertEqual(err.getvalue(), "")

    def test_gw_agent_policy_issue_accepts_whole_number_range(self):
        for issue in (1, 119, 120, 121, 10**9):
            with self.subTest(issue=issue):
                self._write_json(_valid_payload(gw_agent_policy={"issue": issue}))
                loaded = owner_anchors.load_owner_anchors(home=self.home)
                self.assertEqual(loaded.gw_agent_policy.issue, issue)
                self.assertIsNone(loaded.gw_agent_policy.comment_id)

    # -- Hardening rules -------------------------------------------------

    def test_hardening_directory_mode_and_ancestor_mode(self):
        self._write_json(_valid_payload())
        os.chmod(self.llmtool_dir, 0o755)
        self._assert_error("OWNER_ANCHORS_DIRECTORY_NOT_PRIVATE")

        os.chmod(self.llmtool_dir, 0o700)
        os.chmod(self.config_root, 0o775)
        self._assert_error("OWNER_ANCHORS_ANCESTOR_INVALID")

        os.chmod(self.config_root, 0o700)
        os.chmod(self.home, 0o777)
        self._assert_error("OWNER_ANCHORS_ANCESTOR_INVALID")

    def test_hardening_ancestor_with_dot_git(self):
        self._write_json(_valid_payload())
        for parent in (Path(self.home), self.config_root, self.llmtool_dir):
            dot_git = parent / ".git"
            dot_git.mkdir()
            try:
                self._assert_error("OWNER_ANCHORS_INSIDE_WORKTREE")
            finally:
                dot_git.rmdir()

    def test_hardening_file_mode(self):
        for bad_mode in (0o644, 0o640, 0o400, 0o660):
            with self.subTest(mode=oct(bad_mode)):
                self._write_json(_valid_payload(), mode=bad_mode)
                self._assert_error("OWNER_ANCHORS_FILE_NOT_PRIVATE")

    def test_hardening_link_count(self):
        self._write_json(_valid_payload())
        hard_link = self.llmtool_dir / "owner-anchors-link.json"
        os.link(self.anchors_path, hard_link)
        self._assert_error("OWNER_ANCHORS_FILE_NOT_PRIVATE")

    def test_hardening_size_empty_and_too_large(self):
        self._write_raw(b"")
        self._assert_error("OWNER_ANCHORS_TOO_LARGE")

        self._write_raw(b" " * (owner_anchors.MAX_ANCHORS_BYTES + 1))
        self._assert_error("OWNER_ANCHORS_TOO_LARGE")

    def test_hardening_changed_during_read(self):
        self._write_json(_valid_payload())
        real_read = os.read

        def short_read(fd, n):
            data = real_read(fd, n)
            return data[:-1] if len(data) > 1 else data

        with patch("llmtool.owner_anchors.os.read", side_effect=short_read):
            self._assert_error("OWNER_ANCHORS_CHANGED_DURING_READ")

    def test_hardening_symlinks(self):
        target = Path(self.home) / "real-anchors.json"
        target.write_bytes(json.dumps(_valid_payload()).encode("utf-8"))
        os.chmod(target, 0o600)

        self.anchors_path.symlink_to(target)
        self._assert_error("OWNER_ANCHORS_FILE_NOT_PRIVATE")
        self.anchors_path.unlink()

        shutil.rmtree(self.llmtool_dir)
        real_dir = Path(self.home) / "real-llmtool"
        real_dir.mkdir(mode=0o700)
        self.llmtool_dir.symlink_to(real_dir)
        self._assert_error("OWNER_ANCHORS_ANCESTOR_INVALID")

        symlink_home = Path(self.home) / "symlink-home"
        symlink_home.symlink_to(self.home)
        try:
            self._assert_error("OWNER_ANCHORS_HOME_INVALID", home=str(symlink_home))
        finally:
            symlink_home.unlink()

    def test_missing_file_and_directory(self):
        self._assert_error("OWNER_ANCHORS_MISSING")
        self.llmtool_dir.rmdir()
        self._assert_error("OWNER_ANCHORS_MISSING")

    def test_platform_and_identity_guards(self):
        self._write_json(_valid_payload())
        with patch("llmtool.owner_anchors._HAS_DIR_FD_SUPPORT", False):
            self._assert_error("OWNER_ANCHORS_UNSUPPORTED_PLATFORM")
        with patch("llmtool.owner_anchors.os.geteuid", return_value=0), \
                patch("llmtool.owner_anchors.os.getuid", return_value=0):
            self._assert_error("OWNER_ANCHORS_IDENTITY_INVALID")
        with patch("llmtool.owner_anchors.os.geteuid", return_value=1000), \
                patch("llmtool.owner_anchors.os.getuid", return_value=1001):
            self._assert_error("OWNER_ANCHORS_IDENTITY_INVALID")

    # -- Schema & content validation -------------------------------------

    def test_unknown_keys_refused(self):
        cases = [
            _valid_payload(extra="x"),
            _valid_payload(github_logins={"owner": "example-owner", "ai": "example-ai-bot", "extra": "x"}),
            _valid_payload(gw_agent_policy={"issue": 120, "extra": 1}),
        ]
        for payload in cases:
            with self.subTest(payload=payload):
                self._write_json(payload)
                self._assert_error("OWNER_ANCHORS_SCHEMA_INVALID")

    def test_missing_required_keys_refused(self):
        for key in ("schema_version", "github_logins"):
            with self.subTest(missing=key):
                payload = _valid_payload()
                del payload[key]
                self._write_json(payload)
                self._assert_error("OWNER_ANCHORS_SCHEMA_INVALID")

        for subkey in ("owner", "ai"):
            with self.subTest(missing_login=subkey):
                payload = _valid_payload()
                del payload["github_logins"][subkey]
                self._write_json(payload)
                self._assert_error("OWNER_ANCHORS_SCHEMA_INVALID")

        payload = _valid_payload()
        del payload["gw_agent_policy"]["issue"]
        self._write_json(payload)
        self._assert_error("OWNER_ANCHORS_SCHEMA_INVALID")

    def test_wrong_schema_version_refused(self):
        for bad_version in (0, 2, "1", True, None):
            with self.subTest(version=bad_version):
                self._write_json(_valid_payload(schema_version=bad_version))
                self._assert_error("OWNER_ANCHORS_SCHEMA_VERSION_UNSUPPORTED")

    def test_malformed_or_equal_logins_refused_with_github_identity_invalid(self):
        bad_pairs = [
            ("example-owner", "example-owner"),
            ("", "example-ai-bot"),
            ("-bad", "example-ai-bot"),
            ("bad-", "example-ai-bot"),
            ("bad login", "example-ai-bot"),
            ("a" * 40, "example-ai-bot"),
            (123, "example-ai-bot"),
            ("example-owner", None),
        ]
        for owner, ai in bad_pairs:
            with self.subTest(owner=owner, ai=ai):
                self._write_json(_valid_payload(github_logins={"owner": owner, "ai": ai}))
                self._assert_error("GITHUB_IDENTITY_INVALID")

    def test_invalid_issue_list_and_policy_numbers_refused(self):
        for bad_issues in (
            [],
            [1, 2, 3, 4, 5, 6, 7, 8, 9],
            [289, 289],
            [0],
            [-1],
            [True],
            ["289"],
            [10**9 + 1],
            None,
            "289",
        ):
            with self.subTest(retain_release_issues=bad_issues):
                self._write_json(_valid_payload(retain_release_issues=bad_issues))
                self._assert_error("OWNER_ANCHORS_SCHEMA_INVALID")

        for bad_issue in (0, -1, 10**9 + 1, True, "120", 120.5, None):
            with self.subTest(issue=bad_issue):
                self._write_json(_valid_payload(gw_agent_policy={"issue": bad_issue}))
                self._assert_error("OWNER_ANCHORS_SCHEMA_INVALID")

        for bad_policy in (None, [], "issue", {"comment_id": 1}):
            with self.subTest(gw_agent_policy=bad_policy):
                self._write_json(_valid_payload(gw_agent_policy=bad_policy))
                self._assert_error("OWNER_ANCHORS_SCHEMA_INVALID")

        for bad_comment in (0, -1, True, "120", 10**15 + 1, None):
            with self.subTest(comment_id=bad_comment):
                self._write_json(_valid_payload(gw_agent_policy={"issue": 120, "comment_id": bad_comment}))
                self._assert_error("OWNER_ANCHORS_SCHEMA_INVALID")

    def test_malformed_json_refused(self):
        for raw in (
            b"{bad json",
            b"\xef\xbb\xbf" + json.dumps(_valid_payload()).encode("utf-8"),
            b'{"schema_version": 1, "schema_version": 1}',
            b'{"schema_version": NaN}',
            b"[" * 40 + b"]" * 40,
        ):
            with self.subTest(raw=raw[:24]):
                self._write_raw(raw)
                self._assert_error("OWNER_ANCHORS_MALFORMED")

    # -- Preflight -------------------------------------------------------

    def test_preflight_prints_ok_or_fixed_code_and_never_prints_values_or_paths(self):
        self._write_json(_valid_payload())
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = owner_anchors.main(["--home", self.home])
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue(), "OK\n")
        self.assertEqual(err.getvalue(), "")

        self._write_json(_valid_payload(github_logins={"owner": "example-owner", "ai": "example-owner"}))
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = owner_anchors.main(["--home", self.home])
        self.assertEqual(code, 1)
        self.assertEqual(out.getvalue(), "GITHUB_IDENTITY_INVALID\n")
        self.assertEqual(err.getvalue(), "")

        combined = out.getvalue() + err.getvalue()
        for sensitive in ("example-owner", "example-ai-bot", "120", "6760670167", "289", "529", self.home):
            self.assertNotIn(sensitive, combined)

    def test_preflight_runnable_as_module(self):
        self._write_json(_valid_payload())
        out, err = io.StringIO(), io.StringIO()
        with patch.dict(sys.modules), \
                patch.object(sys, "argv", ["llmtool.owner_anchors", "--home", self.home]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            sys.modules.pop("llmtool.owner_anchors", None)
            with self.assertRaises(SystemExit) as caught:
                runpy.run_module("llmtool.owner_anchors", run_name="__main__")
        self.assertEqual(caught.exception.code, 0)
        self.assertEqual(out.getvalue(), "OK\n")
        self.assertEqual(err.getvalue(), "")

    def test_preflight_argument_errors_return_fixed_code_without_echoing_input(self):
        self._write_json(_valid_payload())
        path_arg = "/tmp/private-anchors-path/owner"
        login_arg = "example-owner"
        bad_argvs = [
            ["--unknown"],
            ["-x"],
            ["--help"],
            ["-h"],
            ["--help", path_arg, login_arg],
            ["--home", self.home, "--help"],
            ["--ho", self.home],
            ["--home"],
            [path_arg, login_arg],
            ["--home", self.home, path_arg, login_arg],
        ]
        for argv in bad_argvs:
            with self.subTest(argv=argv):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = owner_anchors.main(argv)
                self.assertEqual(code, 1)
                self.assertEqual(out.getvalue(), "OWNER_ANCHORS_ARGS_INVALID\n")
                self.assertEqual(err.getvalue(), "")
                for sensitive in (path_arg, login_arg, self.home):
                    self.assertNotIn(sensitive, out.getvalue())
                    self.assertNotIn(sensitive, err.getvalue())

        out, err = io.StringIO(), io.StringIO()
        with patch.dict(sys.modules), \
                patch.object(sys, "argv", ["llmtool.owner_anchors", path_arg, login_arg]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            sys.modules.pop("llmtool.owner_anchors", None)
            with self.assertRaises(SystemExit) as caught:
                runpy.run_module("llmtool.owner_anchors", run_name="__main__")
        self.assertEqual(caught.exception.code, 1)
        self.assertEqual(out.getvalue(), "OWNER_ANCHORS_ARGS_INVALID\n")
        self.assertEqual(err.getvalue(), "")
        for sensitive in (path_arg, login_arg):
            self.assertNotIn(sensitive, out.getvalue())
            self.assertNotIn(sensitive, err.getvalue())

    # -- Stdlib-only and import-time isolation ---------------------------

    def test_module_imports_only_stdlib(self):
        module_path = Path(__file__).resolve().parents[1] / "llmtool" / "owner_anchors.py"
        tree = ast.parse(module_path.read_text(encoding="utf-8"), filename=str(module_path))
        stdlib = getattr(sys, "stdlib_module_names", _STDLIB_FALLBACK)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".", 1)[0]
                    self.assertIn(top, stdlib, alias.name)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0, "relative imports are forbidden")
                self.assertIsNotNone(node.module)
                top = node.module.split(".", 1)[0]
                self.assertIn(top, stdlib, node.module)

    def test_importing_module_reads_no_file(self):
        module_path = Path(__file__).resolve().parents[1] / "llmtool" / "owner_anchors.py"
        spec = importlib.util.spec_from_file_location("_test_private_owner_anchors", module_path)
        self.assertIsNotNone(spec)
        module = importlib.util.module_from_spec(spec)
        with patch("os.open", side_effect=AssertionError("os.open called at import")), \
                patch("builtins.open", side_effect=AssertionError("open called at import")), \
                patch("pwd.getpwuid", side_effect=AssertionError("getpwuid called at import")):
            spec.loader.exec_module(module)
        self.assertTrue(hasattr(module, "load_owner_anchors"))


if __name__ == "__main__":
    unittest.main()
