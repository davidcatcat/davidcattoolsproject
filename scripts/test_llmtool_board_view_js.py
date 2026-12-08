"""Node-run tests for scripts/llmtool_board_web/board_view.js (#3867): the pure
helpers of the board's office style and plain style."""
from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from pathlib import Path

_FOUND_NODE = shutil.which("node")
if _FOUND_NODE is None:
    raise unittest.SkipTest("node is not installed; the board_view.js tests need it")

_VIEW = Path(__file__).resolve().parent / "llmtool_board_web" / "board_view.js"

_RUNNER = r"""
"use strict";
const fs = require("fs");
const vm = require("vm");
const box = {};
// node -e: the arguments start at process.argv[1] (no script path).
vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), box);
const V = box.BoardView;
const cards = JSON.parse(process.argv[2]);
const out = {
  style: [null, "", "office", "plain", "dark", "PLAIN"].map(V.pickStyle),
  fold: [[0, false], [7, false], [8, false], [9, false], [9, true], [42, false], [42, true]]
    .map(a => V.foldPlan(a[0], a[1])),
  running: cards.map(V.isRunning),
  passOff: cards.map(c => V.passesRunning(c, false)),
  passOn: cards.map(c => V.passesRunning(c, true)),
  machines: V.machines(cards),
  machinesNone: V.machines([]),
  faces: cards.map(V.face),
  wall: V.wall(cards, 2),
  reviewer: ["codex-reviewer", "claude", "", null].map(V.reviewer),
  foldAt: V.FOLD_AT,
};
process.stdout.write(JSON.stringify(out));
"""

CARDS = [
    {"column": "developing", "running": "developer"},
    {"column": "testing", "running": "ec2"},
    {"column": "reviewing", "running": "", "ci": {"linux": "running", "mac": "waiting"}},
    {"column": "repairing", "running": "", "debug_now": "codex-debug"},
    {"column": "done", "running": "", "ci": {"mac": "running"}},
    {"column": "blocked", "running": ""},
    {"column": "issues", "kind": "issue", "running": ""},
]


def run() -> dict:
    proc = subprocess.run([_FOUND_NODE, "-e", _RUNNER, str(_VIEW), json.dumps(CARDS)],
                          capture_output=True, text=True, timeout=60, check=True)
    return json.loads(proc.stdout)


class BoardViewTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = run()

    def test_office_is_the_default_and_only_plain_picks_the_plain_style(self):
        self.assertEqual(self.out["style"], ["office", "office", "office", "plain", "office", "office"])

    def test_a_column_folds_past_eight_cards_like_the_office(self):
        self.assertEqual(self.out["foldAt"], 8)
        f = self.out["fold"]
        self.assertEqual(f[0], {"shown": 0, "more": 0, "button": ""})
        self.assertEqual(f[2], {"shown": 8, "more": 0, "button": ""})
        self.assertEqual(f[3], {"shown": 7, "more": 2, "button": "▤ 還有 2 張"})
        self.assertEqual(f[4], {"shown": 9, "more": 2, "button": "▲ 摺回"})
        self.assertEqual(f[5]["shown"], 7)
        self.assertEqual(f[5]["button"], "▤ 還有 35 張")
        self.assertEqual(f[6]["shown"], 42)

    def test_only_running_keeps_a_seen_process_or_an_open_debug(self):
        self.assertEqual(self.out["running"], [True, True, False, True, False, False, False])
        self.assertEqual(self.out["passOff"], [True] * len(CARDS))
        self.assertEqual(self.out["passOn"], self.out["running"])

    def test_machines_work_only_when_the_data_says_so(self):
        # A done card's Mac check does not make the Mac CI robot work.
        self.assertEqual(self.out["machines"], {"ec2": True, "linux": True, "mac": False})
        self.assertEqual(self.out["machinesNone"], {"ec2": False, "linux": False, "mac": False})

    def test_faces(self):
        self.assertEqual(self.out["faces"], ["focus", "normal", "normal", "worry", "happy", "normal", "normal"])

    def test_wall_numbers_follow_the_given_cards_and_count_asks_as_blocked(self):
        self.assertEqual(self.out["wall"], [["待建", 1], ["待派工", 0], ["開發", 1], ["測試", 1], ["審查", 1],
                                            ["修復", 1], ["等合併", 0], ["正在跑", 3], ["阻塞", 3]])

    def test_reviewer_short_name(self):
        self.assertEqual(self.out["reviewer"], ["codex", "claude", "", ""])


if __name__ == "__main__":
    unittest.main()
