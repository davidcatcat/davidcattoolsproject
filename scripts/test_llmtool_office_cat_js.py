"""Node-run tests for scripts/llmtool_board_web/office_cat.js (#3877): the office
cat's frames and its pure choices of what to do next."""
from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from pathlib import Path

_FOUND_NODE = shutil.which("node")
if _FOUND_NODE is None:
    raise unittest.SkipTest("node is not installed; the office_cat.js tests need it")

_CAT = Path(__file__).resolve().parent / "llmtool_board_web" / "office_cat.js"

_RUNNER = r"""
"use strict";
const fs = require("fs");
const vm = require("vm");
const box = {};
// node -e: the arguments start at process.argv[1] (no script path).
vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), box);
const C = box.OfficeCat;
const grid = n => Array.from({ length: n }, (_, i) => (i + 0.5) / n);
const idle = (night, cozy) => {
  const n = {};
  grid(1000).forEach(r => { const s = C.pickIdle(r, 0.5, night, cozy).state; n[s] = (n[s] || 0) + 1; });
  return n;
};
const box4 = [170, 1420, 186, 318];
const out = {
  px: C.PX, pal: C.PAL, poses: C.POSES, show: C.SHOW, walk: C.WALK, run: C.RUN, waitLift: C.WAIT_LIFT, pet: C.PET,
  day: idle(false, false), night: idle(true, false), cozy: idle(false, true), both: idle(true, true),
  ms: ["sleep", "lie", "groom", "scratch", "sit"].map(s => {
    const r = { sleep: 0.05, lie: 0.15, groom: 0.3, scratch: 0.4, sit: 0.9 }[s];
    return [C.pickIdle(r, 0, false, false), C.pickIdle(r, 1, false, false)];
  }),
  after: grid(1000).reduce((n, r) => { const k = C.afterStop(r); n[k] = (n[k] || 0) + 1; return n; }, {}),
  clamp: [C.strollTo(200, 200, box4, false, 0, 0, 1, 0.9), C.strollTo(1400, 300, box4, false, 1, 1, 1, 0.9)],
  short: C.strollTo(700, 250, box4, false, 1, 0.5, 0, 0.9),
  far: C.strollTo(700, 250, box4, true, 1, 0.5, 0, 0.0),
  runs: grid(100).filter(r => C.strollTo(700, 250, box4, false, 0.5, 0.5, 0.5, r).run).length,
  floors: [1, 2, 3].map(f => grid(30).map(r => C.otherFloor(f, r))),
};
process.stdout.write(JSON.stringify(out));
"""


def run() -> dict:
    proc = subprocess.run([_FOUND_NODE, "-e", _RUNNER, str(_CAT)],
                          capture_output=True, text=True, timeout=60, check=True)
    return json.loads(proc.stdout)


SIZES = {"sit": (20, 20), "happy": (20, 20), "lick1": (20, 20), "lick2": (20, 20), "scr1": (20, 20),
         "scr2": (20, 20), "lie": (24, 13), "sleep": (24, 9), "walk1": (24, 15), "walk2": (24, 15)}


class OfficeCatTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = run()

    def test_ten_frames_with_their_sizes_and_one_pixel_size(self):
        poses = self.out["poses"]
        self.assertEqual(set(poses), set(SIZES))
        for name, (w, h) in SIZES.items():
            rows = poses[name]
            self.assertEqual(len(rows), h, name)
            self.assertEqual({len(r) for r in rows}, {w}, name)
        self.assertEqual(self.out["px"], 2.5)

    def test_every_pixel_has_a_colour_and_the_collar_and_bell_are_there(self):
        known = set(self.out["pal"]) | {".", "o"}
        for name, rows in self.out["poses"].items():
            self.assertLessEqual(set("".join(rows)), known, name)
        self.assertEqual(self.out["pal"]["r"], "#d63b3b")
        self.assertEqual(self.out["pal"]["y"], "#f5c542")
        for name in ("sit", "happy", "lie", "walk1"):
            text = "".join(self.out["poses"][name])
            self.assertIn("r", text, name)
            self.assertIn("y", text, name)

    def test_the_two_walking_frames_differ_only_in_the_legs(self):
        a, b = self.out["poses"]["walk1"], self.out["poses"]["walk2"]
        self.assertEqual(a[:11], b[:11])
        self.assertNotEqual(a[11:], b[11:])

    def test_every_state_shows_a_known_frame(self):
        for state, frame in self.out["show"].items():
            self.assertIn(frame, self.out["poses"], state)

    def test_lazy_by_day_sitting_most_and_more_sleep_at_night_or_in_the_rest_room(self):
        day = self.out["day"]
        self.assertEqual(day, {"sleep": 120, "lie": 130, "groom": 140, "scratch": 100, "sit": 510})
        self.assertEqual(self.out["night"]["sleep"], 370)
        self.assertEqual(self.out["cozy"]["sleep"], 270)
        self.assertEqual(self.out["both"]["sleep"], 520)
        self.assertEqual(max(self.out["both"], key=self.out["both"].get), "sleep")

    def test_how_long_each_stop_lasts(self):
        want = {"sleep": (15000, 35000), "lie": (6000, 14000), "groom": (3000, 6000),
                "scratch": (2200, 4000), "sit": (5000, 11000)}
        for lo, hi in self.out["ms"]:
            self.assertEqual(lo["state"], hi["state"])
            self.assertEqual((lo["ms"], hi["ms"]), want[lo["state"]])

    def test_after_a_stop_it_strolls_a_third_of_the_time_and_rarely_takes_the_lift(self):
        self.assertEqual(self.out["after"], {"stroll": 340, "lift": 50, "idle": 610})

    def test_strolls_stay_on_the_floor_are_mostly_short_and_one_in_five_runs(self):
        lo, hi = self.out["clamp"]
        self.assertEqual((lo["x"], lo["y"]), (170, 186))
        self.assertEqual((hi["x"], hi["y"]), (1420, 318))
        self.assertEqual(self.out["short"]["x"], 740)
        self.assertEqual(self.out["far"]["x"], 1220)
        self.assertFalse(self.out["far"]["run"])
        self.assertEqual(self.out["runs"], 20)
        self.assertAlmostEqual(self.out["run"], self.out["walk"] * 3)

    def test_the_lift_takes_it_to_another_of_the_three_office_floors(self):
        for here, picks in zip((1, 2, 3), self.out["floors"]):
            self.assertNotIn(here, picks)
            self.assertNotIn(4, picks)
            self.assertEqual(set(picks), {1, 2, 3} - {here})
        self.assertEqual(self.out["waitLift"], 30000)
        self.assertEqual(self.out["pet"], 2600)


if __name__ == "__main__":
    unittest.main()
