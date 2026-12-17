"""#2793: spec test-module folders come from the default test layout."""

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from llmtool import spec_template, test_layout  # noqa: E402
from llmtool.test_layout import TestLayout  # noqa: E402

SCRIPT = ROOT / "scripts" / "spec_preflight.py"
_SPEC = importlib.util.spec_from_file_location(
    "spec_preflight_test_folders_2793", SCRIPT
)
spec_preflight = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(spec_preflight)

CUSTOM_LAYOUT = TestLayout(
    search_dirs=("tools/llmtool/unit_tests", "scripts/checks"),
    unittest_dirs=("tools/llmtool/unit_tests",),
    unittest_discovery_root="tools/llmtool/unit_tests",
    unittest_discovery_cwd=".",
)

WRITE = "tools/llmtool/llmtool/example.py"
DEFAULT_TEST = "tools/llmtool/tests/test_example.py"
CUSTOM_TEST = "tools/llmtool/unit_tests/test_example.py"
DEFAULT_SCRIPT_TEST = "scripts/test_monitor.py"
CUSTOM_SCRIPT_TEST = "scripts/checks/test_monitor.py"
CUSTOM_SCRIPT_WRITE = "scripts/checks/monitor.py"
DEFAULT_SCRIPT_WRITE = "scripts/monitor.py"


class SpecTemplateTestFoldersTests(unittest.TestCase):
    def test_default_layout_gives_main_answers(self):
        self.assertTrue(spec_template._has_test_module([DEFAULT_TEST], [WRITE]))
        self.assertFalse(
            spec_template._has_test_module([DEFAULT_SCRIPT_TEST], [WRITE])
        )
        self.assertTrue(
            spec_template._has_test_module(
                [DEFAULT_SCRIPT_TEST], [DEFAULT_SCRIPT_WRITE]
            )
        )
        self.assertFalse(
            spec_template._has_test_module(
                [DEFAULT_SCRIPT_TEST], [DEFAULT_SCRIPT_WRITE, WRITE]
            )
        )
        self.assertFalse(
            spec_template._has_test_module(
                ["scripts/sub/test_monitor.py"], [DEFAULT_SCRIPT_WRITE]
            )
        )
        self.assertEqual(
            spec_template._code_writes(
                [DEFAULT_TEST, DEFAULT_SCRIPT_TEST, WRITE, "docs/example.py"]
            ),
            [DEFAULT_SCRIPT_TEST, WRITE],
        )

    def test_layout_folders_change_code_writes_and_admitted_reads(self):
        with mock.patch.object(
            test_layout, "default_layout", return_value=CUSTOM_LAYOUT
        ):
            self.assertEqual(
                spec_template._code_writes([CUSTOM_TEST, DEFAULT_TEST, WRITE]),
                [DEFAULT_TEST, WRITE],
            )
            self.assertFalse(
                spec_template._has_test_module([DEFAULT_TEST], [WRITE])
            )
            self.assertTrue(
                spec_template._has_test_module([CUSTOM_TEST], [WRITE])
            )
            self.assertTrue(
                spec_template._has_test_module(
                    [CUSTOM_SCRIPT_TEST], [CUSTOM_SCRIPT_WRITE]
                )
            )
            self.assertFalse(
                spec_template._has_test_module(
                    [DEFAULT_SCRIPT_TEST], [CUSTOM_SCRIPT_WRITE]
                )
            )
            self.assertFalse(
                spec_template._has_test_module(
                    [CUSTOM_SCRIPT_TEST], [CUSTOM_SCRIPT_WRITE, WRITE]
                )
            )


class SpecPreflightTestFoldersTests(unittest.TestCase):
    def _check_scope(self, writes, reads):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            for rel in set(writes) | set(reads):
                path = repo / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("# file\n", encoding="utf-8")
            spec = {"write": writes, "read": reads, "acceptance": []}
            return spec_preflight.check_read_scope(spec, repo)

    def test_default_layout_gives_main_answers(self):
        self.assertEqual(
            self._check_scope([WRITE], [WRITE, DEFAULT_TEST]), []
        )
        self.assertEqual(
            self._check_scope(
                [DEFAULT_SCRIPT_WRITE],
                [DEFAULT_SCRIPT_WRITE, DEFAULT_SCRIPT_TEST],
            ),
            [],
        )
        self.assertEqual(
            self._check_scope([WRITE], [WRITE, DEFAULT_SCRIPT_TEST]),
            ["read_no_test_module"],
        )
        self.assertEqual(
            self._check_scope(
                [DEFAULT_SCRIPT_WRITE, WRITE],
                [DEFAULT_SCRIPT_WRITE, WRITE, DEFAULT_SCRIPT_TEST],
            ),
            ["read_no_test_module"],
        )
        self.assertEqual(
            self._check_scope([DEFAULT_TEST], [DEFAULT_TEST]), []
        )

    def test_layout_folders_change_code_writes_and_admitted_reads(self):
        with mock.patch.object(
            test_layout, "default_layout", return_value=CUSTOM_LAYOUT
        ):
            self.assertEqual(
                self._check_scope([CUSTOM_TEST], []), []
            )
            self.assertEqual(
                self._check_scope([DEFAULT_TEST], []),
                ["read_no_test_module"],
            )
            self.assertEqual(
                self._check_scope([WRITE], [WRITE, DEFAULT_TEST]),
                ["read_no_test_module"],
            )
            self.assertEqual(
                self._check_scope([WRITE], [WRITE, CUSTOM_TEST]), []
            )
            self.assertEqual(
                self._check_scope(
                    [CUSTOM_SCRIPT_WRITE],
                    [CUSTOM_SCRIPT_WRITE, CUSTOM_SCRIPT_TEST],
                ),
                [],
            )
            self.assertEqual(
                self._check_scope(
                    [CUSTOM_SCRIPT_WRITE],
                    [CUSTOM_SCRIPT_WRITE, DEFAULT_SCRIPT_TEST],
                ),
                ["read_no_test_module"],
            )
            self.assertEqual(
                self._check_scope(
                    [CUSTOM_SCRIPT_WRITE, WRITE],
                    [CUSTOM_SCRIPT_WRITE, WRITE, CUSTOM_SCRIPT_TEST],
                ),
                ["read_no_test_module"],
            )


if __name__ == "__main__":
    unittest.main()
