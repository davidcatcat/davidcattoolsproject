"""#4052: a module with no failing test must not fail on its skipped count.

The local exact-head driver runs each module in its own unittest process; these
tests run that real driver over small synthetic modules. A class skipped as a
whole is counted in both the Ran line and the skipped count, so one module's two
counts cannot show whether a test truly ran; the run's totals decide that.
"""
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from llmtool import remote_test_local  # noqa: E402

GROUP_SKIPPED = """
import unittest

@unittest.skip("whole class skipped")
class SkippedGroup(unittest.TestCase):
    def test_one(self):
        pass
    def test_two(self):
        pass
    def test_three(self):
        pass
    def test_four(self):
        pass
    def test_five(self):
        pass

class RanOne(unittest.TestCase):
    def test_one(self):
        self.assertTrue(True)
"""

ALL_SKIPPED = """
import unittest

@unittest.skip("whole class skipped")
class AllSkipped(unittest.TestCase):
    def test_one(self):
        pass
    def test_two(self):
        pass
"""

ONE_PASS = """
import unittest

class OnePass(unittest.TestCase):
    def test_one(self):
        self.assertTrue(True)
    def test_two(self):
        self.assertTrue(True)
    def test_three(self):
        self.assertTrue(True)
    def test_four(self):
        self.assertTrue(True)
    def test_five(self):
        self.assertTrue(True)
    def test_six(self):
        self.assertTrue(True)
"""


class LocalSkippedModuleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / "root"
        package = self.root / "tools" / "llmtool" / "llmtool"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text("", encoding="utf-8")
        (self.root / "tools" / "llmtool" / "tests").mkdir()

    def write_module(self, name, source):
        path = self.root / "tools" / "llmtool" / "tests" / (name + ".py")
        path.write_text(textwrap.dedent(source), encoding="utf-8")

    def run_driver(self, names):
        scratch = Path(tempfile.mkdtemp(dir=self.base, prefix="tmp-"))
        env = dict(os.environ, TMPDIR=str(scratch))
        proc = subprocess.run(
            [sys.executable, "-I", "-c", remote_test_local._LOCAL_DRIVER, "120", *names],
            cwd=str(self.root), env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180, check=False)
        summary = json.loads(
            (scratch / "llmtool-local-receipt.json").read_text(encoding="utf-8"))
        return proc.returncode, summary

    def test_group_skipped_module_passes_beside_a_ran_module(self):
        self.write_module("test_group_skipped", GROUP_SKIPPED)
        self.write_module("test_one_pass", ONE_PASS)

        code, summary = self.run_driver(["test_group_skipped", "test_one_pass"])

        self.assertEqual(code, 0)
        self.assertEqual(summary["result"], "PASS")
        self.assertEqual(summary["failures"], [])
        self.assertEqual(summary["module_results"][0]["ran"], 6)
        self.assertEqual(summary["module_results"][0]["skipped"], 5)

    def test_all_skipped_module_passes_when_the_run_has_a_ran_module(self):
        self.write_module("test_all_skipped", ALL_SKIPPED)
        self.write_module("test_one_pass", ONE_PASS)

        code, summary = self.run_driver(["test_all_skipped", "test_one_pass"])

        self.assertEqual(code, 0)
        self.assertEqual(summary["result"], "PASS")
        self.assertEqual(summary["failures"], [])
        self.assertEqual(summary["module_results"][0]["ran"], 2)
        self.assertEqual(summary["module_results"][0]["skipped"], 2)

    def test_a_single_module_ran_not_greater_than_skipped_is_not_pass(self):
        self.write_module("test_all_skipped", ALL_SKIPPED)

        code, summary = self.run_driver(["test_all_skipped"])

        self.assertNotEqual(code, 0)
        self.assertEqual(summary["result"], "FAIL")
        # The module itself did not fail; only the run's totals did not pass.
        self.assertEqual(summary["failures"], [])
        self.assertEqual(summary["ran_total"], 2)
        self.assertEqual(summary["module_results"][0]["skipped"], 2)


if __name__ == "__main__":
    unittest.main()
