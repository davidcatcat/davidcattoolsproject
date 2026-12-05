// llmtool office: the task board drawn as one open office (#3286). Read-only.
// It polls the same board.json as the board. Every figure, ticket and motion
// comes from that data: nothing moves unless the real state says so.
(function () {
  "use strict";
  var root = document.documentElement;
  if (window.self !== window.top) root.classList.add("embedded");
  var POLL_MS = 3000;
  var INK = "#3b2f3a";
  var ROUTES = [["claude", "Claude Dev", "#ff9a5a"], ["agy", "AGY", "#5aa9ff"],
    ["opencode", "OpenCode", "#5fcf9a"], ["gw-agent", "家用 LLM", "#a98bff"]];
  var OTHER = "#b9aec0";
  var ZONE = { issues: "inbox", queued: "pm", developing: "dev", testing: "test", reviewing: "review",
    repairing: "repair", merging: "ship", done: "done", blocked: "blocked" };
  var CAP = { inbox: 3, pm: 4, desk: 3, crew: 4, test: 8, reviewer: 6, loose: 4, repair: 3, ship: 4, blocked: 5 };
  var reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  // ---- helpers -----------------------------------------------------------
  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    for (var i = 3; i < arguments.length; i++) if (arguments[i]) node.appendChild(arguments[i]);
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
  function two(n) { return (n < 10 ? "0" : "") + n; }
  function shade(hex, f) {
    var out = "#";
    for (var i = 1; i < 7; i += 2) {
      var v = parseInt(hex.substr(i, 2), 16);
      v = Math.max(0, Math.min(255, Math.round(f <= 1 ? v * f : v + (255 - v) * (f - 1))));
      out += (v < 16 ? "0" : "") + v.toString(16);
    }
    return out;
  }
  function routeColor(route) {
    for (var i = 0; i < ROUTES.length; i++) if (ROUTES[i][0] === route) return ROUTES[i][2];
    return OTHER;
  }
  function reviewerColor(name) {
    if (name.indexOf("codex") === 0) return "#8b93a6";
    if (name.indexOf("claude") === 0) return "#ffc48a";
    if (name.indexOf("agy") === 0) return "#5aa9ff";
    return OTHER;
  }

  // ---- pixel sprites (drawn on a canvas: the page's CSP has no inline style) --
  function sprite(rows, pal, px, cls) {
    var w = 0, y, x;
    for (y = 0; y < rows.length; y++) w = Math.max(w, rows[y].length);
    var c = el("canvas", "spr" + (cls ? " " + cls : ""));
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
  function body(color) {
    return { b: color, h: shade(color, 1.55), s: shade(color, 0.82), e: INK, c: "#ff8fa3", w: "#ffffff", l: "#ffffff" };
  }
  var AWAKE = ["....oooo....", "..oobbbboo..", ".obhhbbbbbo.", ".obhbbbbbbo.", "obbbebbebbbo", "obbbebbebbbo",
    "obcbbbbbbcbo", "obbbbbbbbsso", ".obbbbbbsso.", "..oooooooo.."];
  var ASLEEP = AWAKE.slice(0, 4).concat(["obbbbbbbbbbo", "obbeebbeebbo"], AWAKE.slice(6));
  var ROBOT_ON = ["..oooooooo..", ".obbbbbbbbo.", ".obwbbbbwbo.", ".obwbbbbwbo.", ".obbbbbbbbo.", ".obbllllbbo.",
    ".obbbbbbbbo.", ".obssssssbo.", ".obbbbbbbbo.", "..oooooooo.."];
  var ROBOT_OFF = ROBOT_ON.slice(0, 2).concat([".obbbbbbbbo.", ".obeebbeebo."], ROBOT_ON.slice(4));
  var ART = {
    cup: [["..w.w...", ".w.w....", "oooooo..", "obbbbooo", "obbbbo.o", "obbbbooo", "obbbbo..", ".oooo..."], body("#c98f5a")],
    crate: [["oooooooo", "obbssbbo", "obbssbbo", "osssssso", "obbssbbo", "obbssbbo", "oooooooo"], body("#e2b072")],
    plant: [["..gg.g..", ".gGgggG.", "gggGgggg", ".gGgggG.", "..gggg..", "...tt...", ".oooooo.", ".oPPPPo.", "..oPPo..", "..oooo.."],
      { g: "#6fcf7f", G: "#3f9d57", t: "#8a5a3b", P: "#e58f5e" }],
    tall: [["...g....", "..gGg.g.", ".gGggGg.", "..gGgg..", ".ggGgGg.", "..gggg..", "...tt...", "...tt...", ".oooooo.", ".oPPPPo.", ".oPPPPo.", "..oooo.."],
      { g: "#7ad68c", G: "#3f9d57", t: "#8a5a3b", P: "#f0c6d0" }],
    shelf: [["oooooooooooo", "owwwwwwwwwwo", "orrbyygbbrro", "orrbyygbbrro", "owwwwwwwwwwo", "obbgrryyggbo", "obbgrryyggbo",
      "owwwwwwwwwwo", "oyyrbbggrryo", "oyyrbbggrryo", "owwwwwwwwwwo", "oooooooooooo"],
      { w: "#c9955e", r: "#ff8fa3", b: "#7fb7ff", y: "#ffd76b", g: "#8ddba0" }],
    books: [["oooooooooooo", "orrbyygbbrro", "orrbyygbbrro", "owwwwwwwwwwo", "obbgrryyggbo", "obbgrryyggbo", "oooooooooooo"],
      { w: "#c9955e", r: "#ff8fa3", b: "#7fb7ff", y: "#ffd76b", g: "#8ddba0" }],
    sofa: [["..oooooooooo..", ".oSSSSSSSSSSo.", "ooSSSSSSSSSSoo", "osooooooooooso", "osssssssssssso", "oooooooooooooo", ".oo........oo."],
      { s: "#ffb3c7", S: "#ffd0dc" }],
    cooler: [[".oooo.", "oBBBBo", "oBbBBo", "oBBBBo", "oooooo", "owwwwo", "owkwwo", "owwwwo", "owwwwo", "owwwwo", "oooooo", "o....o"],
      { B: "#8fd3ff", b: "#e3f5ff", w: "#ffffff", k: "#ff6b81" }],
    printer: [["..oooooo..", "..owwwwo..", "oooooooooo", "oggggggkgo", "oggggggggo", "oooooooooo", ".owwwwwwo.", ".oooooooo."],
      { g: "#cfd3dc", k: "#55d98a", w: "#ffffff" }],
    cabinet: [["ooooooo", "ogggggo", "oggdggo", "ooooooo", "ogggggo", "oggdggo", "ooooooo", "ogggggo", "oggdggo", "ooooooo"],
      { g: "#b9c4d6", d: "#6b7890" }],
    chair: [["oooo", "occo", "oooo", ".oo."], { c: "#b9aec0" }],
    lamp: [["..oooo..", ".oyyyyo.", "oyyyyyyo", "oooooooo", "...oo...", "...oo...", "...oo...", "..oooo.."], { y: "#ffe08a" }],
    table: [["oooooooooo", "owwwwwwwwo", "oooooooooo", ".o......o.", ".o......o."], { w: "#f1c98f" }],
    tray: [["o........o", "o........o", "owwwwwwwwo", "oooooooooo"], { w: "#f1c98f" }],
    truck: [["......oooooo..", "......owwwbbo.", "ooooooowwwbbbo", "occccccwwwwwwo", "occccccwwwwwwo", "oooooooooooooo", ".okko....okko.", "..oo......oo.."],
      { c: "#ffd76b", w: "#ffffff", b: "#8fd3ff", k: "#8b93a6" }],
    hammer: [[".ooooooo.", "obbbbbbbo", "obbssssso", ".ooohooo.", "...oho...", "...oho...", "...oho...", "...oho...", "...ooo..."],
      { b: "#cfd3dc", s: "#a4a9b6", h: "#c98f5a" }]
  };
  function art(name, px, cls) { return sprite(ART[name][0], ART[name][1], px || 4, cls); }
  function blob(color, state, px) {
    // state: "busy" (hops), "still" (awake, waiting) or "sleep"
    var wrap = el("div", "blob " + state);
    wrap.appendChild(sprite(state === "sleep" ? ASLEEP : AWAKE, body(color), px || 5));
    if (state === "sleep") wrap.appendChild(el("span", "zz", "Zz"));
    return wrap;
  }
  // A figure or machine that can be clicked: the key says whose facts to show.
  function ask(node, key) {
    node.setAttribute("data-info", key);
    node.title = "點一下看它在做什麼";
    return node;
  }
  function bubble(text, sub) {
    var b = el("div", "bubble", null, el("div", "say", text));
    if (sub) b.firstChild.appendChild(el("span", "sub", sub));
    b.appendChild(el("i", "tail"));
    return b;
  }
  function dot(color) { var d = el("i", "dot2"); d.style.background = color; return d; }
  function name(text, color, note) {
    var n = el("div", "who");
    if (color) n.appendChild(dot(color));
    n.appendChild(el("span", "", text));
    if (note) n.appendChild(el("span", "note", note));
    return n;
  }

  // ---- tickets -----------------------------------------------------------
  function label(c) {
    if (c.kind === "issue") return "#" + c.issue;
    if (c.pr) return "PR #" + c.pr;
    if (c.issue) return "#" + c.issue;
    return c.short || "UNKNOWN";
  }
  function ticket(c, extra) {
    var t = el("button", "tk" + (c.running ? " run" : "") + (extra ? " " + extra : ""));
    t.type = "button";
    t.setAttribute("data-id", c.id);
    var bar = el("i", "stripe");
    bar.style.background = c.kind === "issue" ? OTHER : routeColor(c.route);
    t.appendChild(bar);
    t.appendChild(el("span", "t", label(c)));
    if (c.column === "external") t.appendChild(el("span", "hold", "⏳"));
    else if (c.resend) t.appendChild(el("span", "hold again", "↻"));
    else if (c.stuck) t.appendChild(el("span", "late", "…"));
    if (c.repairs) t.appendChild(el("span", "n", "×" + c.repairs));
    t.title = c.title || "";
    return t;
  }
  function tickets(list, cap, extra) {
    var box = el("div", "tks");
    list.slice(0, cap).forEach(function (c) {
      box.appendChild(ticket(c, typeof extra === "function" ? extra(c) : extra));
    });
    if (list.length > cap) box.appendChild(el("span", "more", "還有 " + (list.length - cap) + " 張"));
    return box;
  }
  function sig(list) {
    return list.map(function (c) {
      return [c.id, label(c), c.route, c.repairs, c.stuck ? 1 : 0, c.running, c.verdict, c.ready ? 1 : 0, c.column,
        c.wait, c.review_by, c.quota ? 1 : 0, c.resend ? 1 : 0].join(",");
    }).join("|");
  }

  // ---- the room (built once) ---------------------------------------------
  var office = document.getElementById("office");
  var zones = {};
  var wall = {};
  var walk;
  function zone(key, title, color) {
    var count = el("span", "zcount", "0");
    var bodyEl = el("div", "zbody");
    var node = el("section", "zone z-" + key, null,
      el("div", "zhead", null, el("div", "sign", null, dot(color), el("b", "", title)), count), bodyEl);
    zones[key] = { el: node, count: count, body: bodyEl, sig: null };
    return node;
  }
  function deco(z, artName, where, px) { zones[z].el.appendChild(art(artName, px || 4, "deco " + where)); }
  function note(key, title) {
    var n = el("div", "nb nb-" + key);
    var num = el("b", "num", "0");
    var bodyEl = el("div", "nbody");
    n.appendChild(el("div", "ntitle", title, num));
    n.appendChild(bodyEl);
    wall[key] = { el: n, num: num, body: bodyEl, sig: null };
    return n;
  }
  function hostNote() {
    // This Mac: 1-minute load average and how full the home volume is.
    var load = el("b", "num", "—"), disk = el("b", "num", "—");
    var loadSub = el("span", "note"), diskSub = el("span", "note");
    wall.host = { load: load, loadSub: loadSub, disk: disk, diskSub: diskSub };
    return el("div", "nb nb-host", null, el("div", "ntitle", "Mac 負載", load, loadSub),
      el("div", "ntitle", "硬碟已用", disk, diskSub));
  }
  function level(node, word) { node.className = "num" + (word ? " " + word : ""); }
  function drawHost(h) {
    h = h || {};
    var known = typeof h.load === "number", cores = typeof h.cores === "number" && h.cores > 0 ? h.cores : null;
    wall.host.load.textContent = known ? h.load.toFixed(1) : "UNKNOWN";
    wall.host.loadSub.textContent = cores ? cores + " 核" : BoardCheck.shown(h.cores);
    level(wall.host.load, !known ? "dim" : cores && h.load > cores * 2 ? "" : cores && h.load > cores ? "warn" : "fine");
    known = typeof h.disk === "number";
    wall.host.disk.textContent = known ? h.disk + "%" : "UNKNOWN";
    wall.host.diskSub.textContent = typeof h.free_gb === "number" ? "剩 " + h.free_gb + " GB" : BoardCheck.shown(h.free_gb);
    level(wall.host.disk, !known ? "dim" : h.disk >= 90 ? "" : "fine");
  }

  // ---- one fixed canvas, scaled to the window ---------------------------------
  // The room is laid out once at DESIGN_W x DESIGN_H and the whole of it is
  // scaled to fit, so nothing inside ever reflows or overlaps on another screen.
  // Below MIN_SCALE it stops shrinking and the page scrolls instead.
  var DESIGN_W = 1560, DESIGN_H = 860, MIN_SCALE = 0.6, MAX_SCALE = 3;
  var scale = 1, stage = null, room = null;
  function fit() {
    if (!stage) return;
    var w = office.clientWidth - 28, h = office.clientHeight - 22;
    if (w <= 0 || h <= 0) return;
    scale = Math.max(MIN_SCALE, Math.min(MAX_SCALE, w / DESIGN_W, h / DESIGN_H));
    room.style.transform = "scale(" + scale + ")";
    stage.style.width = Math.floor(DESIGN_W * scale) + "px";
    stage.style.height = Math.floor(DESIGN_H * scale) + "px";
  }
  function mount(node) {
    room = node;
    stage = el("div", "stage", null, room);
    office.appendChild(stage);
    fit();
    window.addEventListener("resize", fit);
    if (window.ResizeObserver) new ResizeObserver(fit).observe(office);
  }
  function pane() { return el("div", "pane2", null, el("i", "c1"), el("i", "c2")); }
  function build() {
    var sum = el("div", "sum");
    wall.sum = sum;
    wall.clock = el("div", "clock", "--:--");
    var w = el("div", "wall", null, art("books", 5), sum, note("blocked", "阻塞公告板"), note("external", "等外部"),
      hostNote(), pane(), wall.clock, pane());
    var top = el("div", "row top", null, zone("inbox", "收件區", "#b9aec0"), zone("pm", "PM 派工台", "#f7785a"),
      zone("dev", "開發區", "#5aa9ff"), zone("rest", "休息區", "#5fcf9a"));
    walk = el("div", "walk", null, el("span", "", "走道：單子換區時從這裡走過去"));
    var bottom = el("div", "row bottom", null, zone("test", "測試機房", "#5bbfb5"), zone("review", "審查區", "#8a6bff"),
      zone("repair", "修復區", "#e8a12d"), zone("ship", "出貨口", "#55c27a"));
    mount(el("div", "room", null, w, el("div", "floor", null, top, walk, bottom)));
    deco("inbox", "plant", "br up"); deco("pm", "cabinet", "bl"); deco("dev", "printer", "tr");
    deco("rest", "cooler", "tr"); deco("rest", "tall", "br"); deco("review", "books", "tr", 4);
    deco("review", "lamp", "bl");
  }

  // ---- what the board says, sorted into the room ---------------------------
  function sortInto(d) {
    var m = { inbox: [], pm: [], dev: [], test: [], review: [], repair: [], ship: [], blocked: [], external: [],
      done: [], zoneOf: {}, ciRunning: {}, linuxRunning: {}, linuxCards: {}, ec2: 0 };
    d.cards.forEach(function (c) {
      var col = c.column === "external" ? c.stage : c.column;
      var z = ZONE[col] || "blocked";
      var linux = c.pr && c.ci && c.ci.linux;
      var waitingForReview = c.step === "DISPATCH_REVIEW" || c.step === "REVIEW_REDISPATCH";
      if (z === "review" && waitingForReview && (linux === "running" || linux === "waiting")) {
        m.linuxCards[c.id] = c;
        z = "test";
      } else {
        m[z].push(c);
      }
      m.zoneOf[c.id] = z;
      if (c.column === "external") m.external.push(c);
      if (c.running === "ec2") m.ec2++;
      if (c.ci && c.pr && z !== "done") {
        Object.keys(c.ci).forEach(function (k) { if (c.ci[k] === "running") m.ciRunning[c.pr] = 1; });
        if (linux === "running") m.linuxRunning[c.pr] = true;
      }
    });
    return m;
  }
  function byKey(list, key) {
    var out = {}, order = [];
    list.forEach(function (c) {
      var k = c[key] || "";
      if (!out[k]) { out[k] = []; order.push(k); }
      out[k].push(c);
    });
    return { map: out, order: order };
  }
  function anyRun(list) { return list.some(function (c) { return !!c.running; }); }

  // Where each Developer is: at its desk (one figure per ticket in 開發中), at
  // the repair bench (one figure per running repair of its work), or on the
  // sofa when it has neither.
  function developers(m) {
    var seen = ROUTES.map(function (r) { return r[0]; });
    m.dev.concat(m.repair).forEach(function (c) { if (c.route && seen.indexOf(c.route) < 0) seen.push(c.route); });
    return seen.map(function (route) {
      var dev = m.dev.filter(function (c) { return c.route === route; });
      var rep = m.repair.filter(function (c) { return c.route === route; });
      var title = route;
      ROUTES.forEach(function (r) { if (r[0] === route) title = r[1]; });
      var quota = dev.concat(rep).some(function (c) { return c.quota; });
      var fixing = rep.filter(function (c) { return !!c.running; });
      var at = dev.length ? "desk" : fixing.length ? "bench" : "sofa";
      return { route: route, title: title, color: routeColor(route), dev: dev, rep: rep, fixing: fixing, at: at, quota: quota,
        busy: at === "desk" ? anyRun(dev) : at === "bench" };
    });
  }

  // ---- zone bodies ---------------------------------------------------------
  function fill(z, signature, make) {
    var zn = zones[z] || wall[z];
    if (zn.sig === signature) return;
    zn.sig = signature;
    zn.body.textContent = "";
    make(zn.body);
  }
  function drawInbox(m, d) {
    zones.inbox.count.textContent = "待建任務 " + m.inbox.length;
    fill("inbox", sig(m.inbox.slice(0, CAP.inbox)) + "/" + m.inbox.length, function (b) {
      b.appendChild(el("div", "mid", null, art("shelf", 4), tickets(m.inbox, CAP.inbox)));
      b.appendChild(el("div", "cap", m.inbox.length ? "GitHub 上開著、還沒建任務的 Issue" : "沒有等建任務的 Issue"));
    });
  }
  // The PM figure follows the real PM: d.pm names the session that owns the
  // work and says whether its CLI is running (busy, idle, waiting, away).
  var PM_SAY = { busy: "工作中", idle: "待命中", waiting: "在等你回覆", running: "在線", away: "不在線", UNKNOWN: "狀態不明" };
  function drawPm(m, d) {
    var pm = d.pm || { line: "", state: "UNKNOWN" };
    var state = PM_SAY[pm.state] ? pm.state : "UNKNOWN";
    zones.pm.count.textContent = "待派工 " + m.pm.length;
    fill("pm", sig(m.pm) + "/" + pm.line + "/" + state, function (b) {
      var here = state !== "away" && state !== "UNKNOWN";
      var figure = ask(blob(here ? "#f7785a" : "#b9aec0", state === "busy" ? "busy" : here ? "still" : "sleep"), "pm");
      var who = el("div", "walker" + (state === "busy" && m.pm.length ? " on" : ""), null,
        bubble(PM_SAY[state], m.pm.length ? "派工籃有 " + m.pm.length + " 張" : "派工籃是空的"), figure);
      var desk = el("div", "desk wide", null, el("i", "scr pm" + (state === "busy" ? " on" : here ? "" : " off")), art("cup", 3));
      b.appendChild(el("div", "mid stack", null, who, desk,
        name("PM " + (pm.line || "UNKNOWN"), null, state === "waiting" ? "⚠" : "")));
      // the tray under the desk is the 派工籃: it says so, and says when it is empty
      b.appendChild(el("div", "trayrow" + (m.pm.length ? "" : " empty"), null,
        el("div", "traybox", null, art("tray", 4), el("span", "note", "派工籃")),
        m.pm.length ? tickets(m.pm, CAP.pm) : el("span", "note", "空的：沒有等派工的單子")));
    });
  }
  function drawDev(m, devs) {
    zones.dev.count.textContent = "開發中 " + m.dev.length;
    fill("dev", devs.map(function (v) { return v.route + ":" + v.at + ":" + v.fixing.length + ":" + sig(v.dev); }).join("/"), function (b) {
      var grid = el("div", "desks");
      devs.forEach(function (v) {
        var here = v.at === "desk";
        var scr = el("i", "scr" + (here && v.busy ? " on" : ""));
        if (here) scr.style.background = v.color;
        // one figure per ticket, standing right under its own ticket (Owner
        // 2026-12-04); it hops while its own run is going
        var shown = v.dev.slice(0, CAP.desk), running = v.dev.filter(function (c) { return !!c.running; }).length;
        var pairs = el("div", "pairs");
        shown.forEach(function (c) {
          pairs.appendChild(el("div", "pair", null, ticket(c),
            ask(blob(v.color, c.running ? "busy" : "still", shown.length > 2 ? 3 : 4), "work:" + c.id)));
        });
        if (v.dev.length > shown.length) pairs.appendChild(el("span", "more", "還有 " + (v.dev.length - shown.length) + " 張"));
        var say = !here ? (v.fixing.length ? "在修復區" : "休息中")
          : v.dev.length === 1 ? (running ? "開發中" : "等下一步")
            : running ? "開發中 " + running + "／" + v.dev.length : "等下一步 ×" + v.dev.length;
        var d = el("div", "seat", null, el("div", "desk", null, scr), here ? pairs : art("chair", 4),
          name(v.title, v.color), el("span", "note", say));
        grid.appendChild(d);
      });
      b.appendChild(grid);
    });
  }
  function drawRest(m, devs) {
    var idle = devs.filter(function (v) { return v.at === "sofa"; });
    zones.rest.count.textContent = "沒在跑 " + idle.length;
    fill("rest", idle.map(function (v) { return v.route + v.quota; }).join("/"), function (b) {
      var row = el("div", "sofas");
      for (var i = 0; i < idle.length; i += 2) {
        var seat = el("div", "onsofa");
        idle.slice(i, i + 2).forEach(function (v) {
          seat.appendChild(el("div", "sleeper", null, el("span", "nm", v.title + (v.quota ? "（等額度）" : "")), ask(blob(v.color, "sleep", 4), "rest:" + v.route)));
        });
        row.appendChild(el("div", "sofa", null, seat, art("sofa", 4)));
        if (i === 0) row.appendChild(el("div", "tea", null, el("span", "steam", "~"), art("cup", 4), art("table", 4)));
      }
      if (!idle.length) row.appendChild(el("div", "tea", null, art("sofa", 4), art("table", 4)));
      b.appendChild(row);
      b.appendChild(el("div", "cap ok", idle.length ? "沒有程序在跑的開發 AI" : "開發 AI 都在忙"));
    });
  }
  function drawTest(m) {
    var ci = Object.keys(m.ciRunning).length;
    var linuxCount = Object.keys(m.linuxRunning).length;
    var linux = Object.keys(m.linuxCards).map(function (id) { return m.linuxCards[id]; });
    var tests = m.test.concat(linux);
    var hold = tests.filter(function (c) { return c.column === "external"; }).length;
    var entrance = m.test.filter(function (c) { return !c.pr; });
    var ec2 = m.test.filter(function (c) { return c.pr; });
    var ec2Running = ec2.filter(function (c) { return c.running === "ec2"; });
    var ec2Queued = ec2.filter(function (c) { return c.running !== "ec2"; });
    var linuxRunning = linux.filter(function (c) { return c.ci.linux === "running"; });
    var linuxQueued = linux.filter(function (c) { return c.ci.linux === "waiting"; });
    zones.test.count.textContent = "測試中 " + (tests.length - hold) + (hold ? "＋⏳" + hold : "");
    fill("test", [sig(entrance), sig(ec2Running), sig(ec2Queued), sig(linuxRunning), sig(linuxQueued), m.ec2, ci, linuxCount].join("/"), function (b) {
      function machine(title, n, unit, key) {
        return ask(el("div", "machine" + (n ? " on" : ""), null,
          sprite(n ? ROBOT_ON : ROBOT_OFF, body(n ? "#5bbfb5" : "#a9b5b3"), 5), name(title), el("span", "note", n ? n + unit : "閒置")), key);
      }
      b.appendChild(el("div", "machines", null, machine("EC2", m.ec2, " 件在跑", "m:ec2"), machine("GitHub CI", ci, " 個 PR 在跑", "m:ci")));
      if (entrance.length) {
        b.appendChild(el("div", "test-entrance", null,
          el("span", "note", "待開 PR"), tickets(entrance, 2)));
      }
      b.appendChild(el("div", "test-belts", null,
        el("div", "test-lane test-ec2", null, el("div", "cap", "EC2 · " + ec2Running.length + " 在跑"),
          tickets(ec2Running.concat(ec2Queued), CAP.test / 2, function (c) {
            return c.running === "ec2" ? "test-active" : "";
          }), el("div", "belt" + (ec2Running.length ? " on" : ""))),
        el("div", "test-lane test-ci", null, el("div", "cap", "Linux CI · " + linuxCount + " 在跑"),
          tickets(linuxRunning.concat(linuxQueued), CAP.test / 2, function (c) {
            return c.ci.linux === "running" ? "ci-card test-active" : "ci-card";
          }), el("div", "belt" + (linuxCount ? " on" : "")))));
    });
  }
  function drawReview(m) {
    var hold = m.review.filter(function (c) { return c.column === "external"; }).length;
    zones.review.count.textContent = "審查中 " + (m.review.length - hold) + (hold ? "＋⏳" + hold : "");
    var groups = byKey(m.review, "review_by");
    var names = groups.order.filter(function (k) { return k; }).sort();
    if (names.indexOf("codex") < 0) names.unshift("codex");
    fill("review", sig(m.review), function (b) {
      var row = el("div", "reviewers");
      names.forEach(function (who) {
        var list = groups.map[who] || [];
        var now = list.filter(function (c) { return c.running || (c.wait || "").indexOf("審查進行中") >= 0; });
        var color = reviewerColor(who);
        var seat = el("div", "seat rv");
        if (now.length) seat.appendChild(bubble(label(now[0]), "審查進行中"));
        seat.appendChild(el("div", "desk wide", null, el("i", "paper" + (now.length ? " flip" : "")), el("i", "paper")));
        seat.appendChild(ask(blob(color, now.length ? "busy" : list.length ? "still" : "sleep"), "rev:" + who));
        seat.appendChild(name("審查員 " + who, color));
        seat.appendChild(tickets(list, CAP.reviewer));
        seat.appendChild(el("span", "note", "桌上 " + list.length + " 份"));
        row.appendChild(seat);
      });
      var loose = groups.map[""] || [];
      if (loose.length) row.appendChild(el("div", "seat loose", null, art("tray", 4), el("span", "note", "還沒有審查紀錄"), tickets(loose, CAP.loose)));
      b.appendChild(row);
    });
  }
  function drawRepair(m, devs) {
    var hold = m.repair.filter(function (c) { return c.column === "external"; }).length;
    zones.repair.count.textContent = "修復中 " + (m.repair.length - hold) + (hold ? "＋⏳" + hold : "");
    // Four repair desks (2x2), each with a small hammer. Every running repair
    // takes one desk: its Developer's figure, its ticket, and the hammer strikes.
    // The same Developer may also have other work at its own desk.
    var here = [];
    devs.forEach(function (v) { v.fixing.forEach(function (c) { here.push({ v: v, c: c }); }); });
    var waiting = m.repair.filter(function (c) { return !c.running; });
    fill("repair", sig(m.repair) + "/" + here.map(function (x) { return x.v.route; }).join(","), function (b) {
      var grid = el("div", "benches");
      for (var i = 0; i < CAP.crew; i++) {
        var x = here[i];
        var top = el("div", "tks");
        if (x) top.appendChild(ticket(x.c));
        grid.appendChild(el("div", "seat", null, top,
          el("div", "benchrow", null, el("div", "desk"),
            el("div", "tool" + (x ? " on" : ""), null, art("hammer", 3), el("span", "spark", "✦"))),
          x ? ask(blob(x.v.color, "busy", 3), "work:" + x.c.id) : art("chair", 3),
          x ? name(x.v.title, x.v.color) : el("span", "note", "空桌")));
      }
      b.appendChild(grid);
      var rest = el("div", "trayrow");
      if (here.length > CAP.crew) rest.appendChild(el("span", "more", "還有 " + (here.length - CAP.crew) + " 個在修"));
      if (waiting.length) { rest.appendChild(el("span", "note", "等修：")); rest.appendChild(tickets(waiting, CAP.repair)); }
      b.appendChild(rest);
      b.appendChild(el("div", "cap", !m.repair.length ? "沒有單子要修" : here.length ? "正在修 " + here.length + " 張" : "審查沒過，等下一步來修"));
    });
  }
  function drawShip(m, d) {
    var hold = m.ship.filter(function (c) { return c.column === "external"; }).length;
    zones.ship.count.textContent = "等合併 " + (m.ship.length - hold) + (hold ? "＋⏳" + hold : "");
    fill("ship", sig(m.ship) + "/" + d.counts.done + "/" + d.done_hours, function (b) {
      var list = el("div", "shiplist");
      m.ship.slice(0, CAP.ship).forEach(function (c) {
        list.appendChild(el("div", "shiprow", null, ticket(c), c.ready ? el("span", "stamp", "PASS") : null,
          el("span", "note", c.ready ? "可合併" : (c.wait || c.step_text || ""))));
      });
      if (m.ship.length > CAP.ship) list.appendChild(el("span", "more", "還有 " + (m.ship.length - CAP.ship) + " 張"));
      b.appendChild(list);
      b.appendChild(el("div", "dock", null, art("crate", 4, "load"), art("truck", 5, "truck")));
      b.appendChild(el("div", "shipped", d.done_hours + " 小時內出貨 ", el("b", "", d.counts.done), el("span", "", " 件")));
    });
  }
  function drawWall(m, d) {
    var c = d.counts;
    var text = "今日白板　待建 " + c.issues + "・待派工 " + c.queued + "・開發 " + c.developing + "・測試 " + c.testing +
      "\n審查 " + c.reviewing + "・修復 " + c.repairing + "・等合併 " + c.merging + "・" + d.done_hours + " 小時完成 " + c.done;
    if (wall.sum.textContent !== text) wall.sum.textContent = text;
    var now = new Date();
    wall.clock.textContent = two(now.getHours()) + ":" + two(now.getMinutes());
    root.classList.toggle("night", now.getHours() < 6 || now.getHours() >= 18);
    // Owner 2026-12-04: a decision waiting for the Owner is pinned here too, first.
    var asksKnown = !BoardCheck.unavailable(d.asks);
    var asks = asksKnown ? d.asks : [];
    wall.blocked.num.textContent = asksKnown ? m.blocked.length + asks.length : BoardCheck.shown(d.asks);
    wall.blocked.el.classList.toggle("clear", asksKnown && !m.blocked.length && !asks.length);
    var worst = m.blocked.slice().sort(function (a, b) { return (b.waiting_seconds || 0) - (a.waiting_seconds || 0); });
    var askSig = asksKnown
      ? asks.map(function (a) { return [a.ref, a.title, a.text].join(","); }).join("|")
      : "UNKNOWN";
    fill("blocked", askSig + "/" + sig(worst), function (b) {
      if (!asksKnown) {
        b.appendChild(el("span", "note", "★ 等你決定的事：" + BoardCheck.shown(d.asks) + "（讀不到）"));
      }
      if (asksKnown && asks.length) {
        var pins = el("div", "tks");
        asks.slice().reverse().forEach(function (a) {
          var pin = el("span", "tk hot ask", null, el("span", "t", "★ 等你決定 " + a.ref));
          ask(pin, "owner:" + a.ref).title = "點一下看要你決定什麼";
          pins.appendChild(pin);
        });
        b.appendChild(pins);
      }
      if (!worst.length) {
        if (asksKnown && !asks.length) b.appendChild(el("span", "note ok", "✓ 沒有卡住的工作"));
        return;
      }
      var box = tickets(worst, CAP.blocked, "hot");
      if (box.firstChild) box.firstChild.classList.add("worst");
      b.appendChild(box);
    });
    wall.external.num.textContent = m.external.length;
    wall.external.el.classList.toggle("clear", !m.external.length);
    var kinds = { CI: 0, EC2: 0, "額度": 0, "其他": 0 };
    m.external.forEach(function (x) {
      var w = x.wait || "";
      kinds[w.indexOf("CI") >= 0 ? "CI" : w.indexOf("EC2") >= 0 ? "EC2" : w.indexOf("額度") >= 0 ? "額度" : "其他"]++;
    });
    var parts = Object.keys(kinds).filter(function (k) { return kinds[k]; }).map(function (k) { return k + " " + kinds[k]; });
    fill("external", parts.join("・"), function (b) {
      b.appendChild(el("span", "note", parts.length ? parts.join("・") + "（單子上有 ⏳）" : "會自己往下走的等待：沒有"));
    });
    drawHost(d.host);
  }

  // ---- motion that follows a real change ----------------------------------
  var prev = null;         // id -> {zone, verdict}
  var flights = 0;
  function rects() {
    var out = {};
    Array.prototype.forEach.call(office.querySelectorAll(".tk[data-id]"), function (t) {
      var r = t.getBoundingClientRect();
      if (r.width) out[t.getAttribute("data-id")] = r;
    });
    return out;
  }
  function anchor(z) {
    if (z === "done") return office.querySelector(".truck");
    var zn = zones[z] || wall[z];
    return zn ? (zn.count || zn.num) : null;
  }
  function find(id) { return office.querySelector('.tk[data-id="' + id + '"]'); }
  function flash(node, cls, ms) {
    if (!node) return;
    node.classList.remove(cls); void node.offsetWidth; node.classList.add(cls);
    setTimeout(function () { node.classList.remove(cls); }, ms);
  }
  function fly(from, target, c, then, options) {
    if (!from || !target || reduce || flights >= 6 || !target.animate) { if (then) then(); return; }
    var to = target.getBoundingClientRect();
    if (!to.width) { if (then) then(); return; }
    var ghost = ticket(c, "ghost");
    var labelNode = ghost.querySelector(".t");
    var publishedFrom = options && options.publishedFrom;
    var duration = publishedFrom ? 2000 : 2500;
    var labelTimer;
    if (publishedFrom) {
      labelNode.textContent = publishedFrom;
      labelTimer = setTimeout(function () { labelNode.textContent = label(c); }, duration / 2);
    }
    ghost.style.left = from.left + "px"; ghost.style.top = from.top + "px";
    ghost.style.transformOrigin = "0 0";
    var zoom = " scale(" + scale + ")";   // the flying copy is as large as the tickets in the scaled room
    document.body.appendChild(ghost);
    var isTicket = target.classList.contains("tk");
    if (isTicket) target.classList.add("landing");
    var lane = walk.getBoundingClientRect();
    var wy = lane.top + 2 - from.top, dx = to.left - from.left, dy = to.top - from.top;
    flights++;
    var start = { transform: "translate(0,0)" + zoom };
    var end = { transform: "translate(" + dx + "px," + dy + "px)" + zoom };
    var anim = ghost.animate(options && options.direct ? [start, end] : [
      start,
      { transform: "translate(0," + wy + "px)" + zoom, offset: 0.22 },
      { transform: "translate(" + dx + "px," + wy + "px)" + zoom, offset: 0.78 },
      end
    ], { duration: duration, easing: "steps(30, end)" });
    var landed = false;
    function land() {
      if (landed) return;
      landed = true;
      clearTimeout(labelTimer);
      flights--;
      ghost.remove();
      target.classList.remove("landing");
      if (then) then();
    }
    anim.onfinish = anim.oncancel = land;
    setTimeout(land, duration + 800);   // a paused animation must never leave a ticket hidden
  }
  function motion(m, d, before) {
    var now = {};
    d.cards.forEach(function (c) {
      var zone = m.zoneOf[c.id];
      now[c.id] = { zone: zone, waitingForPR: zone === "test" && !c.pr, linux: !!m.linuxCards[c.id], label: label(c),
        verdict: c.verdict, blocked: c.column === "blocked" };
    });
    var old = prev;
    prev = now;
    var frame = window.frameElement;
    if (!old || document.hidden || (frame && frame.hidden)) return;
    d.cards.forEach(function (c) {
      var was = old[c.id], is = now[c.id];
      if (!was) return;
      var node = find(c.id);
      if (was.zone !== is.zone) {
        var from = before[c.id] || (anchor(was.zone) ? anchor(was.zone).getBoundingClientRect() : null);
        if (is.zone === "done") {
          fly(from, anchor("done"), c, function () {
            flash(office.querySelector(".dock"), "go", 3600);
            flash(office.querySelector(".shipped b"), "bump", 900);
          });
        } else {
          fly(from, node || anchor(is.zone), c, function () {
            var landed = find(c.id);
            if (is.blocked) flash(wall.blocked.el, "alarm", 1800);
            else if (is.zone === "repair") flash(landed, "fx-fail", 1500);
            else if (is.zone === "ship") flash(landed, "fx-pass", 1500);
          });
        }
      } else if ((was.waitingForPR && c.pr) || was.linux !== is.linux) {
        fly(before[c.id], node, c, null, { direct: true, publishedFrom: was.waitingForPR ? was.label : "" });
      } else if (was.verdict !== is.verdict && is.verdict) {
        flash(node, is.verdict === "PASS" ? "fx-pass" : "fx-fail", 1500);
      }
    });
  }

  // ---- one ticket's facts ---------------------------------------------------
  var tip = document.getElementById("tip");
  var data = null;
  var ZNAME = { inbox: "收件區（待建任務）", pm: "PM 派工台（待派工）", dev: "開發區", test: "測試機房", review: "審查區",
    repair: "修復區", ship: "出貨口（等待合併）", blocked: "阻塞公告板", done: "已出貨" };
  function showTip(node) {
    var id = node.getAttribute("data-id"), c = null;
    if (data) data.cards.forEach(function (x) { if (x.id === id) c = x; });
    if (!c) return;
    tip.textContent = "";
    tip.appendChild(el("b", "", label(c) + (c.issue && c.pr ? "（Issue #" + c.issue + "）" : "")));
    tip.appendChild(el("p", "", c.title || ""));
    function row(k, v) { tip.appendChild(el("div", "kv", null, el("span", "", k), el("span", "", v))); }
    var col = c.column === "external" ? c.stage : c.column;
    var inLinuxLane = node.classList.contains("ci-card");
    row("位置", (inLinuxLane ? ZNAME.test : ZNAME[ZONE[col] || "blocked"]) + (c.column === "external" ? "・等外部" : ""));
    row("現在", c.wait || c.step_text || "UNKNOWN");
    if (inLinuxLane) row("Linux CI", c.ci.linux === "running" ? "執行中" : "等待中");
    if (c.kind !== "issue") {
      row("在此區", (c.since_known ? "" : "約 ") + dur(c.column_seconds) + (c.stuck ? "（超過 30 分鐘）" : ""));
      row("開發 AI", (c.route || "UNKNOWN") + (c.model ? "・" + c.model : ""));
      row("審查", (c.review_version ? "v" + c.review_version + "・" + (c.review_by || "UNKNOWN") + " " : "") + (c.verdict || "尚無"));
      row("修復次數", String(c.repairs || 0));
      row("執行中", c.running || "未觀察到");
    }
    tip.appendChild(el("div", "hint", "完整紀錄在「任務白板」頁點同一張卡"));
    place(node);
  }
  function place(node) {
    tip.hidden = false;
    var r = node.getBoundingClientRect(), w = tip.offsetWidth, h = tip.offsetHeight;
    tip.style.left = Math.max(8, Math.min(window.innerWidth - w - 8, r.left)) + "px";
    tip.style.top = (r.bottom + h + 12 > window.innerHeight ? Math.max(8, r.top - h - 6) : r.bottom + 6) + "px";
  }

  // ---- what one figure or machine is doing (read from the newest data) ------
  var CI_NAME = { linux: "Linux", mac: "Mac", docs: "Docs", all: "CI" };
  var RUN_SAY = { developer: "開發程序在跑", drive: "drive 在跑", ec2: "EC2 測試在跑" };
  function doing(c) { return c.wait || c.step_text || "UNKNOWN"; }
  function line(c) { return label(c) + "　" + doing(c); }
  function routeTitle(route) {
    for (var i = 0; i < ROUTES.length; i++) if (ROUTES[i][0] === route) return ROUTES[i][1];
    return route || "UNKNOWN";
  }
  function showInfo(node) {
    if (!data) return;
    var key = node.getAttribute("data-info"), cut = key.indexOf(":");
    var kind = cut < 0 ? key : key.slice(0, cut), arg = cut < 0 ? "" : key.slice(cut + 1);
    var m = sortInto(data);
    tip.textContent = "";
    function head(text, sub) { tip.appendChild(el("b", "", text)); if (sub) tip.appendChild(el("p", "", sub)); }
    function row(k, v) { tip.appendChild(el("div", "kv", null, el("span", "", k), el("span", "", v))); }
    function many(k, list, none) {
      if (!list.length) { row(k, none); return; }
      list.slice(0, 6).forEach(function (text, i) { row(i ? "" : k + " " + list.length, text); });
      if (list.length > 6) row("", "還有 " + (list.length - 6) + " 張");
    }
    if (kind === "owner") {
      var q = null;
      (BoardCheck.unavailable(data.asks) ? [] : data.asks).forEach(function (x) { if (x.ref === arg) q = x; });
      if (!q) return;
      head("★ 等你決定　GitHub " + q.ref, q.title || "");
      row("問的事", q.text || "UNKNOWN");
      row("已等", dur(Math.max(0, data.now - q.since)));
      row("怎麼回", "在 PM 對話回覆，PM 會代為記錄");
      if (q.ungated) row("注意", "這則提問未經提問閘門");
    } else if (kind === "work") {
      var c = null;
      data.cards.forEach(function (x) { if (x.id === arg) c = x; });
      if (!c) return;
      head(routeTitle(c.route) + (c.model && c.model !== "UNKNOWN" ? "・" + c.model : ""), "正在做 " + label(c) + "：" + (c.title || ""));
      row("現在", doing(c));
      row("程序", c.running ? (RUN_SAY[c.running] || c.running) : "沒有觀察到程序在跑");
      row("在此區", (c.since_known ? "" : "約 ") + dur(c.column_seconds) + (c.stuck ? "（超過 30 分鐘）" : ""));
      row("修復次數", String(c.repairs || 0));
    } else if (kind === "rest") {
      var mine = data.cards.filter(function (x) { return x.kind !== "issue" && x.route === arg && x.column !== "done"; });
      var quota = mine.some(function (x) { return x.quota; });
      head(routeTitle(arg), quota ? "等額度恢復，沒有程序在跑" : "休息中：沒有開發或修復的程序在跑");
      many("它的單子", mine.map(line), "目前沒有進行中的單子");
    } else if (kind === "pm") {
      var pm = data.pm || { line: "", state: "UNKNOWN" };
      var state = PM_SAY[pm.state] ? pm.state : "UNKNOWN";
      head("PM " + (pm.line || "UNKNOWN"), PM_SAY[state]);
      row("派工籃", m.pm.length ? m.pm.length + " 張等派工" : "空的");
      row("阻塞", m.blocked.length ? m.blocked.length + " 張要處理" : "沒有");
      many("等派工", m.pm.map(line), "沒有");
    } else if (kind === "rev") {
      var list = m.review.filter(function (x) { return (x.review_by || "") === arg; });
      var now = list.filter(function (x) { return x.running || (x.wait || "").indexOf("審查進行中") >= 0; });
      head("審查員 " + arg, now.length ? "正在審 " + now.map(label).join("、") : list.length ? "桌上有單子，沒有審查在跑" : "桌上沒有單子");
      many("桌上", list.map(line), "沒有");
    } else if (kind === "m" && arg === "ec2") {
      var run = m.test.filter(function (x) { return x.running === "ec2"; });
      var again = m.test.filter(function (x) { return x.resend; });
      var queue = m.test.filter(function (x) { return x.step === "RUN_REMOTE_TEST" && x.running !== "ec2" && !x.resend; });
      head("EC2 測試機", run.length ? "正在跑 " + run.length + " 件" : "閒置：沒有測試在跑");
      many("正在跑", run.map(function (x) { return label(x) + "　" + (x.title || ""); }), "沒有");
      many("等 EC2", queue.map(line), "沒有");
      many("等重送", again.map(line), "沒有");
    } else if (kind === "m" && arg === "ci") {
      var rows = [];
      data.cards.forEach(function (x) {
        if (!x.ci || !x.pr || x.column === "done") return;
        var names = Object.keys(x.ci).filter(function (k) { return x.ci[k] === "running"; }).map(function (k) { return CI_NAME[k] || k; });
        if (names.length) rows.push("PR #" + x.pr + "　" + names.join("、") + " 執行中");
      });
      head("GitHub CI", rows.length ? rows.length + " 個 PR 的檢查在跑" : "閒置：沒有檢查在跑");
      many("正在跑", rows, "沒有");
    } else return;
    tip.appendChild(el("div", "hint", "資料來自白板；白板沒有的不會顯示"));
    place(node);
  }
  document.addEventListener("click", function (e) {
    var node = e.target.closest ? e.target.closest(".tk[data-id]") : null;
    var who = !node && e.target.closest ? e.target.closest("[data-info]") : null;
    if (node && !node.classList.contains("ghost")) showTip(node);
    else if (who) showInfo(who);
    else tip.hidden = true;
  });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") tip.hidden = true; });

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
  var pulse = document.getElementById("pulse");
  var stamp = document.getElementById("stamp");
  var problems = document.getElementById("problems");
  var lastOk = 0;
  function render(d) {
    var before = prev ? rects() : {};
    var m = sortInto(d);
    var devs = developers(m);
    drawWall(m, d); drawInbox(m, d); drawPm(m, d); drawDev(m, devs); drawRest(m, devs);
    drawTest(m); drawReview(m); drawRepair(m, devs); drawShip(m, d);
    motion(m, d, before);
  }
  function poll() {
    var frame = window.frameElement;
    var away = document.hidden || (frame && frame.hidden);
    fetch("board.json", { cache: "no-store" }).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }).then(function (d) {
      // Every response, including the first, must match board_fields.json;
      // on rejection the previous view stays as it was.
      if (BoardCheck.check(d).length) return;
      if (d.loading) { stamp.textContent = "第一次讀取任務紀錄中…"; return; }
      data = d;
      lastOk = Date.now();
      render(d);
      var age = Math.max(0, Date.now() / 1000 - d.now);
      var t = new Date(d.now * 1000);
      stamp.textContent = "更新 " + two(t.getHours()) + ":" + two(t.getMinutes()) + ":" + two(t.getSeconds()) +
        (age > 30 ? "（資料已 " + dur(age) + " 未更新）" : "");
      pulse.classList.toggle("stale", age > 30);
      pulse.classList.remove("tick"); void pulse.offsetWidth; pulse.classList.add("tick");
      problems.hidden = !d.problems.length;
      problems.textContent = d.problems.join("；");
    }).catch(function () {
      if (Date.now() - lastOk > 15000) { pulse.classList.add("stale"); stamp.textContent = "連不到白板服務"; }
    }).then(function () { setTimeout(poll, away ? POLL_MS * 4 : POLL_MS); });
  }
  build();
  BoardCheck.load().then(poll, function () {
    stamp.textContent = "讀不到欄位表，辦公室暫不更新";
  });
})();
