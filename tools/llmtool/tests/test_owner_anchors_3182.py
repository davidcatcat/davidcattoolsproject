"""Tests for tools/llmtool/llmtool/owner_anchors.py (invented values only)."""

import ast
import importlib.util
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest import mock

_MODULE_PATH = Path(__file__).resolve().parents[1] / "llmtool" / "owner_anchors.py"


def _load_by_path(name="private_owner_anchors_reader"):
    spec = importlib.util.spec_from_file_location(name, str(_MODULE_PATH))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


oa = _load_by_path()


def _write_anchors(config_dir: Path, payload, *, mode: int = 0o600) -> Path:
    config_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(config_dir, 0o700)
    target = config_dir / oa.ANCHORS_FILENAME
    if isinstance(payload, bytes):
        target.write_bytes(payload)
    elif isinstance(payload, str):
        target.write_text(payload, encoding="utf-8")
    else:
        target.write_text(json.dumps(payload), encoding="utf-8")
    os.chmod(target, mode)
    return target


def _valid_payload():
    return {
        "schema_version": 1,
        "github_logins": {
            "owner": "example-owner",
            "ai": "example-ai-bot",
        },
        "gw_agent_policy": {
            "issue_number": 42,
            "comment_id": 9001,
        },
        "retain_release_issues": [11, 22],
    }


class OwnerAnchorsModuleTest(unittest.TestCase):
    def test_module_imports_only_stdlib_and_nothing_from_package(self):
        tree = ast.parse(_MODULE_PATH.read_text(encoding="utf-8"), filename=str(_MODULE_PATH))
        stdlib = getattr(sys, "stdlib_module_names", None)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".", 1)[0]
                    self.assertNotEqual(top, "llmtool")
                    if stdlib is not None:
                        self.assertIn(top, stdlib)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0)
                if node.module:
                    top = node.module.split(".", 1)[0]
                    self.assertNotEqual(top, "llmtool")
                    if stdlib is not None:
                        self.assertIn(top, stdlib)

    def test_module_contains_no_writer(self):
        source = _MODULE_PATH.read_text(encoding="utf-8")
        for forbidden in (
            "O_WRONLY",
            "O_RDWR",
            "O_CREAT",
            "write_text",
            "write_bytes",
            ".unlink(",
            ".rename(",
            ".replace(",
        ):
            self.assertNotIn(forbidden, source)

    def test_load_by_file_path_returns_immutable_full_value(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            _write_anchors(home / ".config" / "llmtool", _valid_payload())
            anchors = oa.load_owner_anchors(home=str(home))

        self.assertEqual(anchors.schema_version, 1)
        self.assertEqual(anchors.github_logins.owner, "example-owner")
        self.assertEqual(anchors.github_logins.ai, "example-ai-bot")
        self.assertEqual(anchors.gw_agent_policy.issue_number, 42)
        self.assertEqual(anchors.gw_agent_policy.comment_id, 9001)
        self.assertEqual(anchors.retain_release_issues, (11, 22))
        self.assertIsInstance(anchors.retain_release_issues, tuple)

        with self.assertRaises(AttributeError):
            anchors.schema_version = 2
        with self.assertRaises(AttributeError):
            anchors.github_logins.owner = "other-owner"
        with self.assertRaises(AttributeError):
            anchors.gw_agent_policy.issue_number = 99
        with self.assertRaises(AttributeError):
            del anchors.schema_version

    def test_optional_fields_may_be_omitted(self):
        payload = {
            "schema_version": 1,
            "github_logins": {
                "owner": "example-owner",
                "ai": "example-ai-bot",
            },
            "gw_agent_policy": {
                "issue_number": 42,
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            _write_anchors(home / ".config" / "llmtool", payload)
            anchors = oa.load_owner_anchors(home=str(home))

        self.assertIsNone(anchors.gw_agent_policy.comment_id)
        self.assertIsNone(anchors.retain_release_issues)

    def test_ignores_xdg_config_home_and_reads_beside_trust(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            home = base / "home"
            xdg = base / "xdg-cfg"
            _write_anchors(home / ".config" / "llmtool", _valid_payload())
            decoy = _valid_payload()
            decoy["github_logins"]["owner"] = "decoy-owner"
            _write_anchors(xdg, decoy)

            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(xdg)}):
                anchors = oa.load_owner_anchors(home=str(home))
                self.assertEqual(anchors.github_logins.owner, "example-owner")

                fake_pw = mock.Mock(pw_dir=str(home))
                with mock.patch.object(oa.pwd, "getpwuid", return_value=fake_pw):
                    default_anchors = oa.load_owner_anchors()
                self.assertEqual(default_anchors.github_logins.owner, "example-owner")


class OwnerAnchorsFailClosedTest(unittest.TestCase):
    def _assert_error(self, home: Path, expected_code: str, forbidden_values=()):
        with self.assertRaises(oa.OwnerAnchorsError) as ctx:
            oa.load_owner_anchors(home=str(home))
        self.assertEqual(ctx.exception.code, expected_code)
        message = str(ctx.exception)
        self.assertEqual(message, expected_code)
        for secret in forbidden_values:
            self.assertNotIn(secret, message)

    def test_distinct_codes_for_all_required_failure_modes(self):
        codes = {
            oa.CODE_MISSING,
            oa.CODE_NOT_REGULAR_FILE,
            oa.CODE_LINK,
            oa.CODE_NOT_OWNED,
            oa.CODE_READABLE_BY_OTHERS,
            oa.CODE_TOO_LARGE,
            oa.CODE_INVALID,
            oa.CODE_VERSION_UNSUPPORTED,
            oa.CODE_FIELD_INVALID,
        }
        self.assertEqual(len(codes), 9)

    def test_file_absent(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            cfg = home / ".config" / "llmtool"
            cfg.mkdir(parents=True)
            os.chmod(cfg, 0o700)
            self._assert_error(home, oa.CODE_MISSING)

    def test_not_a_regular_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            cfg = home / ".config" / "llmtool"
            cfg.mkdir(parents=True)
            os.chmod(cfg, 0o700)
            target = cfg / oa.ANCHORS_FILENAME
            target.mkdir()
            os.chmod(target, 0o700)
            self._assert_error(home, oa.CODE_NOT_REGULAR_FILE)

    def test_symlink_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            cfg = home / ".config" / "llmtool"
            cfg.mkdir(parents=True)
            os.chmod(cfg, 0o700)
            real_file = cfg / "real.json"
            real_file.write_text(json.dumps(_valid_payload()), encoding="utf-8")
            os.chmod(real_file, 0o600)
            (cfg / oa.ANCHORS_FILENAME).symlink_to(real_file)
            self._assert_error(home, oa.CODE_LINK)

    def test_hardlink_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            cfg = home / ".config" / "llmtool"
            target = _write_anchors(cfg, _valid_payload())
            os.link(target, cfg / "second-link.json")
            self._assert_error(home, oa.CODE_LINK)

    def test_not_owned_by_caller(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            _write_anchors(home / ".config" / "llmtool", _valid_payload())
            real_fstat = os.fstat

            def fake_fstat(fd):
                info = real_fstat(fd)
                if stat.S_ISREG(info.st_mode):
                    values = list(info)
                    values[4] = info.st_uid + 1
                    return os.stat_result(values)
                return info

            with mock.patch.object(oa.os, "fstat", side_effect=fake_fstat):
                self._assert_error(home, oa.CODE_NOT_OWNED)

    def test_readable_by_others(self):
        for bad_mode in (0o640, 0o604, 0o644):
            with tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp).resolve()
                _write_anchors(home / ".config" / "llmtool", _valid_payload(), mode=bad_mode)
                self._assert_error(home, oa.CODE_READABLE_BY_OTHERS)

    def test_file_mode_must_be_0600(self):
        for bad_mode in (0o700, 0o400):
            with tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp).resolve()
                _write_anchors(home / ".config" / "llmtool", _valid_payload(), mode=bad_mode)
                self._assert_error(home, oa.CODE_FILE_NOT_PRIVATE)

    def test_directory_mode_must_be_0700(self):
        for bad_mode in (0o750, 0o755, 0o500):
            with tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp).resolve()
                cfg = home / ".config" / "llmtool"
                _write_anchors(cfg, _valid_payload())
                os.chmod(cfg, bad_mode)
                try:
                    self._assert_error(home, oa.CODE_DIRECTORY_NOT_PRIVATE)
                finally:
                    os.chmod(cfg, 0o700)

    def test_too_large(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            oversized = b"{" + (b" " * (oa.MAX_ANCHORS_BYTES + 1)) + b"}"
            _write_anchors(home / ".config" / "llmtool", oversized)
            self._assert_error(home, oa.CODE_TOO_LARGE)

    def test_not_valid_and_no_leaked_values(self):
        sentinel_owner = "sentinel-owner-value"
        sentinel_ai = "sentinel-ai-value"
        bad_cases = [
            b"",
            b"\xef\xbb\xbf" + json.dumps(_valid_payload()).encode("utf-8"),
            b"\xff\xfe",
            "{not-json",
            f'{{"schema_version": 1, "schema_version": 1, "owner": "{sentinel_owner}"}}',
            '{"schema_version": 1, "x": NaN}',
            [1, 2, 3],
            {
                "schema_version": 1,
                "github_logins": {"owner": sentinel_owner, "ai": sentinel_owner},
                "gw_agent_policy": {"issue_number": 42},
            },
            {
                "schema_version": 1,
                "github_logins": {"owner": "-bad-", "ai": sentinel_ai},
                "gw_agent_policy": {"issue_number": 42},
            },
            {
                "schema_version": 1,
                "github_logins": {"owner": sentinel_owner, "ai": sentinel_ai},
                "gw_agent_policy": {"issue_number": 0},
            },
            {
                "schema_version": 1,
                "github_logins": {"owner": sentinel_owner, "ai": sentinel_ai},
                "gw_agent_policy": {"issue_number": True},
            },
            {
                "schema_version": 1,
                "github_logins": {"owner": sentinel_owner, "ai": sentinel_ai},
                "gw_agent_policy": {"issue_number": 42},
                "retain_release_issues": [],
            },
            {
                "schema_version": 1,
                "github_logins": {"owner": sentinel_owner, "ai": sentinel_ai},
                "gw_agent_policy": {"issue_number": 42},
                "retain_release_issues": [11, 11],
            },
        ]
        for payload in bad_cases:
            with tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp).resolve()
                _write_anchors(home / ".config" / "llmtool", payload)
                self._assert_error(
                    home,
                    oa.CODE_INVALID,
                    forbidden_values=(sentinel_owner, sentinel_ai),
                )

    def test_unknown_version_and_no_leaked_values(self):
        for bad_version in (2, 0, "1", True, None):
            payload = _valid_payload()
            payload["schema_version"] = bad_version
            with tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp).resolve()
                _write_anchors(home / ".config" / "llmtool", payload)
                self._assert_error(
                    home,
                    oa.CODE_VERSION_UNSUPPORTED,
                    forbidden_values=("example-owner", "example-ai-bot", str(bad_version)),
                )

    def test_unknown_or_missing_field_and_no_leaked_values(self):
        missing_top = _valid_payload()
        del missing_top["gw_agent_policy"]

        extra_top = _valid_payload()
        extra_top["unexpected_key"] = "secret-value"

        missing_login = _valid_payload()
        del missing_login["github_logins"]["ai"]

        extra_login = _valid_payload()
        extra_login["github_logins"]["extra"] = "secret-login"

        missing_policy = _valid_payload()
        del missing_policy["gw_agent_policy"]["issue_number"]

        extra_policy = _valid_payload()
        extra_policy["gw_agent_policy"]["extra"] = 123

        for payload in (
            missing_top,
            extra_top,
            missing_login,
            extra_login,
            missing_policy,
            extra_policy,
        ):
            with tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp).resolve()
                _write_anchors(home / ".config" / "llmtool", payload)
                self._assert_error(
                    home,
                    oa.CODE_FIELD_INVALID,
                    forbidden_values=("example-owner", "secret-value", "secret-login"),
                )


if __name__ == "__main__":
    unittest.main()
