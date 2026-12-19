"""Tests for llmtool.github_identity_readiness (A13.4 / #3094 first piece).

Each outcome runs on a temporary home. Logins are synthetic examples; the gh
directory only ever holds a synthetic placeholder file, never sign-in content.
"""

import dataclasses
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from llmtool import github_identity, github_identity_readiness as gir


SYNTHETIC_OWNER = "example-owner"
SYNTHETIC_AI = "example-ai-bot"


def _anchors(owner=SYNTHETIC_OWNER, ai=SYNTHETIC_AI):
    return {"schema_version": 1, "github_logins": {"owner": owner, "ai": ai},
            "gw_agent_policy": {"issue": 120}}


class GitHubIdentityReadinessTests(unittest.TestCase):
    def setUp(self):
        self.home = os.path.realpath(tempfile.mkdtemp(prefix="llmtool-ghid-ready-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        os.chmod(self.home, 0o700)
        self.config = Path(self.home) / ".config"
        self.config.mkdir(mode=0o700)
        self.gh_dir = self.config / "gh-ai"

    def _write_anchors(self, payload):
        directory = self.config / "llmtool"
        directory.mkdir(mode=0o700, exist_ok=True)
        os.chmod(directory, 0o700)
        path = directory / "owner-anchors.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        os.chmod(path, 0o600)

    def _make_gh_dir(self):
        self.gh_dir.mkdir(mode=0o700)
        (self.gh_dir / "hosts.yml").write_text("synthetic placeholder\n", encoding="utf-8")

    def _snapshot(self):
        found = {}
        for root, dirs, files in os.walk(self.home):
            for name in dirs + files:
                path = os.path.join(root, name)
                info = os.lstat(path)
                found[path] = (info.st_mode, info.st_size, info.st_mtime_ns)
        return found

    def _readiness(self, environ=None):
        return gir.github_identity_readiness(self.home, environ or {})

    def _assert_record(self, record, anchors, state, code):
        self.assertEqual(dataclasses.asdict(record), {
            "owner_anchors": anchors,
            "ai_gh_config_dir_state": state,
            "ai_gh_config_dir_code": code,
            "ready": anchors == "OK" and code == "OK",
        })

    def _assert_no_login(self, record):
        text = repr(record) + json.dumps(dataclasses.asdict(record))
        for login in (SYNTHETIC_OWNER, SYNTHETIC_AI):
            self.assertNotIn(login, text)

    def test_ready_reads_nothing_inside_gh_dir_writes_nothing_and_has_no_login(self):
        self._write_anchors(_anchors())
        self._make_gh_dir()
        before = self._snapshot()
        opened = []
        real_open = os.open

        def spy_open(path, *args, **kwargs):
            opened.append(os.fspath(path))
            return real_open(path, *args, **kwargs)

        def refuse(*_args, **_kwargs):
            raise AssertionError("no built-in login fallback and no listing")

        with patch("os.open", spy_open), patch("builtins.open", refuse), \
                patch("os.listdir", refuse), patch("os.scandir", refuse), \
                patch.object(github_identity, "owner_login", refuse), \
                patch.object(github_identity, "ai_login", refuse):
            record = self._readiness()
        self._assert_record(record, "OK", "PRESENT", "OK")
        self.assertTrue(record.ready)
        self.assertNotIn("gh-ai", opened)
        self.assertFalse(any(str(self.gh_dir) in path for path in opened))
        self.assertEqual(self._snapshot(), before)
        self._assert_no_login(record)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            record.ready = False

    def test_owner_anchors_missing_returns_its_code(self):
        self._make_gh_dir()
        self._assert_record(self._readiness(), "OWNER_ANCHORS_MISSING", "PRESENT", "OK")

    def test_owner_anchors_invalid_identity_returns_code_without_login(self):
        self._write_anchors(_anchors(ai=SYNTHETIC_OWNER))
        self._make_gh_dir()
        record = self._readiness()
        self._assert_record(record, "GITHUB_IDENTITY_INVALID", "PRESENT", "OK")
        self._assert_no_login(record)

    def test_gh_dir_missing(self):
        self._write_anchors(_anchors())
        record = self._readiness()
        self._assert_record(record, "OK", "MISSING", "AI_GH_CONFIG_MISSING")
        self.assertFalse(self.gh_dir.exists())

    def test_environment_never_redirects_the_gh_dir(self):
        self._write_anchors(_anchors())
        other = Path(self.home) / "other-gh"
        other.mkdir(mode=0o700)
        record = self._readiness({"GH_CONFIG_DIR": str(other), "HOME": str(other)})
        self._assert_record(record, "OK", "MISSING", "AI_GH_CONFIG_MISSING")

    def test_gh_dir_symlink_is_refused(self):
        self._write_anchors(_anchors())
        target = Path(self.home) / "real-gh"
        target.mkdir(mode=0o700)
        os.symlink(target, self.gh_dir)
        self._assert_record(self._readiness(), "OK", "REFUSED", "AI_GH_CONFIG_SYMLINK")

    def test_gh_dir_regular_file_is_refused(self):
        self._write_anchors(_anchors())
        self.gh_dir.write_text("synthetic placeholder\n", encoding="utf-8")
        self._assert_record(self._readiness(), "OK", "REFUSED", "AI_GH_CONFIG_NOT_DIRECTORY")

    def test_gh_dir_owned_by_another_user_is_refused(self):
        self._write_anchors(_anchors())
        self._make_gh_dir()
        with patch.object(gir, "_effective_uid", return_value=os.geteuid() + 1):
            record = self._readiness()
        self._assert_record(record, "OK", "REFUSED", "AI_GH_CONFIG_NOT_OWNED")

    def test_gh_dir_unreadable_is_refused(self):
        self._write_anchors(_anchors())
        with patch.object(gir.os, "lstat", side_effect=PermissionError()):
            record = self._readiness()
        self._assert_record(record, "OK", "REFUSED", "AI_GH_CONFIG_UNREADABLE")

    def test_relative_home_is_refused(self):
        with self.assertRaises(ValueError):
            gir.github_identity_readiness("relative/home", {})


if __name__ == "__main__":
    unittest.main()
