#!/usr/bin/env python3
"""Read-only report of EC2 remote-test TIMEOUT receipts.

Issue #3662 item 3: measure which module was running when an EC2 remote test
timed out, before deciding what ``task advance`` should do next.

The script only reads Task record JSON files. It never writes, and it prints
only the fields needed for the measurement: Task id, receipt times, elapsed
seconds, planned module count, each recorded module with its final word, and
the module the producer's timeout evidence names. It never prints a receipt's
log path, failure excerpt or any other free text.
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
_UTC_SECONDS = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\Z")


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


def _valid_module_results(value):
    if type(value) is not list:
        return False
    for item in value:
        if (type(item) is not dict or
                type(item.get("module")) is not str or not item["module"] or
                type(item.get("final")) is not str):
            return False
    return True


def _valid_timeout_receipt(receipt, modules):
    """The fields this report consumes, strictly typed."""
    return (type(receipt.get("started_at")) is str and
            _UTC_SECONDS.fullmatch(receipt["started_at"]) is not None and
            type(receipt.get("ended_at")) is str and
            _UTC_SECONDS.fullmatch(receipt["ended_at"]) is not None and
            _is_number(receipt.get("elapsed_s")) and receipt["elapsed_s"] >= 0 and
            type(modules) is list and bool(modules) and
            all(type(module) is str and module for module in modules) and
            type(receipt.get("failures")) is list and
            all(type(module) is str for module in receipt["failures"]) and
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


def _running_module(receipt, modules):
    """The module the producer's timeout evidence names, else None.

    Both producers append the interrupted module to ``failures`` and record it
    as the last ``module_results`` entry before stopping. A timeout that ends
    the run outside any module records no such entry, so it stays unknown; the
    final word is never used to guess, because an interrupted module can have
    one recorded too.
    """
    failures = receipt["failures"]
    if not failures:
        return None
    candidate = failures[-1]
    if candidate not in modules:
        return None
    results = receipt.get("module_results")
    if type(results) is not list:
        return candidate
    if results and results[-1]["module"] == candidate:
        return candidate
    return None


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
        if receipt.get("result") != "TIMEOUT":
            continue
        modules = receipt.get("modules")
        if type(modules) is not list or not _valid_timeout_receipt(receipt, modules):
            malformed += 1
            continue
        rows.append({
            "task_id": task_id,
            "started_at": receipt["started_at"],
            "ended_at": receipt["ended_at"],
            "elapsed_s": receipt["elapsed_s"],
            "modules_planned": len(modules),
            "finished": _finished_modules(receipt, modules),
            "running": _running_module(receipt, modules),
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
        if type(task_id) is not str or not task_id:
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
        finished = ", ".join("{}={}".format(module, final)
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
