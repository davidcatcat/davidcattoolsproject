"""#2793: the selected project's declaration is carried by its loaded config."""

import hashlib
import json
import os
import unittest

from llmtool.project_active_selection import load_selected
from llmtool.project_provider_allowance import (
    ProviderDecision, config_provider_allowance, project_provider_allowance)
from llmtool.reviewer_families import REVIEWER_FAMILIES
from test_trust import TrustFixture

ROUTES = ("codex", "codex-developer", "claude-developer", "opencode-developer", "agy",
          "claude-reviewer", "codex-reviewer", "agy-reviewer", "gw-agent")
ALLOWED = ProviderDecision(True, None)
NOT_ALLOWED = ProviderDecision(False, "PROJECT_PROVIDER_NOT_ALLOWED")
UNDECLARED = ProviderDecision(False, "PROJECT_PROVIDER_UNDECLARED")


class LoadedDeclarationTests(TrustFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self._write()
        self.projects = {}

    def register(self, key, **changes):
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
        document.update(changes)
        folder = self.trust_dir / "projects" / key
        folder.parent.mkdir(mode=0o700, exist_ok=True)
        folder.mkdir(mode=0o700, exist_ok=True)
        path = folder / "trust.json"
        raw = json.dumps(document).encode()
        path.write_bytes(raw)
        path.chmod(0o600)
        self.projects[key] = {"trust_sha256": hashlib.sha256(raw).hexdigest()}
        registry = self.trust_dir / "registry.json"
        registry.write_text(json.dumps(dict(schema_version=1, projects=self.projects,
                                            legacy_migration=None)), encoding="utf-8")
        registry.chmod(0o600)
        return document

    def load(self, key):
        return load_selected(key, str(self.home), os.geteuid())

    def test_config_carries_declaration_and_decides_as_the_record(self):
        declared = self.register("alpha", data_class="INTERNAL",
                                 allowed_providers=["codex", "claude"])
        undeclared = self.register("beta")
        alpha, beta = self.load("alpha"), self.load("beta")
        self.assertEqual((alpha.data_class, alpha.allowed_providers),
                         ("INTERNAL", ("codex", "claude")))
        self.assertEqual((beta.data_class, beta.allowed_providers), (None, None))
        for record, config in ((declared, alpha), (undeclared, beta)):
            for route in ROUTES:
                with self.subTest(project=config.project_id, route=route):
                    self.assertEqual(config_provider_allowance(config, route),
                                     project_provider_allowance(record, route))
        self.assertEqual(config_provider_allowance(alpha, "codex-developer"), ALLOWED)
        self.assertEqual(config_provider_allowance(alpha, "agy"), NOT_ALLOWED)
        self.assertEqual(config_provider_allowance(beta, "codex-developer"), UNDECLARED)

    def test_agy_reviewer_needs_agy_on_the_list(self):
        self.register("alpha", data_class="INTERNAL", allowed_providers=["agy"])
        self.register("beta", data_class="INTERNAL", allowed_providers=["claude"])
        self.assertEqual(config_provider_allowance(self.load("alpha"), "agy-reviewer"), ALLOWED)
        self.assertEqual(config_provider_allowance(self.load("beta"), "agy-reviewer"),
                         NOT_ALLOWED)
        # The cross-family Reviewer choice still treats agy-reviewer as Claude.
        self.assertEqual(REVIEWER_FAMILIES["agy-reviewer"], "claude")


if __name__ == "__main__":
    unittest.main()
