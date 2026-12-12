// llmtool home page, "the lobby" (#3286). Read-only. It polls the same
// board.json as the board and the office. Every number is read from that data;
// a value the data does not carry is shown as UNKNOWN, never guessed.
(function () {
  "use strict";
  var root = document.documentElement;
  if (window.self !== window.top) root.classList.add("embedded");
  var POLL_MS = 5000;
  var INK = "#3b2f3a";
  var ROUTES = [["claude", "Claude Dev", "#ff9a5a"], ["agy", "AGY", "#5aa9ff"],
    ["opencode", "OpenCode", "#5fcf9a"], ["gw-agent", "家用 LLM", "#a98bff"],
    ["codex", "Codex Dev", "#8b93a6"]];
  var REVIEWERS = [["codex", "Codex 審查", "#8b93a6"], ["claude", "Claude 審查", "#ffc48a"]];
  var PM_SAY = { busy: "工作中", idle: "待命中", waiting: "在等你回覆", running: "在線", away: "不在線", UNKNOWN: "狀態不明" };
  var UNKNOWN = "UNKNOWN";

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    for (var i = 3; i < arguments.length; i++) if (arguments[i]) node.appendChild(arguments[i]);
    return node;
  }
  function two(n) { return (n < 10 ? "0" : "") + n; }
  function hours(sec) {
    if (typeof sec !== "number") return UNKNOWN;
    return sec < 3600 ? Math.round(sec / 60) + " 分" : (sec / 3600).toFixed(1) + " 小時";
  }
  function shade(hex, f) {
    var out = "#";
    for (var i = 1; i < 7; i += 2) {
      var v = parseInt(hex.substr(i, 2), 16);
      v = Math.max(0, Math.min(255, Math.round(f <= 1 ? v * f : v + (255 - v) * (f - 1))));
      out += (v < 16 ? "0" : "") + v.toString(16);
    }
    return out;
  }
  function label(c) { return c.pr ? "PR #" + c.pr : c.issue ? "#" + c.issue : c.short || ""; }

  // ---- pixel sprites (a canvas each: the page's CSP has no inline style) ----
  function sprite(rows, pal, px) {
    var w = 0, y, x;
    for (y = 0; y < rows.length; y++) w = Math.max(w, rows[y].length);
    var c = el("canvas", "spr");
    c.width = w; c.height = rows.length;
    c.style.width = w * px + "px"; c.style.height = rows.length * px + "px";
    var g = c.getContext("2d");
    for (y = 0; y < rows.length; y++) for (x = 0; x < rows[y].length; x++) {
      var ch = rows[y][x];
      if (ch === ".") continue;
      g.fillStyle = ch === "o" ? INK : pal[ch] || INK;
      g.fillRect(x, y, 1, 1);
    }
    return c;
  }
  var AWAKE = ["....oooo....", "..oobbbboo..", ".obhhbbbbbo.", ".obhbbbbbbo.", "obbbebbebbbo", "obbbebbebbbo",
    "obcbbbbbbcbo", "obbbbbbbbsso", ".obbbbbbsso.", "..oooooooo.."];
  var ASLEEP = AWAKE.slice(0, 4).concat(["obbbbbbbbbbo", "obbeebbeebbo"], AWAKE.slice(6));
  var BOOKS = [["oooooooooooo", "orrbyygbbrro", "orrbyygbbrro", "owwwwwwwwwwo", "obbgrryyggbo", "obbgrryyggbo", "oooooooooooo"],
    { w: "#c9955e", r: "#ff8fa3", b: "#7fb7ff", y: "#ffd76b", g: "#8ddba0" }];
  function blob(color, state) {
    // state: "busy" (hops), "still" (awake) or "sleep"
    var wrap = el("div", "blob " + state);
    wrap.appendChild(sprite(state === "sleep" ? ASLEEP : AWAKE,
      { b: color, h: shade(color, 1.55), s: shade(color, 0.82), e: INK, c: "#ff8fa3" }, 4));
    if (state === "sleep") wrap.appendChild(el("span", "zz", "Zz"));
    return wrap;
  }

  // ---- the room, built once ---------------------------------------------------
  var home = document.getElementById("home");
  var stamp = document.getElementById("stamp"), pulse = document.getElementById("pulse");
  var problems = document.getElementById("problems");
  var ui = {}, zones = {};
  function zone(key, title, color) {
    var count = el("span", "zcount", "");
    var bodyEl = el("div", "zbody");
    var dot = el("i", "dot2");
    dot.style.background = color;
    var node = el("section", "zone z-" + key, null,
      el("div", "zhead", null, el("div", "sign", null, dot, el("b", "", title)), count), bodyEl);
    zones[key] = { count: count, body: bodyEl, sig: null };
    return node;
  }
  function fill(key, signature, make) {
    var z = zones[key];
    if (z.sig === signature) return;   // unchanged data keeps its nodes, so nothing restarts
    z.sig = signature;
    z.body.textContent = "";
    make(z.body);
  }

  // ---- one fixed canvas, scaled to the window ---------------------------------
  // The room is laid out once at DESIGN_W x DESIGN_H and the whole of it is
  // scaled to fit, so nothing inside ever reflows or overlaps on another screen.
  // Below MIN_SCALE it stops shrinking and the page scrolls instead.
  var DESIGN_W = 1560, DESIGN_H = 860, MIN_SCALE = 0.6, MAX_SCALE = 3;
  var scale = 1, stage = null, room = null;
  function fit() {
    if (!stage) return;
    var w = home.clientWidth - 28, h = home.clientHeight - 22;
    if (w <= 0 || h <= 0) return;
    scale = Math.max(MIN_SCALE, Math.min(MAX_SCALE, w / DESIGN_W, h / DESIGN_H));
    room.style.transform = "scale(" + scale + ")";
    stage.style.width = Math.floor(DESIGN_W * scale) + "px";
    stage.style.height = Math.floor(DESIGN_H * scale) + "px";
  }
  function mount(node) {
    room = node;
    stage = el("div", "stage", null, room);
    home.appendChild(stage);
    fit();
    window.addEventListener("resize", fit);
    if (window.ResizeObserver) new ResizeObserver(fit).observe(home);
  }
  function pane() { return el("div", "pane2", null, el("i", "c1"), el("i", "c2")); }
  function frame(key, text) {
    var big = el("span", "big", "—"), note = el("span", "note", "");
    ui[key] = { big: big, note: note };
    return el("div", "frame", null, el("span", "lab", text), big, note);
  }
  function build() {
    ui.motto = el("span", "", "載入中…");
    ui.load = el("b", "num", "—"); ui.loadSub = el("span", "note");
    ui.disk = el("b", "num", "—"); ui.diskSub = el("span", "note");
    ui.clock = el("div", "clock", "--:--");
    var wall = el("div", "wall", null, sprite(BOOKS[0], BOOKS[1], 5),
      el("div", "sum motto", null, el("span", "tag", "今天一句話"), ui.motto),
      el("div", "nb nb-host", null, el("div", "ntitle", "Mac 負載", ui.load, ui.loadSub),
        el("div", "ntitle", "硬碟已用", ui.disk, ui.diskSub)),
      pane(), ui.clock, pane());
    var frames = el("div", "frames", null, frame("merged", "昨天合併的 PR"), frame("issues", "開著的 Issue"),
      frame("prs", "開著的 PR"), frame("done", "最近完成"), frame("blocked", "阻塞"), frame("external", "等外部"));
    var mid = el("div", "row hmid", null, zone("prog", "進度架", "#5aa9ff"), zone("stats", "統計角", "#8a6bff"),
      zone("notice", "公告欄", "#e8a12d"));
    var low = el("div", "row hlow", null, zone("duty", "值班表", "#5fcf9a"), zone("doors", "走去別間", "#b9aec0"));
    mount(el("div", "room", null, wall, el("div", "floor", null, frames, mid, low)));
    zones.doors.count.textContent = "3 扇門";
    var doors = el("div", "doors");
    [["office", "辦公室", "d-office", "看誰在做什麼"], ["board", "任務白板", "d-board", "看每張單子"],
      ["terminal", "終端機", "d-term", "下指令"]].forEach(function (d) {
      var a = el("a", "door " + d[2], null, el("span", "plate", d[1]), el("i", "leaf"), el("span", "note", d[3]));
      a.href = d[0];
      doors.appendChild(a);
    });
    zones.doors.body.appendChild(doors);
  }

  // ---- drawing ---------------------------------------------------------------
  function setBig(key, value, cls, note) {
    var known = typeof value === "number";
    ui[key].big.textContent = known ? value : UNKNOWN;
    ui[key].big.className = "big" + (known ? (cls ? " " + cls : "") : " dim");
    ui[key].note.textContent = note || "";
  }
  function level(node, word) { node.className = "num" + (word ? " " + word : ""); }
  function drawWall(d, days) {
    var h = d.host || {};
    var known = typeof h.load === "number", cores = typeof h.cores === "number" && h.cores > 0 ? h.cores : null;
    ui.load.textContent = known ? h.load.toFixed(1) : UNKNOWN;
    ui.loadSub.textContent = cores ? cores + " 核" : BoardCheck.shown(h.cores);
    level(ui.load, !known ? "dim" : cores && h.load > cores * 2 ? "" : cores && h.load > cores ? "warn" : "fine");
    known = typeof h.disk === "number";
    ui.disk.textContent = known ? h.disk + "%" : UNKNOWN;
    ui.diskSub.textContent = typeof h.free_gb === "number" ? "剩 " + h.free_gb + " GB" : BoardCheck.shown(h.free_gb);
    level(ui.disk, !known ? "dim" : h.disk >= 90 ? "" : "fine");
    var now = new Date();
    ui.clock.textContent = two(now.getHours()) + ":" + two(now.getMinutes());
    root.classList.toggle("night", now.getHours() < 6 || now.getHours() >= 18);
    var y = days.length > 1 ? days[days.length - 2] : null;
    var parts = [];
    parts.push(y ? "昨天合併 " + y.merged + " 個 PR、關掉 " + y.closed + " 張 Issue" : "GitHub 每日統計 " + UNKNOWN);
    if (typeof d.issues_open === "number") parts.push("開著的 Issue 剩 " + d.issues_open + " 張");
    else parts.push("開著的 Issue " + BoardCheck.shown(d.issues_open));
    var asks = askList(d);
    var askCount = asks === null ? 0 : asks.length;
    var blocked = typeof d.counts.blocked === "number" ? d.counts.blocked + askCount : null;
    var tail;
    if (asks === null) {
      tail = "等你決定的事 " + BoardCheck.shown(d.asks) + "（讀不到），阻塞數量不明";
    } else if (blocked === null) {
      tail = "阻塞數量 " + BoardCheck.shown(d.counts.blocked);
    } else if (blocked) {
      tail = "有 " + blocked + " 件阻塞" + (askCount ? "（要你決定 " + askCount + " 件）" : "");
    } else {
      tail = "沒有阻塞";
    }
    var text = parts.join("，") + "；" + tail + "。";
    if (ui.motto.textContent !== text) ui.motto.textContent = text;
  }
  // null means the server reported the ask list as unavailable (not "none").
  function askList(d) { return BoardCheck.unavailable(d.asks) ? null : d.asks; }
  function drawFrames(d, days) {
    var n = days.length, y = n > 1 ? days[n - 2] : null, before = n > 2 ? days[n - 3] : null;
    setBig("merged", y ? y.merged : null, "", before ? "前一天 " + before.merged : "");
    setBig("issues", d.issues_open, "", y ? "昨天新開 " + y.opened + "、關掉 " + y.closed : "");
    setBig("prs", d.stats ? d.stats.open_prs : null, "", "GitHub 上還沒合併的");
    setBig("done", d.counts.done, "", "最近 " + d.done_hours + " 小時，白板的「已完成」");
    // Owner 2026-12-04: a decision waiting for the Owner counts as blocked, and is named.
    var asks = askList(d), stuck = d.counts.blocked;
    if (asks === null || typeof stuck !== "number") {
      setBig("blocked", null, "", "有值讀不到，顯示 " + UNKNOWN);
    } else {
      setBig("blocked", stuck + asks.length, stuck + asks.length ? "bad" : "fine",
        asks.length ? "要你決定 " + asks.length + " 件" + (stuck ? "，要 PM 處理 " + stuck + " 張" : "")
          : stuck ? "要 PM 處理" : "沒有卡住的工作");
    }
    setBig("external", typeof d.counts.external === "number" ? d.counts.external : null,
      "", "等 CI、EC2 或額度");
  }
  // One row per Issue that has Tasks on the board: finished Tasks out of all of
  // them. Finished ones older than the board's done window are not counted.
  function drawProg(d) {
    var by = {}, list = [];
    d.cards.forEach(function (c) {
      if (c.kind === "issue" || !c.issue) return;
      var g = by[c.issue] || (by[c.issue] = { issue: c.issue, total: 0, done: 0, blocked: 0, last: 0 });
      if (!g.total) list.push(g);
      g.total++;
      if (c.column === "done") g.done++;
      if (c.column === "blocked") g.blocked++;
      g.last = Math.max(g.last, c.last || 0);
    });
    list.sort(function (a, b) { return (b.total - b.done) - (a.total - a.done) || b.last - a.last; });
    var open = list.filter(function (g) { return g.done < g.total; }).length;
    zones.prog.count.textContent = "進行中 " + open + " 個 Issue";
    var shown = list.slice(0, 6);
    fill("prog", shown.map(function (g) { return [g.issue, g.total, g.done, g.blocked].join(","); }).join("|") + "/" + open, function (b) {
      var col = el("div", "fillcol");
      shown.forEach(function (g) {
        var state = g.blocked ? "stop" : g.done === g.total ? "done" : "go";
        var cells = el("div", "cells"), on = Math.round(g.done / g.total * 12);
        for (var i = 0; i < 12; i++) cells.appendChild(el("i", i < on ? state : ""));
        col.appendChild(el("div", "prow", null, el("span", "pname", "#" + g.issue), cells,
          el("span", "frac", g.done + "/" + g.total),
          el("span", "chip2", null, el("span", state, state === "stop" ? "!" : state === "done" ? "✓" : "▶"),
            el("span", "", state === "stop" ? " 卡住" : state === "done" ? " 完成" : " 進行中"))));
      });
      if (!shown.length) col.appendChild(el("span", "note ok", "白板上沒有任務"));
      b.appendChild(col);
      var hidden = Math.max(0, open - shown.filter(function (g) { return g.done < g.total; }).length);
      b.appendChild(el("div", "cap", (hidden ? "還有 " + hidden + " 個進行中的 Issue 沒列出。" : "") +
        "數字＝完成的任務／全部任務；只算白板上看得到的"));
    });
  }
  function plot(days, keys) {
    var max = 1;
    days.forEach(function (r) { keys.forEach(function (k) { max = Math.max(max, r[k]); }); });
    var p = el("div", "plot");
    days.forEach(function (r) {
      var colEl = el("div", "pcol");
      keys.forEach(function (k) {
        var bar = el("i");
        bar.style.height = Math.round(r[k] / max * 74) + "px";
        colEl.appendChild(el("div", "pbar " + k, null, el("span", "", r[k]), bar));
      });
      p.appendChild(colEl);
    });
    var names = el("div", "days");
    days.forEach(function (r) { names.appendChild(el("span", "", r.day)); });
    return [p, names];
  }
  function drawStats(d, days) {
    zones.stats.count.textContent = days.length ? "最近 " + days.length + " 天" : UNKNOWN;
    fill("stats", JSON.stringify(days), function (b) {
      if (!days.length) {
        b.appendChild(el("div", "fillcol", null, el("span", "note", "GitHub 每日統計讀不到（" + UNKNOWN + "）")));
        return;
      }
      var a = plot(days, ["opened", "closed"]), m = plot(days, ["merged"]);
      b.appendChild(el("div", "fillcol", null,
        el("div", "chart", null, el("div", "ctitle", null, el("span", "", "Issue 每天"), el("span", "key opened", "新開"),
          el("span", "key closed", "關閉")), a[0], a[1]),
        el("div", "chart", null, el("div", "ctitle", null, el("span", "", "每天合併的 PR")), m[0], m[1])));
      b.appendChild(el("div", "cap", "最右邊是今天，還沒過完"));
    });
  }
  function drawNotice(d) {
    var pins = [];
    var asks = askList(d);
    if (asks === null) {
      pins.push(["warn", "▲", "等你決定的事 " + UNKNOWN + "（讀不到）"]);
    } else if (asks.length) {
      pins.push(["bad", "★", "要你決定 " + asks.length + " 件：" + asks.slice().reverse().slice(0, 3).map(function (a) {
        return a.ref + (a.title ? " " + a.title : "");
      }).join("、") + "（請在 PM 對話回覆）"]);
    }
    var blocked = d.cards.filter(function (c) { return c.column === "blocked"; })
      .sort(function (a, b) { return (b.waiting_seconds || 0) - (a.waiting_seconds || 0); });
    if (blocked.length) {
      pins.push(["bad", "!", blocked.slice(0, 3).map(label).join("、") + (blocked.length > 3 ? " 等 " + blocked.length + " 張" : "") +
        " 阻塞，最久 " + hours(blocked[0].waiting_seconds)]);
    }
    var pm = d.pm || { line: "", state: UNKNOWN };
    if (pm.state === "waiting") pins.push(["bad", "!", "PM " + pm.line + " 在等你回覆"]);
    else if (pm.state === "away") pins.push(["warn", "▲", "PM " + pm.line + " 不在線，沒有人推單子"]);
    else if (pm.state === UNKNOWN || !PM_SAY[pm.state]) pins.push(["warn", "▲", "PM 狀態不明"]);
    var held = d.cards.filter(function (c) { return c.column === "external" && c.stuck; });
    if (held.length) pins.push(["warn", "▲", held.length + " 張等外部超過 30 分：" + held.slice(0, 3).map(label).join("、")]);
    var h = d.host || {};
    if (typeof h.disk === "number" && h.disk >= 90) pins.push(["bad", "!", "硬碟已用 " + h.disk + "%，剩 " + BoardCheck.shown(h.free_gb) + " GB"]);
    if (typeof h.load === "number" && h.cores > 0 && h.load > h.cores * 2) pins.push(["warn", "▲", "Mac 負載 " + h.load.toFixed(1) + "，超過核心數的兩倍"]);
    var ready = d.cards.filter(function (c) { return c.ready; });
    if (ready.length) pins.push(["good", "✓", ready.length + " 張可合併：" + ready.slice(0, 3).map(label).join("、")]);
    (d.problems || []).slice(0, 2).forEach(function (p) { pins.push(["warn", "▲", p]); });
    if (!pins.length) pins.push(["good", "✓", "沒有需要注意的事"]);
    var worry = pins.filter(function (p) { return p[0] !== "good"; }).length;
    zones.notice.count.textContent = worry ? "要注意 " + worry + " 件" : "沒事";
    pins = pins.slice(0, 5);
    fill("notice", JSON.stringify(pins), function (b) {
      var col = el("div", "fillcol");
      pins.forEach(function (p) { col.appendChild(el("div", "pin " + p[0], null, el("b", "", p[1]), el("span", "", p[2]))); });
      b.appendChild(col);
      b.appendChild(el("div", "cap", "從白板現在的狀態自動列出，不是人寫的"));
    });
  }
  function member(color, state, title, text, off) {
    var m = el("div", "member" + (off ? " off" : ""), null, blob(color, state), el("span", "nm", title), el("span", "note", text));
    if (off) m.title = title + "：" + text;
    return m;
  }
  function drawDuty(d) {
    var rows = [];
    var pm = d.pm || { line: "", state: UNKNOWN };
    var st = PM_SAY[pm.state] ? pm.state : UNKNOWN;
    var here = st !== "away" && st !== UNKNOWN;
    rows.push([here ? "#f7785a" : "#b9aec0", st === "busy" ? "busy" : here ? "still" : "sleep", "PM " + (pm.line || ""), PM_SAY[st]]);
    ROUTES.forEach(function (r) {
      var dev = d.cards.filter(function (c) { return c.route === r[0] && c.column === "developing"; });
      var fix = d.cards.filter(function (c) { return c.route === r[0] && c.column === "repairing" && c.running; });
      var run = dev.filter(function (c) { return !!c.running; }).length + fix.length;
      var text = dev.length && fix.length ? "開發 " + dev.length + "・修復 " + fix.length
        : dev.length ? "開發中 " + dev.length + " 張" : fix.length ? "修復中 " + fix.length + " 張" : "休息中";
      var off = BoardCheck.serviceSay(BoardCheck.serviceOf(d, "dev", r[0]));
      rows.push([r[2], run ? "busy" : dev.length ? "still" : "sleep", r[1], off || text, !!off]);
    });
    REVIEWERS.forEach(function (r) {
      var mine = d.cards.filter(function (c) { return c.column === "reviewing" && (c.review_by || "").indexOf(r[0]) === 0; });
      var run = mine.filter(function (c) { return c.running || (c.wait || "").indexOf("審查進行中") >= 0; }).length;
      var off = BoardCheck.serviceSay(BoardCheck.serviceOf(d, "rev", r[0]));
      rows.push([r[2], run ? "busy" : mine.length ? "still" : "sleep", r[1],
        off || (run ? "審查中 " + run + " 份" : "桌上 " + mine.length + " 份"), !!off]);
    });
    var working = rows.filter(function (r) { return r[1] === "busy"; }).length;
    zones.duty.count.textContent = working ? working + " 位在忙" : "都沒在跑";
    fill("duty", JSON.stringify(rows), function (b) {
      var line = el("div", "duty");
      rows.forEach(function (r) { line.appendChild(member(r[0], r[1], r[2], r[3], r[4])); });
      b.appendChild(line);
    });
  }
  function render(d) {
    var days = d.stats && d.stats.days ? d.stats.days : [];
    drawWall(d, days); drawFrames(d, days); drawProg(d); drawStats(d, days); drawNotice(d); drawDuty(d);
  }

  // ---- full screen (the whole page, so the button stays in reach) -----------
  var full = document.getElementById("full");
  if (!document.fullscreenEnabled || !root.requestFullscreen) full.hidden = true;
  full.addEventListener("click", function () {
    if (document.fullscreenElement) document.exitFullscreen();
    else root.requestFullscreen().catch(function () { /* the browser refused: stay as is */ });
  });
  document.addEventListener("fullscreenchange", function () {
    full.textContent = document.fullscreenElement ? "✕ 離開全螢幕" : "⛶ 全螢幕";
  });

  // ---- polling ---------------------------------------------------------------
  var lastOk = Date.now();
  function applyResponse(meaning, d) {
    if (meaning === "unreachable") {
      if (Date.now() - lastOk > 20000) { pulse.classList.add("stale"); stamp.textContent = "連不到白板服務"; }
      return;
    }
    if (meaning === "rejected") {
      // Previous view stays as it was, but mark it stale and never update the time stamp.
      pulse.classList.add("stale");
      stamp.textContent = "白板資料格式不符";
      return;
    }
    if (meaning === "loading") {
      pulse.classList.remove("stale");
      stamp.textContent = "第一次讀取任務紀錄中…";
      return;
    }
    lastOk = Date.now();
    render(d);
    var age = Math.max(0, Date.now() / 1000 - d.now);
    var t = new Date(d.now * 1000);
    stamp.textContent = "更新 " + two(t.getHours()) + ":" + two(t.getMinutes()) + ":" + two(t.getSeconds()) +
      (age > 60 ? "（資料已 " + hours(age) + " 未更新）" : "");
    pulse.classList.toggle("stale", age > 60);
    pulse.classList.remove("tick"); void pulse.offsetWidth; pulse.classList.add("tick");
    problems.hidden = !d.problems.length;
    problems.textContent = d.problems.join("；");
  }
  function poll() {
    var frameEl = window.frameElement;
    var away = document.hidden || (frameEl && frameEl.hidden);
    fetch("board.json", { cache: "no-store" }).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }).then(function (d) {
      applyResponse(BoardCheck.outcome(d, false), d);
    }).catch(function () {
      applyResponse(BoardCheck.outcome(null, true), null);
    }).then(function () { setTimeout(poll, away ? POLL_MS * 4 : POLL_MS); });
  }
  build();
  BoardCheck.load().then(poll, function () {
    stamp.textContent = "讀不到欄位表，主頁暫不更新";
  });
})();
