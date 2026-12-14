// Advisor meeting room page. It reads meeting.json and sends three POSTs:
// meeting-new, meeting-answer and meeting-stop. Every advisor text is shown as
// written, through textContent only.
(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  var WHO = { claude: "Claude 顧問", codex: "Codex 顧問", owner: "你" };
  var KIND = { topic: "題目", independent: "獨立作答", exchange: "回應對方", answer: "讀過你的回答後",
    conclusion: "結論草稿", confirmation: "對結論的確認" };
  var STATUS = { AGREE: "同意", DISAGREE: "不同意", QUESTION_FOR_OWNER: "要問你", UNKNOWN: "未標明" };
  var ERRORS = { MEETING_BUSY: "已經有一場會議在進行，等它結束或先停止它。",
    MEETING_TEXT_INVALID: "內容不能空白，也不能超過 8000 字。",
    ADVISOR_MESSAGE_INVALID: "內容含有不能送出的字元。",
    ADVISOR_MESSAGE_SENSITIVE: "內容看起來含有密碼或金鑰，沒有送出。",
    ADVISOR_SCREEN_UNAVAILABLE: "憑證檢查載入失敗，沒有送出。",
    MEETING_NOT_WAITING: "這場會議現在不是在等你回答。", MEETING_NOT_OPEN: "這場會議已經結束。" };
  var current = (location.hash || "").slice(1), timer = null, shown = "";

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }
  function when(iso) {
    var d = new Date(iso);
    return isNaN(d) ? "" : d.toLocaleString("zh-TW", { hour12: false, month: "numeric", day: "numeric",
      hour: "2-digit", minute: "2-digit" });
  }
  function label(m) {
    if (m.state === "RUNNING") return ["進行中", "run"];
    if (m.state === "WAITING_OWNER") return ["等你回答", "ask"];
    if (m.state === "FAILED") return ["失敗", "bad"];
    if (m.state === "STOPPED") return ["已停止", ""];
    if (m.state === "INTERRUPTED") return ["已中斷", "bad"];
    return { AGREED: ["有共識", "ok"], DISAGREED: ["沒有共識", "ask"],
      CONCLUSION_DISPUTED: ["結論有異議", "ask"], NEEDS_OWNER: ["還要問你", "ask"] }[m.outcome] || ["結束", ""];
  }
  function progress(m, limits) {
    if (m.state !== "RUNNING") return "";
    var round = /^round (\d+)$/.exec(m.phase || "");
    if (round) return "第 " + round[1] + " 輪互相回應中（最多 " + limits.rounds + " 輪）";
    return { independent: "兩位顧問各自獨立作答中，互相看不到對方", answer: "兩位顧問正在讀你的回答",
      conclusion: "Claude 顧問寫結論，Codex 顧問確認中", stopping: "這一步跑完就停止" }[m.phase] || "";
  }
  function speech(who, text, note) {
    var box = el("div");
    var head = el("div", "who " + who, WHO[who] || who);
    if (note) head.appendChild(el("span", "s", note));
    box.appendChild(head);
    box.appendChild(el("p", "text", text));
    return box;
  }
  function sides(positions) {
    var grid = el("div", "sides");
    ["claude", "codex"].forEach(function (who) {
      if (positions && positions[who]) grid.appendChild(speech(who, positions[who]));
    });
    return grid;
  }

  function drawList(meetings) {
    var list = $("list");
    list.textContent = "";
    $("list-empty").hidden = meetings.length > 0;
    meetings.forEach(function (m) {
      var button = el("button", m.id === current ? "on" : "");
      button.type = "button";
      button.appendChild(el("span", "t", m.topic));
      button.appendChild(el("span", "s", label(m)[0] + " · " + when(m.created_at)));
      button.addEventListener("click", function () { select(m.id); });
      var item = el("li");
      item.appendChild(button);
      list.appendChild(item);
    });
  }

  function drawMeeting(m, limits) {
    $("none").hidden = !!m;
    $("meeting").hidden = !m;
    if (!m) return;
    var stamp = m.id + "|" + m.updated_at;
    if (stamp === shown) return;             // unchanged: keep what the Owner is typing or reading
    shown = stamp;
    var state = label(m);
    $("state").textContent = state[0];
    $("state").className = "chip " + state[1];
    $("progress").textContent = progress(m, limits);
    $("stop").hidden = !(m.state === "RUNNING" || m.state === "WAITING_OWNER") || m.phase === "stopping";
    $("m-topic").textContent = m.topic;

    var asking = m.state === "WAITING_OWNER";
    $("ask").hidden = !asking;
    if (asking) {
      $("questions").textContent = "";
      m.questions.forEach(function (q) { $("questions").appendChild(speech(q.speaker, q.text)); });
    }

    var result = $("result"), body = $("result-body"), title = "", note = "";
    body.textContent = "";
    result.className = "card";
    if (m.state === "DONE" && m.outcome === "AGREED") {
      title = "結論（雙方同意）";
      note = "這是兩位顧問的建議，不是正式審查，也不是已經做出的決定。";
      result.className = "card ok";
      body.appendChild(speech("claude", m.conclusion.text, "起草"));
      body.appendChild(speech("codex", m.conclusion.confirmation, "確認"));
    } else if (m.state === "DONE" && m.outcome === "CONCLUSION_DISPUTED") {
      title = "結論草稿有異議";
      note = "雙方都說同意，但 Codex 顧問不接受 Claude 顧問寫的結論。請看兩邊原文後決定。";
      body.appendChild(speech("claude", m.conclusion.text, "起草"));
      body.appendChild(speech("codex", m.conclusion.confirmation, "異議"));
    } else if (m.state === "DONE" && m.outcome === "DISAGREED") {
      title = "討論 " + limits.rounds + " 輪後沒有共識";
      note = "下面是雙方最後的立場，由你決定。";
      body.appendChild(sides(m.positions));
    } else if (m.state === "DONE" && m.outcome === "NEEDS_OWNER") {
      title = "顧問還有問題要問你";
      note = "一場會議只能問你一次。請看下面的問題，帶著答案另開一場會議。";
      m.questions.forEach(function (q) { body.appendChild(speech(q.speaker, q.text)); });
    } else if (m.state === "FAILED") {
      title = "會議沒有跑完";
      note = "原因：" + (m.error || "UNKNOWN") + "。已經完成的部分在下面的討論過程裡。";
    } else if (m.state === "INTERRUPTED") {
      title = "會議被中斷";
      note = "白板服務重新啟動，這場會議沒有跑完。已經完成的部分在下面的討論過程裡。";
    } else if (m.state === "STOPPED") {
      title = "會議已停止";
      note = "已經完成的部分在下面的討論過程裡。";
    }
    result.hidden = !title;
    $("result-title").textContent = title;
    $("result-note").textContent = note;

    var entries = $("entries");
    entries.textContent = "";
    $("log-count").textContent = m.entries.length;
    m.entries.forEach(function (e) {
      var parts = [KIND[e.kind] || e.kind];
      if (e.kind === "exchange") parts.push("第 " + e.round + " 輪");
      if (e.status) parts.push(STATUS[e.status] || e.status);
      parts.push(when(e.at));
      var row = speech(e.speaker, e.text, parts.join(" · "));
      row.className = "entry";
      entries.appendChild(row);
    });
  }

  function refresh() {
    clearTimeout(timer);
    fetch("meeting.json" + (current ? "?id=" + encodeURIComponent(current) : ""), { cache: "no-store" })
      .then(function (reply) { if (!reply.ok) throw new Error(reply.status); return reply.json(); })
      .then(function (data) {
        $("problems").hidden = true;
        $("pulse").classList.remove("stale");
        $("stamp").textContent = "更新於 " + new Date().toLocaleTimeString("zh-TW", { hour12: false });
        var open = data.meetings.some(function (m) { return m.state === "RUNNING" || m.state === "WAITING_OWNER"; });
        $("start").disabled = open;
        $("new-note").textContent = open ? "一次只開一場；等目前這場結束或先停止它。" : "";
        if (current && !data.meeting) current = "";
        drawList(data.meetings);
        drawMeeting(data.meeting, data.limits);
        timer = setTimeout(refresh, open ? 2000 : 15000);
      })
      .catch(function () {
        $("pulse").classList.add("stale");
        $("problems").hidden = false;
        $("problems").textContent = "讀不到會議室資料；白板服務可能沒有在跑。";
        timer = setTimeout(refresh, 5000);
      });
  }
  function select(id) {
    current = id;
    shown = "";
    history.replaceState(null, "", "#" + id);
    refresh();
  }
  function send(name, payload, note, done) {
    note.textContent = "";
    fetch(name, { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload) })
      .then(function (reply) { return reply.json(); })
      .then(function (data) {
        if (data.ok) done(data); else note.textContent = ERRORS[data.error] || ("沒有成功：" + data.error);
      })
      .catch(function () { note.textContent = "沒有送出；白板服務可能沒有在跑。"; });
  }

  $("new").addEventListener("submit", function (e) {
    e.preventDefault();
    send("meeting-new", { topic: $("topic").value }, $("new-note"), function (data) {
      $("topic").value = "";
      select(data.id);
    });
  });
  $("answer-form").addEventListener("submit", function (e) {
    e.preventDefault();
    send("meeting-answer", { id: current, answer: $("answer").value }, $("answer-note"), function () {
      $("answer").value = "";
      shown = "";
      refresh();
    });
  });
  $("stop").addEventListener("click", function () {
    send("meeting-stop", { id: current }, $("progress"), function () { shown = ""; refresh(); });
  });
  refresh();
})();
