// GUI Terminal page (#3416): tabs of interactive terminals on this Mac.
// Each tab is a session of the terminal host (scripts/llmtool_term.py). Owner
// 2026-12-04 (option C): a tab lives only as long as this page, like a macOS
// Terminal window; closing or reloading the page ends its terminals.
(function () {
  "use strict";
  var tabsEl = document.getElementById("tabs");
  var panesEl = document.getElementById("panes");
  var emptyEl = document.getElementById("empty");
  var statusEl = document.getElementById("term-status");
  var tabs = {};          // id -> {info, tab, pane, term, fit, ws, closing, note}
  var order = [];
  var active = null;
  var grid = false;       // 並排: all terminals at once
  try { grid = localStorage.getItem("llmtool-term-layout") === "grid"; } catch (e) { grid = false; }
  var layoutBtn = document.getElementById("layout");
  var encoder = new TextEncoder();
  var dark = true;
  try { dark = localStorage.getItem("llmtool-board-theme") !== "light"; } catch (e) { dark = true; }
  document.documentElement.classList.toggle("dark", dark);

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined) n.textContent = text;
    return n;
  }
  function call(name, body) {
    return fetch(name, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}), cache: "no-store"
    }).then(function (r) { return r.json(); });
  }
  function setStatus(text) { statusEl.textContent = text; }

  // ---- one tab -------------------------------------------------------------
  function makeTab(info) {
    var t = { info: info, closing: false };
    t.tab = el("div", "tab");
    t.tab.setAttribute("role", "tab");
    t.tab.appendChild(el("span", "state"));
    t.name = el("span", "name", info.title);
    t.tab.appendChild(t.name);
    var x = el("button", "x", "×");
    x.type = "button";
    x.title = "關閉這個終端（會結束裡面的程式）";
    t.tab.appendChild(x);
    t.tab.title = "雙擊改名";
    t.tab.addEventListener("click", function () { show(info.id); });
    t.tab.addEventListener("dblclick", function () { rename(info.id); });
    x.addEventListener("click", function (e) { e.stopPropagation(); closeTab(info.id); });
    tabsEl.appendChild(t.tab);

    t.pane = el("div", "pane");
    t.pane.hidden = !grid;
    t.head = el("div", "pane-head", info.title);
    t.head.title = "雙擊：只看這個";
    t.body = el("div", "pane-body");
    t.pane.appendChild(t.head);
    t.pane.appendChild(t.body);
    t.pane.addEventListener("mousedown", function () { if (grid && active !== info.id) show(info.id); });
    t.head.addEventListener("dblclick", function () { setGrid(false); show(info.id); });
    panesEl.appendChild(t.pane);
    t.term = new window.Terminal({
      allowProposedApi: true,          // the Unicode 11 width table
      cursorBlink: true,
      fontFamily: "Menlo, 'SF Mono', Monaco, 'PingFang TC', 'Noto Sans Mono CJK TC', monospace",
      fontSize: 13,
      scrollback: 10000,
      macOptionClickForcesSelection: true,   // Option-drag selects even when a TUI uses the mouse
      theme: { background: "#1e1e1e", foreground: "#e8e8e8", cursor: "#e8e8e8",
        selectionBackground: "#3a5a8a" }
    });
    t.fit = new window.FitAddon.FitAddon();
    t.term.loadAddon(t.fit);
    t.term.loadAddon(new window.Unicode11Addon.Unicode11Addon());
    t.term.unicode.activeVersion = "11";
    t.term.open(t.body);
    t.term.onData(function (d) { send(t, encoder.encode(d)); });
    t.term.onBinary(function (d) {
      var b = new Uint8Array(d.length);
      for (var i = 0; i < d.length; i++) b[i] = d.charCodeAt(i) & 255;
      send(t, b);
    });
    t.term.onResize(function (size) {
      if (t.ws && t.ws.readyState === 1)
        t.ws.send(JSON.stringify({ type: "resize", cols: size.cols, rows: size.rows }));
    });
    t.term.onTitleChange(function (title) { t.tab.title = title + "（雙擊改名）"; });
    tabs[info.id] = t;
    order.push(info.id);
    relayout();
    connect(t);
    return t;
  }

  function send(t, bytes) {
    if (t.ws && t.ws.readyState === 1) t.ws.send(bytes);
  }

  function note(t, text) {
    if (!t.note) { t.note = el("div", "note"); t.pane.appendChild(t.note); }
    t.note.textContent = text;
    t.note.hidden = !text;
  }

  function connect(t) {
    try { t.fit.fit(); } catch (e) { /* hidden pane */ }
    var base = location.pathname.replace(/[^/]*$/, "");
    var url = "ws://" + location.host + base + "term-ws?id=" + encodeURIComponent(t.info.id) +
      "&cols=" + t.term.cols + "&rows=" + t.term.rows;
    var ws = new WebSocket(url);
    ws.binaryType = "arraybuffer";
    t.ws = ws;
    ws.onopen = function () { note(t, ""); };
    ws.onmessage = function (ev) {
      if (typeof ev.data === "string") {
        var msg = null;
        try { msg = JSON.parse(ev.data); } catch (e) { msg = null; }
        if (msg && msg.type === "exit") ended(t, msg.code);
        return;
      }
      t.term.write(new Uint8Array(ev.data));
    };
    ws.onclose = function () {
      if (t.ws !== ws) return;
      t.ws = null;
      if (t.closing || t.tab.classList.contains("ended")) return;
      // The terminal ends with its connection (option C); no reconnect.
      t.tab.classList.add("ended");
      note(t, "連線已中斷，這個終端已結束；按分頁上的 × 移除");
    };
  }

  function ended(t, code) {
    t.tab.classList.add("ended");
    note(t, "這個終端的 shell 已結束" + (code !== undefined && code !== null ? "（代碼 " + code + "）" : "") +
      "；按分頁上的 × 移除");
  }

  function show(id) {
    var t = tabs[id];
    if (!t) return;
    active = id;
    order.forEach(function (k) {
      tabs[k].pane.hidden = !grid && k !== id;
      tabs[k].pane.classList.toggle("on", k === id);
      tabs[k].tab.classList.toggle("on", k === id);
      tabs[k].tab.setAttribute("aria-selected", k === id ? "true" : "false");
    });
    if (grid) t.pane.scrollIntoView({ block: "nearest" });
    requestAnimationFrame(function () {
      if (grid) fitAll();
      else { try { t.fit.fit(); } catch (e) { /* none */ } }
      t.term.focus();
    });
  }

  function removeTab(id) {
    var t = tabs[id];
    if (!t) return;
    t.closing = true;
    if (t.ws) t.ws.close();
    t.term.dispose();
    t.tab.remove();
    t.pane.remove();
    delete tabs[id];
    order = order.filter(function (k) { return k !== id; });
    relayout();
    if (active === id) { active = null; if (order.length) show(order[order.length - 1]); }
    emptyEl.hidden = order.length > 0;
  }

  // ---- actions ---------------------------------------------------------------
  function newTab() {
    var cols = 120, rows = 32;
    if (active && tabs[active]) { cols = tabs[active].term.cols; rows = tabs[active].term.rows; }
    call("term-new", { cols: cols, rows: rows }).then(function (a) {
      if (!a.ok) { setStatus("開不了新終端：" + (a.error || "UNKNOWN")); return; }
      emptyEl.hidden = true;
      makeTab(a.session);
      show(a.session.id);
      setStatus(order.length + " 個終端");
    }).catch(function () { setStatus("連不到白板服務"); });
  }

  function rename(id) {
    var t = tabs[id];
    var title = window.prompt("終端名稱", t.info.title);
    if (title === null || !title.trim()) return;
    call("term-rename", { id: id, title: title }).then(function (a) {
      if (a.ok) {
        t.info.title = title.trim().slice(0, 40);
        t.name.textContent = t.info.title;
        t.head.textContent = t.info.title;
      }
    });
  }

  function closeTab(id) {
    var t = tabs[id];
    if (!t.tab.classList.contains("ended") &&
        !window.confirm("關閉「" + t.info.title + "」？裡面正在執行的程式會被結束。")) return;
    removeTab(id);           // closing the connection ends the terminal on the Mac
    setStatus(order.length + " 個終端");
  }

  function live() {
    return order.filter(function (k) { return !tabs[k].tab.classList.contains("ended"); }).length;
  }
  // Closing or reloading the page ends every terminal: ask first.
  window.addEventListener("beforeunload", function (e) {
    if (live()) { e.preventDefault(); e.returnValue = ""; }
  });

  // ---- layout: 分頁 (one at a time) or 並排 (all at once in a grid) ---------
  function fitAll() {
    order.forEach(function (k) { try { tabs[k].fit.fit(); } catch (e) { /* none */ } });
  }
  function refit() {
    if (grid) fitAll();
    else if (active && tabs[active]) { try { tabs[active].fit.fit(); } catch (e) { /* none */ } }
  }
  function relayout() {
    var n = order.length;
    panesEl.classList.toggle("grid", grid);
    if (grid && n) {
      // Two columns (Owner: 直立兩排). Up to four fill the screen; more rows
      // keep half the screen height each and the page scrolls up and down.
      var cols = n === 1 ? 1 : 2;
      var rows = Math.ceil(n / cols);
      panesEl.style.gridTemplateColumns = "repeat(" + cols + ", minmax(0, 1fr))";
      if (rows <= 2) {
        panesEl.style.gridTemplateRows = "repeat(" + rows + ", minmax(0, 1fr))";
        panesEl.style.gridAutoRows = "";
      } else {
        var half = Math.max(120, Math.floor((panesEl.clientHeight - 12) / 2));
        panesEl.style.gridTemplateRows = "";
        panesEl.style.gridAutoRows = half + "px";
      }
    } else {
      panesEl.style.gridTemplateColumns = "";
      panesEl.style.gridTemplateRows = "";
      panesEl.style.gridAutoRows = "";
    }
    order.forEach(function (k) { tabs[k].pane.hidden = !grid && k !== active; });
    layoutBtn.textContent = grid ? "分頁" : "並排";
    layoutBtn.title = grid ? "改回一次看一個（分頁）" : "把所有終端並排在同一頁";
    requestAnimationFrame(refit);
  }
  function setGrid(on) {
    grid = on;
    try { localStorage.setItem("llmtool-term-layout", on ? "grid" : "tabs"); } catch (e) { /* none */ }
    relayout();
    if (active && tabs[active]) tabs[active].term.focus();
  }
  layoutBtn.addEventListener("click", function () { setGrid(!grid); });

  // ---- 主頁 | 辦公室 | 任務白板 | 終端機 in one page: the other pages are shown in frames, so
  // switching never leaves this page and never ends a terminal -------------
  var views = {
    home: { link: document.getElementById("go-home"), frame: document.getElementById("home-frame"), src: "./" },
    office: { link: document.getElementById("go-office"), frame: document.getElementById("office-frame"), src: "office" },
    board: { link: document.getElementById("go-board"), frame: document.getElementById("board-frame"), src: "board" },
    term: { link: document.getElementById("go-term"), frame: null }
  };
  function view(which) {
    Object.keys(views).forEach(function (key) {
      var v = views[key], on = key === which;
      if (v.frame) {
        if (on && !v.frame.getAttribute("src")) v.frame.setAttribute("src", v.src);
        v.frame.hidden = !on;
      }
      v.link.classList.toggle("on", on);
      if (on) v.link.setAttribute("aria-current", "page"); else v.link.removeAttribute("aria-current");
    });
    document.body.classList.toggle("view-board", which !== "term");
    if (which === "term") {
      requestAnimationFrame(function () {
        refit();
        if (active && tabs[active]) tabs[active].term.focus();
      });
    }
  }
  Object.keys(views).forEach(function (key) {
    views[key].link.addEventListener("click", function (e) { e.preventDefault(); view(key); });
  });

  document.getElementById("new-tab").addEventListener("click", newTab);
  window.addEventListener("resize", relayout);
  if (window.ResizeObserver) new ResizeObserver(refit).observe(panesEl);
  relayout();
  emptyEl.hidden = false;
  setStatus("0 個終端");
})();
