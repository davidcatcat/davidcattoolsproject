"""Pin the pure Task-record project binding rule (design section 5.3, N34)."""

import ast
from pathlib import Path
import unittest
from unittest import mock

from llmtool import task_project_binding as binding
from llmtool.project_migration_marker import LegacyMigrationMarker


DIGEST = "a" * 64
OTHER_DIGEST = "b" * 64
MARKER = {"project_id": "alpha", "legacy_trust_sha256": DIGEST}
PACKAGE = Path(__file__).resolve().parents[1] / "llmtool"


def legacy_record(**extra):
    """A pre-project record shape: both recorded stamps, and they differ."""
    record = {"trust_sha256": OTHER_DIGEST, "trust_binding_sha256": DIGEST}
    record.update(extra)
    return record


class NamedProjectTests(unittest.TestCase):
    def test_record_naming_the_selected_project_is_bound(self):
        result = binding.classify_task_project_binding(
            {"project_id": "alpha"}, "alpha", None)
        self.assertIs(result, binding.BindingCode.BOUND)
        self.assertEqual(result.code, "PROJECT_RECORD_BOUND")
        self.assertTrue(result.bound)
        self.assertFalse(result.via_migration)

    def test_record_naming_another_project_is_refused_with_its_own_code(self):
        result = binding.classify_task_project_binding(
            {"project_id": "beta"}, "alpha", MARKER)
        self.assertIs(result, binding.BindingCode.OTHER_PROJECT)
        self.assertEqual(result.code, "PROJECT_CONTEXT_MISMATCH")
        self.assertFalse(result.bound)


class MigrationMarkerTests(unittest.TestCase):
    def test_valid_marker_binds_a_legacy_record_with_both_stamps(self):
        result = binding.classify_task_project_binding(
            legacy_record(), "alpha", MARKER)
        self.assertIs(result, binding.BindingCode.BOUND_BY_MIGRATION)
        self.assertEqual(result.code, "PROJECT_RECORD_BOUND_BY_MIGRATION")
        self.assertTrue(result.bound)
        self.assertTrue(result.via_migration)

    def test_marker_answers_to_the_binding_digest_not_the_trust_stamp(self):
        records = (
            {"trust_sha256": DIGEST, "trust_binding_sha256": OTHER_DIGEST},
            {"trust_sha256": DIGEST},
        )
        for record in records:
            with self.subTest(record=record):
                result = binding.classify_task_project_binding(
                    record, "alpha", MARKER)
                self.assertIs(result, binding.BindingCode.UNBOUND)

    def test_unprojected_record_without_a_marker_is_unbound(self):
        result = binding.classify_task_project_binding(
            legacy_record(), "alpha", None)
        self.assertIs(result, binding.BindingCode.UNBOUND)
        self.assertEqual(result.code, "PROJECT_RECORD_UNBOUND")
        self.assertFalse(result.bound)

    def test_marker_naming_another_project_leaves_the_record_unbound(self):
        marker = {"project_id": "beta", "legacy_trust_sha256": DIGEST}
        result = binding.classify_task_project_binding(
            legacy_record(), "alpha", marker)
        self.assertIs(result, binding.BindingCode.UNBOUND)

    def test_record_digest_must_equal_the_recorded_legacy_digest(self):
        records = (
            {"trust_sha256": DIGEST,
             "trust_binding_sha256": OTHER_DIGEST},
            {"trust_sha256": OTHER_DIGEST, "trust_binding_sha256": None},
            {},
        )
        for record in records:
            with self.subTest(record=record):
                result = binding.classify_task_project_binding(
                    record, "alpha", MARKER)
                self.assertIs(result, binding.BindingCode.UNBOUND)


class MalformedInputTests(unittest.TestCase):
    def test_malformed_record_is_refused_and_never_bound(self):
        records = (
            None,
            [],
            "record",
            {"project_id": "alpha", "trust_sha256": "short"},
            {"trust_sha256": DIGEST, "trust_binding_sha256": "short"},
        )
        for record in records:
            with self.subTest(record=record):
                result = binding.classify_task_project_binding(
                    record, "alpha", None)
                self.assertIs(result, binding.BindingCode.RECORD_INVALID)
                self.assertEqual(result.code, "PROJECT_RECORD_INVALID")
                self.assertFalse(result.bound)

    def test_explicit_null_project_is_malformed_not_absent(self):
        result = binding.classify_task_project_binding(
            {"project_id": None, "trust_binding_sha256": DIGEST},
            "alpha", MARKER)
        self.assertIs(result, binding.BindingCode.RECORD_INVALID)
        self.assertEqual(result.code, "PROJECT_RECORD_INVALID")
        self.assertFalse(result.bound)

    def test_malformed_selected_or_record_key_is_refused(self):
        for selected in (None, "", "Alpha", "alpha_", 7):
            with self.subTest(selected=selected):
                result = binding.classify_task_project_binding(
                    {}, selected, None)
                self.assertIs(result, binding.BindingCode.KEY_INVALID)
                self.assertEqual(result.code, "PROJECT_KEY_INVALID")
                self.assertFalse(result.bound)
        for project_id in ("Bad_Key", 7, True):
            with self.subTest(project_id=project_id):
                result = binding.classify_task_project_binding(
                    {"project_id": project_id}, "alpha", None)
                self.assertIs(result, binding.BindingCode.KEY_INVALID)
                self.assertFalse(result.bound)

    def test_malformed_marker_is_refused_and_never_bound(self):
        markers = (
            "marker",
            {"project_id": "alpha"},
            dict(MARKER, extra=True),
            {"project_id": "alpha", "legacy_trust_sha256": "a" * 63},
            {"project_id": "Bad_Key", "legacy_trust_sha256": DIGEST},
            LegacyMigrationMarker(project_id="alpha",
                                  legacy_trust_sha256="short"),
        )
        for marker in markers:
            with self.subTest(marker=marker):
                result = binding.classify_task_project_binding(
                    legacy_record(), "alpha", marker)
                self.assertIs(result, binding.BindingCode.MARKER_INVALID)
                self.assertEqual(result.code, "PROJECT_REGISTRY_INVALID")
                self.assertFalse(result.bound)

    def test_malformed_marker_is_refused_even_for_a_named_project(self):
        markers = (
            "marker",
            {"project_id": "alpha", "legacy_trust_sha256": "a" * 63},
            LegacyMigrationMarker(project_id="alpha",
                                  legacy_trust_sha256="short"),
        )
        for marker in markers:
            with self.subTest(marker=marker):
                result = binding.classify_task_project_binding(
                    {"project_id": "alpha"}, "alpha", marker)
                self.assertIs(result, binding.BindingCode.MARKER_INVALID)
                self.assertEqual(result.code, "PROJECT_REGISTRY_INVALID")
                self.assertFalse(result.bound)


class PurityTests(unittest.TestCase):
    def test_check_reads_no_file_and_starts_no_process(self):
        with mock.patch("builtins.open", side_effect=AssertionError("file read")), \
                mock.patch("os.open", side_effect=AssertionError("file read")), \
                mock.patch("os.system", side_effect=AssertionError("process")), \
                mock.patch("subprocess.Popen", side_effect=AssertionError("process")):
            result = binding.classify_task_project_binding(
                legacy_record(), "alpha", MARKER)
        self.assertIs(result, binding.BindingCode.BOUND_BY_MIGRATION)

    def test_module_has_no_caller(self):
        callers = []
        for path in sorted(PACKAGE.glob("*.py")):
            if path.name == "task_project_binding.py":
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    module = node.module or ""
                    if module == "task_project_binding" \
                            or module.endswith(".task_project_binding"):
                        callers.append(path.name)
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name == "llmtool.task_project_binding" \
                                or alias.name.endswith(".task_project_binding"):
                            callers.append(path.name)
        self.assertEqual(callers, [])


if __name__ == "__main__":
    unittest.main()
