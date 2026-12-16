"""Tests for the read-only project listing (A13.1 sections 2.2 and 2.5).

All values are synthetic. The tests pass the registry document and trust-file
bytes directly, so no file, git or network access is needed.
"""

import dataclasses
import hashlib
import json
import unittest
from unittest.mock import patch

from llmtool import project_listing as listing


def _trust(project_id, slug, target_branch, **overrides):
    document = {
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
    document.update(overrides)
    return document


def _raw(document):
    return json.dumps(document, sort_keys=True).encode("utf-8")


def _entry(raw):
    return {"trust_sha256": hashlib.sha256(raw).hexdigest()}


def _registry(projects):
    return {
        "schema_version": 1,
        "projects": projects,
        "legacy_migration": None,
    }


class ProjectListingTests(unittest.TestCase):
    def test_lists_every_registered_key_sorted_with_slug_and_branch(self):
        alpha_raw = _raw(_trust("alpha", "example/alpha", "main"))
        beta_raw = _raw(_trust("beta", "example/beta", "release-1"))
        registry = _registry({
            "beta": _entry(beta_raw),
            "alpha": _entry(alpha_raw),
        })

        rows = listing.list_projects(
            registry, {"alpha": alpha_raw, "beta": beta_raw})

        self.assertEqual(
            [(row.key, row.slug, row.target_branch, row.status)
             for row in rows],
            [
                ("alpha", "example/alpha", "main", listing.OK),
                ("beta", "example/beta", "release-1", listing.OK),
            ],
        )

    def test_digest_mismatch_marks_one_row_and_keeps_the_others(self):
        alpha_raw = _raw(_trust("alpha", "example/alpha", "main"))
        beta_raw = _raw(_trust("beta", "example/beta", "main"))
        registry = _registry({
            "alpha": _entry(alpha_raw),
            "beta": {"trust_sha256": hashlib.sha256(b"other").hexdigest()},
        })

        rows = listing.list_projects(
            registry, {"alpha": alpha_raw, "beta": beta_raw})

        self.assertEqual(
            [(row.key, row.status) for row in rows],
            [
                ("alpha", listing.OK),
                ("beta", "PROJECT_TRUST_DIGEST_MISMATCH"),
            ],
        )

    def test_project_id_mismatch_marks_only_that_row(self):
        alpha_raw = _raw(_trust("alpha", "example/alpha", "main"))
        beta_raw = _raw(_trust("alpha", "example/beta", "main"))
        registry = _registry({
            "alpha": _entry(alpha_raw),
            "beta": _entry(beta_raw),
        })

        rows = listing.list_projects(
            registry, {"alpha": alpha_raw, "beta": beta_raw})

        self.assertEqual(
            [(row.key, row.status) for row in rows],
            [
                ("alpha", listing.OK),
                ("beta", "PROJECT_CONTEXT_MISMATCH"),
            ],
        )

    def test_missing_and_malformed_trust_bytes_do_not_hide_valid_rows(self):
        alpha_raw = _raw(_trust("alpha", "example/alpha", "main"))
        beta_raw = b"{"
        gamma_raw = _raw(_trust("gamma", "example/gamma", "main"))
        registry = _registry({
            "alpha": _entry(alpha_raw),
            "beta": _entry(beta_raw),
            "gamma": _entry(gamma_raw),
        })

        rows = listing.list_projects(
            registry, {"beta": beta_raw, "gamma": gamma_raw})

        self.assertEqual(
            [(row.key, row.status) for row in rows],
            [
                ("alpha", listing.TRUST_MISSING),
                ("beta", listing.TRUST_MALFORMED),
                ("gamma", listing.OK),
            ],
        )

    def test_malformed_trust_uses_the_existing_reader_code(self):
        malformed = (
            b'{"project_id": "alpha", "project_id": "alpha", '
            b'"target_branch": "main"}'
        )
        registry = _registry({"alpha": _entry(malformed)})

        rows = listing.list_projects(registry, {"alpha": malformed})

        self.assertEqual(rows[0].status, listing.TRUST_MALFORMED)

    def test_utf8_bom_is_refused_like_the_existing_reader(self):
        bom_raw = b"\xef\xbb\xbf" + _raw(
            _trust("alpha", "example/alpha", "main"))
        registry = _registry({"alpha": _entry(bom_raw)})

        rows = listing.list_projects(registry, {"alpha": bom_raw})

        self.assertEqual(rows[0].status, listing.TRUST_MALFORMED)

    def test_oversized_trust_bytes_use_the_existing_reader_code(self):
        alpha_raw = _raw(_trust("alpha", "example/alpha", "main"))
        beta_raw = _raw(_trust("beta", "example/beta", "main")) + b" " * (
            16 * 1024)
        registry = _registry({
            "alpha": _entry(alpha_raw),
            "beta": _entry(beta_raw),
        })

        rows = listing.list_projects(
            registry, {"alpha": alpha_raw, "beta": beta_raw})

        self.assertEqual(
            [(row.key, row.status) for row in rows],
            [
                ("alpha", listing.OK),
                ("beta", listing.TRUST_TOO_LARGE),
            ],
        )

    def test_invalid_registry_entry_is_reported_without_hiding_others(self):
        alpha_raw = _raw(_trust("alpha", "example/alpha", "main"))
        registry = _registry({
            "alpha": _entry(alpha_raw),
            "beta": {"trust_sha256": "not-a-digest"},
        })

        rows = listing.list_projects(registry, {"alpha": alpha_raw})

        self.assertEqual(
            [(row.key, row.status) for row in rows],
            [
                ("alpha", listing.OK),
                ("beta", listing.PROJECT_REGISTRY_INVALID),
            ],
        )

    def test_invalid_slug_is_not_reported_ok(self):
        alpha_raw = _raw(_trust("alpha", "example/alpha extra", "main"))
        registry = _registry({"alpha": _entry(alpha_raw)})

        rows = listing.list_projects(registry, {"alpha": alpha_raw})

        self.assertEqual(rows[0].status, listing.TRUST_SCHEMA_INVALID)

    def test_invalid_target_branch_is_not_reported_ok(self):
        alpha_raw = _raw(_trust("alpha", "example/alpha", "-bad branch"))
        registry = _registry({"alpha": _entry(alpha_raw)})

        rows = listing.list_projects(registry, {"alpha": alpha_raw})

        self.assertEqual(rows[0].status, listing.TRUST_SCHEMA_INVALID)

    def test_missing_trust_field_is_not_reported_ok(self):
        document = _trust("alpha", "example/alpha", "main")
        del document["permissions"]
        alpha_raw = _raw(document)
        registry = _registry({"alpha": _entry(alpha_raw)})

        rows = listing.list_projects(registry, {"alpha": alpha_raw})

        self.assertEqual(rows[0].status, listing.TRUST_SCHEMA_INVALID)

    def test_missing_checks_field_is_not_reported_ok(self):
        document = _trust("alpha", "example/alpha", "main")
        del document["checks"]
        alpha_raw = _raw(document)
        registry = _registry({"alpha": _entry(alpha_raw)})

        rows = listing.list_projects(registry, {"alpha": alpha_raw})

        self.assertEqual(rows[0].status, listing.TRUST_SCHEMA_INVALID)

    def test_invalid_checks_list_is_refused_with_the_checks_code(self):
        alpha_raw = _raw(_trust(
            "alpha", "example/alpha", "main", checks="not-a-list"))
        registry = _registry({"alpha": _entry(alpha_raw)})

        rows = listing.list_projects(registry, {"alpha": alpha_raw})

        self.assertEqual(rows[0].status, "PROJECT_CHECKS_INVALID")

    def test_wrong_schema_version_is_not_reported_ok(self):
        alpha_raw = _raw(_trust(
            "alpha", "example/alpha", "main", schema_version=2))
        registry = _registry({"alpha": _entry(alpha_raw)})

        rows = listing.list_projects(registry, {"alpha": alpha_raw})

        self.assertEqual(
            rows[0].status, "TRUST_SCHEMA_VERSION_UNSUPPORTED")

    def test_row_contains_only_key_slug_branch_and_status(self):
        alpha_raw = _raw(_trust("alpha", "example/alpha", "main"))
        registry = _registry({"alpha": _entry(alpha_raw)})

        rows = listing.list_projects(registry, {"alpha": alpha_raw})

        row = rows[0]
        self.assertEqual(
            set(dataclasses.asdict(row)),
            {"key", "slug", "target_branch", "status"},
        )
        self.assertNotIn("/synthetic/alpha", repr(row))

    def test_listing_performs_no_file_access(self):
        alpha_raw = _raw(_trust("alpha", "example/alpha", "main"))
        registry = _registry({"alpha": _entry(alpha_raw)})

        with patch("builtins.open",
                   side_effect=AssertionError("unexpected file access")):
            rows = listing.list_projects(registry, {"alpha": alpha_raw})

        self.assertEqual(rows[0].status, listing.OK)

    def test_declared_record_is_ok_and_row_holds_the_declaration(self):
        alpha_raw = _raw(_trust(
            "alpha", "example/alpha", "main",
            data_class="INTERNAL", allowed_providers=["codex", "claude"]))
        beta_raw = _raw(_trust("beta", "example/beta", "main"))
        registry = _registry({
            "alpha": _entry(alpha_raw),
            "beta": _entry(beta_raw),
        })

        rows = listing.list_projects(
            registry, {"alpha": alpha_raw, "beta": beta_raw})

        self.assertEqual(
            [(row.key, row.status, row.data_class, row.allowed_providers)
             for row in rows],
            [
                ("alpha", listing.OK, "INTERNAL", ("codex", "claude")),
                ("beta", listing.OK, None, None),
            ],
        )

    def test_declaration_the_schema_refuses_is_schema_invalid(self):
        refused = {
            "unknown category": {
                "data_class": "UNKNOWN", "allowed_providers": ["claude"]},
            "empty providers": {
                "data_class": "PUBLIC", "allowed_providers": []},
            "repeated provider": {
                "data_class": "PUBLIC",
                "allowed_providers": ["claude", "claude"]},
            "unknown provider": {
                "data_class": "PUBLIC", "allowed_providers": ["unknown"]},
            "category only": {"data_class": "PUBLIC"},
            "providers only": {"allowed_providers": ["claude"]},
        }
        for name, declaration in refused.items():
            with self.subTest(name):
                alpha_raw = _raw(_trust(
                    "alpha", "example/alpha", "main", **declaration))
                registry = _registry({"alpha": _entry(alpha_raw)})

                rows = listing.list_projects(registry, {"alpha": alpha_raw})

                self.assertEqual(
                    (rows[0].status, rows[0].data_class,
                     rows[0].allowed_providers),
                    (listing.TRUST_SCHEMA_INVALID, None, None),
                )


if __name__ == "__main__":
    unittest.main()
