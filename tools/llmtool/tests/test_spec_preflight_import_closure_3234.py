import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "spec_preflight.py"

SPEC = importlib.util.spec_from_file_location("spec_preflight_import_closure_3234", SCRIPT)
spec_preflight = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(spec_preflight)


class SpecPreflightImportClosureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name)
        self.repo = self.dir / "repo"
        self.pkg = self.repo / "tools" / "llmtool" / "llmtool"
        self.tests_dir = self.repo / "tools" / "llmtool" / "tests"
        self.pkg.mkdir(parents=True)
        self.tests_dir.mkdir(parents=True)
        (self.pkg / "__init__.py").write_text("", encoding="utf-8")
        (self.tests_dir / "test_worker.py").write_text("", encoding="utf-8")

    def _base_spec(self, read_paths, write_paths):
        return {
            "request": "Update worker helper.",
            "summary": "Keep import closure in read scope.",
            "goal": "Check direct in-package imports.",
            "acceptance": ["All imported modules are readable."],
            "read": read_paths,
            "write": write_paths,
        }

    def test_missing_one_of_two_in_package_imports_fails_with_exact_path(self):
        (self.pkg / "alpha.py").write_text("VALUE = 1\n", encoding="utf-8")
        (self.pkg / "beta.py").write_text("VALUE = 2\n", encoding="utf-8")
        (self.pkg / "worker.py").write_text(
            "from . import alpha\nfrom .beta import VALUE\n",
            encoding="utf-8",
        )
        spec = self._base_spec(
            read_paths=[
                "tools/llmtool/llmtool/worker.py",
                "tools/llmtool/llmtool/alpha.py",
                "tools/llmtool/tests/test_worker.py",
            ],
            write_paths=["tools/llmtool/llmtool/worker.py"],
        )
        failures = spec_preflight.check_read_scope(spec, self.repo)
        self.assertEqual(
            failures,
            ["read_import_closure_missing:tools/llmtool/llmtool/beta.py"],
        )

        spec_path = self.dir / "spec.json"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = spec_preflight.main([str(spec_path), "--repo", str(self.repo)])
        self.assertEqual(rc, 1)
        self.assertEqual(
            out.getvalue(),
            "SPEC_PREFLIGHT_FAIL:read_import_closure_missing:tools/llmtool/llmtool/beta.py\n",
        )

    def test_all_imported_in_package_modules_in_read_passes(self):
        (self.pkg / "alpha.py").write_text("VALUE = 1\n", encoding="utf-8")
        (self.pkg / "beta.py").write_text("VALUE = 2\n", encoding="utf-8")
        (self.pkg / "worker.py").write_text(
            "from . import alpha\nfrom llmtool.beta import VALUE\n",
            encoding="utf-8",
        )
        spec = self._base_spec(
            read_paths=[
                "tools/llmtool/llmtool/worker.py",
                "tools/llmtool/llmtool/alpha.py",
                "tools/llmtool/llmtool/beta.py",
                "tools/llmtool/tests/test_worker.py",
            ],
            write_paths=["tools/llmtool/llmtool/worker.py"],
        )
        self.assertEqual(spec_preflight.check_read_scope(spec, self.repo), [])

        spec_path = self.dir / "spec.json"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = spec_preflight.main([str(spec_path), "--repo", str(self.repo)])
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue(), "SPEC_PREFLIGHT_OK\n")

    def test_function_body_and_absolute_llmtool_imports_are_both_checked(self):
        (self.pkg / "lazy_mod.py").write_text("X = 1\n", encoding="utf-8")
        (self.pkg / "abs_mod.py").write_text("Y = 2\n", encoding="utf-8")
        (self.pkg / "worker.py").write_text(
            "import llmtool.abs_mod\n"
            "def run():\n"
            "    from . import lazy_mod\n"
            "    return lazy_mod.X + llmtool.abs_mod.Y\n",
            encoding="utf-8",
        )
        spec = self._base_spec(
            read_paths=[
                "tools/llmtool/llmtool/worker.py",
                "tools/llmtool/tests/test_worker.py",
            ],
            write_paths=["tools/llmtool/llmtool/worker.py"],
        )
        failures = spec_preflight.check_read_scope(spec, self.repo)
        self.assertEqual(
            failures,
            [
                "read_import_closure_missing:tools/llmtool/llmtool/abs_mod.py",
                "read_import_closure_missing:tools/llmtool/llmtool/lazy_mod.py",
            ],
        )

    def test_nonexistent_write_file_is_skipped(self):
        spec = self._base_spec(
            read_paths=["tools/llmtool/tests/test_worker.py"],
            write_paths=["tools/llmtool/llmtool/new_worker.py"],
        )
        self.assertEqual(spec_preflight.check_read_scope(spec, self.repo), [])

    def test_stdlib_only_imports_produce_no_failure(self):
        (self.pkg / "worker.py").write_text(
            "import json\nfrom pathlib import Path\n",
            encoding="utf-8",
        )
        spec = self._base_spec(
            read_paths=[
                "tools/llmtool/llmtool/worker.py",
                "tools/llmtool/tests/test_worker.py",
            ],
            write_paths=["tools/llmtool/llmtool/worker.py"],
        )
        self.assertEqual(spec_preflight.check_read_scope(spec, self.repo), [])


if __name__ == "__main__":
    unittest.main()
