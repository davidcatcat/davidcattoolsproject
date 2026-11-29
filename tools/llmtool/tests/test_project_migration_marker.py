"""Unit tests for in-memory legacy migration marker rules."""

from types import MappingProxyType
import unittest

from llmtool.project_migration_marker import (
    LegacyMigrationMarker,
    require_legacy_entry_allowed,
    require_migration_allowed,
    validate_migration_marker,
)
from llmtool.trust import TrustError

_SYNTHETIC_DIGEST = "0123456789abcdef" * 4
_SYNTHETIC_PROJECTS = {"alpha-repo": {"trust_sha256": "a" * 64}}


class ProjectMigrationMarkerTest(unittest.TestCase):
    def test_none_marker_is_accepted_and_allows_migration_and_legacy_entry(self):
        self.assertIsNone(validate_migration_marker(None, _SYNTHETIC_PROJECTS))
        self.assertIsNone(validate_migration_marker(None, {}))
        require_migration_allowed(None, _SYNTHETIC_PROJECTS)
        require_legacy_entry_allowed(None, _SYNTHETIC_PROJECTS)

    def test_valid_marker_returns_frozen_dataclass(self):
        raw = {
            "project_id": "alpha-repo",
            "legacy_trust_sha256": _SYNTHETIC_DIGEST,
        }
        marker = validate_migration_marker(raw, _SYNTHETIC_PROJECTS)
        self.assertEqual(
            marker,
            LegacyMigrationMarker(
                project_id="alpha-repo",
                legacy_trust_sha256=_SYNTHETIC_DIGEST,
            ),
        )
        frozen_projects = MappingProxyType(_SYNTHETIC_PROJECTS)
        frozen_marker = MappingProxyType(raw)
        self.assertEqual(
            validate_migration_marker(frozen_marker, frozen_projects),
            marker,
        )

    def test_invalid_markers_refuse_project_registry_invalid(self):
        invalid_cases = [
            ("non_mapping_marker_list", [], _SYNTHETIC_PROJECTS),
            ("non_mapping_marker_str", "alpha-repo", _SYNTHETIC_PROJECTS),
            ("non_mapping_marker_bool", False, _SYNTHETIC_PROJECTS),
            ("non_mapping_projects", None, ["alpha-repo"]),
            ("missing_project_id", {"legacy_trust_sha256": _SYNTHETIC_DIGEST}, _SYNTHETIC_PROJECTS),
            ("missing_digest", {"project_id": "alpha-repo"}, _SYNTHETIC_PROJECTS),
            (
                "extra_key",
                {
                    "project_id": "alpha-repo",
                    "legacy_trust_sha256": _SYNTHETIC_DIGEST,
                    "extra": True,
                },
                _SYNTHETIC_PROJECTS,
            ),
            (
                "unknown_project_id",
                {"project_id": "missing-repo", "legacy_trust_sha256": _SYNTHETIC_DIGEST},
                _SYNTHETIC_PROJECTS,
            ),
            (
                "non_str_project_id",
                {"project_id": 123, "legacy_trust_sha256": _SYNTHETIC_DIGEST},
                {123: {}},
            ),
            (
                "uppercase_digest",
                {"project_id": "alpha-repo", "legacy_trust_sha256": _SYNTHETIC_DIGEST.upper()},
                _SYNTHETIC_PROJECTS,
            ),
            (
                "short_digest",
                {"project_id": "alpha-repo", "legacy_trust_sha256": "a" * 63},
                _SYNTHETIC_PROJECTS,
            ),
            (
                "long_digest",
                {"project_id": "alpha-repo", "legacy_trust_sha256": "a" * 65},
                _SYNTHETIC_PROJECTS,
            ),
            (
                "non_hex_digest",
                {"project_id": "alpha-repo", "legacy_trust_sha256": "g" * 64},
                _SYNTHETIC_PROJECTS,
            ),
            (
                "trailing_newline_digest",
                {"project_id": "alpha-repo", "legacy_trust_sha256": _SYNTHETIC_DIGEST + "\n"},
                _SYNTHETIC_PROJECTS,
            ),
            (
                "non_str_digest",
                {"project_id": "alpha-repo", "legacy_trust_sha256": 0},
                _SYNTHETIC_PROJECTS,
            ),
        ]
        for label, marker, projects in invalid_cases:
            with self.subTest(case=label):
                with self.assertRaises(TrustError) as caught:
                    validate_migration_marker(marker, projects)
                self.assertEqual(caught.exception.code, "PROJECT_REGISTRY_INVALID")
                self.assertEqual(str(caught.exception), "PROJECT_REGISTRY_INVALID")

    def test_set_marker_refuses_migration_and_legacy_entry(self):
        marker = {
            "project_id": "alpha-repo",
            "legacy_trust_sha256": _SYNTHETIC_DIGEST,
        }
        for gate in (require_migration_allowed, require_legacy_entry_allowed):
            with self.subTest(gate=gate.__name__):
                with self.assertRaises(TrustError) as caught:
                    gate(marker, _SYNTHETIC_PROJECTS)
                self.assertEqual(caught.exception.code, "PROJECT_LEGACY_ALREADY_MIGRATED")
                self.assertEqual(str(caught.exception), "PROJECT_LEGACY_ALREADY_MIGRATED")

    def test_invalid_marker_at_gates_refuses_project_registry_invalid(self):
        bad_marker = {
            "project_id": "missing-repo",
            "legacy_trust_sha256": _SYNTHETIC_DIGEST,
        }
        for gate in (require_migration_allowed, require_legacy_entry_allowed):
            with self.subTest(gate=gate.__name__):
                with self.assertRaises(TrustError) as caught:
                    gate(bad_marker, _SYNTHETIC_PROJECTS)
                self.assertEqual(caught.exception.code, "PROJECT_REGISTRY_INVALID")
