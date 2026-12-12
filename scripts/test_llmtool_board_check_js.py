"""Node-run tests for scripts/llmtool_board_web/board_check.js against board_fields.json."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

_FOUND_NODE = shutil.which("node")
if _FOUND_NODE is None:
    raise unittest.SkipTest("node is not installed; the board_check.js tests need it")

_HERE = Path(__file__).resolve().parent
_WEB_DIR = _HERE / "llmtool_board_web"
_BOARD_CHECK = _WEB_DIR / "board_check.js"
_BOARD_FIELDS = _WEB_DIR / "board_fields.json"

_NODE_RUNNER = r"""
"use strict";
const fs = require("fs");
const vm = require("vm");

const checkPath = process.argv[2];
const tablePath = process.argv[3];
const mode = process.argv[4];

const table = JSON.parse(fs.readFileSync(tablePath, "utf8"));
const code = fs.readFileSync(checkPath, "utf8");
const sandbox = {
  fetch: () => Promise.resolve({ ok: true, json: () => Promise.resolve(table) }),
  Promise,
  Math,
  Object,
  Array,
  Error,
  isFinite,
};
vm.runInNewContext(code, sandbox);
const BoardCheck = sandbox.BoardCheck;

function validValueForShape(shape, spec) {
  if (shape === "string") return "synthetic";
  if (shape === "integer") return 1;
  if (shape === "number") return 1.5;
  if (shape === "boolean") return false;
  if (shape === "array") return [];
  if (shape === "object") return validSection(spec.section);
  throw new Error("unknown shape: " + shape);
}

function validSection(sectionName) {
  const spec = table.sections[sectionName];
  const keys = Object.keys(spec);
  if (keys.length === 1 && keys[0] === "_entry") {
    return validValueForShape(spec._entry.shapes[0], spec._entry);
  }
  const obj = {};
  for (const key of keys) {
    const field = spec[key];
    obj[key] = validValueForShape(field.shapes[0], field);
  }
  return obj;
}

function placeSection(sectionName, secVal) {
  const payload = validSection("top_level");
  if (sectionName === "top_level") return secVal;
  if (sectionName === "column") { payload.columns = [secVal]; return payload; }
  if (sectionName === "counts") { payload.counts = secVal; return payload; }
  if (sectionName === "problem") { payload.problems = [secVal]; return payload; }
  if (sectionName === "pm") { payload.pm = secVal; return payload; }
  if (sectionName === "host") { payload.host = secVal; return payload; }
  if (sectionName === "stats") { payload.stats = secVal; return payload; }
  if (sectionName === "stats_row") { payload.stats.days = [secVal]; return payload; }
  if (sectionName === "office_item") { payload.consult = [secVal]; return payload; }
  if (sectionName === "ask") { payload.asks = [secVal]; return payload; }
  if (sectionName === "ci_run") { payload.ci_runs = [secVal]; return payload; }
  if (sectionName === "service_item") { payload.service = [secVal]; return payload; }
  if (sectionName === "card") { payload.cards = [secVal]; return payload; }
  if (sectionName === "event") {
    const card = validSection("card");
    card.events = [secVal];
    payload.cards = [card];
    return payload;
  }
  if (sectionName === "command") {
    const card = validSection("card");
    card.commands = [secVal];
    payload.cards = [card];
    return payload;
  }
  if (sectionName === "ci") {
    const card = validSection("card");
    card.ci = secVal;
    payload.cards = [card];
    return payload;
  }
  throw new Error("unhandled section in test runner: " + sectionName);
}

function acceptedValues(spec) {
  const out = [];
  for (const shape of spec.shapes || []) {
    out.push(["shape:" + shape, validValueForShape(shape, spec)]);
  }
  if (spec.nullable) out.push(["null", null]);
  if (spec.unknown) out.push(["unknown", table.unknown_marker]);
  return out;
}

function rejectedValues(spec) {
  const shapes = spec.shapes || [];
  const out = [];
  if (!shapes.includes("string")) out.push(["string", "not-a-shape"]);
  if (!shapes.includes("integer") && !shapes.includes("number")) out.push(["integer", 1]);
  if (shapes.includes("integer") && !shapes.includes("number")) out.push(["float", 1.5]);
  if (!shapes.includes("boolean")) out.push(["boolean", true]);
  if (!shapes.includes("array")) out.push(["array", []]);
  if (!shapes.includes("object")) out.push(["object", {}]);
  if (!spec.nullable) out.push(["null", null]);
  if (!spec.unknown) out.push(["unknown", table.unknown_marker]);
  return out;
}

async function main() {
  await BoardCheck.load();
  if (!BoardCheck.loaded()) throw new Error("BoardCheck.loaded() was false after load()");

  if (mode === "fields") {
    const failures = [];
    let checkedFields = 0;
    const base = validSection("top_level");
    const baseErrors = BoardCheck.check(base);
    if (baseErrors.length) failures.push("base payload failed: " + baseErrors.join("; "));

    for (const [sectionName, sectionSpec] of Object.entries(table.sections)) {
      const isEntry = Object.keys(sectionSpec).length === 1 && Object.prototype.hasOwnProperty.call(sectionSpec, "_entry");
      for (const [fieldName, fieldSpec] of Object.entries(sectionSpec)) {
        checkedFields++;
        for (const [label, val] of acceptedValues(fieldSpec)) {
          const secVal = isEntry ? val : Object.assign(validSection(sectionName), { [fieldName]: val });
          const payload = placeSection(sectionName, secVal);
          const errs = BoardCheck.check(payload);
          if (errs.length) {
            failures.push(`${sectionName}.${fieldName} rejected accepted ${label}: ${errs.join("; ")}`);
          }
        }
        for (const [label, val] of rejectedValues(fieldSpec)) {
          const secVal = isEntry ? val : Object.assign(validSection(sectionName), { [fieldName]: val });
          const payload = placeSection(sectionName, secVal);
          const errs = BoardCheck.check(payload);
          if (!errs.length) {
            failures.push(`${sectionName}.${fieldName} accepted rejected ${label}`);
          }
        }
      }
    }
    process.stdout.write(JSON.stringify({ checked_fields: checkedFields, failures }));
    return;
  }

  if (mode === "rules") {
    const failures = [];
    const loadingPayload = { schema_version: 1, loading: true, columns: [], cards: [] };
    if (BoardCheck.check(loadingPayload).length) {
      failures.push("minimal loading payload was rejected");
    }
    const missingLoadedField = validSection("top_level");
    delete missingLoadedField.now;
    if (!BoardCheck.check(missingLoadedField).length) {
      failures.push("missing required_when_loaded field was accepted when not loading");
    }
    for (const [sectionName, sectionSpec] of Object.entries(table.sections)) {
      const isEntry = Object.keys(sectionSpec).length === 1 && Object.prototype.hasOwnProperty.call(sectionSpec, "_entry");
      if (isEntry) continue;
      const secObj = Object.assign(validSection(sectionName), { unexpected_extra_key: 1 });
      if (!BoardCheck.check(placeSection(sectionName, secObj)).length) {
        failures.push(`${sectionName} accepted unexpected_extra_key`);
      }
    }
    for (const bad of [null, [], "text", 42]) {
      if (!BoardCheck.check(bad).length) {
        failures.push(`non-object payload ${JSON.stringify(bad)} was accepted`);
      }
    }
    process.stdout.write(JSON.stringify({ failures }));
    return;
  }

  if (mode === "outcome") {
    const base = validSection("top_level");
    const loadingPayload = { schema_version: 1, loading: true, columns: [], cards: [] };
    const rejectedPayload = Object.assign({}, base, { unexpected_extra_key: 1 });
    const badLoading = { schema_version: 1, loading: true, columns: [] };
    const outcomes = {
      current: BoardCheck.outcome(base, false),
      loading: BoardCheck.outcome(loadingPayload, false),
      rejected: BoardCheck.outcome(rejectedPayload, false),
      rejected_null: BoardCheck.outcome(null, false),
      rejected_bad_loading: BoardCheck.outcome(badLoading, false),
      unreachable_null: BoardCheck.outcome(null, true),
      unreachable_with_payload: BoardCheck.outcome(base, true),
    };
    process.stdout.write(JSON.stringify({ outcomes }));
    return;
  }

  throw new Error("unknown mode: " + mode);
}

main().catch((err) => {
  process.stderr.write(String(err && err.stack ? err.stack : err) + "\n");
  process.exit(1);
});
"""


def _node_executable() -> str:
    """The node binary itself, so a PATH-dependent shim is not run under test."""
    result = subprocess.run(
        [_FOUND_NODE, "-p", "process.execPath"],
        capture_output=True, text=True, timeout=60, check=True,
    )
    return result.stdout.strip()


class BoardCheckJsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.node = _node_executable()

    def _run_node(self, mode: str) -> dict:
        with tempfile.TemporaryDirectory() as tmp_dir:
            runner = Path(tmp_dir) / "run_board_check.js"
            runner.write_text(_NODE_RUNNER, encoding="utf-8")
            result = subprocess.run(
                [self.node, str(runner), str(_BOARD_CHECK), str(_BOARD_FIELDS), mode],
                capture_output=True, text=True, timeout=60, check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_every_field_accepted_and_rejected_shapes_from_table(self):
        with open(_BOARD_FIELDS, encoding="utf-8") as handle:
            table = json.load(handle)
        expected_fields = sum(len(section) for section in table["sections"].values())
        report = self._run_node("fields")
        self.assertEqual(report["checked_fields"], expected_fields)
        self.assertEqual(report["failures"], [])

    def test_loading_unexpected_field_and_non_object_payloads(self):
        report = self._run_node("rules")
        self.assertEqual(report["failures"], [])

    def test_outcome_returns_the_four_view_meanings(self):
        report = self._run_node("outcome")
        self.assertEqual(
            report["outcomes"],
            {
                "current": "current",
                "loading": "loading",
                "rejected": "rejected",
                "rejected_null": "rejected",
                "rejected_bad_loading": "rejected",
                "unreachable_null": "unreachable",
                "unreachable_with_payload": "unreachable",
            },
        )


if __name__ == "__main__":
    unittest.main()
