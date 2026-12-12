// llmtool office: the task board drawn as a three-floor building (#3286, #3617).
// Read-only. It polls the same board.json as the board. Every figure, ticket
// and motion comes from that data: nothing moves unless the real state says so.
// A ticket that changes room walks to its room's door, rides the floor's belt
// and, across floors, the lift; it never crosses from one room into another.
(function () {
  "use strict";
  var root = document.documentElement;
  if (window.self !== window.top) root.classList.add("embedded");
  var POLL_MS = 3000;
  var INK = "#3b2f3a";
  var ROUTES = [["claude", "Claude Dev", "#ff9a5a"], ["agy", "AGY", "#5aa9ff"],
    ["opencode", "OpenCode", "#5fcf9a"], ["gw-agent", "家用 LLM", "#a98bff"],
    ["codex", "Codex Dev", "#8b93a6"]];
  var OTHER = "#b9aec0";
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
  function routeIndex(route) {
    for (var i = 0; i < ROUTES.length; i++) if (ROUTES[i][0] === route) return i;
    return -1;
  }
  function routeColor(route) { var i = routeIndex(route); return i < 0 ? OTHER : ROUTES[i][2]; }
  function routeTitle(route) { var i = routeIndex(route); return i < 0 ? (route || "UNKNOWN") : ROUTES[i][1]; }

  // ---- pixel sprites (drawn on a canvas: the page's CSP has no inline style) --
  var P = window.Pixel;
  var shade = P.shade, sprite = P.sprite, body = P.body, ROBOT = P.ROBOT, ART = P.ART;

  // ---- the building: fixed geometry on a 1440 x 924 canvas -------------------
  // The roof floor (RF) carries what the old wall carried: today's numbers, the
  // 阻塞公告板, this Mac's load and disk, and the clock. Below it are the three
  // floors of the design (#3617), each with one belt along its bottom.
  var OY = 104, DESIGN_W = 1440, DESIGN_H = 820 + OY;
  var FLOORS = {
    4: { top: 0, h: OY - 10, wall: "#eadfd2", name: "RF", sub: "公告", belt: 64 },
    3: { top: OY, h: 250, wall: "#f3e3cf", name: "3F", sub: "企劃層", belt: 222 + OY },
    2: { top: 260 + OY, h: 260, wall: "#e3eef3", name: "2F", sub: "生產層", belt: 490 + OY },
    1: { top: 530 + OY, h: 282, wall: "#efe6f3", name: "1F", sub: "品管層", belt: 782 + OY }
  };
  var LEVELS = [1, 2, 3, 4];
  var CAR_Y = { 4: 2, 3: 118 + OY, 2: 384 + OY, 1: 668 + OY };
  // qa = queue area [dx, dy, w, h, columnWidth, openHeight] inside the room; no furniture is drawn there.
  // openHeight: how tall the opened fold panel may be where the strip under a low area is free.
  var R = {
    board: { f: 4, x: 470, y: 6, w: 540, h: 50, t: "阻塞公告板", bg: "#ffd9d9", tag: "#d64545", qa: [150, 6, 380, 38, 95], cap: "" },
    inbox: { f: 3, x: 160, y: 12, w: 200, h: 200, t: "收件區", bg: "#e3d3b3", tag: "#c08a2b", qa: [10, 38, 180, 76, 88], cap: "GitHub 開著、還沒建任務的 Issue" },
    pm: { f: 3, x: 370, y: 12, w: 290, h: 200, t: "PM 派工台", bg: "#ffc48c", tag: "#f2643c", qa: [110, 40, 172, 98, 86], cap: "已建任務、等派工的單" },
    consult: { f: 3, x: 670, y: 12, w: 300, h: 200, t: "會診室", bg: "#b7c3ff", tag: "#5b61d6", qa: [160, 44, 132, 96, 132], cap: "已拆單的主單，等子單結束" },
    advisor: { f: 3, x: 980, y: 12, w: 230, h: 200, t: "顧問室", bg: "#8fdcc9", tag: "#2a9d8f", qa: [84, 40, 140, 40, 70], cap: "獨立開發線開著的 PR（owner/ 分支）" },
    owner: { f: 3, x: 1220, y: 12, w: 212, h: 200, t: "Owner 信箱", bg: "#ff9f9f", tag: "#e0466e", qa: [82, 54, 124, 100, 124], stack: true, cap: "★ 等你決定（PM 對話回覆）✉ 通知" },
    dev: { f: 2, x: 160, y: 272, w: 540, h: 206, t: "開發區", bg: "#a6d6ff", tag: "#2f8fe0", qa: [10, 172, 520, 18, 104, 28], cap: "" },
    rest: { f: 2, x: 710, y: 272, w: 278, h: 206, t: "休息區", bg: "#cfee9c", tag: "#2f9e58", cap: "沒有程序在跑的開發 AI" },
    test: { f: 2, x: 998, y: 272, w: 300, h: 206, t: "測試機房", bg: "#c5cede", tag: "#169e8e", qa: [10, 156, 282, 20, 94, 30], cap: "EC2 測試和 GitHub CI" },
    ext: { f: 2, x: 1308, y: 272, w: 124, h: 206, t: "等外部", bg: "#d8d0c8", tag: "#7a7a7a", qa: [10, 40, 104, 100, 104], cap: "等 CI・EC2・額度" },
    review: { f: 1, x: 160, y: 542, w: 300, h: 228, t: "審查區", bg: "#d2b5ff", tag: "#8a55e0", qa: [10, 162, 240, 40, 120], cap: "正式審查" },
    repair: { f: 1, x: 470, y: 542, w: 380, h: 228, t: "修復區", bg: "#ffe066", tag: "#d9920f", qa: [10, 174, 360, 36, 120], cap: "審查沒過，原作者來修" },
    clinic: { f: 1, x: 860, y: 542, w: 340, h: 228, t: "Debug 診所", bg: "#f7a6e3", tag: "#c0369b", qa: [10, 168, 320, 38, 106], cap: "AI Debug 開著、結果還沒記錄的單" },
    ship: { f: 1, x: 1210, y: 542, w: 222, h: 228, t: "出貨口", bg: "#9be3a0", tag: "#3c9a3c", qa: [10, 40, 200, 76, 100], cap: "審查 PASS，等合併上車" }
  };
  Object.keys(R).forEach(function (k) { var r = R[k]; if (r.f !== 4) r.y += OY; r.door = r.x + 16; r.key = k; });
  var TRUCK_DOCK = [R.ship.x + 78, R.ship.y + 160];
  function floorOfY(y) { return y < OY - 2 ? 4 : y < 255 + OY ? 3 : y < 525 + OY ? 2 : 1; }
  // Where a point is: a room, a lift lobby, the lift car, or (null) the belt and door columns between them.
  function regionOf(x, y) {
    if (x < 80) return { id: "car", door: 100 };
    var f = floorOfY(y);
    if (x < 150) return y < FLOORS[f].belt - 4 ? { id: "lobby" + f, door: 100 } : null;
    for (var k in R) {
      var r = R[k];
      if (x >= r.x && x <= r.x + r.w && y >= r.y && y <= r.y + r.h - 4) return { id: k, door: r.door };
    }
    return null;
  }
  // The way from where a ticket is to a target on the same floor. Inside one
  // room it is straight; anything else goes out by a door, along the belt, and
  // in by a door. The start is the ticket's real position, never an old target.
  function pathTo(x, y, tx, ty) {
    var cur = regionOf(x + 4, y + 4), dest = regionOf(tx + 4, ty + 4);
    if (cur && dest && cur.id === dest.id) return [[tx, ty]];
    var B = FLOORS[floorOfY(ty)].belt, path = [];
    if (cur) path.push([cur.door, y], [cur.door, B]);
    else path.push([x, B]);
    var dx = dest ? dest.door : tx;
    path.push([dx, B], [dx, ty], [tx, ty]);
    return path;
  }

  var office = document.getElementById("office");
  var bldg = el("div", "v-bldg");
  function put(node, x, y) { node.style.left = x + "px"; node.style.top = y + "px"; bldg.appendChild(node); return node; }
  function box(cls, x, y, w, h) { var d = put(el("div", cls), x, y); d.style.width = w + "px"; d.style.height = h + "px"; return d; }
  function dec(name, x, y, px) { var d = el("div", "v-dec"); d.appendChild(sprite(ART[name][0], ART[name][1], px || 4)); return put(d, x, y); }
  function lab(text, x, y) { return put(el("div", "v-lab", text), x, y); }
  function place(node, x, y) {
    var v = "translate(" + Math.round(x) + "px," + Math.round(y) + "px)";
    if (node._t !== v) { node.style.transform = v; node._t = v; }
  }
  // A figure or machine that can be clicked: the key says whose facts to show.
  function ask(node, key) { node.setAttribute("data-info", key); return node; }

  var belts = {}, lamps = {}, car, ibelt, truck, puff, shipBig, wall = {}, MACH, REV, DESKS = [], pmFig, pmLab, DOCS = [], advFig;
  // Owner 2026-12-12: desks and repair benches belong to no AI. An AI that is
  // working takes a free desk (or bench) and keeps it while it works there.
  var SEATS = { desk: [], bench: [] };
  // where each AI sits in the rest room (left edge from the room's left): sofa, sofa, armchair
  var REST_SEATS = [8, 48, 102, 142, 204];
  var BEDS = [[R.clinic.x + 18, R.clinic.y + 118], [R.clinic.x + 184, R.clinic.y + 118]];
  var winN = 0;
  function win(room, dx, w) {
    var r = R[room], d = box("v-win", r.x + r.w - dx, r.y + 6, w, 30);
    d.style.setProperty("--w", (w + 10) + "px");
    ["v-sk m", "v-sk d", "v-sk e", "v-sk n", "v-stars", "v-orb"].forEach(function (c) { d.appendChild(el("div", c)); });
    for (var i = 0; i < 2; i++) {
      var c = el("div", "v-cloud"), t = 16 + ((winN * 7 + i * 11) % 13);
      c.style.top = (6 + i * 11 + (winN % 3) * 2) + "px";
      c.style.setProperty("--dur", t + "s"); c.style.setProperty("--dl", (-((winN * 5 + i * 9) % t)) + "s");
      d.appendChild(c);
    }
    d.appendChild(el("div", "v-glare")); d.appendChild(el("div", "v-mull")); winN++;
  }
  // Owner 2026-12-06: the notices can be cleared from the page. The server
  // saves only the time; until its next data arrives the page hides them itself.
  // The cut is the newest notice this page is showing, never the click time:
  // a notice raised after the last poll has not been seen and must stay.
  var clearBtn = null, noticeCut = 0, noticeShown = 0;
  function clearNotices() {
    var upto = noticeShown;
    if (!(upto > 0)) return;
    clearBtn.disabled = true; clearBtn.textContent = "清掉中…";
    fetch("notices-clear?upto=" + encodeURIComponent(upto.toFixed(6)), { method: "POST", cache: "no-store" }).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      noticeCut = upto;
      clearBtn.hidden = true;
    }).catch(function () {
      clearBtn.textContent = "這裡清不了";
    }).then(function () {
      setTimeout(function () { clearBtn.disabled = false; clearBtn.textContent = "清掉通知"; }, 4000);
    });
  }
  function build() {
    LEVELS.forEach(function (k) {
      var f = FLOORS[k];
      var fl = el("div", "v-floor"); fl.style.top = f.top + "px"; fl.style.height = f.h + "px"; fl.style.backgroundColor = f.wall; bldg.appendChild(fl);
      var lb = el("div", "v-lobby"); lb.style.top = f.top + "px"; lb.style.height = f.h + "px";
      var door = el("div", "v-door"); door.style.top = (CAR_Y[k] - f.top) + "px"; door.style.height = "92px"; lb.appendChild(door);
      var lamp = el("div", "v-lamp"); lamp.style.top = Math.max(2, CAR_Y[k] - f.top - 14) + "px"; lb.appendChild(lamp); lamps[k] = lamp;
      bldg.appendChild(lb);
      var fn = el("div", "v-flabel", f.name); fn.style.top = f.top + "px"; fn.appendChild(el("small", "", f.sub)); bldg.appendChild(fn);
      belts[k] = box("v-belt", 80, f.belt - 3, 1356, 22);
    });
    var shaft = el("div", "v-shaft"); shaft.style.height = (DESIGN_H - 8) + "px"; bldg.appendChild(shaft);
    car = el("div", "v-car", null, el("div", "v-carlbl", "電梯")); bldg.appendChild(car);
    Object.keys(R).forEach(function (k) {
      var r = R[k], d = el("div", "v-room" + (r.empty ? " nodata" : "") + (r.stack ? " stack" : ""));
      d.style.left = r.x + "px"; d.style.top = r.y + "px"; d.style.width = r.w + "px"; d.style.height = r.h + "px"; d.style.backgroundColor = r.bg;
      var sq = el("i"); sq.style.background = r.tag;
      r.cnt = el("span", "v-cnt", r.empty ? "還沒有資料" : "0");
      d.appendChild(el("div", "v-head", null, ask(el("span", "v-tag", null, sq, document.createTextNode(r.t)), "room:" + k), r.cnt));
      if (r.cap) d.appendChild(el("div", "v-cap", r.cap));
      if (k === "owner") {
        clearBtn = el("button", "v-clear", "清掉通知"); clearBtn.type = "button"; clearBtn.hidden = true;
        clearBtn.addEventListener("click", clearNotices);
        d.appendChild(clearBtn);
      }
      r.el = d; bldg.appendChild(d);
      box("v-hatch", r.door - 4, r.y + r.h - 6, 26, 12);
    });
    // the roof: today's numbers, this Mac, the clock
    wall.sum = box("v-wb", 160, 8, 300, 46);
    wall.host = box("v-wb", 1020, 8, 250, 46);
    wall.clock = box("v-wb v-time", 1280, 8, 150, 46);
    // windows and furniture (kept out of every queue area)
    win("pm", 76, 64); win("consult", 96, 84); win("advisor", 62, 52); win("dev", 100, 88); win("dev", 196, 88);
    win("rest", 70, 60); win("review", 80, 68); win("repair", 74, 62); win("clinic", 74, 64); win("ship", 60, 50);
    dec("shelf", R.inbox.x + 14, R.inbox.y + 120, 4); dec("plant", R.inbox.x + 150, R.inbox.y + 136, 4);
    dec("desk", R.pm.x + 8, R.pm.y + 100, 4); dec("tall", R.pm.x + 252, R.pm.y + 144, 3);
    var rug = box("v-rug", R.consult.x + 14, R.consult.y + 92, 120, 60); rug.style.background = "#9fadf5";
    dec("table", R.consult.x + 26, R.consult.y + 96, 6); dec("tall", R.consult.x + 140, R.consult.y + 134, 3);
    dec("mailbox", R.owner.x + 16, R.owner.y + 50, 5); dec("cabinet", R.owner.x + 24, R.owner.y + 116, 4);
    dec("desk", R.advisor.x + 20, R.advisor.y + 110, 4); dec("shelf", R.advisor.x + 150, R.advisor.y + 90, 4);
    dec("lamp", R.advisor.x + 104, R.advisor.y + 100, 4); dec("tall", R.advisor.x + 196, R.advisor.y + 150, 3);
    // One desk and one bench per AI, so every AI that works finds a free one;
    // past four AIs the desks close up and the benches go three to a row.
    var deskStep = Math.min(126, Math.floor(500 / ROUTES.length));
    var benchCols = ROUTES.length > 4 ? 3 : 2, benchStep = benchCols === 3 ? 120 : 180;
    ROUTES.forEach(function (r, i) {
      DESKS.push({ route: r[0], title: r[1], color: r[2], ri: i, step: deskStep, bstep: benchStep,
        desk: null, bench: null, brow: 0, workers: [] });
      var desk = { x: R.dev.x + 26 + i * deskStep, route: null };
      dec("desk", desk.x - 6, R.dev.y + 112, 4); dec("monitor", desk.x + 46, R.dev.y + 92, 3);
      desk.lab = lab("", desk.x + 30, R.dev.y + 152); desk.lab.style.visibility = "hidden";
      SEATS.desk.push(desk);
      var bench = { x: R.repair.x + 24 + (i % benchCols) * benchStep, row: Math.floor(i / benchCols) * 64, route: null };
      dec("bench", bench.x - 4, R.repair.y + 76 + bench.row, 4);
      bench.lab = lab("", bench.x + 24, R.repair.y + 94 + bench.row); bench.lab.style.visibility = "hidden";
      SEATS.bench.push(bench);
    });
    dec("tall", R.dev.x + 506, R.dev.y + 118, 3);
    // Owner 2026-12-12: one seat per AI. Two sofas and an armchair in a row,
    // the drinks and the rug below.
    dec("sofa", R.rest.x + 8, R.rest.y + 70, 6); dec("sofa", R.rest.x + 102, R.rest.y + 70, 6);
    dec("armchair", R.rest.x + 200, R.rest.y + 70, 6);
    dec("cooler", R.rest.x + 14, R.rest.y + 130, 3); dec("coffee", R.rest.x + 46, R.rest.y + 152, 4);
    dec("plant", R.rest.x + 240, R.rest.y + 138, 4); dec("books", R.rest.x + 196, R.rest.y + 162, 3);
    var rrug = box("v-rug", R.rest.x + 90, R.rest.y + 136, 110, 44); rrug.style.background = "#b4dc7c";
    dec("rack", R.test.x + 262, R.test.y + 40, 4);
    dec("sign", R.ext.x + 76, R.ext.y + 150, 4); dec("bench2", R.ext.x + 10, R.ext.y + 160, 4);
    dec("lamp", R.review.x + 262, R.review.y + 118, 4); dec("stamp", R.review.x + 136, R.review.y + 100, 3);
    dec("toolbox", R.repair.x + 150, R.repair.y + 40, 4);
    dec("medbox", R.clinic.x + 142, R.clinic.y + 52, 4);
    BEDS.forEach(function (b) { dec("bed", b[0], b[1], 5); });
    dec("boxes", R.ship.x + 158, R.ship.y + 124, 4);
    truck = el("div", "v-truck", null, el("div", "v-load"), sprite(ART.truck[0], ART.truck[1], 5));
    put(truck, R.ship.x + 70, R.ship.y + 166);
    puff = put(el("div", "v-puff", "合併 ✓"), R.ship.x + 80, R.ship.y + 146);
    shipBig = put(el("div", "v-big"), R.ship.x + 12, R.ship.y + 126);
    // test machines: they work only while board.json shows a run
    MACH = [{ key: "ec2", name: "EC2", c: "#8fd3ff", info: "m:ec2" }, { key: "linux", name: "Linux CI", c: "#c9f0a0", info: "m:ci" },
      { key: "mac", name: "Mac CI", c: "#e2d4ff", info: "m:ci" }];
    MACH.forEach(function (m, i) {
      m.pos = [R.test.x + 16 + i * 84, R.test.y + 36];
      var rb = el("button", "v-robot"); rb.type = "button"; rb.setAttribute("aria-label", m.name);
      rb.appendChild(sprite(ROBOT, body(m.c), 4)); rb.appendChild(el("div", "v-scr"));
      rb.appendChild(el("div", "v-led")); rb.appendChild(el("span", "v-gear", "⚙"));
      m.node = put(ask(rb, m.info), m.pos[0], m.pos[1]);
      m.lab = lab(m.name, m.pos[0] + 28, m.pos[1] + 58);
    });
    ibelt = box("v-ibelt", R.test.x + 10, R.test.y + 138, R.test.w - 28, 10);
    REV = [{ key: "codex", color: "#9aa3b5", x: 30 }, { key: "claude", color: "#c7b6ff", x: 172 }];
    REV.forEach(function (r) {
      r.pos = [R.review.x + r.x, R.review.y];
      dec("desk", r.pos[0] - 10, R.review.y + 108, 4); lab("審查員 " + r.key, r.pos[0] + 26, R.review.y + 146);
      r.fig = figure(r.color, "審查員 " + r.key); ask(r.fig, "rev:" + r.key); place(r.fig, r.pos[0], R.review.y + 66);
    });
    // the Debug doctors, one a bed: a nurse hat and a magnifier; busy only while that bed's Debug is open
    BEDS.forEach(function (b) {
      var fig = figure("#ffffff", "Debug 醫生", true); ask(fig, "dbg"); place(fig, b[0] + 4, R.clinic.y + 54);
      DOCS.push({ fig: fig, lab: lab("Debug 醫生", b[0] + 28, R.clinic.y + 97) });
    });
    advFig = figure("#58c7b3", "顧問（獨立開發線）"); ask(advFig, "adv"); place(advFig, R.advisor.x + 22, R.advisor.y + 64);
    lab("顧問", R.advisor.x + 46, R.advisor.y + 134);
    pmFig = figure("#f7a07a", "PM"); ask(pmFig, "pm"); place(pmFig, R.pm.x + 26, R.pm.y + 54);
    pmLab = lab("PM", R.pm.x + 50, R.pm.y + 124);
    stage = el("div", "stage", null, bldg);
    office.appendChild(stage);
    fit();
    window.addEventListener("resize", fit);
    if (window.ResizeObserver) new ResizeObserver(fit).observe(office);
  }

  // ---- one fixed canvas, scaled to the window ---------------------------------
  // "fit" shows the whole building; "big" keeps it readable on a narrow screen
  // and the page scrolls sideways instead.
  var stage = null, zoom = "fit", scale = 1;
  function fit() {
    if (!stage) return;
    var w = office.clientWidth - 28, h = office.clientHeight - 22;
    if (w <= 0 || h <= 0) return;
    var whole = Math.min(3, w / DESIGN_W, h / DESIGN_H);
    scale = zoom === "fit" ? whole : Math.max(whole, 0.7);
    bldg.style.transform = "scale(" + scale + ")";
    stage.style.width = Math.ceil(DESIGN_W * scale) + "px";
    stage.style.height = Math.ceil(DESIGN_H * scale) + "px";
  }
  var zoomBtn = document.getElementById("zoom");
  if (zoomBtn) zoomBtn.addEventListener("click", function () {
    zoom = zoom === "fit" ? "big" : "fit";
    zoomBtn.textContent = zoom === "fit" ? "🔍 放大" : "🏢 整棟";
    office.classList.toggle("zoomed", zoom !== "fit");
    fit();
  });

  // ---- figures: a 16 x 13 blob, one face layer per expression, a blink layer --
  var BODY16 = P.BODY16, FACES = P.FACES, BLINK16 = P.BLINK16, faceRows = P.faceRows;
  var HAT = ["....oooooooo....", "...owwwkkwwwo...", "...owwkkkkwwo...", "...owwwkkwwwo...", "...oooooooooo..."];
  function figure(color, name, hat) {
    var pal = body(color);
    var f = el("button", "v-fig"), bd = el("div", "v-bd");
    f.type = "button"; f.setAttribute("aria-label", name); f.setAttribute("data-face", "normal");
    bd.appendChild(sprite(BODY16, pal, 3));
    Object.keys(FACES).forEach(function (k) { bd.appendChild(sprite(faceRows(FACES[k]), pal, 3, "v-fc f-" + k)); });
    var bk = sprite(faceRows(BLINK16), pal, 3, "v-bk");
    bk.style.animationDelay = (-Math.random() * 4.5).toFixed(2) + "s"; bd.appendChild(bk);
    bd.style.animationDelay = (-Math.random() * 2).toFixed(2) + "s";
    if (hat) { bd.appendChild(sprite(HAT, pal, 3, "v-hat")); f.appendChild(el("span", "v-lens", "🔍")); }
    f.appendChild(el("i", "v-shadow")); f.appendChild(bd);
    f.appendChild(el("span", "v-fx work", "✦")); f.appendChild(el("span", "v-fx zz", "z"));
    bldg.appendChild(f);
    return f;
  }
  function flash(f, face, ms) { f._flash = { face: face, until: Date.now() + (ms || 1800) }; }
  function setFace(f, face) {
    var fl = f._flash, v = fl && fl.until > Date.now() ? fl.face : face;
    if (f.getAttribute("data-face") !== v) f.setAttribute("data-face", v);
  }
  function setMood(f, busy, sleep, face) {
    f.classList.toggle("busy", !!busy); f.classList.toggle("sleep", !!sleep); setFace(f, face);
  }
  // Developers change place by magic: a sparkle puff where they leave, a pop where they land.
  function sparkle(x, y, color, kind) {
    if (reduce || document.hidden) return;
    var fx = el("div", "v-magic " + kind); fx.setAttribute("aria-hidden", "true");
    fx.style.setProperty("--c", color);
    for (var i = 0; i < 8; i++) {
      var st = el("i", "", i % 2 ? "✦" : "✧"), a = i / 8 * Math.PI * 2;
      st.style.setProperty("--dx", Math.round(Math.cos(a) * 30) + "px");
      st.style.setProperty("--dy", Math.round(Math.sin(a) * 26) + "px");
      fx.appendChild(st);
    }
    fx.appendChild(el("b"));
    put(fx, x + 24, y + 20);
    setTimeout(function () { fx.remove(); }, 900);
  }
  function popIn(w, x, y) {
    place(w.fig, x, y);
    sparkle(x, y, w.color, "in");
    w.fig.classList.remove("poofout"); void w.fig.offsetWidth; w.fig.classList.add("poofin"); flash(w.fig, "wow", 700);
    w.t2 = setTimeout(function () { w.fig.classList.remove("poofin"); }, 520);
  }
  function moveFig(w, x, y) {
    if (!w.init) { w.x = x; w.y = y; w.init = true; place(w.fig, x, y); return; }
    if (w.x === x && w.y === y) return;
    clearTimeout(w.t1); clearTimeout(w.t2);
    var ox = w.x, oy = w.y;
    w.x = x; w.y = y;
    if (reduce || document.hidden) { w.fig.classList.remove("poofout", "poofin"); place(w.fig, x, y); return; }
    sparkle(ox, oy, w.color, "out");
    w.fig.classList.remove("poofin"); w.fig.classList.add("poofout");
    w.t1 = setTimeout(function () { popIn(w, x, y); }, 380);
  }
  function vanish(w) {
    clearTimeout(w.t1); clearTimeout(w.t2);
    if (reduce || document.hidden || !w.init) { w.fig.remove(); return; }
    sparkle(w.x, w.y, w.color, "out");
    w.fig.classList.remove("poofin"); w.fig.classList.add("poofout");
    setTimeout(function () { w.fig.remove(); }, 420);
  }

  // ---- what the board says, sorted into the rooms --------------------------
  var COLROOM = { issues: "inbox", queued: "pm", developing: "dev", testing: "test", reviewing: "review",
    repairing: "repair", merging: "ship" };
  // Work that is not a board card: a split ROOT, an Owner notice, a PR of the independent line.
  var XMARK = { consult: "✂ ", notice: "✉ ", advisor: "" };
  var XCOLOR = { consult: "#5b61d6", notice: "#e0466e", advisor: "#2a9d8f" };
  function stripeOf(c) {
    return c.ask ? "#d64545" : c.x ? XCOLOR[c.x.room] || OTHER : c.kind === "issue" ? OTHER : routeColor(c.route);
  }
  function label(c) {
    if (c.ask) return "★ " + c.ask.ref;
    if (c.x) return (XMARK[c.x.room] || "") + c.x.ref;
    if (c.kind === "issue") return "#" + c.issue;
    if (c.pr) return "PR #" + c.pr;
    if (c.issue) return "#" + c.issue;
    return c.short || "UNKNOWN";
  }
  // Give each working AI a desk (or bench): the one it already holds, else the
  // first free one. The seat's sign shows who sits there; a free seat has none.
  function seat(kind, working) {
    var list = SEATS[kind];
    list.forEach(function (s) {
      var i = routeIndex(s.route);
      if (i < 0 || !working(i)) s.route = null;
    });
    DESKS.forEach(function (dk, i) {
      var held = null;
      list.forEach(function (s) { if (s.route === dk.route) held = s; });
      if (!held && working(i)) {
        held = list.filter(function (s) { return s.route === null; })[0] || null;
        if (held) held.route = dk.route;
      }
      if (kind === "desk") dk.desk = held ? held.x : null;
      else { dk.bench = held ? held.x : null; dk.brow = held ? held.row : 0; }
    });
    list.forEach(function (s) {
      var i = routeIndex(s.route);
      s.lab.textContent = i < 0 ? "" : ROUTES[i][1];
      s.lab.style.visibility = i < 0 ? "hidden" : "visible";
    });
  }
  function reviewing(c) { return !!c.running || (c.wait || "").indexOf("審查進行中") >= 0; }
  // Every card gets a room; the ones a figure or a machine is working on also
  // get a fixed spot next to it. The rest wait in the room's queue area.
  function sortInto(d) {
    var m = { rooms: {}, at: {}, spot: {}, blocked: [], external: [], ec2: 0, ciRunning: {}, linuxRunning: 0, macRunning: 0,
      devs: DESKS.map(function () { return { dev: [], fix: [] }; }), rev: {}, asksKnown: !BoardCheck.unavailable(d.asks),
      consult: d.consult || [],
      notices: (d.notices || []).filter(function (x) { return !(x.since <= noticeCut); }), advisorKnown: !BoardCheck.unavailable(d.advisor),
      advisor: (d.advisor || []).filter(function (x) { return x.state === "OPEN"; }),
      shipped: (d.advisor || []).filter(function (x) { return x.state !== "OPEN"; }) };
    Object.keys(R).forEach(function (k) { m.rooms[k] = []; });
    d.cards.forEach(function (c) {
      var room;
      if (c.column === "done") room = "truck";
      else if (c.column === "external") { room = "ext"; m.external.push(c); }
      else if (c.column === "blocked") { room = c.step === "WAITING_OWNER" ? "owner" : "board"; m.blocked.push(c); }
      else room = COLROOM[c.column] || "board";
      // An AI Debug that is open on this work: the ticket lies in the clinic until its result is recorded.
      if (c.debug_now && room !== "truck") room = "clinic";
      var linux = c.pr && c.ci && c.ci.linux;
      // A PR that only waits for its review while Linux CI runs is still in the test room;
      // one whose review runs is at its reviewer's desk.
      if (room === "review" && !((c.wait || "").indexOf("審查進行中") >= 0) && (c.step === "DISPATCH_REVIEW" || c.step === "REVIEW_REDISPATCH") && (linux === "running" || linux === "waiting")) {
        room = "test"; c._linux = linux;
      } else c._linux = "";
      m.at[c.id] = room;
      if (room !== "truck") m.rooms[room].push(c);
      if (c.running === "ec2") m.ec2++;
      if (c.ci && c.pr && c.column !== "done") {
        Object.keys(c.ci).forEach(function (k) { if (c.ci[k] === "running") m.ciRunning[c.pr] = 1; });
        if (c.ci.linux === "running") m.linuxRunning++;
        if (c.ci.mac === "running") m.macRunning++;
      }
    });
    // spots: developers' desks (three tickets a desk), repair benches (two), reviewers, machines
    m.rooms.dev.forEach(function (c) { var i = routeIndex(c.route); if (i >= 0 && m.devs[i].dev.length < 3) m.devs[i].dev.push(c); });
    m.rooms.repair.forEach(function (c) { var i = routeIndex(c.route); if (i >= 0 && c.running && m.devs[i].fix.length < 2) m.devs[i].fix.push(c); });
    seat("desk", function (i) { return m.devs[i].dev.length > 0; });
    seat("bench", function (i) { return m.devs[i].fix.length > 0; });
    DESKS.forEach(function (dk, i) {
      var v = m.devs[i], n = v.dev.length, k = v.fix.length;
      v.dev.forEach(function (c, j) {
        var gap = Math.min(38, Math.floor((dk.step - 24) / 3));
        var fx = n > 1 ? dk.desk + j * gap - 10 : dk.desk;
        c._fig = [fx, R.dev.y + 72];
        m.spot[c.id] = n > 1 ? [fx - 2, R.dev.y + (j === 1 ? 37 : 53), Math.min(j === 1 ? 96 : 72, dk.step - 8)]
          : [dk.desk - 4, R.dev.y + 132, Math.min(118, dk.step - 8)];
      });
      v.fix.forEach(function (c, j) {
        var fx = k > 1 ? dk.bench + j * 38 - 6 : dk.bench;
        c._fig = [fx, R.repair.y + 32 + dk.brow];
        m.spot[c.id] = k > 1 ? [dk.bench + 74, R.repair.y + 30 + dk.brow + j * 16, Math.min(100, dk.bstep - 78)]
          : [dk.bench + 56, R.repair.y + 44 + dk.brow, Math.min(118, dk.bstep - 60)];
      });
    });
    REV.forEach(function (r) { m.rev[r.key] = { list: [], now: [] }; });
    m.rooms.review.forEach(function (c) {
      var who = c.review_by || "", seat = null;
      REV.forEach(function (r) { if (who.indexOf(r.key) === 0) seat = r; });
      if (!seat) return;
      var v = m.rev[seat.key];
      v.list.push(c);
      if (reviewing(c)) { if (!v.now.length) m.spot[c.id] = [seat.pos[0] - 6, R.review.y + 44, 130]; v.now.push(c); }
    });
    m.rooms.clinic.slice(0, BEDS.length).forEach(function (c, i) { m.spot[c.id] = [BEDS[i][0] + 2, BEDS[i][1] + 2, 130]; });
    var onMach = { ec2: 0, linux: 0 };
    m.rooms.test.forEach(function (c) {
      var k = c.running === "ec2" ? "ec2" : c._linux === "running" ? "linux" : "";
      if (!k || onMach[k] >= 2) return;
      var mach = MACH[k === "ec2" ? 0 : 1];
      m.spot[c.id] = [mach.pos[0] - 4, R.test.y + 110 + onMach[k] * 16, 84];
      onMach[k]++;
    });
    return m;
  }

  // ---- tickets ---------------------------------------------------------------
  var tickets = {}, order = [], first = true;
  var CH = { fix: "#3b2f3a", dbg: "#5b3fa8", ok: "#2f9e58", ext: "#8c7f86", late: "#d9831a" };
  var GEAR_SAY = { ec2: "EC2 測試中", linux: "Linux CI 執行中", mac: "Mac CI 執行中" };
  function newTicket(id) {
    var t = { id: id, c: null, node: el("button", first || reduce ? "v-tk" : "v-tk fade"), x: 0, y: 0, tx: 0, ty: 0, path: [], goal: null, key: "", fresh: true,
      mode: "", slot: 0, since: 0, hidden: false, maxW: 150, arrived: true, shipped: false, room: "" };
    t.node.type = "button";
    t.node.setAttribute("data-id", id);
    bldg.appendChild(t.node);
    requestAnimationFrame(function () { requestAnimationFrame(function () { t.node.classList.remove("fade"); }); });
    return t;
  }
  function drawTicket(t) {
    var c = t.c, n = t.node, mini = t.mode === "ride" || t.key.indexOf("lobby") === 0;
    // Which machines test this ticket now: EC2 (its ssh runs) and the CI checks running on its PR head.
    var gears = c.x || c.ask || c.column === "done" ? [] : [c.running === "ec2" ? "ec2" : "",
      c.ci && c.ci.linux === "running" ? "linux" : "", c.ci && c.ci.mac === "running" ? "mac" : ""].filter(Boolean);
    var key = [label(c), mini, c.route, c.repairs, c.debugs, c.column, c.resend, c.stuck, c.ready, c.running, t.maxW, c.rca, c.debug_now, gears.join("+")].join("|");
    if (n._k === key) return;
    n._k = key; n.textContent = "";
    var bar = el("span", "v-stripe");
    bar.style.background = stripeOf(c);
    n.appendChild(bar);
    n.appendChild(el("span", "v-n", mini && !c.ask && !c.x ? "#" + (c.pr || c.issue || c.short) : label(c)));
    function chip(text, color) { var s = el("span", "v-c", text); s.style.background = color; n.appendChild(s); }
    if (!mini && !c.x) {
      if (c.repairs) chip("修" + c.repairs, CH.fix);
      if (c.debugs) chip("D" + c.debugs + (c.rca ? "✓" : ""), CH.dbg);
      if (c.ready) chip("PASS", CH.ok);
      if (c.column === "external") chip("⏳", CH.ext);
      else if (c.resend) chip("↻", CH.late);
      else if (c.stuck) chip("…", CH.late);
    }
    gears.forEach(function (g) {
      var box = el("span", "v-gearc " + g, null, el("i", "", "⚙"));
      box.title = GEAR_SAY[g];
      n.appendChild(box);
    });
    n.classList.toggle("ask", !!c.ask);
    // The running bar is for a Developer, repair or drive process; a test shows its gear instead.
    n.classList.toggle("run", !!c.running && c.running !== "ec2");
    n.style.maxWidth = (t.maxW || 150) + "px";
    n.setAttribute("aria-label", label(c) + " " + (c.title || ""));
  }
  // queue areas: a fixed grid; past eight tickets (or a full area) the last cell folds the rest
  var folds = {}, openFold = {};
  function foldFor(key, x, y) {
    var f = folds[key];
    if (!f) {
      f = folds[key] = { btn: el("button", "v-fold"), panel: null };
      f.btn.type = "button";
      f.btn.addEventListener("click", function (e) { e.stopPropagation(); openFold[key] = !openFold[key]; layout(); });
      bldg.appendChild(f.btn);
    }
    place(f.btn, x, y); f.btn.hidden = false;
    return f;
  }
  function layoutQueue(key, list, ax, ay, aw, ah, colW, openH) {
    var cols = Math.max(1, Math.floor(aw / colW)), rows = Math.max(1, Math.floor((ah + 2) / 19)), slots = cols * rows;
    var cap = Math.min(slots, 8), fold = list.length > cap, show = fold ? cap - 1 : list.length;
    var open = fold && !!openFold[key];
    list.forEach(function (t, i) {
      var j = Math.min(i, show);
      t.tx = ax + (j % cols) * colW; t.ty = ay + Math.floor(j / cols) * 19; t.key = key; t.maxW = colW - 6;
      // an open panel lists the whole queue, so no ticket is left half covered under it
      t.hidden = open || i >= show;
    });
    var f = folds[key];
    if (!fold) { if (f) { f.btn.hidden = true; if (f.panel) f.panel.hidden = true; } openFold[key] = false; return; }
    var fx = ax + (show % cols) * colW, fy = ay + Math.floor(show / cols) * 19;
    var fo = foldFor(key, open ? ax + 3 : fx, open ? ay + 3 : fy), more = list.length - show;
    fo.btn.textContent = open ? "▲ 摺回" : "▤ +" + more;
    fo.btn.classList.toggle("open", open);
    fo.btn.setAttribute("aria-expanded", open ? "true" : "false");
    fo.btn.setAttribute("aria-label", open ? "摺回" : "還有 " + more + " 張，點一下攤開");
    if (!open) { if (fo.panel) fo.panel.hidden = true; return; }
    if (!fo.panel) { fo.panel = el("div", "v-qpanel"); bldg.appendChild(fo.panel); }
    var p = fo.panel; p.hidden = false;
    // the panel takes the queue area itself: never furniture, a wall or the lift
    p.style.left = ax + "px"; p.style.top = ay + "px";
    p.style.width = aw + "px"; p.style.height = Math.max(ah, openH || 0) + "px";
    var sigk = list.map(function (t) { return t.id + label(t.c); }).join(",");
    if (p._k !== sigk) {
      p._k = sigk; p.textContent = "";
      p.appendChild(el("span", "v-qgap"));   // the fold button sits here
      list.forEach(function (t) {
        var b = el("button", "", label(t.c)); b.type = "button"; b.setAttribute("data-id", t.id);
        b.style.borderLeftColor = stripeOf(t.c);
        p.appendChild(b);
      });
    }
  }
  // the lift: one car, four tickets a ride, first come first served
  var lift = { floor: 1, y: CAR_Y[1], shown: CAR_Y[1], target: null, riders: [], doors: 0 };
  var waiting = { 1: [], 2: [], 3: [], 4: [] };
  var model = null, clock = 0;
  function floorOf(t) { return t.room === "truck" ? 1 : R[t.room].f; }
  function targets() {
    var wait = { 1: [], 2: [], 3: [], 4: [] }, lists = {};
    Object.keys(R).forEach(function (k) { if (R[k].qa) lists[k] = []; });
    order.forEach(function (t) {
      if (t.shipped || t.mode === "ride") return;
      var df = floorOf(t), cf = t.fresh ? df : floorOfY(t.y + 4);
      if (cf !== df) { if (!t.since) t.since = ++clock; wait[cf].push(t); return; }
      t.since = 0;
      var s = t.room === "truck" ? [TRUCK_DOCK[0], TRUCK_DOCK[1], 150] : model.spot[t.id];
      if (s) { t.tx = s[0]; t.ty = s[1]; t.maxW = s[2]; t.key = t.room; t.hidden = false; }
      else if (lists[t.room]) lists[t.room].push(t);
      else { t.tx = R[t.room].x + 12; t.ty = R[t.room].y + 40; t.maxW = 150; t.key = t.room; t.hidden = false; }
    });
    LEVELS.forEach(function (f) {
      wait[f].sort(function (a, b) { return a.since - b.since; });
      layoutQueue("lobby" + f, wait[f], 84, FLOORS[f].top + (f === 4 ? 6 : 44), 64, f === 4 ? 38 : 57, 64);
      wait[f].forEach(function (t) { t.maxW = 62; });
    });
    lift.riders.forEach(function (t, i) { t.key = "car"; t.slot = i; t.hidden = false; });
    Object.keys(lists).forEach(function (k) { var r = R[k], q = r.qa; layoutQueue(k, lists[k], r.x + q[0], r.y + q[1], q[2], q[3], q[4], q[5]); });
    waiting = wait;
  }
  function plan(t) {
    if (t.mode === "ride" || t.shipped) { t.path = []; t.goal = null; return; }
    if (t.fresh) { t.fresh = false; t.x = t.tx; t.y = t.ty; t.path = []; t.goal = [t.tx, t.ty]; t.arrived = true; return; }
    if (t.goal && t.goal[0] === t.tx && t.goal[1] === t.ty) return;
    t.goal = [t.tx, t.ty];
    t.path = pathTo(t.x, t.y, t.tx, t.ty);
    t.arrived = false;
  }
  function layout() {
    if (!model) return;
    targets();
    order.forEach(function (t) {
      plan(t);
      if (t.shipped) return;
      drawTicket(t);
      t.node.classList.toggle("mini", t.mode === "ride" || t.key.indexOf("lobby") === 0);
      t.node.classList.toggle("hid", !!t.hidden && !t.path.length);
    });
  }
  // With motion off (or after the tab was away) everything is put where it belongs at once.
  function snap() {
    lift.riders = []; lift.target = null; lift.doors = 0;
    order.forEach(function (t) { if (!t.shipped) { t.mode = ""; t.fresh = true; if (t.room === "truck") ship(t, true); } });
    layout();
    order.forEach(function (t) { if (!t.shipped) place(t.node, t.x, t.y); });
  }
  function elevator() {
    var c = lift;
    if (c.doors > 0) { c.doors--; return; }
    if (c.target === null) {
      var changed = false;
      c.riders = c.riders.filter(function (t) {
        if (floorOf(t) !== c.floor) return true;
        t.mode = ""; t.goal = null; changed = true;
        return false;
      });
      var w = waiting[c.floor];
      while (w.length && c.riders.length < 4 && w[0].arrived && !w[0].path.length) {
        var t = w.shift(); t.mode = "ride"; t.since = 0; c.riders.push(t); changed = true;
      }
      if (changed) { c.doors = 3; return; }
      if (c.riders.length) {
        var best = null;
        c.riders.forEach(function (r) { var to = floorOf(r); if (best === null || Math.abs(to - c.floor) < Math.abs(best - c.floor)) best = to; });
        c.target = best;
      } else {
        var oldest = null, of = null;
        LEVELS.forEach(function (f) {
          var q = waiting[f].filter(function (x) { return x.arrived && !x.path.length; });
          if (q.length && (oldest === null || q[0].since < oldest)) { oldest = q[0].since; of = f; }
        });
        if (of !== null && of !== c.floor) c.target = of;
        // the cat calls the car only when no ticket wants it: tickets always go first
        else if (of === null && cat.call !== null && cat.call !== c.floor) c.target = cat.call;
      }
      return;
    }
    var goal = CAR_Y[c.target], step = 44;
    if (Math.abs(goal - c.y) <= step) { c.y = goal; c.floor = c.target; c.target = null; }
    else c.y += goal > c.y ? step : -step;
  }
  function ship(t, quiet) {
    t.shipped = true; t.node.classList.add("hid");
    if (quiet || reduce) return;
    truck.classList.remove("go"); void truck.offsetWidth; truck.classList.add("go");
    puff.classList.remove("on"); void puff.offsetWidth; puff.classList.add("on");
  }
  var TICK = 140, acc = 0, last = 0;
  function busyNow() {
    if (lift.riders.length || lift.target !== null || lift.doors || cat.call !== null) return true;
    return order.some(function (t) { return !t.shipped && (t.path.length || t.since); });
  }
  function move(dt) {
    var c = lift, dy = c.y - c.shown;
    c.shown += (dy > 0 ? 1 : -1) * Math.min(Math.abs(dy), 44 / TICK * dt);
    place(car, 5, c.shown);
    var v = 0.22, beltOn = { 1: false, 2: false, 3: false, 4: false };
    order.forEach(function (t) {
      if (t.shipped) return;
      if (t.mode === "ride") {
        t.x = 8; t.y = c.shown + 18 + t.slot * 18; t.arrived = false;
      } else if (t.path.length) {
        var budget = v * dt;
        while (budget > 0 && t.path.length) {
          var px = t.path[0][0], py = t.path[0][1], ddx = px - t.x, ddy = py - t.y, dist = Math.sqrt(ddx * ddx + ddy * ddy);
          if (dist <= budget) { t.x = px; t.y = py; budget -= dist; t.path.shift(); }
          else { t.x += ddx / dist * budget; t.y += ddy / dist * budget; budget = 0; }
        }
        var f = floorOfY(t.y);
        if (Math.abs(t.y - FLOORS[f].belt) < 2) beltOn[f] = true;
        t.arrived = !t.path.length;
        if (t.arrived && t.hidden) t.node.classList.add("hid");
      } else t.arrived = true;
      if (t.arrived && t.room === "truck" && t.key === "truck") { ship(t); return; }
      t.node.classList.toggle("moving", t.path.length > 0 || t.mode === "ride");
      place(t.node, t.x, t.y);
    });
    LEVELS.forEach(function (f) { belts[f].classList.toggle("on", beltOn[f]); lamps[f].classList.toggle("lit", c.floor === f && c.target === null); });
  }
  function loop(now) {
    var dt = now - last; last = now;
    if (model) {
      if (reduce || dt > 1000) { snap(); move(0); }
      else {
        acc += dt;
        var steps = 0;
        while (acc >= TICK && steps < 8) { acc -= TICK; steps++; if (busyNow()) { elevator(); layout(); } }
        move(Math.min(dt, 100));
      }
    }
    if (cat.el) catUpdate(Math.min(dt, 100));
    requestAnimationFrame(loop);
  }

  // ---- the office cat (#3877): decoration only, no task data -----------------
  // It sits, naps, lies about, grooms, scratches, strolls its floor in any
  // direction and now and then rides the lift. A click makes it happy (no words).
  var OC = window.OfficeCat;
  var cat = { el: null, x: 0, y: 0, floor: 2, state: "sit", until: 0, clock: 0, path: [], dir: 1, run: false,
    call: null, dest: 0, from: 0, happyUntil: 0 };
  // Where a cat may walk on a floor: the rooms' width, from under the room heads down to the belt.
  function catBox(f) {
    var top = 1e9;
    Object.keys(R).forEach(function (k) { if (R[k].f === f) top = Math.min(top, R[k].y); });
    return [170, 1420, top + 70, FLOORS[f].belt - 8];
  }
  function catLobby(f) { return [118, CAR_Y[f] + 88]; }
  function buildCat() {
    var c = el("div", "v-cat"), inn = el("span", "v-cin"), flip = el("span", "v-cflip");
    c.setAttribute("role", "img"); c.setAttribute("aria-label", "小虎紋貓");
    Object.keys(OC.POSES).forEach(function (k) { flip.appendChild(sprite(OC.POSES[k], OC.PAL, OC.PX, "cp-" + k)); });
    inn.appendChild(flip); c.appendChild(inn);
    var zz = el("span", "v-czz", "z"); zz.setAttribute("aria-hidden", "true"); c.appendChild(zz);
    var h = el("span", "v-chearts"); h.setAttribute("aria-hidden", "true");
    for (var i = 0; i < 3; i++) h.appendChild(el("i", "", "♥"));
    c.appendChild(h);
    c.addEventListener("click", function (e) {
      e.stopPropagation(); tip.hidden = true;
      cat.happyUntil = cat.clock + OC.PET;
      c.classList.remove("pet"); void c.offsetWidth; c.classList.add("pet");
      if (cat.state === "sleep" || cat.state === "lie") { cat.state = "sit"; cat.until = cat.clock + OC.PET + 1500; }
    });
    bldg.appendChild(c);
    cat.el = c;
    cat.x = R.rest.x + 150; cat.y = R.rest.y + R.rest.h - 18; cat.floor = 2;
    cat.state = "sit"; cat.until = 5000 + Math.random() * 6000;
  }
  function catStroll(far) {
    var to = OC.strollTo(cat.x, cat.y, catBox(cat.floor), far, Math.random(), Math.random(), Math.random(), Math.random());
    cat.path = [[to.x, to.y]]; cat.goal = "spot"; cat.state = "walk"; cat.run = to.run;
  }
  function catGoLift() {
    cat.dest = OC.otherFloor(cat.floor, Math.random());
    cat.path = [catLobby(cat.floor)]; cat.goal = "lobby"; cat.state = "walk"; cat.run = false;
  }
  function catIdle() {
    var here = regionOf(cat.x, cat.y - 6);
    var s = OC.pickIdle(Math.random(), Math.random(), bldg._tod === "n", !!here && here.id === "rest");
    cat.state = s.state; cat.until = cat.clock + s.ms;
  }
  function catUpdate(dt) {
    cat.clock += dt;
    var c = lift, happy = cat.clock < cat.happyUntil;
    if (reduce) {
      // motion off: the cat stays sitting in the rest room; a click only shows the happy frame
      cat.state = "sit"; cat.call = null;
    } else if (cat.state === "ride") {
      cat.x = 40; cat.y = c.shown + 88;
      if (c.target === null && c.floor !== cat.from && c.floor <= 3 && Math.abs(c.y - c.shown) < 1) {
        var out = catLobby(c.floor);
        cat.floor = c.floor; cat.call = null; cat.x = out[0]; cat.y = out[1]; catStroll(true);
      }
    } else if (!happy) {
      if (cat.state === "walk") {
        var budget = (cat.run ? OC.RUN : OC.WALK) * dt;
        while (budget > 0 && cat.path.length) {
          var px = cat.path[0][0], py = cat.path[0][1], dx = px - cat.x, dy = py - cat.y, dist = Math.sqrt(dx * dx + dy * dy);
          if (Math.abs(dx) > 6) cat.dir = dx > 0 ? 1 : -1;
          if (dist <= budget) { cat.x = px; cat.y = py; budget -= dist; cat.path.shift(); }
          else { cat.x += dx / dist * budget; cat.y += dy / dist * budget; budget = 0; }
        }
        if (!cat.path.length) {
          if (cat.goal === "lobby") { cat.state = "wait"; cat.until = cat.clock + OC.WAIT_LIFT; cat.call = cat.floor; cat.dir = -1; }
          else catIdle();
        }
      } else if (cat.state === "wait") {
        if (c.floor === cat.floor && c.target === null && !c.doors && Math.abs(c.y - c.shown) < 1) {
          cat.state = "ride"; cat.from = cat.floor; cat.call = cat.dest;
        } else if (cat.clock > cat.until) { cat.call = null; catStroll(true); }
      } else if (cat.clock > cat.until) {
        if (cat.state === "sleep") { cat.state = "stretch"; cat.until = cat.clock + OC.STRETCH; }
        else {
          var next = OC.afterStop(Math.random());
          if (next === "stroll") catStroll(Math.random() < 0.2); else if (next === "lift") catGoLift(); else catIdle();
        }
      }
    }
    var pose = happy ? "happy" : OC.SHOW[cat.state] ? cat.state : "sit";
    var n = cat.el;
    if (n.getAttribute("data-pose") !== pose) n.setAttribute("data-pose", pose);
    if (!happy && n.classList.contains("pet")) n.classList.remove("pet");
    if (n._dir !== cat.dir) { n.style.setProperty("--dir", String(cat.dir)); n._dir = cat.dir; }
    n.classList.toggle("run", cat.state === "walk" && cat.run);
    n.classList.toggle("riding", cat.state === "ride");
    place(n, cat.x, cat.y);
  }

  // ---- drawing one answer of the board -----------------------------------------
  var PM_SAY = { busy: "工作中", idle: "待命中", waiting: "在等你回覆", running: "在線", away: "不在線", UNKNOWN: "狀態不明" };
  var prevVerdict = {};
  function syncTickets(d, m) {
    var seen = {}, next = [];
    function take(id, c, room) {
      var t = tickets[id];
      if (!t) {
        if (room === "truck") return;          // already merged when the page first saw it: nothing to show
        t = tickets[id] = newTicket(id);
      }
      seen[id] = true; t.c = c;
      if (t.room !== room) { t.room = room; t.goal = null; }
      next.push(t);
    }
    if (m.asksKnown) d.asks.slice().reverse().forEach(function (a) { take("ask:" + a.ref, { ask: a, title: a.title }, "owner"); });
    function extra(list, room) {
      list.slice().reverse().forEach(function (x) { take("x:" + x.room + ":" + x.id, { x: x, title: x.title }, room); });
    }
    extra(m.notices, "owner"); extra(m.consult, "consult"); extra(m.advisor, "advisor");
    // a PR of the independent line that merged goes straight to the truck, if the page saw it open
    extra(m.shipped, "truck");
    d.cards.forEach(function (c) { take(c.id, c, m.at[c.id]); });
    Object.keys(tickets).forEach(function (id) {
      if (seen[id]) return;
      var t = tickets[id];
      delete tickets[id];
      lift.riders = lift.riders.filter(function (x) { return x !== t; });
      t.node.classList.add("fade");
      setTimeout(function () { t.node.remove(); }, 400);
    });
    order = next;
  }
  function syncWorkers(m, d) {
    DESKS.forEach(function (dk, i) {
      var v = m.devs[i], want = [];
      // Owner 2026-12-09: a route that cannot take work is drawn half transparent.
      var off = !!BoardCheck.serviceOf(d, "dev", dk.route);
      v.dev.forEach(function (c) { want.push({ key: "dev:" + c.id, c: c, small: v.dev.length > 1, fix: false }); });
      v.fix.forEach(function (c) { want.push({ key: "fix:" + c.id, c: c, small: v.fix.length > 1, fix: true }); });
      if (!want.length) want.push({ key: "rest", c: null });
      var keep = {}, free = [];
      dk.workers.forEach(function (w) { if (want.some(function (x) { return x.key === w.key; })) keep[w.key] = w; else free.push(w); });
      var nextWorkers = [];
      want.forEach(function (x) {
        var w = keep[x.key], pos = x.c ? x.c._fig : [R.rest.x + (REST_SEATS[i] !== undefined ? REST_SEATS[i] : 12 + i * 40), R.rest.y + 46];
        if (!w) {
          w = free.shift();
          if (w) { w.key = x.key; moveFig(w, pos[0], pos[1]); }
          else {
            w = { key: x.key, color: dk.color, fig: figure(dk.color, dk.title), init: true, x: pos[0], y: pos[1] };
            if (first || reduce) place(w.fig, pos[0], pos[1]); else popIn(w, pos[0], pos[1]);
          }
        } else moveFig(w, pos[0], pos[1]);
        w.fig.classList.toggle("small", !!x.small);
        ask(w.fig, x.c ? "work:" + x.c.id : "rest:" + dk.route);
        if (!x.c) setMood(w.fig, false, true, "sleep");
        else setMood(w.fig, !!x.c.running, false, !x.c.running ? "normal" : x.fix ? "worry" : "focus");
        w.fig.classList.toggle("unavail", off);
        nextWorkers.push(w);
      });
      free.forEach(vanish);
      dk.workers = nextWorkers;
    });
  }
  function drawRooms(d, m) {
    var c = d.counts, rooms = m.rooms;
    R.inbox.cnt.textContent = "待建 " + rooms.inbox.length;
    R.pm.cnt.textContent = "待派工 " + rooms.pm.length;
    R.dev.cnt.textContent = "開發中 " + rooms.dev.length;
    R.rest.cnt.textContent = "沒在跑 " + m.devs.filter(function (v) { return !v.dev.length && !v.fix.length; }).length;
    R.ext.cnt.textContent = String(rooms.ext.length);
    R.review.cnt.textContent = "審查中 " + rooms.review.length;
    R.repair.cnt.textContent = "修 " + rooms.repair.filter(function (x) { return x.running; }).length + "・等 " +
      rooms.repair.filter(function (x) { return !x.running; }).length;
    R.ship.cnt.textContent = "等合併 " + rooms.ship.length;
    R.clinic.cnt.textContent = "看診中 " + rooms.clinic.length;
    DOCS.forEach(function (doc, i) {
      var sick = rooms.clinic[i];
      setMood(doc.fig, !!sick, !sick, sick ? "focus" : "sleep");
      doc.lab.textContent = sick ? String(sick.debug_now) : "Debug 醫生";
    });
    var asks = m.asksKnown ? d.asks.length : 0;
    R.owner.cnt.textContent = (m.asksKnown ? "等你 " + (asks + rooms.owner.length) : "等你 " + BoardCheck.shown(d.asks)) +
      (m.notices.length ? "・通知 " + m.notices.length : "");
    noticeShown = m.notices.reduce(function (t, x) { return typeof x.since === "number" && x.since > t ? x.since : t; }, 0);
    if (!clearBtn.disabled) clearBtn.hidden = !(noticeShown > 0);
    R.consult.cnt.textContent = "已拆單 " + m.consult.length;
    R.advisor.cnt.textContent = m.advisorKnown ? "開著 " + m.advisor.length : BoardCheck.shown(d.advisor);
    setMood(advFig, m.advisor.length > 0, !m.advisor.length, m.advisor.length ? "focus" : "sleep");
    R.board.cnt.textContent = String(rooms.board.length);
    R.board.el.classList.toggle("clear", !rooms.board.length);
    R.owner.el.classList.toggle("alarm", asks + rooms.owner.length > 0);
    shipBig.textContent = d.done_hours + " 小時內出貨 " + c.done;
    var sum = "今日白板　待建 " + c.issues + "・待派工 " + c.queued + "・開發 " + c.developing + "・測試 " + c.testing +
      "\n審查 " + c.reviewing + "・修復 " + c.repairing + "・等合併 " + c.merging + "・" + d.done_hours + " 小時完成 " + c.done +
      "\n阻塞 " + (m.blocked.length + asks) + "・等外部 " + m.external.length;
    if (wall.sum.textContent !== sum) wall.sum.textContent = sum;
    var h = d.host || {}, cores = typeof h.cores === "number" && h.cores > 0 ? h.cores : null;
    var loadKnown = typeof h.load === "number", diskKnown = typeof h.disk === "number";
    var host = "Mac 負載 " + (loadKnown ? h.load.toFixed(1) : "UNKNOWN") + "（" + (cores ? cores + " 核" : BoardCheck.shown(h.cores)) + "）" +
      "\n硬碟已用 " + (diskKnown ? h.disk + "%" : "UNKNOWN") + "（" + (typeof h.free_gb === "number" ? "剩 " + h.free_gb + " GB" : BoardCheck.shown(h.free_gb)) + "）";
    if (wall.host.textContent !== host) wall.host.textContent = host;
    wall.host.classList.toggle("bad", (loadKnown && cores && h.load > cores * 2) || (diskKnown && h.disk >= 90));
    // the PM figure follows the real PM session
    var pm = d.pm || { line: "", state: "UNKNOWN" }, state = PM_SAY[pm.state] ? pm.state : "UNKNOWN";
    var here = state !== "away" && state !== "UNKNOWN";
    pmFig.classList.toggle("off", !here);
    setMood(pmFig, state === "busy", !here, !here ? "sleep" : state === "busy" ? "focus" : state === "waiting" ? "worry" : "normal");
    pmLab.textContent = "PM " + (pm.line || "UNKNOWN") + "・" + PM_SAY[state];
    REV.forEach(function (r) {
      var v = m.rev[r.key];
      setMood(r.fig, v.now.length > 0, !v.list.length, v.now.length ? "focus" : v.list.length ? "normal" : "sleep");
      r.fig.classList.toggle("unavail", !!BoardCheck.serviceOf(d, "rev", r.key));
    });
    var ciPrs = Object.keys(m.ciRunning).length, on = [m.ec2, m.linuxRunning, m.macRunning];
    MACH.forEach(function (mc, i) {
      var off = BoardCheck.serviceOf(d, "machine", mc.key);
      mc.node.classList.toggle("work", on[i] > 0);
      mc.node.classList.toggle("unavail", !!off);
      mc.lab.textContent = mc.name + (on[i] ? " " + on[i] + " 在跑" : off ? " 暫停" : " 閒置");
    });
    ibelt.classList.toggle("on", m.ec2 + m.linuxRunning > 0);
    R.test.cnt.textContent = "測試中 " + rooms.test.length + (ciPrs ? "・CI " + ciPrs : "");
  }
  function drawClock() {
    var now = new Date(), hh = now.getHours();
    wall.clock.textContent = two(hh) + ":" + two(now.getMinutes());
    var tod = hh >= 6 && hh < 9 ? "m" : hh >= 9 && hh < 17 ? "d" : hh >= 17 && hh < 19 ? "e" : "n";
    if (bldg._tod !== tod) { bldg.classList.remove("tod-" + bldg._tod); bldg.classList.add("tod-" + tod); bldg._tod = tod; }
  }
  function pulseNode(node, cls, ms) {
    if (!node || reduce) return;
    node.classList.remove(cls); void node.offsetWidth; node.classList.add(cls);
    setTimeout(function () { node.classList.remove(cls); }, ms);
  }
  function render(d) {
    var m = sortInto(d);
    var was = model;
    model = m;
    syncTickets(d, m);
    syncWorkers(m, d);
    drawRooms(d, m);
    drawClock();
    if (first || reduce || document.hidden) snap(); else layout();
    // a new verdict flashes its ticket and its reviewer; a newly blocked ticket rings the board
    d.cards.forEach(function (c) {
      var old = prevVerdict[c.id], t = tickets[c.id];
      if (!first && t && old !== undefined && c.verdict && old !== c.verdict) {
        pulseNode(t.node, c.verdict === "PASS" ? "fx-pass" : "fx-fail", 1500);
        REV.forEach(function (r) { if ((c.review_by || "").indexOf(r.key) === 0) flash(r.fig, c.verdict === "PASS" ? "happy" : "worry"); });
      }
      if (!first && was && was.at[c.id] && was.at[c.id] !== m.at[c.id] && (m.at[c.id] === "board" || m.at[c.id] === "owner")) {
        pulseNode(R[m.at[c.id]].el, "ring", 1800);
      }
    });
    prevVerdict = {};
    d.cards.forEach(function (c) { prevVerdict[c.id] = c.verdict || ""; });
    first = false;
  }

  // ---- one ticket's facts ---------------------------------------------------
  var tip = document.getElementById("tip");
  var data = null;
  var RNAME = { truck: "已出貨" };
  Object.keys(R).forEach(function (k) { RNAME[k] = FLOORS[R[k].f].name + " " + R[k].t; });
  function tipAt(node) {
    tip.hidden = false;
    var r = node.getBoundingClientRect(), w = tip.offsetWidth, h = tip.offsetHeight;
    tip.style.left = Math.max(8, Math.min(window.innerWidth - w - 8, r.left)) + "px";
    tip.style.top = (r.bottom + h + 12 > window.innerHeight ? Math.max(8, r.top - h - 6) : r.bottom + 6) + "px";
  }
  function row(k, v) { tip.appendChild(el("div", "kv", null, el("span", "", k), el("span", "", v))); }
  // The reason a figure is half transparent (Owner 2026-12-09), when it is.
  var OFF_NAME = { linux: "Linux CI", mac: "Mac CI" };
  function offRow(kind, name) {
    var say = BoardCheck.serviceSay(BoardCheck.serviceOf(data, kind, name));
    if (say) row(OFF_NAME[name] ? OFF_NAME[name] + " 停止服務" : "停止服務", say);
  }
  function whereOf(t) {
    if (t.mode === "ride") return "電梯裡，往 " + RNAME[t.room];
    if (t.since) return "電梯口，要去 " + RNAME[t.room];
    return RNAME[t.room] + (t.path.length ? "（輸送帶上）" : "");
  }
  function showTip(node) {
    var id = node.getAttribute("data-id"), t = tickets[id];
    if (!t || !data) return;
    if (t.c.ask) { showAsk(t.c.ask, node); return; }
    if (t.c.x) { showExtra(t, node); return; }
    var c = t.c;
    tip.textContent = "";
    tip.appendChild(el("b", "", label(c) + (c.issue && c.pr ? "（Issue #" + c.issue + "）" : "")));
    tip.appendChild(el("p", "", c.title || ""));
    row("位置", whereOf(t));
    row("現在", c.wait || c.step_text || "UNKNOWN");
    if (c._linux) row("Linux CI", c._linux === "running" ? "執行中" : "等待中");
    if (c.kind !== "issue") {
      row("步驟", c.step || "UNKNOWN");
      row("在此區", (c.since_known ? "" : "約 ") + dur(c.column_seconds) + (c.stuck ? "（超過 30 分鐘）" : ""));
      row("開發 AI", (c.route || "UNKNOWN") + (c.model ? "・" + c.model : ""));
      row("審查", (c.review_version ? "v" + c.review_version + "・" + (c.review_by || "UNKNOWN") + " " : "") + (c.verdict || "尚無"));
      row("修復次數", String(c.repairs || 0));
      row("Debug 次數", (typeof c.debugs === "number" ? String(c.debugs) : "UNKNOWN") + (c.rca ? "（病因已確認）" : ""));
      if (c.debug_now) row("Debug", debugSay(c));
      row("執行中", c.running || "未觀察到");
      (c.events || []).slice(-3).forEach(function (e, i) { row(i ? "" : "最近紀錄", e.text); });
    }
    tip.appendChild(el("div", "hint", "完整紀錄在「任務白板」頁點同一張卡"));
    tipAt(node);
  }
  var XHEAD = { consult: "✂ 已拆單的主單", notice: "✉ 通知：這張單沒有成功結束", advisor: "獨立開發線的 PR" };
  var XHINT = { consult: "子單各有自己的卡片；全部結束後主單才收尾", notice: "只是通知，不用你回覆；細節問 PM",
    advisor: "獨立開發線自己開發、測試、審查、合併，不經過測試機房和審查區" };
  function showExtra(t, node) {
    var x = t.c.x;
    tip.textContent = "";
    tip.appendChild(el("b", "", (XHEAD[x.room] || "") + "　" + x.ref));
    tip.appendChild(el("p", "", x.title || ""));
    row("位置", whereOf(t));
    row("狀態", x.text);
    row(x.state === "OPEN" ? "已開" : "距今", typeof x.since === "number" ? dur(Math.max(0, data.now - x.since)) : "UNKNOWN");
    tip.appendChild(el("div", "hint", XHINT[x.room] || ""));
    tipAt(node);
  }
  function debugSay(c) {
    return c.debug_now + " 診斷中" + (typeof c.debug_since === "number" ? "，已 " + dur(Math.max(0, data.now - c.debug_since)) : "") + "；結果還沒記錄";
  }
  function showAsk(q, node) {
    tip.textContent = "";
    tip.appendChild(el("b", "", "★ 等你決定　GitHub " + q.ref));
    tip.appendChild(el("p", "", q.title || ""));
    row("問的事", q.text || "UNKNOWN");
    row("已等", dur(Math.max(0, data.now - q.since)));
    row("怎麼回", "在 PM 對話回覆，PM 會代為記錄");
    if (q.ungated) row("注意", "這則提問未經提問閘門");
    tipAt(node);
  }

  // ---- what one figure or machine is doing (read from the newest data) ------
  var CI_NAME = { linux: "Linux", mac: "Mac", docs: "Docs", all: "CI" };
  var RUN_SAY = { developer: "開發程序在跑", drive: "drive 在跑", ec2: "EC2 測試在跑" };
  function doing(c) { return c.wait || c.step_text || "UNKNOWN"; }
  // Where a Developer run went (card.place: "MAC", "HOST <alias>" or "HOST #<n>").
  function placeSay(p) {
    if (p === "MAC") return "Mac";
    if (p.indexOf("HOST #") === 0) return "遠端主機（EC2，設定裡的第 " + p.slice(6) + " 台）";
    if (p.indexOf("HOST ") === 0) return "遠端主機 " + p.slice(5);
    return p === "HOST" ? "遠端主機" : p;
  }
  function line(c) { return label(c) + "　" + doing(c); }
  // Owner 2026-12-07: a click on a room's name plate says what the room is for,
  // which work comes in and how it leaves. The words follow sortInto above and
  // the board's column rules; change them together.
  var ROOMHELP = {
    board: ["卡住、要有人處理的單。", "白板判定為「阻塞」的單，例如審查 PASS 但 CI 失敗、流程走不下去。等你決定的不在這裡，在 Owner 信箱。", "問題排除後，回到它原本該在的區。"],
    inbox: ["GitHub 上開著、還沒有人在做的 Issue。", "Issue 開著，而且沒有任何進行中的任務在處理它。", "PM 替它建了任務，就到 PM 派工台。"],
    pm: ["已經建好任務、等 PM 派給開發 AI 的單。", "任務建好了，但還沒派工。", "PM 派工後，到開發區。"],
    consult: ["被拆成幾張子單的主單，在這裡等子單做完。", "主單已拆單，而且至少一張子單還沒結束、最近還有進度。子單各自有自己的卡片，照一般流程走。", "子單全部結束後，主單離開這裡收尾。"],
    advisor: ["獨立開發線（顧問）自己開的 PR。", "owner/ 分支的 PR 開著。這條線自己開發、測試、審查、合併，不經過測試機房和審查區。", "PR 合併後直接上貨車。"],
    owner: ["要給你看的東西：★ 等你決定、✉ 通知。", "★：PM 有事要你決定，或單子停在等 Owner。✉：有單子沒有成功結束（放棄、停止、最終失敗），只是通知，不用回覆。", "★：你在 PM 對話回覆後離開。✉：按「清掉通知」，或滿 24 小時自動消失。"],
    dev: ["開發 AI 正在寫的單。單子放在負責的 AI 桌上。", "PM 已派工，開發還沒交回結果。", "開發交回結果後，去測試機房。"],
    rest: ["這裡不放單子。沒有開發或修復程序在跑的開發 AI 在這裡休息。", "不會有單子過來。", "AI 一有程序在跑，就回開發區或修復區的位子。"],
    test: ["測試階段的單：EC2 測試和 GitHub CI。", "開發完成、進入測試的單；還有已經送審、但 Linux CI 還在跑或排隊的 PR。只是單純在等 EC2 或 CI 的單，會放到「等外部」。", "測試通過後去審查區；沒過去修復區。"],
    ext: ["只在等團隊以外的東西的單，不需要任何人動手。", "單子只差 CI 跑完、EC2 測試、或 AI 額度恢復。", "等到了就自動回到原本的流程。等超過 30 分鐘會標 …。"],
    review: ["正式審查：由另一家 AI 的審查員看。", "測試通過、等審查或正在審查的單。正在審的那張放在審查員桌上。", "審查 PASS 去出貨口；沒過去修復區。"],
    repair: ["審查或測試沒過，由原本的開發 AI 修。", "審查給了 FAIL，或測試沒過，要修。正在修的放在工作台，其餘在排隊。", "修好後重新測試、重新審查。"],
    clinic: ["AI Debug 正在診斷的單。", "這張單開了 AI Debug，而且結果還沒記錄。不管它原本在哪一區，都先躺在這裡。", "Debug 結果記錄後，回到原本的區。"],
    ship: ["審查 PASS、等合併的單。", "審查通過，等合併。CI 還沒全綠的會在「等外部」；CI 失敗的會到阻塞公告板。", "合併後上貨車，算已完成。"]
  };
  function showRoom(node, key) {
    var h = ROOMHELP[key], r = R[key];
    if (!h || !r) return;
    tip.textContent = "";
    tip.appendChild(el("b", "", r.t + "　" + FLOORS[r.f].name));
    tip.appendChild(el("p", "", h[0]));
    row("誰會來", h[1]);
    row("怎麼離開", h[2]);
    if (model && model.rooms[key] && key !== "rest") row("現在", r.cnt.textContent);
    tipAt(node);
  }
  function showInfo(node) {
    if (node.getAttribute("data-info").indexOf("room:") === 0) { showRoom(node, node.getAttribute("data-info").slice(5)); return; }
    if (!data || !model) return;
    var key = node.getAttribute("data-info"), cut = key.indexOf(":");
    var kind = cut < 0 ? key : key.slice(0, cut), arg = cut < 0 ? "" : key.slice(cut + 1);
    var m = model;
    tip.textContent = "";
    function head(text, sub) { tip.appendChild(el("b", "", text)); if (sub) tip.appendChild(el("p", "", sub)); }
    function many(k, list, none) {
      if (!list.length) { row(k, none); return; }
      list.slice(0, 6).forEach(function (text, i) { row(i ? "" : k + " " + list.length, text); });
      if (list.length > 6) row("", "還有 " + (list.length - 6) + " 張");
    }
    if (kind === "work") {
      var c = null;
      data.cards.forEach(function (x) { if (x.id === arg) c = x; });
      if (!c) return;
      head(routeTitle(c.route) + (c.model && c.model !== "UNKNOWN" ? "・" + c.model : ""), "正在做 " + label(c) + "：" + (c.title || ""));
      row("現在", doing(c));
      row("程序", c.running ? (RUN_SAY[c.running] || c.running) : "沒有觀察到程序在跑");
      if (c.place) row("執行地點", placeSay(c.place));
      if (c.commands_total) {
        row("執行過的指令", c.commands_total + " 筆" + (c.commands_failed ? "（" + c.commands_failed + " 筆失敗）" : "") + "，只記指令和結果，不存輸出");
        many("最後幾筆", (c.commands || []).slice(-5).map(function (x) { return (x.end === "FAILED" ? "✗ " : x.end === "SUCCEEDED" ? "✓ " : "？ ") + x.text; }), "沒有");
      }
      row("在此區", (c.since_known ? "" : "約 ") + dur(c.column_seconds) + (c.stuck ? "（超過 30 分鐘）" : ""));
      row("修復次數", String(c.repairs || 0));
      offRow("dev", c.route);
    } else if (kind === "rest") {
      var mine = data.cards.filter(function (x) { return x.kind !== "issue" && x.route === arg && x.column !== "done"; });
      var quota = mine.some(function (x) { return x.quota; });
      head(routeTitle(arg), quota ? "等額度恢復，沒有程序在跑" : "休息中：沒有開發或修復的程序在跑");
      offRow("dev", arg);
      many("它的單子", mine.map(line), "目前沒有進行中的單子");
    } else if (kind === "pm") {
      var pm = data.pm || { line: "", state: "UNKNOWN" };
      var state = PM_SAY[pm.state] ? pm.state : "UNKNOWN";
      head("PM " + (pm.line || "UNKNOWN"), PM_SAY[state]);
      row("派工籃", m.rooms.pm.length ? m.rooms.pm.length + " 張等派工" : "空的");
      row("阻塞", m.blocked.length ? m.blocked.length + " 張要處理" : "沒有");
      many("等派工", m.rooms.pm.map(line), "沒有");
    } else if (kind === "rev") {
      var v = m.rev[arg] || { list: [], now: [] };
      head("審查員 " + arg, v.now.length ? "正在審 " + v.now.map(label).join("、") : v.list.length ? "桌上有單子，沒有審查在跑" : "桌上沒有單子");
      offRow("rev", arg);
      if (data.formal_review === "not_required") row("正式審查", "這台機器設定為不需要：不逐張 PR 派正式審查，需要安全審查的 PR 仍會派");
      many("桌上", v.list.map(line), "沒有");
    } else if (kind === "adv") {
      head("顧問（獨立開發線）", !m.advisorKnown ? "讀不到 GitHub，不知道有沒有開著的 PR" :
        m.advisor.length ? "有 " + m.advisor.length + " 個 PR 開著" : "沒有開著的 PR");
      many("開著的 PR", m.advisor.map(function (x) { return x.ref + "　" + (x.title || ""); }), m.advisorKnown ? "沒有" : "UNKNOWN");
      row("說明", "只看得到 owner/ 分支的 PR；還沒開 PR 的工作白板看不到");
    } else if (kind === "dbg") {
      var sick = m.rooms.clinic;
      head("Debug 醫生", sick.length ? "有 " + sick.length + " 張單的 AI Debug 開著，結果還沒記錄" : "沒有開著的 AI Debug");
      many("看診中", sick.map(function (x) { return label(x) + "　" + debugSay(x); }), "沒有");
      row("說明", "單子上的 D＝Debug 過幾次，✓＝病因已確認");
    } else if (kind === "m" && arg === "ec2") {
      var test = m.rooms.test;
      var run = data.cards.filter(function (x) { return x.running === "ec2"; });
      var again = test.filter(function (x) { return x.resend; });
      var queue = test.filter(function (x) { return x.step === "RUN_REMOTE_TEST" && x.running !== "ec2" && !x.resend; });
      head("EC2 測試機", run.length ? "正在跑 " + run.length + " 件" : "閒置：沒有測試在跑");
      offRow("machine", "ec2");
      many("正在跑", run.map(function (x) { return label(x) + "　" + (x.title || ""); }), "沒有");
      many("等 EC2", queue.map(line), "沒有");
      many("等重送", again.map(line), "沒有");
    } else if (kind === "m" && arg === "ci") {
      var rows = [];
      if (!BoardCheck.unavailable(data.ci_runs)) {
        // Every CI run GitHub has queued or in progress, a PR without a Task
        // and main included (the TUI's hosted CI rows).
        data.ci_runs.forEach(function (r) {
          var said = [];
          if (r.running) said.push("執行中 " + r.running + " 個");
          if (r.queued) said.push("排隊 " + r.queued + " 個");
          rows.push(r.workflow + "（" + r.ref + " @" + r.sha + "）：" + said.join("、") + "：" + r.jobs +
            (typeof r.since === "number" ? "；已 " + dur(Math.max(0, data.now - r.since)) : ""));
        });
        head("GitHub CI", rows.length ? rows.length + " 個 CI 在跑或排隊" : "閒置：沒有 CI 在跑");
        offRow("machine", "linux"); offRow("machine", "mac");
        if (!rows.length) row("正在跑", "沒有");
        rows.forEach(function (text, i) { row(i ? "" : "正在跑 " + rows.length, text); });
        tip.appendChild(el("div", "hint", "資料來自 GitHub（約每分鐘讀一次）：每一張開著的 PR 和 main，沒有 Task 的 PR 也算"));
        tipAt(node);
        return;
      }
      data.cards.forEach(function (x) {
        if (!x.ci || !x.pr || x.column === "done") return;
        var names = Object.keys(x.ci).filter(function (k) { return x.ci[k] === "running"; }).map(function (k) { return CI_NAME[k] || k; });
        if (names.length) rows.push("PR #" + x.pr + "　" + names.join("、") + " 執行中");
      });
      head("GitHub CI", rows.length ? rows.length + " 個 PR 的檢查在跑" : "閒置：沒有檢查在跑");
      offRow("machine", "linux"); offRow("machine", "mac");
      many("正在跑", rows, "沒有");
      row("說明", "CI 清單暫時讀不到，只列白板上有卡片的 PR");
    } else return;
    tip.appendChild(el("div", "hint", "資料來自白板；白板沒有的不會顯示"));
    tipAt(node);
  }
  document.addEventListener("click", function (e) {
    // A mouse release after dragging over text, or a click inside the open box,
    // keeps the box as it is, so its text can be selected and copied.
    var sel = window.getSelection ? window.getSelection() : null;
    if ((sel && !sel.isCollapsed && String(sel)) || (!tip.hidden && tip.contains(e.target))) return;
    var node = e.target.closest ? e.target.closest("[data-id]") : null;
    var who = !node && e.target.closest ? e.target.closest("[data-info]") : null;
    if (node) showTip(node);
    else if (who) showInfo(who);
    else tip.hidden = true;
  });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") tip.hidden = true; });

  // ---- the top bar folds up; a mouse over it opens it (CSS). A touch has no
  // hover: a tap on the bar (not on a link or button) opens or closes it, a
  // tap elsewhere closes it.
  var topBar = document.querySelector("body.office-page:not(.home-page) > .bar");
  if (topBar) {
    topBar.addEventListener("pointerup", function (e) {
      if (e.pointerType === "mouse" || (e.target.closest && e.target.closest("a, button"))) return;
      topBar.classList.toggle("open");
    });
    document.addEventListener("pointerdown", function (e) {
      if (e.pointerType !== "mouse" && !topBar.contains(e.target)) topBar.classList.remove("open");
    });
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
  var pulse = document.getElementById("pulse");
  var stamp = document.getElementById("stamp");
  var problems = document.getElementById("problems");
  var lastOk = 0;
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
    if (meaning === "loading") {
      pulse.classList.remove("stale");
      stamp.textContent = "第一次讀取任務紀錄中…";
      return;
    }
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
  }
  function poll() {
    var frame = window.frameElement;
    var away = document.hidden || (frame && frame.hidden);
    fetch("board.json", { cache: "no-store" }).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }).then(function (d) {
      applyResponse(BoardCheck.outcome(d, false), d);
    }).catch(function () {
      applyResponse(BoardCheck.outcome(null, true), null);
    }).then(function () { setTimeout(poll, away ? POLL_MS * 4 : POLL_MS); });
  }
  // for checks: the route rule can be tried without a browser window
  window.__office = { regionOf: regionOf, pathTo: pathTo, rooms: R, floors: FLOORS, tickets: function () { return order; },
    cat: function () { return cat; }, lift: function () { return lift; } };
  build();
  buildCat();
  drawClock();
  setInterval(drawClock, 20000);
  last = performance.now();
  requestAnimationFrame(loop);
  BoardCheck.load().then(poll, function () {
    stamp.textContent = "讀不到欄位表，辦公室暫不更新";
  });
})();
