// llmtool task board: read-only. Polls board.json and moves cards only when the
// real Task state changed. No drag, no buttons that act on Tasks.
(function () {
  "use strict";
  if (window.self !== window.top) document.documentElement.classList.add("embedded");
  var POLL_MS = 3000;
  var board = document.getElementById("board");
  var lane = document.getElementById("blocked-lane");
  var laneEmpty = document.getElementById("blocked-empty");
  var extLane = document.getElementById("external-lane");
  var extEmpty = document.getElementById("external-empty");
  var STAGE = Object.create(null);      // column key -> title, for 等外部 cards
  var cols = Object.create(null);
  var cards = Object.create(null);      // id -> {el, data}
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

  // ---- helpers -----------------------------------------------------------
  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }
  function dur(sec) {
    if (typeof sec !== "number" || !isFinite(sec)) return "UNKNOWN";
    sec = Math.max(0, Math.round(sec));
    if (sec < 60) return sec + " 秒";
    if (sec < 3600) return Math.floor(sec / 60) + " 分";
    if (sec < 86400) return Math.floor(sec / 3600) + " 時 " + Math.floor(sec % 3600 / 60) + " 分";
    return Math.floor(sec / 86400) + " 天 " + Math.floor(sec % 86400 / 3600) + " 時";
  }
  function clock(t) {
    if (typeof t !== "number" || !isFinite(t) || t <= 0) return "UNKNOWN";
    var d = new Date(t * 1000);
    function p(n) { return (n < 10 ? "0" : "") + n; }
    return p(d.getMonth() + 1) + "/" + p(d.getDate()) + " " + p(d.getHours()) + ":" + p(d.getMinutes());
  }
  function show(card) {
    return (!filters.project || card.project === filters.project) &&
      (!filters.issue || String(card.issue) === filters.issue) &&
      (!filters.route || card.route === filters.route);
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
      var head = el("div", "col-head");
      head.appendChild(el("span", null, c.title));
      var count = el("span", "count", "0");
      head.appendChild(count);
      if (c.key === "done" || c.key === "issues") addFold(col, head, c);
      var list = el("div", "col-cards");
      col.appendChild(head);
      col.appendChild(list);
      board.appendChild(col);
      cols[c.key] = { list: list, count: count };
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
      var label = Object.prototype.hasOwnProperty.call(CI_LABEL, k) ? CI_LABEL[k] : k;
      var val = ci[k] || "UNKNOWN";
      var mark = Object.prototype.hasOwnProperty.call(CI_MARK, val) ? CI_MARK[val] : "?";
      var word = Object.prototype.hasOwnProperty.call(CI_WORD, val) ? CI_WORD[val] : val;
      var c = chip(label + " " + mark, "ci-" + val);
      c.title = label + " CI：" + word;
      box.appendChild(c);
    });
    return box;
  }
  function ciText(ci) {
    if (!ci) return "沒有開啟中的 PR，或尚未讀到";
    return Object.keys(ci).map(function (k) {
      var label = Object.prototype.hasOwnProperty.call(CI_LABEL, k) ? CI_LABEL[k] : k;
      var val = ci[k] || "UNKNOWN";
      var word = Object.prototype.hasOwnProperty.call(CI_WORD, val) ? CI_WORD[val] : val;
      return label + " " + word;
    }).join("、");
  }
  function ciFailed(ci) {
    return !!ci && Object.keys(ci).some(function (k) { return ci[k] === "fail"; });
  }
  function fill(node, c) {
    node.textContent = "";
    node.dataset.col = c.column;
    if (c.kind === "issue") {
      var itop = el("div", "top");
      itop.appendChild(el("span", "id", "Issue " + (c.short || "UNKNOWN")));
      node.appendChild(itop);
      node.appendChild(el("div", "title", c.title || "UNKNOWN"));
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
    top.appendChild(el("span", "id", c.short || "UNKNOWN"));
    node.appendChild(top);
    node.appendChild(el("div", "title", c.title || "UNKNOWN"));
    var stepCode = c.step || "UNKNOWN";
    var stepText = c.step_text || "UNKNOWN";
    var step = stepText;
    if (c.wait) step = (c.resend ? "↻ " : "⏳ ") + c.wait + " · 已等 " + dur(c.waiting_seconds);
    if (c.column === "blocked") step = "⛔ " + stepText + "（" + stepCode + "）· 已等 " + dur(c.waiting_seconds);
    node.classList.toggle("dup", !!c.duplicate);
    node.appendChild(el("div", c.ready ? "step ready" : c.wait && c.column !== "blocked" ? "step wait" : "step", step));
    var chips = el("div", "chips");
    if (c.stage && STAGE[c.stage]) chips.appendChild(chip("階段 " + STAGE[c.stage], "stage"));
    if (isNum(c.column_seconds) && c.column !== "done") {
      var here = chip("在此區 " + (c.since_known ? "" : "約 ") + dur(c.column_seconds), c.stuck ? "stuck" : "");
      here.title = c.since_known ? "這張卡進到這一區的時間" : "白板啟動前就在這一區：從最後一次活動算起";
      chips.appendChild(here);
    }
    chips.appendChild(chip(c.route || "UNKNOWN", "route " + (c.route || "unknown")));
    chips.appendChild(chip(c.model || "UNKNOWN"));
    if (c.repairs) chips.appendChild(chip("修復 " + c.repairs, "warn"));
    if (c.verdict) chips.appendChild(chip("審查 " + (c.review_version ? "v" + c.review_version + "·" +
      (c.review_by || "UNKNOWN") + " " : "") + c.verdict, c.verdict === "PASS" ? "ok" : "bad"));
    else if (c.review_version) chips.appendChild(chip("審查 v" + c.review_version + "·" + (c.review_by || "UNKNOWN")));
    if (c.debugs) chips.appendChild(chip("Debug " + c.debugs, "warn"));
    if (c.ci) chips.appendChild(ciChips(c.ci));
    chips.appendChild(chip("⏱ " + dur(c.work_seconds)));
    node.appendChild(chips);
    if (c.running) {
      var dot = el("span", "live");
      dot.title = "執行中：" + c.running;
      node.appendChild(dot);
    }
    node.title = stepCode + " · 最後活動 " + clock(c.last);
  }
  function signature(c) {
    return JSON.stringify([
      c.kind, c.short, c.column, c.step, c.step_text, c.wait, c.resend, c.duplicate,
      c.merged_open, c.merged_part, c.title, c.issue, c.pr, c.route, c.model, c.repairs, c.verdict,
      c.running, c.ready, c.stage, c.stuck, c.since_known, c.review_by, c.review_version, c.debugs,
      isNum(c.column_seconds) ? Math.floor(c.column_seconds / 60) : null,
      isNum(c.work_seconds) ? Math.floor(c.work_seconds / 60) : null,
      isNum(c.waiting_seconds) ? Math.floor(c.waiting_seconds / 60) : null,
      clock(c.last),
      c.ci || null
    ]);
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
    var rects = Object.create(null);
    Object.keys(cards).forEach(function (id) {
      var entry = cards[id];
      var n = entry.el;
      if (entry.ghost) {
        // Still flying from the last poll: start the next move from where it is now.
        rects[id] = entry.ghost.getBoundingClientRect();
        land(entry);
      } else if (n.isConnected && !n.classList.contains("hidden")) {
        rects[id] = n.getBoundingClientRect();
      }
    });
    var seen = Object.create(null);
    var perCol = Object.create(null);
    Object.keys(cols).forEach(function (k) { perCol[k] = []; });
    d.cards.forEach(function (c) {
      seen[c.id] = true;
      var entry = cards[c.id];
      var prev = entry ? entry.data : null;
      if (!entry) {
        var node = el("article", "card");
        node.addEventListener("click", function () { openDetail(c.id); });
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
    });
    // Owner 2026-12-04: the lane always shows; empty, it says so.
    var clear = Number(cols.blocked.count.textContent) === 0;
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
      if (before && !n.classList.contains("hidden")) {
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
    if (openId && cards[openId]) fillDetail(cards[openId].data, d);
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
    var by = Object.create(null);
    list.forEach(function (c) {
      if (!isNum(c.issue) || c.kind === "issue" || c.column === "done") return;
      var e = by[c.issue] || (by[c.issue] = { n: 0, title: "" });
      e.n += 1;
      var cleaned = (c.title || "").replace(/^#\d+\s*[:：]?\s*/, "");
      if (!e.title || e.title === "UNKNOWN") e.title = cleaned || "UNKNOWN";
    });
    if (current && !by[current]) by[current] = { n: 0, title: "（已無進行中的卡）" };
    return Object.keys(by).map(Number).sort(function (a, b) { return b - a; }).map(function (n) {
      var e = by[n], titleText = e.title || "UNKNOWN";
      var t = titleText.length > 34 ? titleText.slice(0, 34) + "…" : titleText;
      return [String(n), "#" + n + (e.n ? "（" + e.n + " 張）" : "") + " " + t];
    });
  }
  function uniq(list, key) {
    var out = Object.create(null);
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
  function openDetail(id) {
    if (!cards[id]) return;
    openId = id;
    fillDetail(cards[id].data, data);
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

  function fillDetail(c, boardData) {
    var box = document.getElementById("detail");
    box.textContent = "";
    box.className = "detail";
    box.appendChild(el("h2", null, c.title || "UNKNOWN"));
    var kv = el("div", "kv");
    function row(k, v) { kv.appendChild(el("div", null, k)); kv.appendChild(el("div", null, v)); }
    if (c.kind === "issue") {
      row("欄位", "待建任務");
      row("Issue", c.short || "UNKNOWN");
      row("開啟時間", clock(c.started) + "（" + dur(c.waiting_seconds) + " 前）");
      row("狀態", c.merged_open && c.merged_part
        ? "GitHub 上開啟中；部分步驟已合併（最新：" + c.merged_part + "），其餘還沒做"
        : c.merged_open
        ? "GitHub 上開啟中；已有任務合併到 main，請 PM 確認是否結案"
        : "GitHub 上開啟中；白板上沒有進行中的任務在做它");
      box.appendChild(kv);
      if (c.issue) {
        var link = el("a", null, "在 GitHub 開啟 " + (c.short || "UNKNOWN"));
        link.href = "https://github.com/davidcatcat/davidcattoolsproject/issues/" + c.issue;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        box.appendChild(link);
      }
      return;
    }
    var src = boardData || data;
    var col = c.column === "external" ? "等外部" : c.column === "blocked" ? "阻塞" : (src.columns.filter(function (x) {
      return x.key === c.column; })[0] || { title: "UNKNOWN" }).title;
    row("欄位", col);
    row("下一步", (c.step_text || "UNKNOWN") + "（" + (c.step || "UNKNOWN") + "）");
    if (c.stage) row("階段", STAGE[c.stage] || c.stage);
    if (isNum(c.column_seconds))
      row("在此區", (c.since_known ? "" : "約 ") + dur(c.column_seconds) + (c.stuck ? "（超過 30 分鐘）" : ""));
    row("審查者", c.review_version ? "v" + c.review_version + " · " + (c.review_by || "UNKNOWN") : "尚無");
    row("Debug 次數", isNum(c.debugs) ? String(c.debugs) : "UNKNOWN");
    row("Task", c.lead || c.id || "UNKNOWN");
    if (c.lead && c.lead !== c.id) row("最早任務", c.id + "（接續或修復自此）");
    row("Issue", c.issue ? "#" + c.issue : "UNKNOWN");
    row("PR", c.pr ? "#" + c.pr : "尚未發布");
    row("Developer", c.route || "UNKNOWN");
    row("Model", c.model || "UNKNOWN");
    row("修復次數", isNum(c.repairs) ? String(c.repairs) : "UNKNOWN");
    row("最新審查", c.verdict || "尚無");
    row("CI", ciText(c.ci));
    row("工作時間", dur(c.work_seconds));
    row("Developer 執行", isNum(c.dev_seconds) ? dur(c.dev_seconds) : "UNKNOWN");
    row("最後活動", clock(c.last) + "（" + dur(c.waiting_seconds) + " 前）");
    row("執行中", c.running || "未觀察到");
    row("專案", c.project || "UNKNOWN");
    row("派工 PM", !c.line || c.line === "UNKNOWN" ? "UNKNOWN" : "session " + c.line);
    row("任務數", isNum(c.tasks) ? String(c.tasks) + "（含修復與接續）" : "UNKNOWN");
    box.appendChild(kv);
    if (c.goal) { box.appendChild(el("h3", null, "目標")); box.appendChild(el("div", "goal", c.goal)); }
    box.appendChild(el("h3", null, "工作紀錄"));
    var log = el("ul", "log");
    (c.events || []).slice().reverse().forEach(function (e) {
      var li = el("li", "k-" + (e.kind || "unknown"));
      li.appendChild(el("time", null, clock(e.at)));
      li.appendChild(document.createTextNode(e.text || "UNKNOWN"));
      log.appendChild(li);
    });
    box.appendChild(log);
  }

  // ---- polling -----------------------------------------------------------
  var pulse = document.getElementById("pulse");
  var stamp = document.getElementById("stamp");
  var problems = document.getElementById("problems");
  var foot = document.getElementById("foot");
  function isObj(v) { return !!v && typeof v === "object" && !Array.isArray(v); }
  function isNum(v) { return typeof v === "number" && isFinite(v); }
  var EXPECTED_COLS = ["issues", "queued", "developing", "testing", "reviewing", "repairing", "merging", "done"];
  function validColumns(list) {
    if (!Array.isArray(list) || list.length !== EXPECTED_COLS.length) return false;
    var seen = Object.create(null);
    if (!list.every(function (c) {
      if (!isObj(c) || typeof c.key !== "string" || !c.key || typeof c.title !== "string" || !c.title ||
          Object.prototype.hasOwnProperty.call(seen, c.key)) return false;
      seen[c.key] = true;
      return true;
    })) return false;
    return EXPECTED_COLS.every(function (k) { return Object.prototype.hasOwnProperty.call(seen, k); });
  }
  function validCard(c) {
    return isObj(c) && typeof c.id === "string" && !!c.id &&
      typeof c.column === "string" &&
      (c.column === "blocked" || c.column === "external" || EXPECTED_COLS.indexOf(c.column) >= 0) &&
      (c.column !== "external" || (typeof c.stage === "string" &&
        (c.stage === "blocked" || EXPECTED_COLS.indexOf(c.stage) >= 0))) &&
      (c.kind == null || typeof c.kind === "string") &&
      (c.short == null || typeof c.short === "string") &&
      (c.lead == null || typeof c.lead === "string") &&
      (c.stage == null || typeof c.stage === "string") &&
      (c.step == null || typeof c.step === "string") &&
      (c.step_text == null || typeof c.step_text === "string") &&
      (c.wait == null || typeof c.wait === "string") &&
      (c.title == null || typeof c.title === "string") &&
      (c.route == null || typeof c.route === "string") &&
      (c.model == null || typeof c.model === "string") &&
      (c.verdict == null || typeof c.verdict === "string") &&
      (c.review_by == null || typeof c.review_by === "string") &&
      (c.running == null || typeof c.running === "string") &&
      (c.project == null || typeof c.project === "string") &&
      (c.line == null || typeof c.line === "string") &&
      (c.goal == null || typeof c.goal === "string") &&
      (c.merged_part == null || typeof c.merged_part === "string") &&
      (c.merged_open == null || typeof c.merged_open === "boolean") &&
      (c.resend == null || typeof c.resend === "boolean") &&
      (c.duplicate == null || typeof c.duplicate === "boolean") &&
      (c.ready == null || typeof c.ready === "boolean") &&
      (c.stuck == null || typeof c.stuck === "boolean") &&
      (c.since_known == null || typeof c.since_known === "boolean") &&
      (c.issue == null || isNum(c.issue)) &&
      (c.pr == null || isNum(c.pr)) &&
      (c.review_version == null || isNum(c.review_version)) &&
      (c.repairs == null || isNum(c.repairs)) &&
      (c.debugs == null || isNum(c.debugs)) &&
      (c.tasks == null || isNum(c.tasks)) &&
      (c.column_seconds == null || isNum(c.column_seconds)) &&
      (c.work_seconds == null || isNum(c.work_seconds)) &&
      (c.waiting_seconds == null || isNum(c.waiting_seconds)) &&
      (c.dev_seconds == null || isNum(c.dev_seconds)) &&
      (c.started == null || isNum(c.started)) &&
      (c.last == null || isNum(c.last)) &&
      (c.ci == null || (isObj(c.ci) && Object.keys(c.ci).every(function (k) {
        return c.ci[k] == null || typeof c.ci[k] === "string";
      }))) &&
      (c.events == null || (Array.isArray(c.events) && c.events.every(function (e) {
        return isObj(e) && (e.at == null || isNum(e.at)) &&
          (e.kind == null || typeof e.kind === "string") &&
          (e.text == null || typeof e.text === "string");
      })));
  }
  function validBoard(d) {
    return isObj(d) && isNum(d.now) && isNum(d.active_hours) && isNum(d.done_hours) &&
      validColumns(d.columns) && isObj(d.counts) &&
      isNum(d.counts.ended) && isNum(d.counts.hidden_old) && isNum(d.counts.pr_closed) &&
      (d.counts.stale_queued == null || isNum(d.counts.stale_queued)) &&
      (d.counts.issues_unlisted == null || isNum(d.counts.issues_unlisted)) &&
      Array.isArray(d.problems) && d.problems.every(function (p) { return typeof p === "string"; }) &&
      Array.isArray(d.cards) && d.cards.every(validCard);
  }
  function poll() {
    fetch("board.json", { cache: "no-store" }).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }).then(function (d) {
      if (isObj(d) && d.loading === true) {
        if (!validColumns(d.columns) || !Array.isArray(d.cards)) throw new Error("invalid loading data");
        stamp.textContent = "第一次讀取任務紀錄中…";
        return;
      }
      if (!validBoard(d)) throw new Error("invalid board data");
      var nextProject = uniq(d.cards, "project");
      var nextIssue = issueOptions(d.cards, filters.issue);
      var nextRoute = uniq(d.cards, "route");
      if (!Object.keys(cols).length) buildColumns(d.columns);
      options(document.getElementById("f-project"), nextProject, filters.project);
      options(document.getElementById("f-issue"), nextIssue, filters.issue);
      options(document.getElementById("f-route"), nextRoute, filters.route);
      render(d);
      data = d;
      lastOk = Date.now();
      var age = Math.max(0, Date.now() / 1000 - d.now);
      stamp.textContent = "更新 " + clock(d.now) + (age > 30 ? "（資料已 " + dur(age) + " 未更新）" : "");
      pulse.classList.toggle("stale", age > 30);
      pulse.classList.remove("tick"); void pulse.offsetWidth; pulse.classList.add("tick");
      problems.hidden = !d.problems.length;
      problems.textContent = d.problems.join("；");
      var ended = isNum(d.counts.ended) ? d.counts.ended : "UNKNOWN";
      var hiddenOld = isNum(d.counts.hidden_old) ? d.counts.hidden_old : "UNKNOWN";
      var prClosed = isNum(d.counts.pr_closed) ? d.counts.pr_closed : "UNKNOWN";
      foot.textContent = "資料來源：llmtool TaskStore 真實紀錄＋本機程序表（唯讀）。顯示 " +
        d.active_hours + " 小時內有活動的工作、" + d.done_hours + " 小時內合併到 main 的工作；" +
        "結案、放棄或已拆分的 " + ended + " 件不顯示；" +
        (isNum(d.counts.stale_queued) && d.counts.stale_queued > 0 ? "建立超過 24 小時仍未派工的 " + d.counts.stale_queued + " 件不顯示；" : "") +
        "PR 已關閉、等 llmtool 結案的 " + prClosed + " 件不顯示；" +
        (isNum(d.counts.issues_unlisted) && d.counts.issues_unlisted > 0 ? "另有 " + d.counts.issues_unlisted + " 張較舊 Issue 未列出；" : "") +
        "較舊未結案 " + hiddenOld + " 件未顯示。";
    }).catch(function () {
      if (Date.now() - lastOk > 15000) { pulse.classList.add("stale"); stamp.textContent = "連不到白板服務"; }
    }).then(function () { setTimeout(poll, document.hidden ? POLL_MS * 4 : POLL_MS); });
  }
  poll();
})();
