"""The GitHub logins come only from the trusted repository configuration (#2793).

No test reads a real trust.json: ``trust.load_trust`` is patched with a fixture
``TrustConfig``. The logins below are this repository's public account names,
not credentials.
"""

import ast
import copy
import dataclasses
import importlib.util
from pathlib import Path
import sys
from types import MappingProxyType
import unittest
from unittest.mock import patch

import review_trust_fixture
from llmtool import github_identity, trust


THIS_REPOSITORY_OWNER = "davidcatcat"
THIS_REPOSITORY_AI = "ddavidccatssun"
_SOURCE = Path(__file__).resolve().parents[1] / "llmtool" / "github_identity.py"
_FIXED_CODE = "GITHUB_IDENTITY_INVALID"


def trust_with_logins(owner=THIS_REPOSITORY_OWNER, ai=THIS_REPOSITORY_AI):
    """Fixture TrustConfig whose trusted ``github_logins`` are the given pair."""
    return dataclasses.replace(
        review_trust_fixture.make_trust(),
        github_logins=MappingProxyType({"owner": owner, "ai": ai}))


def use_logins(owner=THIS_REPOSITORY_OWNER, ai=THIS_REPOSITORY_AI):
    """Patch ``trust.load_trust`` to return this repository's trusted logins."""
    return review_trust_fixture.use_trust(trust_with_logins(owner, ai))


class ThisRepositoryDecisionTests(unittest.TestCase):
    def test_trusted_values_reproduce_the_current_decisions(self):
        with use_logins():
            self.assertEqual(github_identity.owner_login(), "davidcatcat")
            self.assertEqual(github_identity.ai_login(), "ddavidccatssun")
            identity = github_identity.github_identity("/Users/example")
        self.assertEqual(identity.owner_login, "davidcatcat")
        self.assertEqual(identity.ai_login, "ddavidccatssun")
        self.assertEqual(identity.ai_gh_config_dir, "/Users/example/.config/gh-ai")

    def test_values_follow_the_trusted_configuration(self):
        with use_logins("example-owner", "example-ai"):
            self.assertEqual(github_identity.owner_login(), "example-owner")
            self.assertEqual(github_identity.ai_login(), "example-ai")


class FailClosedTests(unittest.TestCase):
    def assertRefused(self, call, *leaked):
        with self.assertRaises(github_identity.GitHubIdentityError) as caught:
            call()
        error = caught.exception
        self.assertEqual(error.code, _FIXED_CODE)
        self.assertEqual(str(error), _FIXED_CODE)
        self.assertEqual(error.args, (_FIXED_CODE,))
        for value in leaked:
            self.assertNotIn(value, repr(error))
        self.assertIsNone(error.__cause__)
        # No chained trust or loader detail is shown.
        self.assertTrue(error.__context__ is None or error.__suppress_context__)

    def refuse_every_entry_point(self, *leaked):
        for call in (github_identity.owner_login, github_identity.ai_login,
                     lambda: github_identity.github_identity("/Users/example")):
            with self.subTest(call=getattr(call, "__name__", "github_identity")):
                self.assertRefused(call, *leaked)

    def test_missing_trusted_logins_refuse(self):
        config = review_trust_fixture.make_trust()
        self.assertIsNone(config.github_logins)
        with review_trust_fixture.use_trust(config):
            self.refuse_every_entry_point()

    def test_trust_loader_failure_refuses_without_trust_detail(self):
        with patch.object(trust, "load_trust", side_effect=trust.TrustError("TRUST_MISSING")):
            self.refuse_every_entry_point("TRUST_MISSING")

    def test_unexpected_loader_failure_refuses(self):
        with patch.object(trust, "load_trust", side_effect=RuntimeError("detail-text")):
            self.refuse_every_entry_point("detail-text")

    def test_invalid_or_duplicate_values_refuse_without_the_value(self):
        cases = (
            ("bad login", THIS_REPOSITORY_AI),
            (THIS_REPOSITORY_OWNER, "bad/login"),
            ("same-login", "same-login"),
            ("", THIS_REPOSITORY_AI),
            ("-leading", THIS_REPOSITORY_AI),
            ("a" * 40, THIS_REPOSITORY_AI),
            (7, THIS_REPOSITORY_AI),
            (THIS_REPOSITORY_OWNER, None),
        )
        for owner, ai in cases:
            with self.subTest(owner=owner, ai=ai):
                with use_logins(owner, ai):
                    self.refuse_every_entry_point(
                        *(value for value in (owner, ai) if type(value) is str and value))

    def test_malformed_logins_container_refuses(self):
        for logins in ({}, {"owner": THIS_REPOSITORY_OWNER}, {"ai": THIS_REPOSITORY_AI},
                       "not-a-mapping", ()):
            with self.subTest(logins=logins):
                config = dataclasses.replace(review_trust_fixture.make_trust(),
                                             github_logins=logins)
                with review_trust_fixture.use_trust(config):
                    self.refuse_every_entry_point()


class SourceTests(unittest.TestCase):
    def test_source_names_no_login(self):
        source = _SOURCE.read_text(encoding="utf-8")
        for login in (THIS_REPOSITORY_OWNER, THIS_REPOSITORY_AI):
            self.assertNotIn(login, source)
        self.assertFalse(hasattr(github_identity, "_GITHUB_LOGINS"))

    def test_source_has_no_package_relative_import(self):
        tree = ast.parse(_SOURCE.read_text(encoding="utf-8"))
        relative = [node.lineno for node in ast.walk(tree)
                    if isinstance(node, ast.ImportFrom) and node.level]
        self.assertEqual(relative, [])


class StandaloneLoadTests(unittest.TestCase):
    """The monitor loads github_identity.py by path, without the llmtool package."""

    NAME = "_test_standalone_github_identity"

    def load(self):
        spec = importlib.util.spec_from_file_location(self.NAME, _SOURCE)
        module = importlib.util.module_from_spec(spec)
        sys.modules[self.NAME] = module
        self.addCleanup(sys.modules.pop, self.NAME, None)
        self.addCleanup(sys.modules.pop, github_identity._STANDALONE_TRUST_NAME, None)
        spec.loader.exec_module(module)
        return module

    def test_standalone_module_reads_the_trusted_logins(self):
        module = self.load()
        self.assertFalse(module.__package__)
        standalone_trust = module._trust_module()
        self.assertIsNot(standalone_trust, trust)
        self.assertIn(module._STANDALONE_TRUST_NAME, sys.modules)
        with patch.object(standalone_trust, "load_trust",
                          return_value=trust_with_logins()):
            self.assertEqual((module.owner_login(), module.ai_login()),
                             (THIS_REPOSITORY_OWNER, THIS_REPOSITORY_AI))
            # The shape the monitor builds from this interface.
            self.assertEqual(frozenset((module.owner_login(), module.ai_login())),
                             frozenset((THIS_REPOSITORY_OWNER, THIS_REPOSITORY_AI)))
            identity = module.github_identity("/Users/example")
        self.assertEqual((identity.owner_login, identity.ai_login),
                         (THIS_REPOSITORY_OWNER, THIS_REPOSITORY_AI))

    def test_standalone_module_fails_closed_without_trusted_logins(self):
        module = self.load()
        standalone_trust = module._trust_module()
        with patch.object(standalone_trust, "load_trust",
                          side_effect=standalone_trust.TrustError("TRUST_MISSING")):
            with self.assertRaises(module.GitHubIdentityError) as caught:
                module.owner_login()
        self.assertEqual(caught.exception.code, _FIXED_CODE)
        self.assertNotIn("TRUST_MISSING", repr(caught.exception))

    def test_standalone_trust_load_failure_refuses(self):
        module = self.load()
        with patch.object(module, "_standalone_trust", None), \
                patch.object(module.importlib.util, "spec_from_file_location",
                             return_value=None):
            with self.assertRaises(module.GitHubIdentityError) as caught:
                module.ai_login()
        self.assertEqual(caught.exception.code, _FIXED_CODE)


def _document():
    return {
        "schema_version": 1,
        "canonical_root": "/srv/example/canonical",
        "workspace_root": "/srv/example/workspace",
        "tasks_root": "/srv/example/workspace/tasks",
        "repository": {
            "slug": "example-org/example-repo",
            "allowed_origins": ["https://github.com/example-org/example-repo.git"],
            "approval_refs": {
                "reviewer_host_policy_issue": 1,
                "worker_dispatch_issue": 2,
                "worker_dispatch_evidence_pr": 3,
                "retain_release_issues": [4],
            },
        },
        "ci_trust": {
            "mode": "github-hosted",
            "github_actions_app_id": 15368,
            "workflows": [{
                "path": ".github/workflows/ci.yml", "name": "CI",
                "runner_names": None, "runner_labels": ["ubuntu-latest"],
                "code_check": "code", "docs_check": "docs",
            }],
            "not_run_checks": [],
        },
        "tools": {"git": None, "gh_path": None, "lsof": None},
    }


class TrustSchemaLoginsTests(unittest.TestCase):
    def test_logins_key_is_optional(self):
        trust._validate_schema(_document())
        self.assertIsNone(review_trust_fixture.make_trust().github_logins)

    def test_valid_logins_are_accepted(self):
        document = _document()
        document["github_logins"] = {"owner": "example-owner", "ai": "example-ai"}
        trust._validate_schema(document)

    def test_invalid_logins_are_refused_with_the_schema_code(self):
        bad_values = (
            None, [], "text", {}, {"owner": "example-owner"},
            {"owner": "example-owner", "ai": "example-ai", "extra": "x"},
            {"owner": "example-owner", "ai": "example-owner"},
            {"owner": "bad login", "ai": "example-ai"},
            {"owner": "example-owner", "ai": ""},
            {"owner": "example-owner", "ai": "-example"},
            {"owner": "example-owner", "ai": "a" * 40},
            {"owner": "example-owner", "ai": 5},
        )
        for bad in bad_values:
            with self.subTest(value=bad):
                document = copy.deepcopy(_document())
                document["github_logins"] = bad
                with self.assertRaises(trust.TrustError) as caught:
                    trust._validate_schema(document)
                self.assertEqual(caught.exception.code, "TRUST_SCHEMA_INVALID")

    def test_unknown_top_level_key_is_still_refused(self):
        document = _document()
        document["github_login"] = {"owner": "example-owner", "ai": "example-ai"}
        with self.assertRaises(trust.TrustError) as caught:
            trust._validate_schema(document)
        self.assertEqual(caught.exception.code, "TRUST_SCHEMA_INVALID")


if __name__ == "__main__":
    unittest.main()
