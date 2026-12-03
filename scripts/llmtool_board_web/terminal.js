// GUI Terminal page (#3416): tabs of interactive terminals on this Mac.
// Each tab is a session of the terminal host (scripts/llmtool_term.py). The
// session keeps running when this page reloads, closes or loses its
// connection; the page re-attaches and the host replays the recent output.
(function () {
  "use strict";
  var tabsEl = document.getElementById("tabs");
  var panesEl = document.getElementById("panes");
  var emptyEl = document.getElementById("empty");
  var statusEl = document.getElementById("term-status");
  var tabs = {};          // id -> {info, tab, pane, term, fit, ws, retry, closing, note}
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
    var t = { info: info, retry: 0, closing: false };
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
    if (info.alive === false) ended(t, info.exit_code);
    else connect(t);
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
    ws.onopen = function () {
      t.retry = 0;
      t.term.reset();          // the host replays the recent output from the start
      t.tab.classList.remove("off");
      note(t, "");
    };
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
      // The session keeps running on the Mac; try again with a growing pause.
      t.tab.classList.add("off");
      var wait = Math.min(10, 1 + t.retry++);
      note(t, "連線中斷，" + wait + " 秒後重新接回（程式仍在 Mac 上執行）");
      setTimeout(function () { if (tabs[t.info.id] === t && !t.ws) connect(t); }, wait * 1000);
    };
  }

  function ended(t, code) {
    t.tab.classList.add("ended");
    t.tab.classList.remove("off");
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
    try { localStorage.setItem("llmtool-term-active", id); } catch (e) { /* none */ }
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
    call("term-close", { id: id }).then(function () { removeTab(id); });
  }

  // ---- sync with the host (tabs opened in another window, ended shells) ------
  function sync(first) {
    return fetch("term-list", { cache: "no-store" }).then(function (r) { return r.json(); })
      .then(function (a) {
        if (!a.ok) { setStatus("終端服務無法使用"); return; }
        var seen = {};
        a.sessions.forEach(function (info) {
          seen[info.id] = true;
          var t = tabs[info.id];
          if (!t) { makeTab(info); return; }
          if (t.info.title !== info.title) {
            t.info.title = info.title;
            t.name.textContent = info.title;
            t.head.textContent = info.title;
          }
          if (info.alive === false && !t.tab.classList.contains("ended")) ended(t, info.exit_code);
        });
        order.slice().forEach(function (id) { if (!seen[id]) removeTab(id); });
        emptyEl.hidden = order.length > 0;
        setStatus(order.length + " 個終端");
        if (first) {
          var want = null;
          try { want = localStorage.getItem("llmtool-term-active"); } catch (e) { want = null; }
          if (want && tabs[want]) show(want);
          else if (order.length) show(order[0]);
        }
      }).catch(function () { setStatus("連不到白板服務"); });
  }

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

  document.getElementById("new-tab").addEventListener("click", newTab);
  window.addEventListener("resize", relayout);
  if (window.ResizeObserver) new ResizeObserver(refit).observe(panesEl);
  relayout();
  sync(true).then(function () { setInterval(function () { sync(false); }, 5000); });
})();
