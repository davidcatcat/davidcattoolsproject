# GUI Monitor Boundary Record: Browser Pages (`board`, `office`, `home`)

Scope: the three read-only browser pages of the llmtool GUI monitor (`board`, `office`, `home`) under `scripts/llmtool_board_web/` and their HTTP delivery in `scripts/llmtool_board.py` (`BoardRequestHandler`, `BOARD_CSP`, `STATIC`). The interactive `terminal` page (`terminal.html`, `terminal.js`, `terminal.css`, `llmtool_board_term.py`) is outside this record.

## 1. Server Delivery and Security Headers

- **`scripts/llmtool_board.py` — `BoardRequestHandler._route` and `_handle_get_or_head`**:
  - All routes are served under `/<token>/` on `127.0.0.1` (`make_board_server`), where `<token>` is checked with `hmac.compare_digest` (`_route`).
  - `GET`/`HEAD` routes for these pages:
    - `""` or `"home"` → `home.html` (`_send_page(..., BOARD_CSP, ...)`)
    - `"office"` → `office.html` (`_send_page(..., BOARD_CSP, ...)`)
    - `"board"` → `board.html` (`_send_page(..., BOARD_CSP, ...)`)
    - `"board.json"` → `self.server.get_bytes()` as `application/json`
    - `STATIC` files (`board.js`, `board.css`, `home.js`, `home.css`, `office.js`, `office.css`) → served with `text/javascript; charset=utf-8` or `text/css; charset=utf-8`.
- **`scripts/llmtool_board.py` — `BoardRequestHandler._send_page` and `BOARD_CSP`**:
  - Sets `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, and `Content-Security-Policy: default-src 'none'; frame-ancestors 'self'; form-action 'none'; script-src 'self'; style-src 'self'; connect-src 'self'`.
- **`scripts/llmtool_board.py` — `BoardRequestHandler.do_POST`**:
  - Accepts `POST` only for `term-new`, `term-rename`, `term-close`; all other `POST` routes return `405 Method Not Allowed`.

## 2. Scripts, Styles, and Vendored Files per Page

### 2.1 `board` (`scripts/llmtool_board_web/board.html`)
- **Styles**: `<link rel="stylesheet" href="board.css">` (relative URL, same `/<token>/` origin).
- **Scripts**: `<script src="board.js"></script>` (relative URL, same `/<token>/` origin).
- **Inline code**: none (no inline `<script>`, no inline `<style>`, no `style=""` attributes).
- **Navigation links** (`<nav class="pages">`): `./`, `office`, `board`, `terminal` (all relative same-origin links).

### 2.2 `office` (`scripts/llmtool_board_web/office.html`)
- **Styles**: `<link rel="stylesheet" href="board.css">` and `<link rel="stylesheet" href="office.css">` (relative URLs, same `/<token>/` origin).
- **Scripts**: `<script src="office.js"></script>` (relative URL, same `/<token>/` origin).
- **Inline code**: none.
- **Navigation links** (`<nav class="pages">`): `./`, `office`, `board`, `terminal`.

### 2.3 `home` (`scripts/llmtool_board_web/home.html`)
- **Styles**: `<link rel="stylesheet" href="board.css">`, `<link rel="stylesheet" href="office.css">`, and `<link rel="stylesheet" href="home.css">` (relative URLs, same `/<token>/` origin).
- **Scripts**: `<script src="home.js"></script>` (relative URL, same `/<token>/` origin).
- **Inline code**: none.
- **Navigation links**: `<nav class="pages">` (`./`, `office`, `board`, `terminal`) and door links created in `scripts/llmtool_board_web/home.js` `build()` (`office`, `board`, `terminal`).

### 2.4 Vendored Third-Party Files
- None of `board`, `office`, or `home` load any vendored third-party files (`VENDOR` in `scripts/llmtool_board.py` is used only by the separate `terminal` page).

## 3. Server Routes Called and Polling Frequency

- **`board` (`scripts/llmtool_board_web/board.js` — `poll()`)**:
  - Calls `fetch("board.json", { cache: "no-store" })` on initial load and via `setTimeout(poll, document.hidden ? POLL_MS * 4 : POLL_MS)` where `POLL_MS = 3000` (every 3 s while visible; every 12 s while `document.hidden` is true).
- **`office` (`scripts/llmtool_board_web/office.js` — `poll()`)**:
  - Calls `fetch("board.json", { cache: "no-store" })` on initial load and via `setTimeout(poll, away ? POLL_MS * 4 : POLL_MS)` where `POLL_MS = 3000` and `away = document.hidden || (frame && frame.hidden)` (`frame = window.frameElement`) (every 3 s while visible; every 12 s while hidden or in a hidden frame).
- **`home` (`scripts/llmtool_board_web/home.js` — `poll()`)**:
  - Calls `fetch("board.json", { cache: "no-store" })` on initial load and via `setTimeout(poll, away ? POLL_MS * 4 : POLL_MS)` where `POLL_MS = 5000` and `away = document.hidden || (frameEl && frameEl.hidden)` (`frameEl = window.frameElement`) (every 5 s while visible; every 20 s while hidden or in a hidden frame).
- **Other requests**: None of the three pages make any `POST`, `XMLHttpRequest`, `WebSocket`, `EventSource`, or `sendBeacon` requests. In `scripts/llmtool_board_web/board.js` `fillDetail()`, an Issue card renders a user-clickable `<a href="https://github.com/davidcatcat/davidcattoolsproject/issues/<c.issue>" target="_blank" rel="noopener noreferrer">` anchor; this is a user-initiated navigation link, not an automatic request.

## 4. Data Shown and Placement of Record-Derived Text

Server-side in `scripts/llmtool_board.py`, `summarize()`, `github_extra()`, and `Board.refresh()` construct `board.json` from TaskStore records, local process tables, and read-only GitHub GraphQL queries; free-text fields (`title`, `goal`, `reset`) pass through `_text()` (`monitor._state_redact()` + whitespace collapse + length cap), and code/identifier fields are validated against regexes (`CODE`, `ROUTE`, `MODEL`, `HEX32`, `SESSION`).

### 4.1 `board` (`scripts/llmtool_board_web/board.js`)
- **`buildColumns(columns)`**: reads `d.columns` (`c.title` placed as `textContent` in `.col-head > span`; `c.key` used for column lookup and `STAGE` map).
- **`render(d)` and `fill(node, c)`**:
  - Places Issue cards (`c.kind === "issue"`) in `#col-blocked`, `#col-external`, or `#board` columns: `c.short` (`.top .id`), `c.title` (`.title`), `c.waiting_seconds` via `dur()` (`.chips`), `c.merged_part` (`.chips`), and `node.title` tooltip.
  - Places Task cards: `c.pr` (`.top .main`), `c.issue` (`.top`), `c.short` (`.top .id`), `c.title` (`.title`), `c.wait` / `c.step_text` / `c.step` (`.step`), `STAGE[c.stage]` (`.chips`), `c.column_seconds` via `dur()` (`.chips` and `.title`), `c.route` and `c.model` (`.chips`), `c.repairs` (`.chips`), `c.review_version` / `c.review_by` / `c.verdict` (`.chips`), `c.debugs` (`.chips`), `c.ci` via `ciChips()` (`.chips` and `c.title`), `c.work_seconds` via `dur()` (`.chips`), `c.running` (`.live` dot `title`), and `c.step` + `c.last` via `clock()` (`node.title`).
  - Updates column counts (`cols[k].count`), `#blocked-empty`, and `#external-empty`.
- **`options()`, `issueOptions()`, `uniq()` (called in `poll()`)**: populates `<select>` options in `#f-project` (`c.project`), `#f-issue` (`c.issue`, `c.title`), and `#f-route` (`c.route`).
- **`fillDetail(c)` (inside `#drawer` / `#detail`)**:
  - `<h2>`: `c.title`.
  - `.kv` grid: for Issue cards, `c.short`, `c.started` (`clock`), `c.waiting_seconds` (`dur`), `c.merged_open`/`c.merged_part`, and GitHub Issue `<a>` link (`c.issue`, `c.short`). For Task cards, column title, `c.step_text`, `c.step`, `c.stage`, `c.column_seconds`, `c.review_version`, `c.review_by`, `c.debugs`, `c.lead`/`c.id`, `c.issue`, `c.pr`, `c.route`, `c.model`, `c.repairs`, `c.verdict`, `c.ci` (`ciText`), `c.work_seconds`, `c.dev_seconds`, `c.last`, `c.waiting_seconds`, `c.running`, `c.project`, `c.line`, `c.tasks`.
  - `.goal`: `c.goal` (`el("div", "goal", c.goal)`).
  - `ul.log`: `c.events` (`clock(e.at)` in `<time>`, `e.text` via `document.createTextNode(e.text)`, `e.kind` in `li.className`).
- **`poll()`**: `#stamp` (`d.now` via `clock()` and age via `dur()`), `#problems` (`d.problems.join("；")`), `#foot` (`d.active_hours`, `d.done_hours`, `d.counts.*`).

### 4.2 `office` (`scripts/llmtool_board_web/office.js`)
- **`ticket(c, extra)`**: renders `<button class="tk">` with `data-id` = `c.id`, `.t` = `label(c)` (`#issue`, `PR #pr`, or `c.short`), `.n` = `"×" + c.repairs`, and `t.title` = `c.title || ""`.
- **`drawWall(m, d)` and `drawHost(h)`**: `.wall .sum` (`d.counts.*`, `d.done_hours`), `.nb-blocked` (`m.blocked.length` and `tickets()`), `.nb-external` (`m.external.length` and `x.wait` category counts), `.nb-host` (`d.host.load`, `d.host.cores`, `d.host.disk`, `d.host.free_gb`).
- **`drawInbox(m, d)`**: `m.inbox.length` and `tickets(m.inbox, CAP.inbox)` (Issue cards).
- **`drawPm(m, d)`**: `d.pm.line`, `d.pm.state` (mapped via `PM_SAY`), `m.pm.length`, and `tickets(m.pm, CAP.pm)`.
- **`drawDev(m, devs)`**: `m.dev.length` and per-route desks (`v.title`, `ticket(c)`, running/waiting counts).
- **`drawRest(m, devs)`**: idle developer count, `v.title`, and `v.quota` (`"（等額度）"`).
- **`drawTest(m)`**: `m.test.length`, `m.ec2`, `Object.keys(m.ciRunning).length`, and `tickets(m.test, CAP.test)`.
- **`drawReview(m)`**: `m.review.length`, grouped by `c.review_by`, active `label(now[0])` in speech bubble, `tickets(list, CAP.reviewer)` and `tickets(loose, CAP.loose)`.
- **`drawRepair(m, devs)`**: `m.repair.length`, running repair `ticket(x.c)` with `x.v.title`, and waiting `tickets(waiting, CAP.repair)`.
- **`drawShip(m, d)`**: `m.ship.length`, `tickets`, `c.ready` / `c.wait` / `c.step_text`, and `d.done_hours` / `d.counts.done`.
- **`showTip(node)` (inside `#tip`)**: `label(c)`, `c.issue`, `c.title`, zone name, `c.wait || c.step_text`, `c.column_seconds`, `c.route`, `c.model`, `c.review_version`, `c.review_by`, `c.verdict`, `c.repairs`, `c.running`.
- **`poll()`**: `#stamp` (`d.now`, age via `dur()`), `#problems` (`d.problems.join("；")`).

### 4.3 `home` (`scripts/llmtool_board_web/home.js`)
- **`drawWall(d, days)`**: `.motto` (`d.stats.days` yesterday `merged`/`closed`, `d.issues_open`, `d.counts.blocked`), `.nb-host` (`d.host.load`, `d.host.cores`, `d.host.disk`, `d.host.free_gb`).
- **`drawFrames(d, days)`**: 6 frames showing `y.merged`/`before.merged`, `d.issues_open`/`y.opened`/`y.closed`, `d.stats.open_prs`, `d.counts.done`/`d.done_hours`, `d.counts.blocked`, `d.counts.external`.
- **`drawProg(d)`**: top 6 open Issues with cards in `d.cards` (`#<issue>`, `done/total` progress bar and state).
- **`drawStats(d, days)` and `plot(days, keys)`**: 7-day bar charts of `opened`, `closed`, `merged`, and `r.day` labels from `d.stats.days`.
- **`drawNotice(d)`**: up to 5 auto-generated notice pins from blocked cards (`label(c)`, `waiting_seconds`), `d.pm` (`line`, `state`), stuck external cards (`label(c)`), `d.host` (`disk`, `free_gb`, `load`, `cores`), ready-to-merge cards (`label(c)`), and `d.problems.slice(0, 2)`.
- **`drawDuty(d)`**: `d.pm` (`line`, `state` via `PM_SAY`), 4 Developer routes (`ROUTES` from `d.cards`), 2 Reviewers (`REVIEWERS` from `d.cards`).
- **`poll()`**: `#stamp` (`d.now`, age via `hours()`), `#problems` (`d.problems.join("；")`).

## 5. Browser Storage per Page

- **`board` (`scripts/llmtool_board_web/board.js`)**:
  - Uses `localStorage` (wrapped in `try/catch`) solely for UI display preferences:
    - `"llmtool-board-theme"`: `"dark"` or `"light"` (top-level theme setup and `#theme` click listener).
    - `"llmtool-board-done-folded"` and `"llmtool-board-issues-folded"`: `"1"` or `"0"` (`addFold()` for `c.key === "done" || c.key === "issues"`).
    - `"llmtool-board-external-folded"`: `"1"` or `"0"` (`buildColumns()` for `#external-fold`).
  - Stores no cookies, `sessionStorage`, `IndexedDB`, Cache API entries, Service Workers, tokens, or Task data.
- **`office` (`scripts/llmtool_board_web/office.js`)**:
  - Stores nothing in browser storage (`localStorage`, `sessionStorage`, cookies, `IndexedDB`, Cache API, Service Worker are unused); state is held only in module-scoped JS variables.
- **`home` (`scripts/llmtool_board_web/home.js`)**:
  - Stores nothing in browser storage (`localStorage`, `sessionStorage`, cookies, `IndexedDB`, Cache API, Service Worker are unused); state is held only in module-scoped JS variables.

## 6. Verification of Code Properties

1. **Record-derived text cannot become markup or script**:
   - **Holds.** In `board.js`, `office.js`, and `home.js`, `el()` sets `node.textContent = String(text)`, and `board.js` `fillDetail()` also uses `document.createTextNode(e.text)`. Tooltip strings use `.title`. None of the three JS files use `innerHTML`, `outerHTML`, `insertAdjacentHTML`, `document.write`, `eval`, `new Function`, or string-argument timers. `BOARD_CSP` in `scripts/llmtool_board.py` enforces `script-src 'self'; style-src 'self'; default-src 'none'`.
2. **Code loaded only from board server and requests sent only to it**:
   - **Holds.** All `<link>` and `<script>` tags in `board.html`, `office.html`, and `home.html` use relative paths on the same `/<token>/` origin; all JS network calls are `fetch("board.json", { cache: "no-store" })`; `BOARD_CSP` restricts `script-src 'self'`, `style-src 'self'`, and `connect-src 'self'`. (The GitHub Issue `<a href="https://github.com/...">` in `board.js` `fillDetail()` is a user-clicked navigation link, not code loading or a background request.)
3. **Read-only behavior**:
   - **Holds.** None of `board`, `office`, or `home` send `POST` requests, mutate Tasks, dispatches, reviews, merges, or GitHub state, and `BOARD_CSP` sets `form-action 'none'`. All controls (filters, theme, fold, detail drawer, ticket tip, fullscreen, navigation links) are local UI actions.
4. **Missing values shown as `UNKNOWN` (not guessed) and failed/malformed responses leave page usable**:
   - **Partially holds; see shortfalls below.** Missing host/stats/time/PM/review values are explicitly shown as `UNKNOWN` (e.g., `dur()` in `board.js`/`office.js`, `hours()` and `setBig()` in `home.js`, `drawHost()` in `office.js`, `drawWall()`/`drawStats()` in `home.js`, `fillDetail()` in `board.js`). HTTP/network errors and invalid JSON syntax are caught by `.catch()` in `poll()`, keeping the existing DOM interactive and continuing the polling timer.

## 7. Shortfalls Against Code Properties

1. **`lastOk` updated before payload validation/rendering (`board.js` `poll()`, `office.js` `poll()`, `home.js` `poll()`)**:
   - In `scripts/llmtool_board_web/board.js` (line 521), `scripts/llmtool_board_web/office.js` (line 646), and `scripts/llmtool_board_web/home.js` (line 340), `lastOk = Date.now()` is set immediately after `if (d.loading)` and **before** accessing `d.cards`, `d.problems`, `d.counts`, or calling `render(d)`. If `board.json` returns valid JSON that is malformed (e.g., missing `cards`, `counts`, or `problems`), the resulting `TypeError` is caught by `.catch()` and polling continues with the previous DOM intact, **but** `lastOk` has already been refreshed so `#stamp` never enters the stale/error state (`"連不到白板服務"`), and on an initially malformed first response `#stamp` stays `"載入中…"` indefinitely.
2. **Missing `pm.line` on `home` (`home.js` `drawDuty()`)**:
   - In `scripts/llmtool_board_web/home.js` `drawDuty()` (line 292), `PM " + (pm.line || "")` renders `"PM "` when `pm.line` is empty, rather than `"PM UNKNOWN"` (contrast `scripts/llmtool_board_web/office.js` `drawPm()`, line 326, which uses `"PM " + (pm.line || "UNKNOWN")`).
3. **Unescaped `id` in `querySelector` on `office` (`office.js` `find()`)**:
   - In `scripts/llmtool_board_web/office.js` `find(id)` (line 508), `office.querySelector('.tk[data-id="' + id + '"]')` interpolates `c.id` directly into a CSS selector; a malformed `c.id` containing `"` or selector metacharacters would throw a `DOMException` during `motion()`.
4. **Client-side fallbacks to `0` or empty string instead of `UNKNOWN` on missing fields**:
   - `scripts/llmtool_board_web/board.js` `fill()` (lines 184–185) renders `c.route` and `c.model` directly without an `|| "UNKNOWN"` fallback (relying on `scripts/llmtool_board.py` `build_cards()` to populate `"UNKNOWN"`), and `poll()` (line 534) falls back `d.counts.ended || 0`.
   - `scripts/llmtool_board_web/office.js` `showTip()` (line 598) falls back `c.repairs || 0`.
   - `scripts/llmtool_board_web/home.js` `drawWall()` (line 173) and `drawFrames()` (lines 183–184) fall back `d.counts.blocked || 0` and `d.counts.external || 0`.
