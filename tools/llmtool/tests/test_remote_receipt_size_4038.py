"""#4038: a full-selection remote-test receipt fits the limit and is still accepted."""
import ast
import base64
import contextlib
import importlib.util
import io
import json
import re
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from llmtool import remote_test as rt  # noqa: E402

SCRIPT = ROOT / "scripts" / "remote_test_receipt.py"
SPEC = importlib.util.spec_from_file_location("remote_test_receipt_size_4038", SCRIPT)
receipt_script = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(receipt_script)

SHA = "a" * 40
OTHER_SHA = "b" * 40
_MODULE = re.compile(r"test_[a-z0-9_]{1,80}\Z")
# The repository's real test module names: the selection a normal full run uses.
ALL_MODULES = tuple(sorted(
    path.stem for path in Path(__file__).resolve().parent.glob("test_*.py")
    if _MODULE.fullmatch(path.stem)))


class _Store:
    def __init__(self):
        self.saved = None

    def append_remote_test_receipt(self, task_id, receipt):
        self.saved = receipt
        return receipt


class ReceiptSizeTests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.root = Path(self._temp.name)
        self.src = self.root / "src"
        self.src.mkdir()
        self.python = self.root / "python"
        self.python.write_text("#!/bin/sh\n", encoding="utf-8")
        self.counter = 0

    @staticmethod
    def _git(cmd):
        if "rev-parse" in cmd and "HEAD" in cmd:
            return SimpleNamespace(returncode=0, stdout=SHA.encode(), stderr=b"")
        if "status" in cmd:
            return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
        if "rev-parse" in cmd and any(arg.endswith("^{tree}") for arg in cmd):
            return SimpleNamespace(returncode=0, stdout=b"c" * 40, stderr=b"")
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    @staticmethod
    def _ok(python, src, module, timeout):
        return SimpleNamespace(
            returncode=0, stdout=b"Ran 1 test in 0.001s\n\nOK\n", stderr=b"",
            timed_out=False, home=None)

    def _build(self, modules, runner):
        self.counter += 1
        out = self.root / f"out-{self.counter}"
        with contextlib.redirect_stdout(io.StringIO()):
            code = receipt_script.main(
                ["run", "--src", str(self.src), "--python", str(self.python),
                 "--out", str(out), "--sha", SHA, "--fetch-head", SHA, *modules],
                runner=runner, git=self._git)
        return code, (out / "receipt.json").read_bytes()

    def test_full_selection_is_written_compacted_accepted_and_stored(self):
        code, raw = self._build(ALL_MODULES, self._ok)

        self.assertEqual(code, 0)
        self.assertLessEqual(len(raw), 32768)
        # The full selection only fits as the compact envelope.
        self.assertEqual(set(json.loads(raw.decode())), {"z"})

        parsed = rt._validate_remote_receipt(raw, sha=SHA, modules=ALL_MODULES)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["result"], "PASS")
        self.assertTrue(rt.pass_receipt_covers(parsed, ALL_MODULES))
        self.assertEqual(parsed["modules"], list(ALL_MODULES))
        self.assertEqual([entry["module"] for entry in parsed["module_results"]],
                         list(ALL_MODULES))

        store = _Store()
        task = {"run_id": "2" * 32, "pm_session_id": "pm-" + "3" * 32}
        send = lambda: SimpleNamespace(stdout=raw, stderr=b"", returncode=0)
        with mock.patch.object(rt, "record_remote_test_event"):
            saved = rt._ec2_session(store, "1" * 32, task, "d6-task", SHA,
                                    ALL_MODULES, "e" * 64, send)
        self.assertEqual(saved["result"], "PASS")
        self.assertIs(store.saved, saved)

        # The Task store accepts and holds that same receipt.
        from llmtool import task_store
        task_store._validate_remote_test_receipts({
            "task_id": "1" * 32, "run_id": "2" * 32,
            "pm_session_id": "pm-" + "3" * 32,
            "remote_test_receipts": [saved],
        })

    def test_failing_and_timed_out_full_selection_keep_their_failure(self):
        bad = ALL_MODULES[len(ALL_MODULES) // 2]
        for result, returncode, output in (
                ("FAIL", 1, b"Ran 1 test in 0.001s\nFAILED (failures=1)\n"),
                ("TIMEOUT", 124, b"")):
            with self.subTest(result=result):
                def runner(python, src, module, timeout, *, bad=bad,
                           returncode=returncode, output=output):
                    if module == bad:
                        return SimpleNamespace(
                            returncode=returncode, stdout=output, stderr=b"",
                            timed_out=returncode == 124, home=None)
                    return self._ok(python, src, module, timeout)

                code, raw = self._build(ALL_MODULES, runner)

                self.assertNotEqual(code, 0)
                self.assertLessEqual(len(raw), 32768)
                parsed = rt._validate_remote_receipt(raw, sha=SHA, modules=ALL_MODULES)
                self.assertIsNotNone(parsed)
                self.assertEqual(parsed["result"], result)
                self.assertEqual(parsed["failures"], [bad])

    def test_oversized_answer_and_oversized_for_selection_are_refused(self):
        # Any answer over the fixed byte limit is refused before parsing.
        self.assertIsNone(rt._validate_remote_receipt(
            b" " * 32769, sha=SHA, modules=ALL_MODULES))

        # Under the byte limit, but larger than two modules can ever need.
        limit = 65536 + 1400 * 2
        packed = zlib.compress(b"0" * (limit + 1), 9)
        envelope = json.dumps(
            {"z": base64.b64encode(packed).decode("ascii")},
            separators=(",", ":")).encode()
        self.assertLessEqual(len(envelope), 32768)
        self.assertIsNone(rt._validate_remote_receipt(
            envelope, sha=SHA, modules=("test_a", "test_b")))

        # Bytes after the zlib stream end do not extend the envelope.
        body = {
            "result": "PASS", "exit_code": 0, "source_sha": SHA, "tree": "c" * 40,
            "fetch_head": SHA, "modules": ["test_a"], "identity": {"uid": 65534},
            "started_at": "2026-11-16T00:00:00Z",
            "ended_at": "2026-11-16T00:00:01Z", "elapsed_s": 1.0,
            "ran_total": 1, "final": ["OK"], "failures": [],
            "log_bytes": 0, "log_sha256": "d" * 64, "remote_log_path": None,
        }
        packed = zlib.compress(json.dumps(body, separators=(",", ":")).encode(), 9)
        clean = json.dumps(
            {"z": base64.b64encode(packed).decode("ascii")},
            separators=(",", ":")).encode()
        self.assertIsNotNone(rt._validate_remote_receipt(
            clean, sha=SHA, modules=("test_a",)))
        trailing = json.dumps(
            {"z": base64.b64encode(packed + b"extra").decode("ascii")},
            separators=(",", ":")).encode()
        self.assertIsNone(rt._validate_remote_receipt(
            trailing, sha=SHA, modules=("test_a",)))

    def test_transport_reads_at_most_the_cap_and_stops_the_host(self):
        for stream, limit in (("stdout", rt._TRANSPORT_STDOUT_LIMIT),
                              ("stderr", rt._TRANSPORT_STDERR_LIMIT)):
            with self.subTest(stream=stream):
                marker = self.root / f"host-finished-{stream}"
                program = (
                    "import sys\n"
                    f"sys.{stream}.write('x' * 10_000_000)\n"
                    f"sys.{stream}.flush()\n"
                    "open(sys.argv[1], 'w').close()\n"
                )
                result = rt._ssh_transport(
                    [sys.executable, "-", str(marker)], program, 60)
                self.assertLessEqual(len(getattr(result, stream)), limit)
                self.assertFalse(marker.exists())
        self.assertIsNone(rt._validate_remote_receipt(
            rt._ssh_transport(
                [sys.executable, "-"], "import sys; sys.stdout.write('x' * 10_000_000)\n", 60
            ).stdout,
            sha=SHA, modules=ALL_MODULES))

    def test_ec2_script_compaction_line_matches_the_written_receipt(self):
        code, raw = self._build(ALL_MODULES, self._ok)
        self.assertEqual(code, 0)
        self.assertEqual(set(json.loads(raw.decode())), {"z"})
        original = zlib.decompress(base64.b64decode(json.loads(raw.decode())["z"]))
        parsed = ast.parse(rt._REMOTE_SCRIPT)
        node = next(
            item for item in parsed.body
            if isinstance(item, ast.If) and any(
                isinstance(stmt, ast.Assign) and any(
                    isinstance(target, ast.Name) and target.id == "raw"
                    for target in stmt.targets)
                for stmt in item.body)
            and any(isinstance(part, ast.Constant) and part.value == 32768
                    for part in ast.walk(item.test)))
        namespace = {"base64": base64, "json": json, "zlib": zlib, "raw": original}
        exec(compile(ast.Module(body=[node], type_ignores=[]),
                     "<remote-compact>", "exec"), namespace)
        self.assertEqual(namespace["raw"], raw)

    def test_pass_is_refused_when_it_does_not_cover_every_selected_module(self):
        code, raw = self._build(("test_a", "test_b"), self._ok)
        self.assertEqual(code, 0)
        parsed = rt._validate_remote_receipt(
            raw, sha=SHA, modules=("test_a", "test_b"))
        self.assertIsNotNone(parsed)
        self.assertFalse(rt.pass_receipt_covers(
            parsed, ("test_a", "test_b", "test_c")))
        self.assertIsNone(rt._validate_remote_receipt(
            raw, sha=SHA, modules=("test_a", "test_b", "test_c")))

    def test_receipts_made_before_this_change_are_still_read_as_before(self):
        body = {
            "result": "PASS", "exit_code": 0, "source_sha": SHA, "tree": "c" * 40,
            "fetch_head": SHA, "modules": ["test_a", "test_b"],
            "identity": {"uid": 65534},
            "started_at": "2026-11-16T00:00:00Z",
            "ended_at": "2026-11-16T00:00:01Z", "elapsed_s": 1.0,
            "ran_total": 2, "final": ["OK", "OK"], "failures": [],
            "log_bytes": 0, "log_sha256": "d" * 64, "remote_log_path": None,
        }
        raw = json.dumps(body, separators=(",", ":")).encode()

        self.assertEqual(rt._validate_remote_receipt(
            raw, sha=SHA, modules=("test_a", "test_b")), body)
        body["fetch_head"] = OTHER_SHA
        self.assertIsNone(rt._validate_remote_receipt(
            json.dumps(body, separators=(",", ":")).encode(),
            sha=SHA, modules=("test_a", "test_b")))


if __name__ == "__main__":
    unittest.main()
