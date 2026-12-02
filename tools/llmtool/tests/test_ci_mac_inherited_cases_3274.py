"""#3274: the Mac selector recognizes test modules whose TestCase classes are inherited.

A test module whose TestCase classes inherit from a base defined in another flat
test module it imports, or earlier in the same module, or through a chain of
either, is a test module. A base that never reaches unittest.TestCase does not
make a test module. Fixture files live in a temporary directory; the real tests
directory is only read for the seven modules named in the issue. Synthetic
data only; no credential-shaped strings.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))
import ci_mac_modules  # noqa: E402


REPO_ROOT = Path(__file__).resolve().parents[3]
TESTS = "tools/llmtool/tests/"
SEVEN_MODULES = (
    "test_idle_route_assignment_1019",
    "test_idle_route_notes",
    "test_idle_route_stale_run_1019",
    "test_idle_route_unknown_stale_1019",
    "test_inbox_wake_new_1019",
    "test_merge_train_files_max_2281",
    "test_terminal_events_1019",
)

BASE_MODULE = (
    "import unittest\n\n\n"
    "class Base(unittest.TestCase):\n"
    "    pass\n\n\n"
    "class _Plain:\n"
    "    pass\n"
)


class _FixtureCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / TESTS).mkdir(parents=True)

    def write(self, name: str, text: str) -> None:
        (self.root / TESTS / f"{name}.py").write_text(text, encoding="utf-8")

    def module_id(self, name: str):
        return ci_mac_modules._module_id(f"{TESTS}{name}.py", self.root)

    def valid_id(self, test_id: str) -> bool:
        return ci_mac_modules._valid_test_id(test_id, self.root)


class InheritedBaseTests(_FixtureCase):
    def test_from_import_of_base_in_another_test_module(self):
        self.write("test_base", BASE_MODULE)
        self.write("test_child", "from test_base import Base\n\n\nclass Child(Base):\n    pass\n")
        self.assertEqual(self.module_id("test_child"), "test_child")
        self.assertTrue(self.valid_id("test_child"))
        self.assertTrue(self.valid_id("test_child.Child"))

    def test_from_import_with_alias(self):
        self.write("test_base", BASE_MODULE)
        self.write("test_child",
                   "from test_base import Base as Root\n\n\nclass Child(Root):\n    pass\n")
        self.assertEqual(self.module_id("test_child"), "test_child")

    def test_module_import_with_attribute_base(self):
        self.write("test_base", BASE_MODULE)
        self.write("test_child", "import test_base\n\n\nclass Child(test_base.Base):\n    pass\n")
        self.assertEqual(self.module_id("test_child"), "test_child")

    def test_module_import_alias_with_attribute_base(self):
        self.write("test_base", BASE_MODULE)
        self.write("test_child",
                   "import test_base as fixture\n\n\nclass Child(fixture.Base):\n    pass\n")
        self.assertEqual(self.module_id("test_child"), "test_child")

    def test_base_defined_earlier_in_same_module(self):
        self.write("test_base", BASE_MODULE)
        self.write("test_child",
                   "import test_base as fixture\n\n\n"
                   "class _Case(fixture.Base):\n    pass\n\n\n"
                   "class Child(_Case):\n    pass\n")
        self.assertEqual(self.module_id("test_child"), "test_child")
        self.assertTrue(self.valid_id("test_child.Child"))
        self.assertTrue(self.valid_id("test_child._Case"))

    def test_chain_through_several_modules(self):
        self.write("test_base", BASE_MODULE)
        self.write("test_mid", "import test_base as one\n\n\nclass Mid(one.Base):\n    pass\n")
        self.write("test_top", "from test_mid import Mid\n\n\nclass Top(Mid):\n    pass\n")
        self.write("test_leaf", "import test_top as two\n\n\nclass Leaf(two.Top):\n    pass\n")
        for name in ("test_mid", "test_top", "test_leaf"):
            self.assertEqual(self.module_id(name), name)

    def test_one_inheriting_class_among_other_classes_is_enough(self):
        self.write("test_base", BASE_MODULE)
        self.write("test_child",
                   "from test_base import Base\n\n\n"
                   "class Helper:\n    pass\n\n\n"
                   "class Child(Base):\n    pass\n")
        self.assertEqual(self.module_id("test_child"), "test_child")
        self.assertFalse(self.valid_id("test_child.Helper"))

    def test_multiple_bases_with_one_inherited_test_case(self):
        self.write("test_base", BASE_MODULE)
        self.write("test_child",
                   "from test_base import Base\n\n\n"
                   "class Mixin:\n    pass\n\n\n"
                   "class Child(Mixin, Base):\n    pass\n")
        self.assertEqual(self.module_id("test_child"), "test_child")


class NonTestCaseBaseTests(_FixtureCase):
    def test_plain_imported_base_is_not_recognized(self):
        self.write("test_base", BASE_MODULE)
        self.write("test_child", "from test_base import _Plain\n\n\nclass Child(_Plain):\n    pass\n")
        self.assertIsNone(self.module_id("test_child"))
        self.assertFalse(self.valid_id("test_child"))
        self.assertFalse(self.valid_id("test_child.Child"))

    def test_plain_base_through_module_attribute_is_not_recognized(self):
        self.write("test_base", BASE_MODULE)
        self.write("test_child", "import test_base\n\n\nclass Child(test_base._Plain):\n    pass\n")
        self.assertIsNone(self.module_id("test_child"))

    def test_plain_base_in_same_module_is_not_recognized(self):
        self.write("test_child",
                   "class Plain:\n    pass\n\n\nclass Child(Plain):\n    pass\n")
        self.assertIsNone(self.module_id("test_child"))

    def test_chain_of_plain_classes_is_not_recognized(self):
        self.write("test_mid", "class Plain:\n    pass\n\n\nclass Mid(Plain):\n    pass\n")
        self.write("test_child", "from test_mid import Mid\n\n\nclass Child(Mid):\n    pass\n")
        self.assertIsNone(self.module_id("test_child"))

    def test_base_from_non_test_module_is_not_recognized(self):
        (self.root / TESTS / "helper_base.py").write_text(BASE_MODULE, encoding="utf-8")
        self.write("test_child", "from helper_base import Base\n\n\nclass Child(Base):\n    pass\n")
        self.assertIsNone(self.module_id("test_child"))

    def test_missing_imported_module_is_not_recognized(self):
        self.write("test_child", "from test_absent import Base\n\n\nclass Child(Base):\n    pass\n")
        self.assertIsNone(self.module_id("test_child"))

    def test_unknown_name_in_imported_module_is_not_recognized(self):
        self.write("test_base", BASE_MODULE)
        self.write("test_child", "from test_base import Missing\n\n\nclass Child(Missing):\n    pass\n")
        self.assertIsNone(self.module_id("test_child"))

    def test_unimported_name_is_not_recognized(self):
        self.write("test_base", BASE_MODULE)
        self.write("test_child", "import test_base\n\n\nclass Child(Base):\n    pass\n")
        self.assertIsNone(self.module_id("test_child"))

    def test_module_with_test_function_is_still_recognized(self):
        self.write("test_child", "def test_something():\n    pass\n")
        self.assertEqual(self.module_id("test_child"), "test_child")


class FailClosedTests(_FixtureCase):
    def test_malformed_base_module_gives_no_inherited_recognition(self):
        self.write("test_base", "class Base(:\n")
        self.write("test_child", "from test_base import Base\n\n\nclass Child(Base):\n    pass\n")
        self.assertIsNone(self.module_id("test_child"))
        self.assertFalse(self.valid_id("test_child"))

    def test_unreadable_base_module_gives_no_inherited_recognition(self):
        (self.root / TESTS / "test_base.py").write_bytes(b"\xff\xfe\x00bad")
        self.write("test_child", "from test_base import Base\n\n\nclass Child(Base):\n    pass\n")
        self.assertIsNone(self.module_id("test_child"))

    def test_malformed_child_module_is_not_recognized(self):
        self.write("test_base", BASE_MODULE)
        self.write("test_child", "from test_base import Base\nclass Child(Base:\n")
        self.assertIsNone(self.module_id("test_child"))
        self.assertFalse(self.valid_id("test_child"))

    def test_import_scan_fails_closed_on_malformed_test_module(self):
        self.write("test_base", BASE_MODULE)
        self.write("test_broken", "class Broken(:\n")
        self.assertIsNone(ci_mac_modules._importing_test_ids("llmtool.widget", self.root))

    def test_import_scan_fails_closed_on_unreadable_test_module(self):
        (self.root / TESTS / "test_broken.py").write_bytes(b"\xff\xfe\x00bad")
        self.assertIsNone(ci_mac_modules._importing_test_ids("llmtool.widget", self.root))


class CycleTests(_FixtureCase):
    def test_two_module_cycle_terminates(self):
        self.write("test_one",
                   "from test_two import Two\n\n\nclass One(Two):\n    pass\n")
        self.write("test_two",
                   "from test_one import One\n\n\nclass Two(One):\n    pass\n")
        self.assertIsNone(self.module_id("test_one"))
        self.assertIsNone(self.module_id("test_two"))

    def test_cycle_does_not_hide_a_real_test_case_in_the_loop(self):
        self.write("test_one",
                   "import unittest\nimport test_two\n\n\n"
                   "class Own(unittest.TestCase):\n    pass\n\n\n"
                   "class One(test_two.Two):\n    pass\n")
        self.write("test_two",
                   "import test_one\n\n\nclass Two(test_one.Own):\n    pass\n")
        self.assertEqual(self.module_id("test_one"), "test_one")
        self.assertEqual(self.module_id("test_two"), "test_two")

    def test_self_import_terminates(self):
        self.write("test_one", "from test_one import Own\n\n\nclass One(Own):\n    pass\n")
        self.assertIsNone(self.module_id("test_one"))

    def test_three_module_cycle_terminates(self):
        self.write("test_a", "import test_b\n\n\nclass A(test_b.B):\n    pass\n")
        self.write("test_b", "import test_c\n\n\nclass B(test_c.C):\n    pass\n")
        self.write("test_c", "import test_a\n\n\nclass C(test_a.A):\n    pass\n")
        for name in ("test_a", "test_b", "test_c"):
            self.assertIsNone(self.module_id(name))


class SelectionTests(_FixtureCase):
    def setUp(self):
        super().setUp()
        ci = self.root / "tools" / "llmtool" / "ci"
        ci.mkdir(parents=True)
        (ci / "mac-modules.txt").write_text("test_base\n", encoding="utf-8")
        source = self.root / "tools" / "llmtool" / "llmtool"
        source.mkdir(parents=True)
        (source / "widget.py").write_text("VALUE = 1\n", encoding="utf-8")
        self.write("test_base", BASE_MODULE)

    def test_inheriting_module_importing_changed_module_is_selected(self):
        self.write("test_child",
                   "import test_base as fixture\nfrom llmtool import widget\n\n\n"
                   "class Child(fixture.Base):\n    pass\n")
        self.assertEqual(ci_mac_modules._importing_test_ids("llmtool.widget", self.root),
                         {"test_child"})
        selected = ci_mac_modules.select_test_ids(
            ["tools/llmtool/llmtool/widget.py"], self.root)
        self.assertEqual(selected, {"test_base", "test_child"})

    def test_chained_inheriting_module_is_selected(self):
        self.write("test_mid", "from test_base import Base\n\n\nclass _Mid(Base):\n    pass\n")
        self.write("test_child",
                   "import test_mid\nimport llmtool.widget\n\n\n"
                   "class Child(test_mid._Mid):\n    pass\n")
        self.assertEqual(ci_mac_modules._importing_test_ids("llmtool.widget", self.root),
                         {"test_child"})

    def test_non_test_case_base_module_is_not_selected(self):
        self.write("test_child",
                   "from test_base import _Plain\nfrom llmtool import widget\n\n\n"
                   "class Child(_Plain):\n    pass\n")
        self.assertEqual(ci_mac_modules._importing_test_ids("llmtool.widget", self.root),
                         set())

    def test_changed_inheriting_test_module_is_selected_directly(self):
        self.write("test_child", "from test_base import Base\n\n\nclass Child(Base):\n    pass\n")
        selected = ci_mac_modules.select_test_ids(
            [f"{TESTS}test_child.py"], self.root)
        self.assertEqual(selected, {"test_base", "test_child"})

    def test_changed_non_test_case_module_falls_back(self):
        self.write("test_child", "from test_base import _Plain\n\n\nclass Child(_Plain):\n    pass\n")
        reasons: list[str] = []
        selected = ci_mac_modules.select_test_ids(
            [f"{TESTS}test_child.py"], self.root, reasons)
        self.assertIsNone(selected)
        self.assertEqual(reasons, ["missing_or_invalid_test_module"])

    def test_cycle_in_selection_scan_terminates(self):
        self.write("test_one", "import test_two\nimport llmtool.widget\n\n\n"
                   "class One(test_two.Two):\n    pass\n")
        self.write("test_two", "import test_one\n\n\nclass Two(test_one.One):\n    pass\n")
        self.assertEqual(ci_mac_modules._importing_test_ids("llmtool.widget", self.root),
                         set())


class RealTreeTests(unittest.TestCase):
    def test_seven_modules_on_main_are_recognized(self):
        for name in SEVEN_MODULES:
            with self.subTest(module=name):
                self.assertEqual(
                    ci_mac_modules._module_id(f"{TESTS}{name}.py", REPO_ROOT), name)


if __name__ == "__main__":
    unittest.main()
