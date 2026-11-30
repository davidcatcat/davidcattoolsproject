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


def _trust(project_id, slug, target_branch, **extra):
    document = {
        "schema_version": 1,
        "project_id": project_id,
        "repository": {"slug": slug},
        "target_branch": target_branch,
    }
    document.update(extra)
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
                ("beta", listing.TRUST_JSON_INVALID),
                ("gamma", listing.OK),
            ],
        )

    def test_duplicate_json_keys_are_unreadable(self):
        repeated = (
            b'{"project_id": "alpha", "project_id": "alpha", '
            b'"repository": {"slug": "example/alpha"}, '
            b'"target_branch": "main"}'
        )
        registry = _registry({"alpha": _entry(repeated)})

        rows = listing.list_projects(registry, {"alpha": repeated})

        self.assertEqual(rows[0].status, listing.TRUST_JSON_INVALID)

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

    def test_row_contains_only_key_slug_branch_and_status(self):
        alpha_raw = _raw(_trust(
            "alpha", "example/alpha", "main",
            checks=["synthetic-check"],
            note="not part of a row",
        ))
        registry = _registry({"alpha": _entry(alpha_raw)})

        rows = listing.list_projects(registry, {"alpha": alpha_raw})

        row = rows[0]
        self.assertEqual(
            set(dataclasses.asdict(row)),
            {"key", "slug", "target_branch", "status"},
        )
        self.assertNotIn("synthetic-check", repr(row))
        self.assertNotIn("not part of a row", repr(row))

    def test_listing_performs_no_file_access(self):
        alpha_raw = _raw(_trust("alpha", "example/alpha", "main"))
        registry = _registry({"alpha": _entry(alpha_raw)})

        with patch("builtins.open",
                   side_effect=AssertionError("unexpected file access")):
            rows = listing.list_projects(registry, {"alpha": alpha_raw})

        self.assertEqual(rows[0].status, listing.OK)


if __name__ == "__main__":
    unittest.main()
