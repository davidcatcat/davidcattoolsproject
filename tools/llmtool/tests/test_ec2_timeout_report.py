import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "ec2_timeout_report.py"

MISSING = object()


def _load_report():
    spec = importlib.util.spec_from_file_location("ec2_timeout_report", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


report = _load_report()

PASS_TASK = "1" * 32
FAIL_TASK = "2" * 32
TIMEOUT_TASK = "3" * 32


def _module_result(module, final):
    return {"module": module, "ran": 1, "skipped": 0, "final": final}


def _receipt(*, result="TIMEOUT", modules=("test_alpha",), elapsed=10,
             failures=(), module_results=MISSING, final=MISSING, **extra):
    receipt = {
        "result": result,
        "modules": list(modules),
        "started_at": "2026-01-02T03:04:05Z",
        "ended_at": "2026-01-02T03:04:15Z",
        "elapsed_s": elapsed,
        "failures": None if failures is None else list(failures),
    }
    if module_results is not MISSING:
        receipt["module_results"] = module_results
    if final is MISSING:
        if type(module_results) is list:
            receipt["final"] = [item["final"] for item in module_results]
        else:
            receipt["final"] = ["NO_FINAL"] * len(receipt["modules"])
    else:
        receipt["final"] = final
    receipt.update(extra)
    return receipt


def _write_record(state_dir, task_id, receipts):
    (Path(state_dir) / (task_id + ".json")).write_text(
        json.dumps({"task_id": task_id, "remote_test_receipts": receipts}),
        encoding="utf-8")


def _run(state_dir):
    stdout = io.StringIO()
    with contextlib.redirect_stdout(stdout):
        code = report.main(["--state-dir", str(state_dir)])
    return code, stdout.getvalue()


class TimeoutReportTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_only_timeout_receipts_are_reported(self):
        _write_record(self.root, PASS_TASK, [_receipt(
            result="PASS", modules=("test_pass",), final=["OK"],
            module_results=[_module_result("test_pass", "OK")])])
        _write_record(self.root, FAIL_TASK, [_receipt(
            result="FAIL", modules=("test_fail",), failed=["test_fail"],
            module_results=[_module_result("test_fail", "FAILED (failures=1)")])])
        _write_record(self.root, TIMEOUT_TASK, [_receipt(
            modules=("test_alpha", "test_beta"), failures=("test_beta",),
            module_results=[_module_result("test_alpha", "OK"),
                            _module_result("test_beta", "NO_FINAL")])])

        code, output = _run(self.root)

        self.assertEqual(code, 0)
        self.assertIn("TIMEOUT RECEIPTS: 1", output)
        self.assertIn("task=" + TIMEOUT_TASK, output)
        self.assertNotIn(PASS_TASK, output)
        self.assertNotIn(FAIL_TASK, output)

    def test_each_timeout_shape_names_the_running_module_or_unknown(self):
        with_final = "4" * 32
        without_final = "5" * 32
        outside = "6" * 32
        # A later planned module proves the run stopped while the named module
        # was running instead of finishing every module.
        _write_record(self.root, with_final, [_receipt(
            modules=("test_first", "test_second", "test_later"),
            failures=("test_second",),
            module_results=[_module_result("test_first", "OK"),
                            _module_result("test_second", "OK")])])
        _write_record(self.root, without_final, [_receipt(
            modules=("test_hang", "test_later"), failures=("test_hang",),
            module_results=[_module_result("test_hang", "NO_FINAL")])])
        _write_record(self.root, outside, [_receipt(
            modules=("test_alpha", "test_beta"), failures=(),
            module_results=[])])

        _, output = _run(self.root)

        self.assertIn("task=" + with_final, output)
        self.assertIn("  running: test_second", output)
        self.assertIn("task=" + without_final, output)
        self.assertIn("  running: test_hang", output)
        self.assertIn("task=" + outside, output)
        self.assertIn("  running: unknown", output)
        # The interrupted module's final word never decides the running module.
        self.assertNotIn("  running: test_first", output)

    def test_hosted_deadline_before_next_module_is_unknown(self):
        # remote_test_receipt.py appends the next planned module with NO_FINAL
        # and ran=0 when the 540 s total deadline expires, although that
        # module never started. The receipt cannot tell this from a module's
        # own run hitting the limit, so the running module is unknown.
        task_id = "f" * 32
        _write_record(self.root, task_id, [_receipt(
            modules=("test_alpha", "test_beta", "test_gamma"),
            failures=("test_gamma",), elapsed=540,
            module_results=[_module_result("test_alpha", "OK"),
                            _module_result("test_beta", "OK"),
                            {"module": "test_gamma", "ran": 0, "skipped": 0,
                             "final": "NO_FINAL"}])])

        _, output = _run(self.root)

        self.assertIn("task=" + task_id, output)
        self.assertIn("  running: unknown", output)

    def test_timeout_after_last_module_ended_is_unknown(self):
        # A cleanup timeout at the total limit ends the run after the last
        # module already produced its failed summary. The last failure and the
        # last module_results entry agree, but no module was running then.
        task_id = "d" * 32
        _write_record(self.root, task_id, [_receipt(
            modules=("test_alpha", "test_beta", "test_gamma"),
            failures=("test_gamma",), elapsed=540,
            module_results=[_module_result("test_alpha", "OK"),
                            _module_result("test_beta", "OK"),
                            _module_result("test_gamma",
                                           "FAILED (failures=1)")])])

        _, output = _run(self.root)

        self.assertIn("task=" + task_id, output)
        self.assertIn("  running: unknown", output)
        self.assertIn("test_gamma=FAILED (failures=1)", output)

    def test_late_module_timeout_without_final_word_is_unknown(self):
        # A module can start with less than the remaining total budget and
        # time out at the 540 s limit with no final word or Ran line. That is
        # indistinguishable from a deadline before or after a module, so the
        # running module is unknown rather than named.
        task_id = "a" * 32
        _write_record(self.root, task_id, [_receipt(
            modules=("test_alpha", "test_beta", "test_gamma"),
            failures=("test_beta",), elapsed=540,
            module_results=[_module_result("test_alpha", "OK"),
                            {"module": "test_beta", "ran": 0, "skipped": 0,
                             "final": "NO_FINAL"}])])

        _, output = _run(self.root)

        self.assertIn("task=" + task_id, output)
        self.assertIn("  running: unknown", output)

    def test_module_timeout_after_a_failed_summary_is_reported(self):
        # Both producers append the interrupted module to failures and record
        # it in module_results even when it already emitted a FAILED summary.
        # The final word therefore never makes the module unknown.
        task_id = "c" * 32
        _write_record(self.root, task_id, [_receipt(
            modules=("test_alpha", "test_beta", "test_later"),
            failures=("test_beta",), elapsed=200,
            module_results=[_module_result("test_alpha", "OK"),
                            _module_result("test_beta",
                                           "FAILED (failures=1)")])])

        _, output = _run(self.root)

        self.assertIn("task=" + task_id, output)
        self.assertIn("  running: test_beta", output)
        self.assertNotIn("  running: unknown", output)

    def test_ec2_timeout_before_a_later_module_is_recorded_is_unknown(self):
        # remote_test_part1.py can raise TimeoutExpired while executing a later
        # module. The interrupted module is absent from both failures and
        # module_results, so the receipt names no running module.
        task_id = "b" * 32
        _write_record(self.root, task_id, [_receipt(
            modules=("test_alpha", "test_beta", "test_gamma"),
            failures=(), elapsed=480,
            module_results=[_module_result("test_alpha", "OK"),
                            _module_result("test_beta", "OK")])])

        _, output = _run(self.root)

        self.assertIn("task=" + task_id, output)
        self.assertIn("  running: unknown", output)

    def test_ec2_cleanup_timeout_after_a_failed_module_is_unknown(self):
        # The cleanup timeout ends the run outside any module. The last
        # recorded result belongs to a later module that already passed, so the
        # earlier failure is not the running module.
        task_id = "e" * 32
        _write_record(self.root, task_id, [_receipt(
            modules=("test_alpha", "test_beta", "test_gamma"),
            failures=("test_beta",), elapsed=540,
            module_results=[_module_result("test_alpha", "OK"),
                            _module_result("test_beta",
                                           "FAILED (failures=1)"),
                            _module_result("test_gamma", "OK")])])

        _, output = _run(self.root)

        self.assertIn("task=" + task_id, output)
        self.assertIn("  running: unknown", output)
        self.assertIn("test_beta=FAILED (failures=1)", output)
        self.assertIn("TOTALS BY RUNNING MODULE\nunknown: 1\n", output)
        self.assertIn("TOTALS BY ELAPSED BAND\n"
                      "<60s: 0\n60-179s: 0\n180-539s: 0\n>=540s: 1\n", output)

    def test_ec2_cleanup_timeout_before_the_total_limit_is_unknown(self):
        # Cleanup runs after the last planned module failed, so its failure and
        # module result agree even though the module had already ended and no
        # module was running. Cleanup can time out well before the total limit.
        task_id = "1" * 32
        _write_record(self.root, task_id, [_receipt(
            modules=("test_alpha", "test_beta", "test_gamma"),
            failures=("test_gamma",), elapsed=200,
            module_results=[_module_result("test_alpha", "OK"),
                            _module_result("test_beta", "OK"),
                            _module_result("test_gamma",
                                           "FAILED (failures=1)")])])

        _, output = _run(self.root)

        self.assertIn("task=" + task_id, output)
        self.assertIn("  running: unknown", output)
        self.assertIn("test_gamma=FAILED (failures=1)", output)

    def test_ec2_module_timeout_before_the_total_limit_is_reported(self):
        # A module's own timeout is recorded before the EC2 work deadline, but
        # cleanup can push elapsed_s past the old 480 s cutoff. The matching
        # failure and module result with a later planned module still identify
        # the interrupted module, so it is reported below the total limit.
        task_id = "2" * 32
        _write_record(self.root, task_id, [_receipt(
            modules=("test_alpha", "test_beta", "test_gamma"),
            failures=("test_beta",), elapsed=500,
            module_results=[_module_result("test_alpha", "OK"),
                            _module_result("test_beta", "NO_FINAL")])])

        _, output = _run(self.root)

        self.assertIn("task=" + task_id, output)
        self.assertIn("  running: test_beta", output)
        self.assertNotIn("  running: unknown", output)

    def test_totals_group_by_running_module_and_elapsed_band(self):
        fixtures = (
            ("7" * 32, "test_a", 10),
            ("8" * 32, "test_a", 100),
            ("9" * 32, "test_b", 200),
            ("a" * 32, None, 600),
        )
        for task_id, running, elapsed in fixtures:
            if running is None:
                modules = ("test_alpha",)
                failures = ()
                module_results = []
            else:
                modules = (running, "test_later")
                failures = (running,)
                module_results = [_module_result(running, "NO_FINAL")]
            _write_record(self.root, task_id, [_receipt(
                modules=modules, elapsed=elapsed, failures=failures,
                module_results=module_results)])

        _, output = _run(self.root)

        self.assertIn(
            "TOTALS BY RUNNING MODULE\ntest_a: 2\ntest_b: 1\nunknown: 1\n",
            output)
        self.assertIn(
            "TOTALS BY ELAPSED BAND\n"
            "<60s: 1\n60-179s: 1\n180-539s: 1\n>=540s: 1\n",
            output)

    def test_output_has_no_log_path_excerpt_or_other_receipt_free_text(self):
        _write_record(self.root, TIMEOUT_TASK, [_receipt(
            modules=("test_alpha",), failures=("test_alpha",),
            module_results=[_module_result("test_alpha", "NO_FINAL")],
            failure_excerpt="EXCERPT_MARKER_9f",
            remote_log_path="/tmp/REMOTE_LOG_PATH_MARKER",
            log_sha256="LOG_SHA_MARKER",
            command_digest="COMMAND_DIGEST_MARKER",
            tree="TREE_MARKER")])

        _, output = _run(self.root)

        for marker in ("EXCERPT_MARKER_9f", "REMOTE_LOG_PATH_MARKER",
                       "LOG_SHA_MARKER", "COMMAND_DIGEST_MARKER", "TREE_MARKER"):
            self.assertNotIn(marker, output)
        self.assertIn("test_alpha=NO_FINAL", output)

    def test_output_derived_final_words_are_redacted(self):
        _write_record(self.root, TIMEOUT_TASK, [_receipt(
            modules=("test_alpha",), failures=("test_alpha",),
            module_results=[_module_result(
                "test_alpha", "ERROR: /tmp/FINAL_FREE_TEXT_MARKER")])])

        _, output = _run(self.root)

        self.assertNotIn("FINAL_FREE_TEXT_MARKER", output)
        self.assertNotIn("ERROR: /tmp", output)
        self.assertIn("test_alpha=REDACTED", output)

    def test_malformed_result_fields_are_counted_not_skipped(self):
        missing_result = _receipt(
            modules=("test_alpha",), failures=("test_alpha",),
            module_results=[_module_result("test_alpha", "NO_FINAL")])
        del missing_result["result"]
        _write_record(self.root, "d" * 32, [
            missing_result,
            _receipt(result=None),
            _receipt(result=7),
            _receipt(result=["TIMEOUT"]),
            _receipt(result="NOT_A_RESULT"),
            _receipt(result="PASS", modules=("test_pass",), final=["OK"],
                     module_results=[_module_result("test_pass", "OK")]),
        ])

        code, output = _run(self.root)

        self.assertEqual(code, 0)
        self.assertIn("TIMEOUT RECEIPTS: 0", output)
        self.assertIn("MALFORMED RECEIPTS: 5", output)

    def test_malformed_non_timeout_receipts_are_counted(self):
        bad_final = _receipt(
            result="PASS", modules=("test_pass",), final=[7],
            module_results=[_module_result("test_pass", "OK")])
        bad_elapsed = _receipt(
            result="FAIL", modules=("test_fail",), elapsed=None,
            failures=("test_fail",), final=["FAILED"],
            module_results=[_module_result("test_fail", "FAILED")])
        missing_started = _receipt(
            result="PASS", modules=("test_pass",), final=["OK"],
            module_results=[_module_result("test_pass", "OK")])
        del missing_started["started_at"]
        _write_record(self.root, "e" * 32, [
            bad_final,
            bad_elapsed,
            missing_started,
            _receipt(result="PASS", modules=("test_pass",), final=["OK"],
                     module_results=[_module_result("test_pass", "OK")]),
        ])

        code, output = _run(self.root)

        self.assertEqual(code, 0)
        self.assertIn("TIMEOUT RECEIPTS: 0", output)
        self.assertIn("MALFORMED RECEIPTS: 3", output)

    def test_malformed_records_and_receipts_are_counted_and_skipped(self):
        (self.root / "bad-record.json").write_text("{not json", encoding="utf-8")
        _write_record(self.root, "b" * 32, "not-a-list")
        _write_record(self.root, "c" * 32, [
            None,
            _receipt(elapsed=None),
            _receipt(module_results=None),
            _receipt(failures=None),
            _receipt(module_results=[{"module": "test_alpha", "ran": None,
                                      "skipped": 0, "final": "NO_FINAL"}]),
            _receipt(module_results=[{"module": "test_alpha", "ran": 1,
                                      "skipped": 0, "final": 7}]),
            _receipt(modules=("test_alpha",), failures=("test_alpha",),
                     module_results=[_module_result("test_alpha", "NO_FINAL")]),
        ])

        code, output = _run(self.root)

        self.assertEqual(code, 0)
        self.assertIn("TIMEOUT RECEIPTS: 1", output)
        self.assertIn("MALFORMED RECORDS: 2", output)
        self.assertIn("MALFORMED RECEIPTS: 6", output)

    def test_script_writes_nothing_into_the_state_directory(self):
        _write_record(self.root, TIMEOUT_TASK, [_receipt(
            modules=("test_alpha",), failures=("test_alpha",),
            module_results=[_module_result("test_alpha", "NO_FINAL")])])
        before = self._snapshot()
        _run(self.root)
        after = self._snapshot()
        self.assertEqual(before, after)

    def _snapshot(self):
        snapshot = {}
        for path in sorted(self.root.rglob("*")):
            relative = path.relative_to(self.root).as_posix()
            if path.is_dir():
                snapshot[relative] = ("dir",)
            else:
                snapshot[relative] = (
                    "file", path.stat().st_size, path.stat().st_mtime_ns,
                    path.read_bytes())
        return snapshot

    def test_elapsed_band_boundaries(self):
        self.assertEqual(report.elapsed_band(0), "<60s")
        self.assertEqual(report.elapsed_band(59.9), "<60s")
        self.assertEqual(report.elapsed_band(60), "60-179s")
        self.assertEqual(report.elapsed_band(180), "180-539s")
        self.assertEqual(report.elapsed_band(540), ">=540s")


if __name__ == "__main__":
    unittest.main()
