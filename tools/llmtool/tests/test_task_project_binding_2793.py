"""Pin the pure Task-record project binding rule (design section 5.3, N34)."""

import ast
from pathlib import Path
import unittest
from unittest import mock

from llmtool import task_project_binding as binding
from llmtool.project_migration_marker import LegacyMigrationMarker


# Four distinct digests: the legacy bytes digest recorded in the marker, the
# supplied legacy bytes digest, the record's binding digest and the supplied
# legacy binding digest. Keeping them distinct means a comparison of the
# wrong pair fails the tests.
MARKER_BYTES = "1" * 64
SUPPLIED_BYTES = "2" * 64
RECORD_BINDING = "3" * 64
SUPPLIED_BINDING = "4" * 64
AUDIT_ONLY = "5" * 64
MARKER = {"project_id": "alpha", "legacy_trust_sha256": MARKER_BYTES}
PACKAGE = Path(__file__).resolve().parents[1] / "llmtool"


def legacy_record(**extra):
    """A pre-project record shape: an audit-only stamp and a binding stamp."""
    record = {"trust_sha256": AUDIT_ONLY,
              "trust_binding_sha256": RECORD_BINDING}
    record.update(extra)
    return record


def classify(record, selected="alpha", marker=MARKER,
             legacy_trust_sha256=MARKER_BYTES,
             legacy_trust_binding_sha256=RECORD_BINDING):
    return binding.classify_task_project_binding(
        record, selected, marker,
        legacy_trust_sha256=legacy_trust_sha256,
        legacy_trust_binding_sha256=legacy_trust_binding_sha256)


class NamedProjectTests(unittest.TestCase):
    def test_record_naming_the_selected_project_is_bound(self):
        result = binding.classify_task_project_binding(
            {"project_id": "alpha"}, "alpha")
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
    def test_marker_binds_a_legacy_record_when_all_three_hold(self):
        result = classify(legacy_record())
        self.assertIs(result, binding.BindingCode.BOUND_BY_MIGRATION)
        self.assertEqual(result.code, "PROJECT_RECORD_BOUND_BY_MIGRATION")
        self.assertTrue(result.bound)
        self.assertTrue(result.via_migration)

    def test_each_condition_failing_alone_is_unbound(self):
        self.assertEqual(
            len({MARKER_BYTES, SUPPLIED_BYTES,
                 RECORD_BINDING, SUPPLIED_BINDING}), 4)
        cases = (
            ("marker names another project",
             dict(marker={"project_id": "beta",
                          "legacy_trust_sha256": MARKER_BYTES})),
            ("supplied bytes digest differs from the marker",
             dict(legacy_trust_sha256=SUPPLIED_BYTES)),
            ("record binding digest differs from the supplied binding",
             dict(legacy_trust_binding_sha256=SUPPLIED_BINDING)),
        )
        for label, changes in cases:
            with self.subTest(label=label):
                result = classify(legacy_record(), **changes)
                self.assertIs(result, binding.BindingCode.UNBOUND)
                self.assertEqual(result.code, "PROJECT_RECORD_UNBOUND")
                self.assertFalse(result.bound)

    def test_record_audit_only_trust_digest_takes_no_part(self):
        for value in (MARKER_BYTES, SUPPLIED_BYTES, SUPPLIED_BINDING,
                      AUDIT_ONLY):
            with self.subTest(value=value):
                result = classify(legacy_record(trust_sha256=value))
                self.assertIs(result, binding.BindingCode.BOUND_BY_MIGRATION)

    def test_binding_digest_answers_to_the_supplied_binding_not_the_marker(self):
        # Binding matches the supplied binding but not the marker: bound.
        result = classify(legacy_record(trust_binding_sha256=SUPPLIED_BINDING),
                          legacy_trust_binding_sha256=SUPPLIED_BINDING)
        self.assertIs(result, binding.BindingCode.BOUND_BY_MIGRATION)
        # Binding matches the marker but not the supplied binding: unbound.
        result = classify(legacy_record(trust_binding_sha256=MARKER_BYTES),
                          legacy_trust_binding_sha256=SUPPLIED_BINDING)
        self.assertIs(result, binding.BindingCode.UNBOUND)
        # Supplied bytes matches the record binding, not the marker: unbound.
        result = classify(legacy_record(),
                          legacy_trust_sha256=RECORD_BINDING)
        self.assertIs(result, binding.BindingCode.UNBOUND)

    def test_unprojected_record_without_marker_or_binding_stamp_is_unbound(self):
        self.assertIs(classify(legacy_record(), marker=None),
                      binding.BindingCode.UNBOUND)
        # The audit-only stamp never substitutes for the binding digest, even
        # when it equals the marker's or the supplied binding digest.
        for stamp in (MARKER_BYTES, SUPPLIED_BINDING):
            with self.subTest(stamp=stamp):
                self.assertIs(classify({"trust_sha256": stamp}),
                              binding.BindingCode.UNBOUND)
        # Both legacy digests are absent when the caller supplies neither.
        result = binding.classify_task_project_binding(
            legacy_record(), "alpha", MARKER)
        self.assertIs(result, binding.BindingCode.UNBOUND)


class MalformedInputTests(unittest.TestCase):
    def test_malformed_record_is_refused_and_never_bound(self):
        records = (
            None,
            [],
            "record",
            {"project_id": "alpha", "trust_sha256": "short"},
            {"project_id": "alpha", "trust_binding_sha256": "short"},
            {"trust_sha256": MARKER_BYTES, "trust_binding_sha256": "short"},
        )
        for record in records:
            with self.subTest(record=record):
                result = classify(record)
                self.assertIs(result, binding.BindingCode.RECORD_INVALID)
                self.assertEqual(result.code, "PROJECT_RECORD_INVALID")
                self.assertFalse(result.bound)

    def test_present_null_record_project_or_digest_is_malformed(self):
        records = (
            {"project_id": None, "trust_binding_sha256": RECORD_BINDING},
            {"trust_sha256": None, "trust_binding_sha256": RECORD_BINDING},
            {"trust_sha256": AUDIT_ONLY, "trust_binding_sha256": None},
        )
        for record in records:
            with self.subTest(record=record):
                result = classify(record)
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
            {"project_id": "alpha", "legacy_trust_sha256": "1" * 63},
            {"project_id": None, "legacy_trust_sha256": MARKER_BYTES},
            {"project_id": "alpha", "legacy_trust_sha256": None},
            {"project_id": "Bad_Key", "legacy_trust_sha256": MARKER_BYTES},
            LegacyMigrationMarker(project_id="alpha",
                                  legacy_trust_sha256="short"),
            LegacyMigrationMarker(project_id=None,
                                  legacy_trust_sha256=MARKER_BYTES),
        )
        for marker in markers:
            with self.subTest(marker=marker):
                result = classify(legacy_record(), marker=marker)
                self.assertIs(result, binding.BindingCode.MARKER_INVALID)
                self.assertEqual(result.code, "PROJECT_REGISTRY_INVALID")
                self.assertFalse(result.bound)

    def test_malformed_marker_is_refused_even_for_a_named_project(self):
        markers = (
            "marker",
            {"project_id": "alpha", "legacy_trust_sha256": "1" * 63},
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

    def test_malformed_supplied_digest_is_refused_and_never_bound(self):
        malformed = (None, "", "short", 7, True, "1" * 63,
                     "g" * 64, "A" * 64)
        for value in malformed:
            with self.subTest(field="bytes", value=value):
                result = classify(legacy_record(), legacy_trust_sha256=value)
                self.assertIs(result, binding.BindingCode.RECORD_INVALID)
                self.assertEqual(result.code, "PROJECT_RECORD_INVALID")
                self.assertFalse(result.bound)
            with self.subTest(field="binding", value=value):
                result = classify(legacy_record(),
                                  legacy_trust_binding_sha256=value)
                self.assertIs(result, binding.BindingCode.RECORD_INVALID)
                self.assertEqual(result.code, "PROJECT_RECORD_INVALID")
                self.assertFalse(result.bound)
        # A named-project record refuses a malformed supplied digest too; it
        # is never read as bound because the digest is present.
        result = binding.classify_task_project_binding(
            {"project_id": "alpha"}, "alpha", None,
            legacy_trust_sha256="short")
        self.assertIs(result, binding.BindingCode.RECORD_INVALID)
        self.assertFalse(result.bound)


class PurityTests(unittest.TestCase):
    def test_check_reads_no_file_and_starts_no_process(self):
        with mock.patch("builtins.open", side_effect=AssertionError("file read")), \
                mock.patch("os.open", side_effect=AssertionError("file read")), \
                mock.patch("os.system", side_effect=AssertionError("process")), \
                mock.patch("subprocess.Popen", side_effect=AssertionError("process")):
            result = classify(legacy_record())
        self.assertIs(result, binding.BindingCode.BOUND_BY_MIGRATION)

    def test_only_task_store_checks_record_bindings(self):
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
        self.assertEqual(callers, ["task_store.py"])


if __name__ == "__main__":
    unittest.main()
