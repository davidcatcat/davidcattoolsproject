"""Tests for the A13.1 legacy entry gate.

All values are synthetic; no credential-shaped data is used.
"""

import unittest

from llmtool.legacy_entry_gate import (
    PROJECT_LEGACY_ALREADY_MIGRATED,
    PROJECT_REGISTRY_MISSING,
    LegacyEntryGateError,
    legacy_entry_allowed,
)


def _registry(marker=None):
    return {"schema_version": 1, "projects": {}, "legacy_migration": marker}


_SYNTHETIC_MARKER = {
    "project_id": "example-project",
    "legacy_trust_sha256": "0" * 64,
}


class LegacyEntryGateTest(unittest.TestCase):
    def _assert_refused(self, code, **kwargs):
        with self.assertRaises(LegacyEntryGateError) as caught:
            legacy_entry_allowed(**kwargs)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(str(caught.exception), code)

    def test_absent_registry_with_absent_or_empty_projects_proceeds(self):
        self.assertTrue(legacy_entry_allowed(
            registry_exists=False,
            registry=None,
            migration_marker=None,
            project_entries=[],
        ))

    def test_absent_registry_with_projects_is_missing(self):
        self._assert_refused(
            PROJECT_REGISTRY_MISSING,
            registry_exists=False,
            registry=None,
            migration_marker=None,
            project_entries=["example-project"],
        )

    def test_present_registry_without_marker_proceeds(self):
        self.assertTrue(legacy_entry_allowed(
            registry_exists=True,
            registry=_registry(),
            migration_marker=None,
            project_entries=[],
        ))

    def test_present_registry_without_marker_allows_existing_projects(self):
        self.assertTrue(legacy_entry_allowed(
            registry_exists=True,
            registry=_registry(),
            migration_marker=None,
            project_entries=["example-project"],
        ))

    def test_set_marker_is_already_migrated(self):
        self._assert_refused(
            PROJECT_LEGACY_ALREADY_MIGRATED,
            registry_exists=True,
            registry=_registry(_SYNTHETIC_MARKER),
            migration_marker=_SYNTHETIC_MARKER,
            project_entries=["example-project"],
        )

    def test_set_marker_is_refused_with_no_projects(self):
        self._assert_refused(
            PROJECT_LEGACY_ALREADY_MIGRATED,
            registry_exists=True,
            registry=_registry(_SYNTHETIC_MARKER),
            migration_marker=_SYNTHETIC_MARKER,
            project_entries=[],
        )

    def test_inconsistent_registry_presence_fails_closed(self):
        with self.assertRaises(ValueError):
            legacy_entry_allowed(
                registry_exists=False,
                registry=_registry(),
                migration_marker=None,
                project_entries=[],
            )
        with self.assertRaises(ValueError):
            legacy_entry_allowed(
                registry_exists=True,
                registry=None,
                migration_marker=None,
                project_entries=[],
            )


if __name__ == "__main__":
    unittest.main()
