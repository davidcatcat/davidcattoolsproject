#!/usr/bin/env python3
"""Read-only report of EC2 remote-test TIMEOUT receipts.

Issue #3662 item 3: measure which module was running when an EC2 remote test
timed out, before deciding what ``task advance`` should do next.

The script only reads Task record JSON files. It never writes, and it prints
only the fields needed for the measurement: Task id, receipt times, elapsed
seconds, planned module count, each recorded module with a fixed final word or
a redaction, and the module the producer's timeout evidence names. It never
prints a receipt's log path, failure excerpt or any other free text.
"""

import argparse
import json
import math
import re
import sys
from pathlib import Path

# Same value as llmtool.task_store.default_root(); kept local so the script
# runs without importing the package.
DEFAULT_STATE_DIR = Path.home() / ".local" / "state" / "llmtool" / "tasks"

# Timed-out remote tests are bounded by a 180 s module limit and a 540 s total
# limit, so the bands line up with those producer thresholds.
ELAPSED_BANDS = (
    (60.0, "<60s"),
    (180.0, "60-179s"),
    (540.0, "180-539s"),
    (math.inf, ">=540s"),
)
UNKNOWN = "unknown"
REDACTED = "REDACTED"
# The producers stop a run at this total limit (remote_test_receipt.py
# _TOTAL_TIMEOUT); the hosted producer records the next module as unstarted
# when it expires before that module begins.
_TOTAL_TIMEOUT_S = 540.0
_UTC_SECONDS = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\Z")
_TASK_ID = re.compile(r"[0-9a-f]{32}\Z")
_MODULE_NAME = re.compile(r"test_[a-z0-9_]{1,80}\Z")
# Results both producers can write. Anything else is a malformed receipt, not
# a non-TIMEOUT receipt to skip, so a missing or wrongly typed result is
# counted instead of disappearing.
_VALID_RESULTS = frozenset(("PASS", "FAIL", "TIMEOUT", "SHA_MISMATCH", "UNKNOWN"))
# Only fixed unittest summaries and producer constants are printed. A final
# word is output-derived free text, because final_line() accepts any line that
# starts with ERROR, so anything else is redacted.
_SAFE_FINAL = re.compile(
    r"(?:OK|NO_FINAL|LAUNCH_FAILED|CHECKOUT_INVALID|"
    r"OK \((?:skipped=\d+|expected failures=\d+)"
    r"(?:, (?:skipped=\d+|expected failures=\d+))*\)|"
    r"FAILED(?: \((?:failures|errors)=\d+"
    r"(?:, (?:failures|errors)=\d+)*\))?)\Z")


def elapsed_band(seconds):
    """Return the label of the elapsed-time band holding ``seconds``."""
    for upper, label in ELAPSED_BANDS:
        if seconds < upper:
            return label
    return ELAPSED_BANDS[-1][1]


def _is_number(value):
    if type(value) not in (int, float) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except (OverflowError, ValueError):
        return False


def _is_non_negative_int(value):
    return type(value) is int and value >= 0


def _valid_module_results(value):
    if type(value) is not list:
        return False
    for item in value:
        if (type(item) is not dict or
                type(item.get("module")) is not str or
                _MODULE_NAME.fullmatch(item["module"]) is None or
                not _is_non_negative_int(item.get("ran")) or
                not _is_non_negative_int(item.get("skipped")) or
                type(item.get("final")) is not str):
            return False
    return True


def _valid_receipt(receipt, modules):
    """The fields this report consumes, strictly typed.

    Applied to every receipt result, not just TIMEOUT, so a PASS or FAIL
    receipt with missing, null or wrongly typed fields is counted as malformed
    instead of disappearing from the malformed count.
    """
    return (type(receipt.get("started_at")) is str and
            _UTC_SECONDS.fullmatch(receipt["started_at"]) is not None and
            type(receipt.get("ended_at")) is str and
            _UTC_SECONDS.fullmatch(receipt["ended_at"]) is not None and
            _is_number(receipt.get("elapsed_s")) and receipt["elapsed_s"] >= 0 and
            type(modules) is list and bool(modules) and
            all(type(module) is str and _MODULE_NAME.fullmatch(module)
                for module in modules) and
            type(receipt.get("failures")) is list and
            all(type(module) is str and _MODULE_NAME.fullmatch(module)
                for module in receipt["failures"]) and
            type(receipt.get("final")) is list and
            all(type(line) is str for line in receipt["final"]) and
            ("module_results" not in receipt or
             _valid_module_results(receipt["module_results"])))


def _finished_modules(receipt, modules):
    """Recorded (module, final) pairs, from module_results or the final list."""
    results = receipt.get("module_results")
    if type(results) is list:
        return [(item["module"], item["final"]) for item in results]
    finals = receipt.get("final")
    if (type(finals) is list and len(finals) == len(modules) and
            all(type(line) is str for line in finals)):
        return list(zip(modules, finals))
    return []


def _completed_failure(final):
    """A unittest failure summary means the module finished before the timeout."""
    return final.startswith("FAILED")


def _unstarted_module(receipt, module, final):
    """True when a NO_FINAL result is the producer's unstarted-module placeholder.

    The hosted producer (``remote_test_receipt.py``) appends the next planned
    module to ``failures`` and ``module_results`` with ``NO_FINAL`` and
    ``ran=0`` when the 540 s total deadline expires before that module starts.
    It never ran a test, so this is not the running module even though its name
    is the last one recorded. A module that did start before the total deadline
    has either a final word or a non-zero ``ran`` count; only the combination
    of the total budget being spent and ``NO_FINAL`` with ``ran=0`` matches the
    unstarted placeholder, so the receipt has no evidence that the module
    started and the running module is unknown.
    """
    if final != "NO_FINAL":
        return False
    total = receipt.get("elapsed_s")
    if not _is_number(total) or total < _TOTAL_TIMEOUT_S:
        return False
    entries = receipt.get("module_results")
    if type(entries) is not list or not entries:
        return False
    last = entries[-1]
    return (type(last) is dict and last.get("module") == module and
            last.get("ran") == 0)


def _running_module(receipt, modules, results):
    """The module the producer's timeout evidence names, else None.

    A timeout inside the module loop appends the interrupted module to
    ``failures`` and records it as the last ``module_results`` entry before
    stopping. A timeout that ends the run outside a module (for example the
    EC2 producer's cleanup after the last module already failed, or a later
    module raising ``TimeoutExpired`` before it is recorded) leaves no
    interrupted entry; in that case the last ``module_results`` entry belongs
    to a module that already completed with a failure, so it is not running.
    The final word alone is never used to choose the module, because an
    interrupted module can have one recorded too.
    """
    failures = receipt["failures"]
    if not failures or not results:
        return None
    candidate = failures[-1]
    if candidate not in modules:
        return None
    last_module, last_final = results[-1]
    if last_module != candidate:
        return None
    if _completed_failure(last_final):
        return None
    if _unstarted_module(receipt, candidate, last_final):
        return None
    return candidate


def _rows_for_record(record, task_id):
    """Return (rows, malformed_receipt_count) for one parsed Task record."""
    receipts = record.get("remote_test_receipts")
    if type(receipts) is not list:
        return None, 0
    rows = []
    malformed = 0
    for receipt in receipts:
        if type(receipt) is not dict:
            malformed += 1
            continue
        result = receipt.get("result")
        if type(result) is not str or result not in _VALID_RESULTS:
            malformed += 1
            continue
        modules = receipt.get("modules")
        if type(modules) is not list or not _valid_receipt(receipt, modules):
            malformed += 1
            continue
        if result != "TIMEOUT":
            continue
        finished = _finished_modules(receipt, modules)
        rows.append({
            "task_id": task_id,
            "started_at": receipt["started_at"],
            "ended_at": receipt["ended_at"],
            "elapsed_s": receipt["elapsed_s"],
            "modules_planned": len(modules),
            "finished": finished,
            "running": _running_module(receipt, modules, finished),
        })
    return rows, malformed


def timeout_rows(state_dir):
    """Read ``state_dir`` and return (rows, malformed_records, malformed_receipts)."""
    rows = []
    malformed_records = 0
    malformed_receipts = 0
    try:
        entries = sorted(Path(state_dir).iterdir(), key=lambda entry: entry.name)
    except OSError:
        return rows, malformed_records, malformed_receipts

    for entry in entries:
        if entry.name.startswith(".") or not entry.name.endswith(".json"):
            continue
        try:
            if not entry.is_file():
                continue
            with open(entry, "r", encoding="utf-8") as stream:
                record = json.load(stream)
        except (OSError, UnicodeError, ValueError, RecursionError):
            malformed_records += 1
            continue
        if type(record) is not dict:
            malformed_records += 1
            continue
        task_id = record.get("task_id")
        if type(task_id) is not str or _TASK_ID.fullmatch(task_id) is None:
            malformed_records += 1
            continue
        found, malformed = _rows_for_record(record, task_id)
        if found is None:
            if "remote_test_receipts" in record:
                malformed_records += 1
            continue
        rows.extend(found)
        malformed_receipts += malformed
    return rows, malformed_records, malformed_receipts


def _format_number(value):
    return format(value, "g")


def build_report(state_dir):
    """Return the report text for one state directory."""
    rows, malformed_records, malformed_receipts = timeout_rows(state_dir)
    lines = ["TIMEOUT RECEIPTS: {}".format(len(rows))]
    for row in rows:
        lines.append(
            "task={} started={} ended={} elapsed_s={} modules_planned={}".format(
                row["task_id"], row["started_at"], row["ended_at"],
                _format_number(row["elapsed_s"]), row["modules_planned"]))
        finished = ", ".join(
            "{}={}".format(module, final if _SAFE_FINAL.fullmatch(final)
                           else REDACTED)
            for module, final in row["finished"])
        lines.append("  finished: {}".format(finished) if finished else "  finished:")
        lines.append("  running: {}".format(row["running"] or UNKNOWN))

    module_totals = {}
    band_totals = {label: 0 for _, label in ELAPSED_BANDS}
    for row in rows:
        name = row["running"] or UNKNOWN
        module_totals[name] = module_totals.get(name, 0) + 1
        band_totals[elapsed_band(row["elapsed_s"])] += 1

    lines.append("TOTALS BY RUNNING MODULE")
    for name in sorted(module_totals, key=lambda value: (value == UNKNOWN, value)):
        lines.append("{}: {}".format(name, module_totals[name]))

    lines.append("TOTALS BY ELAPSED BAND")
    for _, label in ELAPSED_BANDS:
        lines.append("{}: {}".format(label, band_totals[label]))

    lines.append("MALFORMED RECORDS: {}".format(malformed_records))
    lines.append("MALFORMED RECEIPTS: {}".format(malformed_receipts))
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="ec2_timeout_report.py",
        description="Report TIMEOUT remote-test receipts (read-only).")
    parser.add_argument(
        "--state-dir", default=str(DEFAULT_STATE_DIR),
        help="llmtool Task state directory (default: %(default)s)")
    args = parser.parse_args(argv)
    sys.stdout.write(build_report(Path(args.state_dir)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
