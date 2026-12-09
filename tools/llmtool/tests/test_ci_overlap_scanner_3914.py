"""#3914: overlap sees that fixture/guard tests read the files the PR changed.

``test_fixture_check`` reads the test files and ``test_owner_literal_guard``
reads the llmtool source files as text, so a change to one of those files can
break them even though the PR touched neither the test itself nor a stem or
import of it. A change to files they do not read must not count.
"""
import unittest

from llmtool import ci_failure_overlap as ov

TOOL_TEST = 'tools/llmtool/tests/test_task_store.py'
TOOL_SOURCE = 'tools/llmtool/llmtool/ci_failure_overlap.py'
SCRIPT_TEST = 'scripts/test_helper_check.py'
SCRIPT_SOURCE = 'tools/llmtool/scripts/hosted_ci_repair.py'
DOCS = ['docs/user_guide.md', 'docs/release_notes.md']


class FixtureCheckReadsTestFilesTests(unittest.TestCase):
    def test_changed_llmtool_test_file_overlaps(self):
        self.assertEqual(
            ov.overlap(['test_fixture_check'], [TOOL_TEST]), ov.OVERLAP)

    def test_changed_scripts_test_file_overlaps(self):
        self.assertEqual(
            ov.overlap(['test_fixture_check'], [SCRIPT_TEST]), ov.OVERLAP)

    def test_one_of_many_changed_test_files_overlaps(self):
        changed = [SCRIPT_SOURCE, TOOL_SOURCE, DOCS[0], TOOL_TEST, DOCS[1]]
        self.assertEqual(
            ov.overlap(['test_fixture_check'], changed), ov.OVERLAP)


class OwnerLiteralGuardReadsSourceFilesTests(unittest.TestCase):
    def test_changed_llmtool_source_overlaps(self):
        self.assertEqual(
            ov.overlap(['test_owner_literal_guard'], [TOOL_SOURCE]), ov.OVERLAP)

    def test_changed_llmtool_scripts_source_overlaps(self):
        self.assertEqual(
            ov.overlap(['test_owner_literal_guard'], [SCRIPT_SOURCE]), ov.OVERLAP)

    def test_one_of_many_changed_source_files_overlaps(self):
        changed = [DOCS[0], TOOL_TEST, TOOL_SOURCE, DOCS[1]]
        self.assertEqual(
            ov.overlap(['test_owner_literal_guard'], changed), ov.OVERLAP)


class UnrelatedChangesStayUnrelatedTests(unittest.TestCase):
    def test_documentation_only_change_is_no_overlap(self):
        self.assertEqual(
            ov.overlap(['test_fixture_check'], DOCS), ov.NO_OVERLAP)
        self.assertEqual(
            ov.overlap(['test_owner_literal_guard'], DOCS), ov.NO_OVERLAP)

    def test_guard_does_not_read_test_files(self):
        self.assertEqual(
            ov.overlap(['test_owner_literal_guard'], [TOOL_TEST]), ov.NO_OVERLAP)

    def test_fixture_check_does_not_read_source_files(self):
        self.assertEqual(
            ov.overlap(['test_fixture_check'], [TOOL_SOURCE]), ov.NO_OVERLAP)
        self.assertEqual(
            ov.overlap(['test_fixture_check'], [SCRIPT_SOURCE]), ov.NO_OVERLAP)

    def test_test_file_outside_llmtool_tests_and_scripts_is_no_overlap(self):
        self.assertEqual(
            ov.overlap(['test_fixture_check'], ['pkg/test_other.py']),
            ov.NO_OVERLAP)


if __name__ == '__main__':
    unittest.main()
