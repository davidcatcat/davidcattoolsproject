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
    var first = on ? document.querySelector(".card.ci-run:not(.hidden)") : null;
    if (first && first.scrollIntoView) first.scrollIntoView({ block: "center", inline: "center" });
  });
  function ciFailed(ci) {
    return !!ci && Object.keys(ci).some(function (k) { return ci[k] === "fail"; });
  }
  function fill(node, c) {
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
    chips.appendChild(chip(c.route, "route " + c.route));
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
    return [c.column, c.step, c.wait, c.merged_open, c.merged_part, c.title, c.issue, c.pr, c.route, c.model, c.repairs, c.verdict,
      c.running, c.ready, c.stage, c.stuck, c.since_known, c.review_by, c.review_version, c.debugs,
      Math.floor((c.column_seconds || 0) / 60), Math.floor((c.work_seconds || 0) / 60), Math.floor((c.waiting_seconds || 0) / 60),
      JSON.stringify(c.ci || null)].join("|");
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
      } else if (n.isConnected && !n.classList.contains("hidden")) {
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
        var node = el("article", "card");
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
    });
    // Owner 2026-12-04: a decision waiting for the Owner is blocked work too. Each
    // open ask is a card at the front of the lane, whatever the filter, and counts.
    var asksUnknown = BoardCheck.unavailable(d.asks);
    var asks = asksUnknown ? [] : d.asks;
    var askSig = asksUnknown ? "UNKNOWN" : asks.map(function (a) { return [a.ref, a.title, a.text, a.since, a.ungated].join("\u0001"); }).join("\u0002");
    if (askSig !== asksBox.sig) {
      asksBox.sig = askSig;
      asksBox.textContent = "";
      if (asksUnknown) {
        asksBox.appendChild(el("article", "card ask",
          "★ 等你決定的事：" + BoardCheck.shown(d.asks) + "（讀不到）"));
      } else {
        asks.slice().reverse().forEach(function (a) {
          var node = el("article", "card ask");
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
    // Text being selected in the drawer is left alone: a redraw would drop the selection (copying).
    if (openId && cards[openId] && !selecting(drawer)) fillDetail(cards[openId].data);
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
    box.appendChild(el("h2", null, c.title));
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
