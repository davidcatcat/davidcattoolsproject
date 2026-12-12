// llmtool task board: read-only. Polls board.json and moves cards only when the
// real Task state changed. No drag, no buttons that act on Tasks.
(function () {
  "use strict";
  if (window.self !== window.top) document.documentElement.classList.add("embedded");
  var POLL_MS = 3000;
  var board = document.getElementById("board");
  var lane = document.getElementById("blocked-lane");
  var laneEmpty = document.getElementById("blocked-empty");
  var asksBox = document.getElementById("col-asks");
  asksBox.sig = "";
  var extLane = document.getElementById("external-lane");
  var extEmpty = document.getElementById("external-empty");
  var STAGE = {};      // column key -> title, for 等外部 cards
  var cols = {};
  var cards = {};      // id -> {el, data}
  var first = true;
  var lastOk = 0;
  var openId = null;
  var data = null;
  var filters = { project: "", issue: "", route: "" };

  // ---- theme -------------------------------------------------------------
  var root = document.documentElement;
  var saved = null;
  try { saved = localStorage.getItem("llmtool-board-theme"); } catch (e) { saved = null; }
  var dark = saved ? saved === "dark" : window.matchMedia("(prefers-color-scheme: dark)").matches;
  root.classList.toggle("dark", dark);
  document.getElementById("theme").addEventListener("click", function () {
    dark = !dark;
    root.classList.toggle("dark", dark);
    try { localStorage.setItem("llmtool-board-theme", dark ? "dark" : "light"); } catch (e) { /* none */ }
  });

  // ---- look: office style (default) or plain style (#3867) -----------------
  // Both looks share the data, the filters and this file; only the CSS and the
  // card's inner layout differ. The choice is kept in this browser.
  var BV = window.BoardView;
  var P = window.Pixel;
  var savedStyle = null;
  try { savedStyle = localStorage.getItem(BV.STYLE_KEY); } catch (e) { savedStyle = null; }
  var office = BV.pickStyle(savedStyle) === "office";
  var onlyRunning = false;
  var dense = false;
  try { dense = localStorage.getItem(BV.DENSE_KEY) === "1"; } catch (e) { dense = false; }
  var openFold = {};   // column key -> true while its folded cards are spread out
  root.classList.toggle("office", office);
  root.classList.toggle("dense", office && dense);
  var styleSel = document.getElementById("f-style");
  styleSel.value = office ? "office" : "plain";
  styleSel.addEventListener("change", function () {
    office = styleSel.value === "office";
    try { localStorage.setItem(BV.STYLE_KEY, office ? "office" : "plain"); } catch (e) { /* none */ }
    root.classList.toggle("office", office);
    root.classList.toggle("dense", office && dense);
    restyle();
  });
  function pill(id, get, set) {
    var b = document.getElementById(id);
    function mark() { b.classList.toggle("on", get()); b.setAttribute("aria-pressed", get() ? "true" : "false"); }
    mark();
    b.addEventListener("click", function () { set(!get()); mark(); if (data) render(data); });
  }
  pill("f-running", function () { return onlyRunning; }, function (v) { onlyRunning = v; });
  pill("f-dense", function () { return dense; }, function (v) {
    dense = v;
    root.classList.toggle("dense", office && dense);
    try { localStorage.setItem(BV.DENSE_KEY, dense ? "1" : "0"); } catch (e) { /* none */ }
  });

  // ---- helpers -----------------------------------------------------------
  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }
  function dur(sec) {
    if (sec === null || sec === undefined) return "UNKNOWN";
    sec = Math.max(0, Math.round(sec));
    if (sec < 60) return sec + " 秒";
    if (sec < 3600) return Math.floor(sec / 60) + " 分";
    if (sec < 86400) return Math.floor(sec / 3600) + " 時 " + Math.floor(sec % 3600 / 60) + " 分";
    return Math.floor(sec / 86400) + " 天 " + Math.floor(sec % 86400 / 3600) + " 時";
  }
  function clock(t) {
    if (!t) return "UNKNOWN";
    var d = new Date(t * 1000);
    function p(n) { return (n < 10 ? "0" : "") + n; }
    return p(d.getMonth() + 1) + "/" + p(d.getDate()) + " " + p(d.getHours()) + ":" + p(d.getMinutes());
  }
  function show(card) {
    return (!filters.project || card.project === filters.project) &&
      (!filters.issue || String(card.issue) === filters.issue) &&
      (!filters.route || card.route === filters.route) &&
      (!office || BV.passesRunning(card, onlyRunning));
  }

  // ---- columns -----------------------------------------------------------
  // Folding only hides cards on this page; nothing is changed.
  function addFold(col, head, c) {
    var fold = el("button", "fold");
    fold.type = "button";
    var key = "llmtool-board-" + c.key + "-folded";
    var folded = false;
    function setFold(on) {
      col.classList.toggle("folded", on);
      fold.textContent = on ? "▸" : "▾";
      fold.title = (on ? "展開" : "折疊") + c.title;
      fold.setAttribute("aria-expanded", on ? "false" : "true");
    }
    try { folded = localStorage.getItem(key) === "1"; } catch (e) { folded = false; }
    setFold(folded);
    fold.addEventListener("click", function () {
      folded = !folded;
      setFold(folded);
      try { localStorage.setItem(key, folded ? "1" : "0"); } catch (e) { /* none */ }
    });
    head.insertBefore(fold, head.firstChild);
  }
  function buildColumns(columns) {
    columns.forEach(function (c) {
      var col = el("section", "col");
      col.setAttribute("data-col", c.key);
      var head = el("div", "col-head");
      head.appendChild(el("i", "tag"));   // the office name plate's colour square
      head.appendChild(el("span", "name", c.title));
      var count = el("span", "count", "0");
      head.appendChild(count);
      if (c.key === "done" || c.key === "issues") addFold(col, head, c);
      // The office style's room scene under the name plate; the plain style hides it.
      var scene = el("div", "scene office-only");
      scene.sig = "";
      var list = el("div", "col-cards");
      var more = el("button", "more office-only");
      more.type = "button";
      more.hidden = true;
      more.addEventListener("click", function () {
        openFold[c.key] = !openFold[c.key];
        if (data) render(data);
      });
      col.appendChild(head);
      col.appendChild(scene);
      col.appendChild(list);
      col.appendChild(more);
      board.appendChild(col);
      cols[c.key] = { list: list, count: count, scene: scene, more: more };
    });
    Array.prototype.forEach.call(document.querySelectorAll("[data-art]"), function (n) {
      var a = P.ART[n.getAttribute("data-art")];
      if (a && !n.firstChild) n.appendChild(P.sprite(a[0], a[1], 3));
    });
    cols.blocked = { list: document.getElementById("col-blocked"),
      count: document.getElementById("count-blocked") };
    cols.external = { list: document.getElementById("col-external"),
      count: document.getElementById("count-external") };
    columns.forEach(function (c) { STAGE[c.key] = c.title; });
    // 等外部 folds like 已完成; only this page changes.
    var extFold = document.getElementById("external-fold");
    var folded = false;
    try { folded = localStorage.getItem("llmtool-board-external-folded") === "1"; } catch (e) { folded = false; }
    function setExt(on) {
      extLane.classList.toggle("folded", on);
      extFold.textContent = on ? "▸" : "▾";
      extFold.title = on ? "展開等外部" : "折疊等外部";
      extFold.setAttribute("aria-expanded", on ? "false" : "true");
    }
    setExt(folded);
    extFold.addEventListener("click", function () {
      folded = !folded;
      setExt(folded);
      try { localStorage.setItem("llmtool-board-external-folded", folded ? "1" : "0"); } catch (e) { /* none */ }
    });
  }

  // ---- one card ----------------------------------------------------------
  function chip(text, cls) { return el("span", "chip" + (cls ? " " + cls : ""), text); }
  var CI_LABEL = { linux: "Linux", mac: "Mac", docs: "Docs", all: "CI" };
  var CI_MARK = { pass: "✓", fail: "✗", running: "⏳", waiting: "…", skipped: "–", UNKNOWN: "?" };
  var CI_WORD = { pass: "通過", fail: "失敗", running: "執行中", waiting: "尚未開始",
    skipped: "略過", UNKNOWN: "讀不到" };
  function ciChips(ci) {
    var box = el("span", "ci");
    Object.keys(ci).forEach(function (k) {
      // A check that is running says so in words: it is what the office's CI machine shows.
      var c = chip(ci[k] === "running" ? "CI 執行中：" + (CI_LABEL[k] || k) : CI_LABEL[k] + " " + (CI_MARK[ci[k]] || "?"), "ci-" + ci[k]);
      c.title = (CI_LABEL[k] || k) + " CI：" + (CI_WORD[ci[k]] || ci[k]);
      box.appendChild(c);
    });
    return box;
  }
  function ciText(ci) {
    if (!ci) return "沒有開啟中的 PR，或尚未讀到";
    return Object.keys(ci).map(function (k) {
      return (CI_LABEL[k] || k) + " " + (CI_WORD[ci[k]] || ci[k]);
    }).join("、");
  }
  function ciRunning(c) {
    return !!c.ci && c.column !== "done" && Object.keys(c.ci).some(function (k) { return c.ci[k] === "running"; });
  }
  // The header count of cards whose GitHub CI is running; a click marks them.
  var ciNow = document.getElementById("ci-now");
  ciNow.addEventListener("click", function () {
    var on = !document.body.classList.contains("show-ci");
    document.body.classList.toggle("show-ci", on);
    ciNow.setAttribute("aria-pressed", on ? "true" : "false");
    var first = on ? document.querySelector(".card.ci-run:not(.hidden):not(.over)") : null;
    if (first && first.scrollIntoView) first.scrollIntoView({ block: "center", inline: "center" });
  });
  function ciFailed(ci) {
    return !!ci && Object.keys(ci).some(function (k) { return ci[k] === "fail"; });
  }
  // ---- office-style card: the office's paper ticket, enlarged (#3867) -------
  // The same facts as the plain card, laid out as: route stripe; label and ids;
  // title; what happens now; a row of small marks.
  var ROUTE_SHORT = { claude: "Claude", agy: "AGY", opencode: "OpenCode", "gw-agent": "家用 LLM", codex: "Codex" };
  var GEAR = [["ec2", "⚙ EC2", "EC2 測試中"], ["linux", "⚙ Linux CI", "Linux CI 執行中"], ["mac", "⚙ Mac CI", "Mac CI 執行中"]];
  var RUN_SAY = { developer: "開發程序在跑", drive: "drive 在跑", ec2: "EC2 測試在跑" };
  function routeColor(route) {
    for (var i = 0; i < P.ROUTES.length; i++) if (P.ROUTES[i][0] === route) return P.ROUTES[i][2];
    return P.OTHER;
  }
  function blob(color, face, px) {
    var rows = P.BODY16.map(function (r, i) {
      var f = (P.FACES[face] || P.FACES.normal)[i];
      if (!f) return r;
      return r.split("").map(function (ch, x) { return f[x] !== "." ? f[x] : ch; }).join("");
    });
    return P.sprite(rows, P.body(color), px);
  }
  // Owner 2026-12-09: why an AI or test machine cannot work now ("" when it can).
  function offSay(kind, name) { return BoardCheck.serviceSay(BoardCheck.serviceOf(data, kind, name)); }
  function reviewingNow(c) { return !!c.running || (c.wait || "").indexOf("審查進行中") >= 0; }
  function stepOf(c) {
    var step = c.step_text;
    if (c.wait) step = (c.resend ? "↻ " : "⏳ ") + c.wait + " · 已等 " + dur(c.waiting_seconds);
    if (c.column === "blocked") step = "⛔ " + c.step_text + "（" + c.step + "）· 已等 " + dur(c.waiting_seconds);
    return step;
  }
  function tag(box, text, cls, title) {
    var s = el("span", "tag-c" + (cls ? " " + cls : ""), text);
    if (title) s.title = title;
    box.appendChild(s);
    return s;
  }
  function fillOffice(node, c) {
    node.textContent = "";
    node.dataset.col = c.column;
    var known = !!ROUTE_SHORT[c.route];
    var bar = el("span", "tk-bar");
    bar.style.background = c.kind === "issue" || !known ? P.OTHER : routeColor(c.route);
    node.appendChild(bar);
    var inn = el("span", "tk-in");
    node.appendChild(inn);
    var l1 = el("span", "tk-l1");
    inn.appendChild(l1);
    if (c.kind === "issue") {
      l1.appendChild(el("b", null, "#" + c.issue));
      l1.appendChild(el("small", null, "Issue"));
      inn.appendChild(el("span", "tk-title", c.title));
      var ib = el("span", "tk-tags");
      tag(ib, "已開 " + dur(c.waiting_seconds));
      if (c.merged_open) {
        if (c.merged_part) tag(ib, "部分合併（" + c.merged_part + "）", "merged-part");
        else tag(ib, "已有合併，Issue 未關閉", "merged-open");
      }
      inn.appendChild(ib);
      node.classList.toggle("merged-open", !!c.merged_open && !c.merged_part);
      node.title = c.merged_open && c.merged_part
        ? "這個 Issue 有部分步驟已合併（最新：" + c.merged_part + "），其餘還沒做"
        : c.merged_open
        ? "這個 Issue 已有任務合併到 main，但 GitHub 上仍開著：請 PM 確認是否結案"
        : "GitHub 上開啟中、還沒有任務在做的 Issue";
      node.setAttribute("aria-label", "Issue #" + c.issue + " " + c.title);
      return;
    }
    var main = c.pr ? "PR #" + c.pr : c.issue ? "#" + c.issue : c.short;
    l1.appendChild(el("b", null, main));
    l1.appendChild(el("small", null, (c.pr && c.issue ? "#" + c.issue + " · " : "") + c.short));
    inn.appendChild(el("span", "tk-title", c.title));
    node.classList.toggle("dup", !!c.duplicate);
    var now = c.column === "blocked" ? "bad" : c.wait ? "wait" : c.ready || c.verdict === "PASS" && c.column === "merging" ? "good" : "";
    inn.appendChild(el("span", "tk-now" + (now ? " " + now : ""), stepOf(c)));
    var row = el("span", "tk-tags");
    inn.appendChild(row);
    // The Developer: a small figure; it hops with a ✦ while its Developer runs.
    var busy = c.running === "developer";
    var who = el("span", "who" + (busy ? " busy" : ""));
    who.appendChild(blob(known ? routeColor(c.route) : P.OTHER, BV.face(c), 1));
    who.appendChild(document.createTextNode(ROUTE_SHORT[c.route] || c.route));
    if (busy) who.appendChild(el("span", "spark", "✦"));
    var off = offSay("dev", c.route);
    who.title = "Developer：" + c.route + (busy ? "（執行中）" : "") + (off ? "；停止服務：" + off : "");
    if (off) who.classList.add("off");
    row.appendChild(who);
    tag(row, c.model, "model");
    if (c.column !== "done") {
      if (c.running === "ec2") tag(row, GEAR[0][1], "run gear", GEAR[0][2]);
      if (c.ci && c.ci.linux === "running") tag(row, GEAR[1][1], "run gear", GEAR[1][2]);
      if (c.ci && c.ci.mac === "running") tag(row, GEAR[2][1], "run gear", GEAR[2][2]);
    }
    if (c.running && c.running !== "developer" && c.running !== "ec2")
      tag(row, "▶ " + (RUN_SAY[c.running] || c.running), "run", "執行中：" + c.running);
    if (c.column === "reviewing" && c.review_by && reviewingNow(c)) tag(row, "✦ " + BV.reviewer(c.review_by) + " 審查", "run");
    if (c.stage && STAGE[c.stage]) tag(row, "階段 " + STAGE[c.stage], "stage");
    if (c.repairs) tag(row, "修×" + c.repairs, "fix", "修復 " + c.repairs + " 次");
    if (c.debugs || c.debug_now)
      tag(row, "D×" + (c.debugs || 0) + (c.rca ? " ✓" : "") + (c.debug_now ? " 看診中" : ""), "dbg",
        "Debug " + (c.debugs || 0) + " 次" + (c.rca ? "，病因已確認" : "") + (c.debug_now ? "；" + c.debug_now + " 診斷中" : ""));
    var rv = c.review_version ? "v" + c.review_version + "·" + (c.review_by || "UNKNOWN") : "";
    if (c.verdict === "PASS") tag(row, "PASS", "ok", "審查 " + (rv ? rv + " " : "") + "PASS");
    else if (c.verdict) tag(row, "審查 " + (rv ? rv + " " : "") + c.verdict, "bad");
    else if (rv) tag(row, "審查 " + rv);
    if (c.ci) Object.keys(c.ci).forEach(function (k) {
      if (c.ci[k] === "running" && c.column !== "done" && (k === "linux" || k === "mac")) return;   // shown as ⚙
      tag(row, c.ci[k] === "running" ? "CI 執行中：" + (CI_LABEL[k] || k) : (CI_LABEL[k] || k) + " " + (CI_MARK[c.ci[k]] || "?"),
        "ci ci-" + c.ci[k], (CI_LABEL[k] || k) + " CI：" + (CI_WORD[c.ci[k]] || c.ci[k]));
    });
    node.classList.toggle("ci-run", ciRunning(c));
    if (typeof c.column_seconds === "number" && c.column !== "done") {
      var here = tag(row, (c.stuck ? "… " : "") + "在此區 " + (c.since_known ? "" : "約 ") + dur(c.column_seconds), c.stuck ? "stuck" : "");
      here.title = c.since_known ? "這張卡進到這一區的時間" : "白板啟動前就在這一區：從最後一次活動算起";
    }
    tag(row, "⏱ " + dur(c.work_seconds), "", "工作時間");
    node.title = c.step + " · 最後活動 " + clock(c.last);
    node.setAttribute("aria-label", main + " " + c.title);
  }

  function fill(node, c) {
    if (office) { fillOffice(node, c); return; }
    node.textContent = "";
    node.dataset.col = c.column;
    if (c.kind === "issue") {
      var itop = el("div", "top");
      itop.appendChild(el("span", "id", "Issue " + c.short));
      node.appendChild(itop);
      node.appendChild(el("div", "title", c.title));
      var ichips = el("div", "chips");
      ichips.appendChild(chip("已開 " + dur(c.waiting_seconds)));
      if (c.merged_open) ichips.appendChild(c.merged_part
        ? chip("部分合併（" + c.merged_part + "）", "merged-part")
        : chip("已有合併，Issue 未關閉", "merged-open"));
      node.appendChild(ichips);
      node.classList.toggle("merged-open", !!c.merged_open && !c.merged_part);
      node.title = c.merged_open && c.merged_part
        ? "這個 Issue 有部分步驟已合併（最新：" + c.merged_part + "），其餘還沒做"
        : c.merged_open
        ? "這個 Issue 已有任務合併到 main，但 GitHub 上仍開著：請 PM 確認是否結案"
        : "GitHub 上開啟中、還沒有任務在做的 Issue";
      return;
    }
    // PM 2026-12-04: the PR number is the main label; the Task ID is small.
    var top = el("div", "top");
    if (c.pr) top.appendChild(el("span", "main", "PR #" + c.pr));
    if (c.issue) top.appendChild(el("span", c.pr ? null : "main", "#" + c.issue));
    top.appendChild(el("span", "id", c.short));
    node.appendChild(top);
    node.appendChild(el("div", "title", c.title));
    var step = c.step_text;
    if (c.wait) step = (c.resend ? "↻ " : "⏳ ") + c.wait + " · 已等 " + dur(c.waiting_seconds);
    if (c.column === "blocked") step = "⛔ " + c.step_text + "（" + c.step + "）· 已等 " + dur(c.waiting_seconds);
    node.classList.toggle("dup", !!c.duplicate);
    node.appendChild(el("div", c.ready ? "step ready" : c.wait && c.column !== "blocked" ? "step wait" : "step", step));
    var chips = el("div", "chips");
    if (c.stage && STAGE[c.stage]) chips.appendChild(chip("階段 " + STAGE[c.stage], "stage"));
    if (typeof c.column_seconds === "number" && c.column !== "done") {
      var here = chip("在此區 " + (c.since_known ? "" : "約 ") + dur(c.column_seconds), c.stuck ? "stuck" : "");
      here.title = c.since_known ? "這張卡進到這一區的時間" : "白板啟動前就在這一區：從最後一次活動算起";
      chips.appendChild(here);
    }
    var routeChip = chip(c.route, "route " + c.route);
    var routeOff = offSay("dev", c.route);
    if (routeOff) { routeChip.classList.add("off"); routeChip.title = "停止服務：" + routeOff; }
    chips.appendChild(routeChip);
    chips.appendChild(chip(c.model));
    if (c.repairs) chips.appendChild(chip("修復 " + c.repairs, "warn"));
    if (c.verdict) chips.appendChild(chip("審查 " + (c.review_version ? "v" + c.review_version + "·" +
      (c.review_by || "UNKNOWN") + " " : "") + c.verdict, c.verdict === "PASS" ? "ok" : "bad"));
    else if (c.review_version) chips.appendChild(chip("審查 v" + c.review_version + "·" + (c.review_by || "UNKNOWN")));
    if (c.debugs) chips.appendChild(chip("Debug " + c.debugs, "warn"));
    if (c.ci) chips.appendChild(ciChips(c.ci));
    node.classList.toggle("ci-run", ciRunning(c));
    chips.appendChild(chip("⏱ " + dur(c.work_seconds)));
    node.appendChild(chips);
    if (c.running) {
      var dot = el("span", "live");
      dot.title = "執行中：" + c.running;
      node.appendChild(dot);
    }
    node.title = c.step + " · 最後活動 " + clock(c.last);
  }
  function signature(c) {
    return [office, c.column, c.step, c.wait, c.merged_open, c.merged_part, c.title, c.issue, c.pr, c.route, c.model, c.place, c.commands_total, c.repairs, c.verdict,
      c.running, c.ready, c.stage, c.stuck, c.since_known, c.review_by, c.review_version, c.debugs, c.debug_now, c.rca, c.duplicate, c.resend, c.short,
      Math.floor((c.column_seconds || 0) / 60), Math.floor((c.work_seconds || 0) / 60), Math.floor((c.waiting_seconds || 0) / 60),
      JSON.stringify(c.ci || null), offSay("dev", c.route)].join("|");
  }
  function feedback(prev, c) {
    if (!prev) return first ? null : "enter";
    // A CI check that just failed on GitHub flashes red, like a review FAIL.
    if (prev.column === c.column && ciFailed(c.ci) && !ciFailed(prev.ci)) return "fx-fail";
    if (prev.column === c.column && prev.verdict === c.verdict) return null;
    if (c.column === "done") return c.step === "MERGED" ? "fx-merged" : "fx-pass";
    if (c.column === "blocked") return "fx-blocked";
    if (c.column === "repairing") return prev.verdict !== c.verdict && c.verdict && c.verdict !== "PASS"
      ? "fx-fail" : "fx-repair";
    if (prev.verdict !== c.verdict && c.verdict) return c.verdict === "PASS" ? "fx-pass" : "fx-fail";
    if (c.column === "merging") return "fx-pass";
    return null;
  }
  function play(node, cls) {
    if (!cls) return;
    node.classList.remove("enter", "fx-fail", "fx-repair", "fx-blocked", "fx-pass", "fx-merged");
    void node.offsetWidth;   // restart the animation
    node.classList.add(cls);
    node.addEventListener("animationend", function done() {
      node.classList.remove(cls);
      node.removeEventListener("animationend", done);
    });
  }

  // ---- a card that changes column is pulled across in 1 s ---------------
  // Each column's card list clips its overflow, so the card itself cannot
  // travel between columns. A copy flies above the board instead, and the
  // real card shows again when the copy lands.
  var REDUCED = !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  var FLY_MS = 1000;
  function land(entry) {
    var ghost = entry.ghost;
    if (!ghost) return;
    entry.ghost = null;
    clearTimeout(entry.flyTimer);
    if (ghost.parentNode) ghost.parentNode.removeChild(ghost);
    entry.el.style.visibility = "";
  }
  function fly(entry, from) {
    var n = entry.el;
    var to = n.getBoundingClientRect();
    var shrink = 1;
    if (!to.width) {
      // Folded column: fly into its count in the column head.
      to = (cols[entry.data.column] || cols.blocked).count.getBoundingClientRect();
      shrink = 0.3;
    }
    var ghost = n.cloneNode(true);
    ghost.classList.add("flying");
    ghost.classList.remove("enter", "fx-fail", "fx-repair", "fx-blocked", "fx-pass", "fx-merged");
    ghost.setAttribute("aria-hidden", "true");
    ghost.style.transition = "";   // drop any copied in-column move
    ghost.style.transform = "";
    ghost.style.visibility = "";
    ghost.style.left = from.left + "px";
    ghost.style.top = from.top + "px";
    ghost.style.width = from.width + "px";
    ghost.style.height = from.height + "px";
    document.body.appendChild(ghost);
    n.style.visibility = "hidden";
    entry.ghost = ghost;
    var fx = entry.fx;
    entry.fx = null;
    void ghost.offsetWidth;   // commit the start position so the move animates
    ghost.style.transform = "translate(" + (to.left - from.left) + "px," + (to.top - from.top) + "px)" +
      (shrink < 1 ? " scale(" + shrink + ")" : "");
    if (shrink < 1) ghost.style.opacity = "0";
    entry.flyTimer = setTimeout(function () {
      if (entry.ghost !== ghost) return;
      land(entry);
      play(n, fx);
    }, FLY_MS + 50);
  }

  // ---- render with FLIP moves (no full repaint, no flicker) -------------
  function render(d) {
    var rects = {};
    Object.keys(cards).forEach(function (id) {
      var entry = cards[id];
      var n = entry.el;
      if (entry.ghost) {
        // Still flying from the last poll: start the next move from where it is now.
        rects[id] = entry.ghost.getBoundingClientRect();
        land(entry);
      } else if (n.isConnected && !n.classList.contains("hidden") && !n.classList.contains("over")) {
        rects[id] = n.getBoundingClientRect();
      }
    });
    var seen = {};
    var perCol = {};
    Object.keys(cols).forEach(function (k) { perCol[k] = []; });
    d.cards.forEach(function (c) {
      seen[c.id] = true;
      var entry = cards[c.id];
      var prev = entry ? entry.data : null;
      if (!entry) {
        // The office style's card is a button (keyboard: Tab, Enter); the plain one stays as it was.
        var node = el(office ? "button" : "article", "card");
        if (office) node.type = "button";
        node.addEventListener("click", function () { if (!selecting()) openDetail(c.id); });
        entry = cards[c.id] = { el: node, data: null, sig: "" };
      }
      var sig = signature(c);
      if (sig !== entry.sig) { fill(entry.el, c); entry.sig = sig; }
      entry.fx = feedback(prev, c);
      entry.moved = !!prev && prev.column !== c.column;
      entry.data = c;
      entry.el.classList.toggle("hidden", !show(c));
      (perCol[c.column] || perCol.blocked).push(entry.el);
    });
    var ciCount = d.cards.filter(ciRunning).length;
    ciNow.textContent = "CI 執行中 " + ciCount;
    ciNow.classList.toggle("on", ciCount > 0);
    // Remove cards that left the board.
    Object.keys(cards).forEach(function (id) {
      if (seen[id]) return;
      var n = cards[id].el;
      delete cards[id];
      n.classList.add("leave");
      setTimeout(function () { if (n.parentNode) n.parentNode.removeChild(n); }, 420);
    });
    // Place cards in order; appendChild moves an existing node without re-creating it.
    Object.keys(perCol).forEach(function (k) {
      var list = cols[k].list;
      perCol[k].forEach(function (n, i) {
        if (list.children[i] !== n) list.insertBefore(n, list.children[i] || null);
      });
      var visible = perCol[k].filter(function (n) { return !n.classList.contains("hidden"); }).length;
      var count = cols[k].count;
      // A newly finished card bumps the 已完成 count, seen even when folded.
      if (k === "done" && !first && visible > Number(count.textContent)) {
        count.classList.remove("bump");
        void count.offsetWidth;
        count.classList.add("bump");
      }
      count.textContent = visible;
      foldColumn(k, perCol[k]);
    });
    // Owner 2026-12-04: a decision waiting for the Owner is blocked work too. Each
    // open ask is a card at the front of the lane, whatever the filter, and counts.
    var asksUnknown = BoardCheck.unavailable(d.asks);
    var asks = asksUnknown ? [] : d.asks;
    var askSig = (office ? "o:" : "p:") + (asksUnknown ? "UNKNOWN" : asks.map(function (a) { return [a.ref, a.title, a.text, a.since, a.ungated].join("\u0001"); }).join("\u0002"));
    if (askSig !== asksBox.sig) {
      asksBox.sig = askSig;
      asksBox.textContent = "";
      if (asksUnknown) {
        asksBox.appendChild(el("article", "card ask",
          "★ 等你決定的事：" + BoardCheck.shown(d.asks) + "（讀不到）"));
      } else {
        asks.slice().reverse().forEach(function (a) {
          var node = el(office ? "button" : "article", "card ask");
          if (office) node.type = "button";
          node.title = "點一下看要你決定什麼";
          node.addEventListener("click", function () { if (!selecting()) openAsk(a); });
          node.appendChild(el("div", "top", "★ 等你決定　GitHub " + a.ref));
          if (a.title) node.appendChild(el("div", "title", a.title));
          if (a.text) node.appendChild(el("div", "meta", a.text));
          var wait = el("div", "step", "");
          wait.setAttribute("data-since", a.since);
          node.appendChild(wait);
          node.appendChild(el("div", "meta", (a.ungated ? "未經提問閘門；" : "") + "請在 PM 對話回覆"));
          asksBox.appendChild(node);
        });
      }
    }
    Array.prototype.forEach.call(asksBox.querySelectorAll("[data-since]"), function (n) {
      n.textContent = "⛔ 已等 " + dur(Math.max(0, d.now - Number(n.getAttribute("data-since"))));
    });
    asksBox.hidden = !asksUnknown && !asks.length;
    if (!asksUnknown && asks.length) cols.blocked.count.textContent = Number(cols.blocked.count.textContent) + asks.length;
    if (office) drawOffice(d, asksUnknown ? 0 : asks.length);
    // Owner 2026-12-04: the lane always shows; empty, it says so.
    var clear = Number(cols.blocked.count.textContent) === 0 && !asksUnknown;
    lane.hidden = false;
    lane.classList.toggle("clear", clear);
    laneEmpty.hidden = !clear;
    var extClear = Number(cols.external.count.textContent) === 0;
    extEmpty.hidden = !extClear;
    extEmpty.textContent = perCol.external.length
      ? "目前的篩選條件下沒有在等外部的工作（全部共 " + perCol.external.length + " 張）"
      : "目前沒有在等外部的工作";
    laneEmpty.textContent = perCol.blocked.length
      ? "✓ 目前的篩選條件下沒有阻塞（全部共 " + perCol.blocked.length + " 張）"
      : "✓ 目前沒有阻塞：沒有需要 PM 或 Owner 出手的工作";
    // FLIP: animate from the old position to the new one.
    Object.keys(cards).forEach(function (id) {
      var entry = cards[id];
      var n = entry.el;
      var before = rects[id];
      if (entry.moved && before && before.width > 0 && !n.classList.contains("hidden") && !REDUCED) {
        fly(entry, before);
        entry.moved = false;
        return;
      }
      entry.moved = false;
      if (before && before.width > 0 && !n.classList.contains("hidden") && !n.classList.contains("over")) {
        var after = n.getBoundingClientRect();
        var dx = before.left - after.left, dy = before.top - after.top;
        if (Math.abs(dx) > 1 || Math.abs(dy) > 1) {
          n.style.transition = "none";
          n.style.transform = "translate(" + dx + "px," + dy + "px)";
          requestAnimationFrame(function () {
            requestAnimationFrame(function () {
              n.style.transition = "transform .6s cubic-bezier(.2,.8,.2,1)";
              n.style.transform = "";
            });
          });
        }
      }
      play(n, entry.fx);
      entry.fx = null;
    });
    first = false;
    laneHeights();
    // Text being selected in the drawer is left alone: a redraw would drop the selection (copying).
    if (openId && cards[openId] && !selecting(drawer)) fillDetail(cards[openId].data);
  }

  // ---- office style: folding, the wall numbers, the rooms' residents ----------
  // A column of more than 8 visible cards shows 7 and a cell "▤ 還有 N 張" (the
  // office page's rule); the plain style never folds this way. The 阻塞 and
  // 等外部 lanes keep their own fold.
  function foldColumn(k, nodes) {
    var col = cols[k];
    if (!col.more) return;
    var shown = nodes.filter(function (n) { return !n.classList.contains("hidden"); });
    var plan = office ? BV.foldPlan(shown.length, !!openFold[k]) : { shown: shown.length, button: "" };
    nodes.forEach(function (n) { n.classList.remove("over"); });
    shown.slice(plan.shown).forEach(function (n) { n.classList.add("over"); });
    col.more.hidden = !plan.button;
    col.more.textContent = plan.button;
    col.more.classList.toggle("open", !!openFold[k] && !!plan.button);
    col.more.setAttribute("aria-expanded", openFold[k] ? "true" : "false");
  }
  function wallFill(visible, asks) {
    var wallBox = document.getElementById("wall");
    var parts = BV.wall(visible, asks);
    var sig = JSON.stringify(parts);
    if (wallBox.sig === sig) return;
    wallBox.sig = sig;
    wallBox.textContent = "";
    parts.forEach(function (p) {
      var d = el("div", "w-n", p[0] + " ");
      d.appendChild(el("b", null, String(p[1])));
      wallBox.appendChild(d);
    });
  }
  // A small figure that hops only while `busy` (the data says its work runs).
  function figure(color, face, busy, px, title, off) {
    var w = el("span", "who" + (busy ? " busy" : "") + (off ? " off" : ""));
    w.appendChild(blob(color, face, px));
    if (title) w.title = title + (off ? "；停止服務：" + off : "");
    return w;
  }
  function art(name, px) { var a = P.ART[name]; return a ? P.sprite(a[0], a[1], px || 3) : el("span"); }
  var REVIEWERS = [["codex", "#9aa3b5"], ["claude", "#c7b6ff"]];
  function sceneOf(key, list, all) {
    var s = el("div", "scene-in");
    var busy = list.some(function (c) { return !!c.running; });
    var say = "";
    if (key === "issues") { s.appendChild(art("shelf", 4)); say = list.length ? "還沒有人接" : "沒有待建"; }
    else if (key === "queued") {
      s.appendChild(figure("#f7a07a", busy ? "focus" : "normal", busy, 3, "PM"));
      s.appendChild(art("desk", 3));
      say = list.length ? "等派工 " + list.length + " 張" : "沒有待派";
    } else if (key === "developing") {
      var seen = {};
      list.forEach(function (c) {
        if (seen[c.route]) return;
        var mine = list.filter(function (x) { return x.route === c.route; });
        var on = mine.some(function (x) { return !!x.running; });
        seen[c.route] = 1;
        s.appendChild(figure(routeColor(c.route), on ? "focus" : "normal", on, 2,
          (ROUTE_SHORT[c.route] || c.route) + "：" + mine.length + " 張" + (on ? "，執行中" : ""), offSay("dev", c.route)));
      });
      say = busy ? "寫程式中" : list.length ? "等開工" : "沒有在寫的";
    } else if (key === "testing") {
      var m = BV.machines(all);
      [["ec2", "#8fd3ff", "EC2"], ["linux", "#c9f0a0", "Linux CI"], ["mac", "#e2d4ff", "Mac CI"]].forEach(function (x) {
        var r = P.sprite(P.ROBOT, P.body(x[1]), 3);
        var off = offSay("machine", x[0]);
        var box = el("span", "bot" + (m[x[0]] ? " work" : "") + (off ? " off" : ""));
        box.title = x[2] + (m[x[0]] ? "：有單在跑" : off ? "：停止服務（" + off + "）" : "：閒置");
        box.appendChild(r);
        s.appendChild(box);
      });
      if (m.ec2 || m.linux || m.mac) s.appendChild(el("i", "belt"));
      say = m.ec2 || m.linux || m.mac ? "測試在跑" : "機器閒置";
    } else if (key === "reviewing") {
      var any = false;
      REVIEWERS.forEach(function (r) {
        var on = list.some(function (c) { return BV.reviewer(c.review_by) === r[0] && reviewingNow(c); });
        any = any || on;
        s.appendChild(figure(r[1], on ? "focus" : "normal", on, 3, "審查員 " + r[0] + (on ? "：審查中" : ""), offSay("rev", r[0])));
      });
      s.appendChild(art("stamp", 3));
      say = any ? "審查中" : list.length ? "等審查員" : "沒有待審";
    } else if (key === "repairing") {
      s.appendChild(figure("#5aa9ff", busy ? "worry" : "normal", busy, 3, busy ? "修復中" : "等原作者"));
      s.appendChild(art("toolbox", 3));
      say = busy ? "修復中" : list.length ? "等原作者" : "沒有要修的";
    } else if (key === "merging") { s.appendChild(art("truck", 4)); say = list.length ? "等上車" : "沒有待合併"; }
    else if (key === "done") { s.appendChild(art("boxes", 4)); s.appendChild(art("boxes", 3)); say = "已出貨"; }
    s.appendChild(el("span", "say", say));
    return s;
  }
  function drawOffice(d, asks) {
    var visible = d.cards.filter(show);
    wallFill(visible, asks);
    var m = BV.machines(visible);
    d.columns.forEach(function (c) {
      var col = cols[c.key];
      if (!col || !col.scene) return;
      var list = visible.filter(function (x) { return x.column === c.key; });
      var sig = [list.length, m.ec2, m.linux, m.mac, JSON.stringify(d.service || [])].concat(list.map(function (x) {
        return [x.route, x.running, x.review_by, reviewingNow(x)].join(":");
      })).join("|");
      if (col.scene.sig === sig) return;
      col.scene.sig = sig;
      col.scene.textContent = "";
      col.scene.appendChild(sceneOf(c.key, list, visible));
    });
  }
  // Owner 2026-12-09: in the office style the 阻塞 and 等外部 lanes are one card row
  // high (the tallest card of the first row); the rest scrolls up and down.
  var laneBoxes = Array.prototype.slice.call(document.querySelectorAll(".lane-scroll"));
  function laneHeights() {
    // The lane cards take the width of a column card (phone: the lane's width, in CSS).
    var colCard = office ? document.querySelector(".col:not(.folded) .col-cards .card:not(.hidden)") : null;
    var phone = window.matchMedia && window.matchMedia("(max-width: 600px)").matches;
    var w = colCard && !phone ? colCard.offsetWidth : 0;
    laneBoxes.forEach(function (box) {
      box.style.gridTemplateColumns = w ? "repeat(auto-fill, " + w + "px)" : "";
      if (!office) { box.style.maxHeight = ""; return; }
      var shown = Array.prototype.filter.call(box.querySelectorAll(".card"), function (n) {
        return !n.classList.contains("hidden") && n.offsetParent !== null;
      });
      if (!shown.length) { box.style.maxHeight = ""; return; }
      var top = shown[0].offsetTop, bottom = 0;
      shown.forEach(function (n) {
        if (Math.abs(n.offsetTop - top) < 2) bottom = Math.max(bottom, n.offsetTop + n.offsetHeight);
      });
      // +6: the card's hard shadow and the box's bottom padding stay visible.
      box.style.maxHeight = Math.max(60, bottom - top + 6) + "px";
    });
  }
  window.addEventListener("resize", function () { laneHeights(); });

  // The look changed: every card is made again in the new layout, without the
  // move and change animations (nothing about the work changed).
  function restyle() {
    Object.keys(cards).forEach(function (id) {
      land(cards[id]);
      var n = cards[id].el;
      if (n.parentNode) n.parentNode.removeChild(n);
    });
    cards = {};
    asksBox.sig = "";
    Object.keys(cols).forEach(function (k) { if (cols[k].scene) cols[k].scene.sig = ""; });
    document.getElementById("wall").sig = "";
    if (openId) closeDetail();
    if (data) { first = true; render(data); }
  }

  // ---- filters -----------------------------------------------------------
  // values: strings, or [value, label] pairs
  function options(select, values, current) {
    values = values.map(function (v) { return typeof v === "string" ? [v, v] : v; });
    var have = Array.prototype.map.call(select.options, function (o) { return o.value + "=" + o.textContent; }).join("|");
    var want = [["", select.options[0].textContent]].concat(values)
      .map(function (v) { return v[0] + "=" + v[1]; }).join("|");
    if (have === want) return;
    while (select.options.length > 1) select.remove(1);
    values.forEach(function (v) { var o = el("option", null, v[1]); o.value = v[0]; select.appendChild(o); });
    var keys = values.map(function (v) { return v[0]; });
    select.value = keys.indexOf(current) >= 0 ? current : "";
  }
  // One entry per Issue being worked on: it has a Task card that is not done
  // (blocked included). Newest Issue first, labelled "#N（cards）title".
  // The chosen Issue stays listed after its work ends, so the choice holds.
  function issueOptions(list, current) {
    var by = {};
    list.forEach(function (c) {
      if (typeof c.issue !== "number" || c.kind === "issue" || c.column === "done") return;
      var e = by[c.issue] || (by[c.issue] = { n: 0, title: "" });
      e.n += 1;
      if (!e.title) e.title = (c.title || "").replace(/^#\d+\s*[:：]?\s*/, "");
    });
    if (current && !by[current]) by[current] = { n: 0, title: "（已無進行中的卡）" };
    return Object.keys(by).map(Number).sort(function (a, b) { return b - a; }).map(function (n) {
      var e = by[n], t = e.title.length > 34 ? e.title.slice(0, 34) + "…" : e.title;
      return [String(n), "#" + n + (e.n ? "（" + e.n + " 張）" : "") + " " + t];
    });
  }
  function uniq(list, key) {
    var out = {};
    list.forEach(function (c) { if (c[key]) out[c[key]] = true; });
    return Object.keys(out).sort();
  }
  ["project", "issue", "route"].forEach(function (key) {
    document.getElementById("f-" + key).addEventListener("change", function (e) {
      filters[key] = e.target.value;
      if (data) render(data);
    });
  });

  // ---- detail drawer -----------------------------------------------------
  var drawer = document.getElementById("drawer");
  var scrim = document.getElementById("scrim");
  // True while the reader has text selected (inside `box`, when given): a mouse
  // release after dragging over text is a selection, not a click.
  function selecting(box) {
    var sel = window.getSelection ? window.getSelection() : null;
    if (!sel || sel.isCollapsed || !String(sel)) return false;
    return !box || box.contains(sel.anchorNode);
  }
  function openDetail(id) {
    openId = id;
    fillDetail(cards[id].data);
    drawer.classList.add("open");
    scrim.classList.add("open");
    drawer.setAttribute("aria-hidden", "false");
  }
  // An Owner ask in the 阻塞 lane: what is asked, how long it has waited, where to answer.
  function openAsk(a) {
    openId = null;
    var box = document.getElementById("detail");
    box.textContent = "";
    box.className = "detail";
    box.appendChild(el("h2", null, "★ 等你決定　GitHub " + a.ref));
    var kv = el("div", "kv");
    function row(k, v) { kv.appendChild(el("div", null, k)); kv.appendChild(el("div", null, v)); }
    row("欄位", "阻塞");
    row("標題", a.title || "UNKNOWN");
    row("問的事", a.text || "UNKNOWN");
    row("提問時間", clock(a.since) + "（" + dur(Math.max(0, data.now - a.since)) + " 前）");
    row("怎麼回", "在 PM 對話回覆，PM 會代為記錄");
    if (a.ungated) row("注意", "這則提問未經提問閘門");
    box.appendChild(kv);
    var link = el("a", null, "在 GitHub 開啟 " + a.ref);
    link.href = "https://github.com/davidcatcat/davidcattoolsproject/issues/" + String(a.ref).replace(/\D/g, "");
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    box.appendChild(link);
    drawer.classList.add("open");
    scrim.classList.add("open");
    drawer.setAttribute("aria-hidden", "false");
  }
  function closeDetail() {
    openId = null;
    drawer.classList.remove("open");
    scrim.classList.remove("open");
    drawer.setAttribute("aria-hidden", "true");
  }
  document.getElementById("close").addEventListener("click", closeDetail);
  scrim.addEventListener("click", closeDetail);
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") closeDetail(); });

  function fillDetail(c) {
    var box = document.getElementById("detail");
    box.textContent = "";
    box.className = "detail";
    // The office style's clipboard carries the label in its wooden strip.
    var lab = c.kind === "issue" ? "#" + c.issue : c.pr ? "PR #" + c.pr : c.issue ? "#" + c.issue : c.short;
    box.appendChild(el("h2", null, office ? lab + "　" + c.title : c.title));
    var kv = el("div", "kv");
    function row(k, v) { kv.appendChild(el("div", null, k)); kv.appendChild(el("div", null, v)); }
    if (c.kind === "issue") {
      row("欄位", "待建任務");
      row("Issue", c.short);
      row("開啟時間", clock(c.started) + "（" + dur(c.waiting_seconds) + " 前）");
      row("狀態", c.merged_open && c.merged_part
        ? "GitHub 上開啟中；部分步驟已合併（最新：" + c.merged_part + "），其餘還沒做"
        : c.merged_open
        ? "GitHub 上開啟中；已有任務合併到 main，請 PM 確認是否結案"
        : "GitHub 上開啟中；白板上沒有進行中的任務在做它");
      box.appendChild(kv);
      var link = el("a", null, "在 GitHub 開啟 " + c.short);
      link.href = "https://github.com/davidcatcat/davidcattoolsproject/issues/" + c.issue;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      box.appendChild(link);
      return;
    }
    var col = c.column === "external" ? "等外部" : (data.columns.filter(function (x) {
      return x.key === c.column; })[0] || { title: "阻塞" }).title;
    row("欄位", col);
    row("下一步", c.step_text + "（" + c.step + "）");
    if (c.stage) row("階段", STAGE[c.stage] || c.stage);
    if (typeof c.column_seconds === "number")
      row("在此區", (c.since_known ? "" : "約 ") + dur(c.column_seconds) + (c.stuck ? "（超過 30 分鐘）" : ""));
    row("審查者", c.review_version ? "v" + c.review_version + " · " + (c.review_by || "UNKNOWN") : "尚無");
    row("Debug 次數", String(c.debugs || 0));
    row("Task", c.lead || c.id);
    if (c.lead && c.lead !== c.id) row("最早任務", c.id + "（接續或修復自此）");
    row("Issue", c.issue ? "#" + c.issue : "UNKNOWN");
    row("PR", c.pr ? "#" + c.pr : "尚未發布");
    row("Developer", c.route);
    row("Model", c.model);
    if (c.place) row("執行地點", c.place === "MAC" ? "Mac" : c.place.indexOf("HOST #") === 0 ? "遠端主機（EC2，設定裡的第 " + c.place.slice(6) + " 台）" : c.place.indexOf("HOST ") === 0 ? "遠端主機 " + c.place.slice(5) : "遠端主機");
    if (c.commands_total) row("執行過的指令", c.commands_total + " 筆" + (c.commands_failed ? "（" + c.commands_failed + " 筆失敗）" : ""));
    row("修復次數", String(c.repairs));
    row("最新審查", c.verdict || "尚無");
    row("CI", ciText(c.ci));
    row("工作時間", dur(c.work_seconds));
    row("Developer 執行", c.dev_seconds ? dur(c.dev_seconds) : "UNKNOWN");
    row("最後活動", clock(c.last) + "（" + dur(c.waiting_seconds) + " 前）");
    row("執行中", c.running || "未觀察到");
    row("專案", c.project);
    row("派工 PM", c.line === "UNKNOWN" ? c.line : "session " + c.line);
    row("任務數", String(c.tasks) + "（含修復與接續）");
    box.appendChild(kv);
    if (c.goal) { box.appendChild(el("h3", null, "目標")); box.appendChild(el("div", "goal", c.goal)); }
    if (c.commands && c.commands.length) {
      // #4139: what a remote Developer run started; command text and end state only.
      box.appendChild(el("h3", null, "執行過的指令（最後 " + c.commands.length + " 筆，共 " + c.commands_total + " 筆）"));
      c.commands.forEach(function (x) {
        box.appendChild(el("div", "goal", (x.end === "FAILED" ? "✗ " : x.end === "SUCCEEDED" ? "✓ " : "？ ") + x.text));
      });
    }
    box.appendChild(el("h3", null, "工作紀錄"));
    var log = el("ul", "log");
    c.events.slice().reverse().forEach(function (e) {
      var li = el("li", "k-" + e.kind);
      li.appendChild(el("time", null, clock(e.at)));
      li.appendChild(document.createTextNode(e.text));
      log.appendChild(li);
    });
    box.appendChild(log);
  }

  // ---- polling -----------------------------------------------------------
  var pulse = document.getElementById("pulse");
  var stamp = document.getElementById("stamp");
  var problems = document.getElementById("problems");
  var foot = document.getElementById("foot");
  function applyResponse(meaning, d) {
    if (meaning === "unreachable") {
      if (Date.now() - lastOk > 15000) { pulse.classList.add("stale"); stamp.textContent = "連不到白板服務"; }
      return;
    }
    if (meaning === "rejected") {
      // Previous view stays as it was, but mark it stale and never update the time stamp.
      pulse.classList.add("stale");
      stamp.textContent = "白板資料格式不符";
      return;
    }
    if (!Object.keys(cols).length) buildColumns(d.columns);
    if (meaning === "loading") {
      pulse.classList.remove("stale");
      stamp.textContent = "第一次讀取任務紀錄中…";
      return;
    }
    data = d;
    lastOk = Date.now();
    options(document.getElementById("f-project"), uniq(d.cards, "project"), filters.project);
    options(document.getElementById("f-issue"), issueOptions(d.cards, filters.issue), filters.issue);
    options(document.getElementById("f-route"), uniq(d.cards, "route"), filters.route);
    render(d);
    var age = Math.max(0, Date.now() / 1000 - d.now);
    stamp.textContent = "更新 " + clock(d.now) + (age > 30 ? "（資料已 " + dur(age) + " 未更新）" : "");
    pulse.classList.toggle("stale", age > 30);
    pulse.classList.remove("tick"); void pulse.offsetWidth; pulse.classList.add("tick");
    problems.hidden = !d.problems.length;
    problems.textContent = d.problems.join("；");
    foot.textContent = "資料來源：llmtool TaskStore 真實紀錄＋本機程序表（唯讀）。顯示 " +
      d.active_hours + " 小時內有活動的工作、" + d.done_hours + " 小時內合併到 main 的工作；" +
      "結案、放棄或已拆分的 " + (d.counts.ended || 0) + " 件不顯示；" +
      (d.counts.stale_queued ? "建立超過 24 小時仍未派工的 " + d.counts.stale_queued + " 件不顯示；" : "") +
      "PR 已關閉、等 llmtool 結案的 " + (d.counts.pr_closed || 0) + " 件不顯示；" +
      (d.counts.issues_unlisted ? "另有 " + d.counts.issues_unlisted + " 張較舊 Issue 未列出；" : "") +
      "較舊未結案 " + d.counts.hidden_old + " 件未顯示。";
  }
  function poll() {
    fetch("board.json", { cache: "no-store" }).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }).then(function (d) {
      applyResponse(BoardCheck.outcome(d, false), d);
    }).catch(function () {
      applyResponse(BoardCheck.outcome(null, true), null);
    }).then(function () { setTimeout(poll, document.hidden ? POLL_MS * 4 : POLL_MS); });
  }
  BoardCheck.load().then(poll, function () {
    stamp.textContent = "讀不到欄位表，白板暫不更新";
  });
})();
