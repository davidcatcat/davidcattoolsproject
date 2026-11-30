"""A13.1 record binding: explicit project_id or a matching migration marker."""

import unittest
from unittest import mock

from llmtool.project_migration_marker import validate_migration_marker
from llmtool.project_record_binding import PROJECT_RECORD_UNBOUND, record_is_bound
from llmtool.trust import TrustError

SELECTED = "alpha"
OTHER = "beta"
DIGEST = "a" * 64
OTHER_DIGEST = "b" * 64


def make_marker(project_id=SELECTED, digest=DIGEST):
    return validate_migration_marker(
        {"project_id": project_id, "legacy_trust_sha256": digest},
        {project_id: {"trust_sha256": digest}},
    )


class RefusalMixin:
    def assertRefused(self, record, **kwargs):
        with self.assertRaises(TrustError) as caught:
            record_is_bound(record, **kwargs)
        message = str(caught.exception)
        self.assertIn(PROJECT_RECORD_UNBOUND, message)
        return message


class ExplicitProjectIdTests(RefusalMixin, unittest.TestCase):
    def test_explicit_matching_project_id_is_bound(self):
        self.assertTrue(record_is_bound(
            {"project_id": SELECTED, "path": "synthetic-record"},
            selected_project_id=SELECTED,
            migration_marker=None,
            record_trust_sha256=None,
        ))

    def test_explicit_other_project_id_refuses_even_with_matching_legacy_inputs(self):
        self.assertRefused(
            {"project_id": OTHER},
            selected_project_id=SELECTED,
            migration_marker=make_marker(),
            record_trust_sha256=DIGEST,
        )

    def test_explicit_non_string_project_id_refuses(self):
        for value in (None, 7, ["alpha"], True):
            with self.subTest(value=value):
                self.assertRefused(
                    {"project_id": value},
                    selected_project_id=SELECTED,
                    migration_marker=make_marker(),
                    record_trust_sha256=DIGEST,
                )


class LegacyMigrationBindingTests(RefusalMixin, unittest.TestCase):
    def test_marker_naming_selected_project_and_matching_digest_is_bound(self):
        self.assertTrue(record_is_bound(
            {"path": "synthetic-record"},
            selected_project_id=SELECTED,
            migration_marker=make_marker(),
            record_trust_sha256=DIGEST,
        ))

    def test_absent_marker_refuses(self):
        self.assertRefused(
            {"path": "synthetic-record"},
            selected_project_id=SELECTED,
            migration_marker=None,
            record_trust_sha256=DIGEST,
        )

    def test_marker_naming_another_project_refuses(self):
        self.assertRefused(
            {"path": "synthetic-record"},
            selected_project_id=SELECTED,
            migration_marker=make_marker(project_id=OTHER, digest=OTHER_DIGEST),
            record_trust_sha256=OTHER_DIGEST,
        )

    def test_mismatched_record_digest_refuses(self):
        self.assertRefused(
            {"path": "synthetic-record"},
            selected_project_id=SELECTED,
            migration_marker=make_marker(),
            record_trust_sha256=OTHER_DIGEST,
        )

    def test_missing_or_malformed_record_digest_refuses(self):
        for value in (None, "", 7, ["a" * 64], "a" * 63, "\u00e9" * 64):
            with self.subTest(value=value):
                self.assertRefused(
                    {"path": "synthetic-record"},
                    selected_project_id=SELECTED,
                    migration_marker=make_marker(),
                    record_trust_sha256=value,
                )

    def test_malformed_marker_refuses(self):
        self.assertRefused(
            {"path": "synthetic-record"},
            selected_project_id=SELECTED,
            migration_marker=object(),
            record_trust_sha256=DIGEST,
        )


class MalformedInputTests(RefusalMixin, unittest.TestCase):
    def test_non_mapping_record_refuses_with_the_fixed_code(self):
        for record in (None, "alpha", ["alpha"], 1):
            with self.subTest(record=record):
                message = self.assertRefused(
                    record,
                    selected_project_id=SELECTED,
                    migration_marker=make_marker(),
                    record_trust_sha256=DIGEST,
                )
                self.assertEqual(message, PROJECT_RECORD_UNBOUND)

    def test_invalid_selected_project_id_refuses(self):
        for value in (None, "", 7, ["alpha"]):
            with self.subTest(value=value):
                self.assertRefused(
                    {"project_id": value},
                    selected_project_id=value,
                    migration_marker=make_marker(),
                    record_trust_sha256=DIGEST,
                )


class RefusalDetailTests(RefusalMixin, unittest.TestCase):
    def test_refusals_never_include_input_values(self):
        record_value = "untrusted-record-value"
        digest_value = "untrusted-digest-value"
        message = self.assertRefused(
            {"project_id": record_value},
            selected_project_id=SELECTED,
            migration_marker=make_marker(),
            record_trust_sha256=digest_value,
        )
        self.assertNotIn(record_value, message)
        self.assertNotIn(digest_value, message)
        self.assertNotIn(SELECTED, message)

    def test_binding_performs_no_io(self):
        with mock.patch("builtins.open", side_effect=AssertionError("I/O attempted")) as opened:
            self.assertTrue(record_is_bound(
                {"project_id": SELECTED},
                selected_project_id=SELECTED,
                migration_marker=None,
                record_trust_sha256=None,
            ))
            with self.assertRaises(TrustError):
                record_is_bound(
                    {"path": "synthetic-record"},
                    selected_project_id=SELECTED,
                    migration_marker=None,
                    record_trust_sha256=DIGEST,
                )
        self.assertFalse(opened.called)


if __name__ == "__main__":
    unittest.main()
