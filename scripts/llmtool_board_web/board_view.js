// Pure helpers of the task board's two looks (#3867): the office style (the
// default) and the plain style (the board as it was). No DOM, no state, so
// test_llmtool_board_view_js.py runs them in Node. Both looks use the same
// data, filters and cards; only the drawing differs.
(function (g) {
  "use strict";
  var STYLE_KEY = "llmtool-board-style";
  var DENSE_KEY = "llmtool-board-dense";
  // Owner 2026-12-08 (#3867): a column folds from 8 cards, as on the office page.
  var FOLD_AT = 8;

  // The saved choice; anything but "plain" (none, unreadable, unknown) is the office style.
  function pickStyle(saved) { return saved === "plain" ? "plain" : "office"; }

  // How a column of `count` visible cards is shown: all of them, or the first
  // FOLD_AT - 1 and a fold cell that says how many more ("open" shows all and
  // the cell folds them back).
  function foldPlan(count, open) {
    if (count <= FOLD_AT) return { shown: count, more: 0, button: "" };
    var more = count - (FOLD_AT - 1);
    if (open) return { shown: count, more: more, button: "▲ 摺回" };
    return { shown: FOLD_AT - 1, more: more, button: "▤ 還有 " + more + " 張" };
  }

  // "Running": a process of this work is seen (Developer, drive, EC2), or an AI Debug is open on it.
  function isRunning(c) { return !!(c && (c.running || c.debug_now)); }

  // The office's "✦ 只看正在跑的" filter; off, every card passes.
  function passesRunning(c, onlyRunning) { return !onlyRunning || isRunning(c); }

  // Which test machines are working, from the given (visible) cards: EC2 from its
  // ssh process, Linux and Mac CI from the checks running on an open PR head.
  function machines(cards) {
    var m = { ec2: false, linux: false, mac: false };
    (cards || []).forEach(function (c) {
      if (c.column === "done" || c.kind === "issue") return;
      if (c.running === "ec2") m.ec2 = true;
      if (c.ci && c.ci.linux === "running") m.linux = true;
      if (c.ci && c.ci.mac === "running") m.mac = true;
    });
    return m;
  }

  // The figure's face on a card: worried while repairing, happy once done,
  // focused while its Developer runs, otherwise normal.
  function face(c) {
    if (c.column === "repairing") return "worry";
    if (c.column === "done") return "happy";
    if (c.running === "developer") return "focus";
    return "normal";
  }

  // The wall numbers under the filters: [label, count] in order. `cards` are the
  // visible cards; `asks` the open Owner asks (counted in 阻塞, as in its lane).
  function wall(cards, asks) {
    var n = {};
    (cards || []).forEach(function (c) { n[c.column] = (n[c.column] || 0) + 1; });
    var run = (cards || []).filter(isRunning).length;
    return [["待建", n.issues || 0], ["待派工", n.queued || 0], ["開發", n.developing || 0],
      ["測試", n.testing || 0], ["審查", n.reviewing || 0], ["修復", n.repairing || 0],
      ["等合併", n.merging || 0], ["正在跑", run], ["阻塞", (n.blocked || 0) + (asks || 0)]];
  }

  // A reviewer's short name from review_by ("codex-reviewer" -> "codex").
  function reviewer(by) { return String(by || "").split(/[-\s·]/)[0]; }

  g.BoardView = { STYLE_KEY: STYLE_KEY, DENSE_KEY: DENSE_KEY, FOLD_AT: FOLD_AT, pickStyle: pickStyle,
    foldPlan: foldPlan, isRunning: isRunning, passesRunning: passesRunning, machines: machines,
    face: face, wall: wall, reviewer: reviewer };
})(this);
