"""Tests for loading llmtool's own trust.json regardless of project selection."""

import hashlib
import json
import os
import unittest
from types import SimpleNamespace
from unittest import mock

from llmtool import trust
from llmtool.own_repository_trust import load_own_repository_trust
from llmtool.trust import TrustConfig, TrustError
from test_trust import TrustFixture


class OwnRepositoryTrustTests(TrustFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ))
        os.environ.pop(trust.PROJECT_ENV, None)
        self.enterContext(mock.patch.object(
            trust.pwd, "getpwuid", return_value=SimpleNamespace(pw_dir=str(self.home))))
        self.own_path = self._write()
        self.own_raw = self.own_path.read_bytes()
        self.projects = {}

    def _register(self, key):
        root = self.home / key
        root.mkdir(mode=0o700, exist_ok=True)
        document = dict(
            self.data, project_id=key, canonical_root=str(root),
            repository={"slug": "example/" + key,
                        "allowed_origins": ["https://github.com/example/" + key + ".git"]},
            repository_identity={"host": "github.com", "repository_id": 12},
            root_identity={k: {"device": 1, "inode": 2}
                           for k in ("canonical_root", "git_dir")},
            target_branch="main", github_identity={"login": "example", "user_id": 3},
            permissions={k: False for k in ("worktree_write", "branch_push",
                                            "pull_request_write", "issue_write", "merge")},
            checks=[], ci_trust=None)
        folder = self.trust_dir / "projects" / key
        folder.parent.mkdir(mode=0o700, exist_ok=True)
        folder.mkdir(mode=0o700, exist_ok=True)
        path = folder / "trust.json"
        raw = json.dumps(document).encode("utf-8")
        path.write_bytes(raw)
        path.chmod(0o600)
        self.projects[key] = {"trust_sha256": hashlib.sha256(raw).hexdigest()}
        registry = self.trust_dir / "registry.json"
        registry.write_text(json.dumps(dict(schema_version=1, projects=self.projects,
                                            legacy_migration=None)), encoding="utf-8")
        registry.chmod(0o600)
        return document, root

    def _assert_own_document(self, result):
        self.assertIs(type(result), TrustConfig)
        self.assertEqual(result.repository["slug"], "example/project")
        self.assertEqual(result.canonical_root, str(self.canonical))
        self.assertEqual(result.workspace_root, str(self.workspace))
        self.assertEqual(result.tasks_root, str(self.tasks))
        self.assertEqual(result.sha256, hashlib.sha256(self.own_raw).hexdigest())
        self.assertEqual(result.binding_sha256, trust._binding(self.data))

    def test_without_selection_equals_loader(self):
        expected = trust.load_trust(home=str(self.home), _allow_root=self.allow_root)
        actual = load_own_repository_trust(home=str(self.home), _allow_root=self.allow_root)
        self.assertIs(type(actual), type(expected))
        self.assertEqual(actual, expected)

    def test_selected_project_loader_before_own(self):
        _, root = self._register("alpha")
        os.environ[trust.PROJECT_ENV] = "alpha"
        selected_before = trust.load_trust(_allow_root=self.allow_root)
        self.assertEqual(selected_before.project_id, "alpha")
        self.assertEqual(selected_before.canonical_root, str(root))

        own = load_own_repository_trust(_allow_root=self.allow_root)
        self._assert_own_document(own)
        self.assertIs(trust._TRUST_CACHE, selected_before)

        selected_after = trust.load_trust(_allow_root=self.allow_root)
        self.assertIs(selected_after, selected_before)
        self.assertEqual(selected_after.repository["slug"], "example/alpha")

    def test_selected_project_own_before_loader(self):
        _, root = self._register("alpha")
        os.environ[trust.PROJECT_ENV] = "alpha"
        own = load_own_repository_trust(_allow_root=self.allow_root)
        self._assert_own_document(own)
        self.assertIsNone(trust._TRUST_CACHE)

        selected = trust.load_trust(_allow_root=self.allow_root)
        self.assertEqual(selected.project_id, "alpha")
        self.assertEqual(selected.repository["slug"], "example/alpha")
        self.assertEqual(selected.canonical_root, str(root))
        self.assertIs(trust._TRUST_CACHE, selected)
        self.assertIs(trust.load_trust(_allow_root=self.allow_root), selected)

    def test_refuses_invalid_own_trust_even_with_valid_selected_project(self):
        self._register("alpha")
        os.environ[trust.PROJECT_ENV] = "alpha"
        selected = trust.load_trust(home=str(self.home), _allow_root=self.allow_root)
        self.assertEqual(selected.project_id, "alpha")

        cases = (
            ("missing", lambda: self.own_path.unlink(), "TRUST_MISSING"),
            ("unsafe_mode", lambda: self._write(mode=0o644), "TRUST_FILE_NOT_PRIVATE"),
            ("malformed", lambda: self._write(raw=b"{"), "TRUST_MALFORMED"),
        )
        for name, corrupt, code in cases:
            with self.subTest(case=name):
                corrupt()
                with self.assertRaises(TrustError) as caught:
                    load_own_repository_trust(home=str(self.home), _allow_root=self.allow_root)
                self.assertEqual(caught.exception.code, code)
                still_selected = trust.load_trust(home=str(self.home), _allow_root=self.allow_root)
                self.assertEqual(still_selected.project_id, "alpha")


if __name__ == "__main__":
    unittest.main()
