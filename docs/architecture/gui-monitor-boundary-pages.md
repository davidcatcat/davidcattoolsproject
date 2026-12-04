# GUI board, office and home pages: boundary record

Issue #3447, part 2. This record describes the browser pages (`home`, `office`, `board`), the shared shape check (`board_check.js` and `board_fields.json` from fix C: PR #3496, PR #3492), and the server side of PR #3481 in `scripts/llmtool_board.py` (`asks` in `board.json`), as they stand on `main` at source SHA `eaad0812` (`eaad08120c1298654fce8b9eef9ed2e94a884f13`).

## 1. Scope and method

- **Code described:** the files of this Task's read list at `eaad08120c1298654fce8b9eef9ed2e94a884f13`:
  - `docs/architecture/gui-monitor-boundary-board.md` (part 1, written at `afd4fc8a`);
  - `scripts/llmtool_board.py`;
  - `scripts/llmtool_board_web/home.html`, `home.js`;
  - `scripts/llmtool_board_web/office.html`, `office.js`;
  - `scripts/llmtool_board_web/board.html`, `board.js`;
  - `scripts/llmtool_board_web/board_check.js`, `board_fields.json`;
  - `scripts/test_llmtool_board.py`.
- **Outside this record, not examined:** `board.css`, `office.css`, `home.css`, `terminal.html`, `terminal.js`, `terminal.css`, `vendor/*`, and `scripts/llmtool_monitor.py` at `eaad0812` (including `GitHubSource.refresh`, `owner_pending`, `ask_titles`, `_ask_text`, and `OwnerPending`, which part 1 did not cover).
- **Method:** written by reading the files above. No test was run, no server was started, and no Git command was run. Test names are given as pointers; that they pass is not claimed.
- **Note on v2 findings on head `637f6b2`:** the text of the three v2 review findings on `637f6b2` is not in this Task's `read_paths` or prompt. Every property of the new code at `eaad0812`—including fix C (`board_check.js` / `board_fields.json`), missing-value handling, PR #3481, DOM/CSP safety, and open shortfalls—is documented below with exact file and function citations, without guessing what the `637f6b2` review text stated.

## 2. Shared shape check and field table (fix C: PR #3496, PR #3492)

Every page that reads `board.json` (`home`, `office`, `board`) preloads `board_fields.json`, loads `board_check.js`, and then loads its own script (`home.html`, `office.html`, `board.html`; checked by `test_llmtool_board.py` `ServerTests.test_pages_load_the_field_table_and_shared_check_first`).

| Behaviour | File and function |
|---|---|
| Startup gate: each page calls `BoardCheck.load().then(poll, ...)` before any poll runs. If `board_fields.json` fails to load, `poll` never runs and `#stamp` shows a fixed error (`"讀不到欄位表，…暫不更新"`). | `home.js`, `office.js`, `board.js` (top-level IIFE init); `board_check.js` `load`. |
| Table load: `load()` fetches `"board_fields.json"` with `{ cache: "no-store" }`, parses JSON, and caches it in `table`. | `board_check.js` `load`, `TABLE_URL`. |
| Per-response gate: every `board.json` response (including the first and `loading: true` responses) is passed to `BoardCheck.check(d)`. If `BoardCheck.check(d).length` is non-zero, `poll` returns early without updating `data`, `lastOk`, `render(d)`, `stamp`, or `problems`; the previous view stays as it was. | `home.js` `poll`, `office.js` `poll`, `board.js` `poll`; `board_check.js` `check`. |
| Top-level and section validation: `check(payload)` requires `table` to be loaded and `payload` to be a plain object (`isObject`), then runs `sectionErrors(payload, "top_level", "top_level", payload.loading === true)`. | `board_check.js` `check`, `isObject`, `sectionErrors`. |
| Strict key and required-field checks: `sectionErrors` rejects any unexpected key not listed in `table.sections[sectionName]`. A missing key is an error if `!field.optional` or if `!isLoading && field.required_when_loaded`. | `board_check.js` `sectionErrors`; `board_fields.json`. |
| Value shape checks: `fieldError` allows `null` only when `spec.nullable === true`; allows `table.unknown_marker` (`"UNKNOWN"`) only when `spec.unknown === true` and `"string"` is in `spec.shapes`; otherwise requires `matchesShape` (`string`, finite `integer`, finite `number`, `boolean`, `array`, `object`). | `board_check.js` `fieldError`, `matchesShape`. |
| Recursive traversal: `nestedErrors` traverses every nested object and array element against `spec.section`, rejecting nested values that lack a `section`. Sections whose only key is `_entry` (e.g. `problem`) validate bare list elements and reject objects/arrays. | `board_check.js` `nestedErrors`, `sectionErrors`, `ENTRY_KEY`. |
| Unavailable-value helpers: `unavailable(v)` returns `v === null \|\| v === undefined`; `shown(v)` returns `table.unknown_marker` (`"UNKNOWN"`) when `unavailable(v)` is true, else `v`. | `board_check.js` `unavailable`, `shown`. |

## 3. Server side of PR #3481 in `scripts/llmtool_board.py` (asks in `board.json`)

Part 1 (`docs/architecture/gui-monitor-boundary-board.md`, at `afd4fc8a`) predated Owner asks in `board.json`. At `eaad0812`:

| Behaviour | File and function |
|---|---|
| `_AskSource` subclasses `monitor.GitHubSource` (`DEFAULT_GITHUB_REPO`), overriding `refresh_pr_checks` (sets `self.pr_checks = None`) and `refresh_ci` (returns `None`), so it refreshes only the comment/PR data behind open Owner asks. | `llmtool_board.py` `_AskSource`. |
| `owner_asks(pending, titles)` takes up to `ASKS_SHOWN` (20) newest items from `pending` (keeping oldest-first order among those 20) and formats each as `{ref, title, text, since, decide, ungated}`. `ref` (16 chars), `title` (120 chars), and `text` (200 chars via `monitor._ask_text`) pass through `_text` (`monitor._state_redact`, whitespace-collapsed, length-bounded). | `llmtool_board.py` `owner_asks`, `_text`, `ASKS_SHOWN`. |
| `CiSource.__init__` enables `self.read_asks = self._read_asks` only when neither custom `read` nor `read_extra` is passed (unless `read_asks` is explicitly given). `self.asks` starts as `None`. | `llmtool_board.py` `CiSource.__init__`. |
| `CiSource._read_asks` lazily constructs `_AskSource(monitor.DEFAULT_GITHUB_REPO)`, calls `self.github.refresh(force=True)`, raises `RuntimeError("owner asks")` if `read_failed` or not `successful_read`, and otherwise returns `owner_asks(self.github.pending, self.github.ask_titles)`. | `llmtool_board.py` `CiSource._read_asks`. |
| `CiSource.refresh` calls `self.read_asks()` when present; on any `Exception`, sets `self.asks = None` (never `[]`) and appends `"GITHUB_ASKS_UNAVAILABLE (<type>)：等你決定的事暫時讀不到"` to `self.problem`. | `llmtool_board.py` `CiSource.refresh`. |
| `Board.refresh` reads `asks = getattr(self.ci, "asks", None)`, includes `asks` in the `inputs` cache key, and writes `"asks": asks` in `board.json`. With `--no-github` (`ci=None`), `asks` is `None`. `render_text` and `render_tsv` do not read `asks`. | `llmtool_board.py` `Board.refresh`. |
| Tests: `test_open_owner_asks_reach_the_payload_and_a_failed_read_is_unknown` checks `owner_asks`, `CiSource` default isolation, `board.json` `"asks"`, and `None` on failure. | `test_llmtool_board.py` `PmStatusTests`. |

## 4. What PR #3481 added to the pages

### 4.1 Owner asks on the pages

- **`board.html` / `board.js`:**
  - `board.html` adds `<div class="lane-cards asks-row" id="col-asks" hidden></div>` inside `#blocked-lane` above `#col-blocked`, and `#blocked-empty` states `"✓ 目前沒有阻塞：沒有需要 PM 或 Owner 出手的工作"`.
  - `board.js` `render` checks `asksUnknown = BoardCheck.unavailable(d.asks)`. When `asksUnknown` is true, `#col-asks` renders one `.card.ask` reading `"★ 等你決定的事：" + BoardCheck.shown(d.asks) + "（讀不到）"`. When known and non-empty, `#col-asks` renders `d.asks.slice().reverse()` (newest first) as `.card.ask` elements regardless of the project/issue/route filters, updates each `data-since` wait timer from `d.now - a.since`, and adds `asks.length` to `cols.blocked.count`.
  - Clicking an ask card calls `board.js` `openAsk(a)`, which opens `#drawer` with `a.ref`, `a.title || "UNKNOWN"`, `a.text || "UNKNOWN"`, `clock(a.since)` and wait duration, reply instruction, optional `a.ungated` note, and a link `https://github.com/davidcatcat/davidcattoolsproject/issues/<digits>` (`target="_blank"`, `rel="noopener noreferrer"`).
- **`office.js`:**
  - `drawWall` checks `asksKnown = !BoardCheck.unavailable(d.asks)`. It sets `wall.blocked.num` to `m.blocked.length + asks.length` when known, or `BoardCheck.shown(d.asks)` (`"UNKNOWN"`) when unknown.
  - Inside `fill("blocked", ...)`, if `!asksKnown` it renders `"★ 等你決定的事：UNKNOWN（讀不到）"`; if `asksKnown && asks.length`, it renders `asks.slice().reverse()` as `.tk.hot.ask` pins `"★ 等你決定 " + a.ref`, each wrapped with `ask(pin, "owner:" + a.ref)`.
- **`home.js`:**
  - `askList(d)` returns `null` when `BoardCheck.unavailable(d.asks)`.
  - `drawWall` adds `asks.length` to `d.counts.blocked` in the motto; when `asks === null`, it writes `"等你決定的事 UNKNOWN（讀不到），阻塞數量不明"`.
  - `drawFrames` sets the `"blocked"` frame to `stuck + asks.length` (naming both Owner decisions and PM-handled cards), or `UNKNOWN` (`"有值讀不到，顯示 UNKNOWN"`) when `asks === null || typeof stuck !== "number"`.
  - `drawNotice` pushes a warning pin when `asks === null`, or a `"★ 要你決定 N 件：..."` pin listing up to 3 newest asks when `asks.length > 0`.

### 4.2 Figure and machine clicks (`office.js`)

- `office.js` `ask(node, key)` sets `data-info` and `title="點一下看它在做什麼"` on:
  - the PM figure (`drawPm`: `"pm"`),
  - Developer figures at desks (`drawDev`: `"work:" + c.id`) and repair benches (`drawRepair`: `"work:" + x.c.id`),
  - Developer figures on the sofa (`drawRest`: `"rest:" + v.route`),
  - Reviewer figures (`drawReview`: `"rev:" + who`),
  - the EC2 and GitHub CI machines (`drawTest`: `"m:ec2"`, `"m:ci"`),
  - Owner ask pins on the blocked wall (`drawWall`: `"owner:" + a.ref`).
- The document click listener (`office.js`) opens `showTip(node)` for `.tk[data-id]` (not `.ghost`), `showInfo(who)` for `[data-info]`, and hides `#tip` otherwise (as does `Escape`).
- `showInfo(node)` reads only from the latest accepted `data` snapshot in memory and writes to `#tip` via `el()` (`textContent`).

### 4.3 Where CI runs (`board.html`, `board.js`, `office.js`)

- **`board.html` / `board.js`:**
  - `board.html` provides `<button id="ci-now" type="button" class="ci-now">CI 執行中 0</button>`.
  - `board.js` `ciRunning(c)` returns true when `c.ci` exists, `c.column !== "done"`, and any check in `c.ci` equals `"running"`.
  - `board.js` `fill` toggles `.ci-run` on the card; `ciChips` renders `"running"` checks as `"CI 執行中：" + (CI_LABEL[k] || k)`.
  - `board.js` `render` updates `#ci-now` with `"CI 執行中 " + ciCount` and toggles `.on`. Clicking `#ci-now` toggles `body.show-ci`, updates `aria-pressed`, and scrolls the first visible `.card.ci-run:not(.hidden)` into view.
- **`office.js`:**
  - `sortInto(d)` records `m.ciRunning[c.pr] = 1` for non-`done` cards with `c.pr` and any `c.ci[k] === "running"`.
  - `drawTest(m)` renders the `"GitHub CI"` machine with `Object.keys(m.ciRunning).length` (`"N 個 PR 在跑"` or `"閒置"`).
  - `showInfo` for `"m:ci"` lists each non-`done` card with `c.pr` and running checks (`CI_NAME[k] || k`).

## 5. Requests, DOM sinks, storage and CSP

| Aspect | `home.html` / `home.js` | `office.html` / `office.js` | `board.html` / `board.js` |
|---|---|---|---|
| Network requests | `fetch("board_fields.json", { cache: "no-store" })` (`BoardCheck.load`); `fetch("board.json", { cache: "no-store" })` every 5 s, 20 s when hidden (`home.js` `poll`). | Same `board_fields.json` fetch; `board.json` every 3 s, 12 s when hidden (`office.js` `poll`). | Same `board_fields.json` fetch; `board.json` every 3 s, 12 s when `document.hidden` (`board.js` `poll`). |
| Write / interactive requests | None (no POST, PUT, DELETE, WebSocket). | None. | None. |
| DOM sinks | `el()` (`textContent = String(text)`), `canvas` `fillRect`, `style.width/height/background/transform`. No `innerHTML`, `outerHTML`, `insertAdjacentHTML`, `eval`, `document.write`, `new Function`, `window.open`, `postMessage`, `WebSocket`. | Same (`el()` `textContent`, `canvas` `fillRect`, `style.*`, `animate()`). No HTML/eval/WS sinks. | Same (`el()` `textContent`, `document.createTextNode`, `style.*`). No HTML/eval/WS sinks. |
| External links | None (only relative `./`, `office`, `board`, `terminal` in HTML and doors). | None (only relative links in HTML). | `https://github.com/davidcatcat/davidcattoolsproject/issues/<digits>` in `fillDetail` (issue cards) and `openAsk` (ask cards, digits stripped from `a.ref`), both with `target="_blank"` and `rel="noopener noreferrer"`. |
| Browser storage | None. | None. | `localStorage` only for `llmtool-board-theme`, `llmtool-board-done-folded`, `llmtool-board-issues-folded`, `llmtool-board-external-folded`. |
| HTML & CSP | No inline `<script>`, no `style=` attributes (`home.html`; `test_llmtool_board.py` `ServerTests.test_page_and_files_need_the_token`). Served with `BOARD_CSP` and `Referrer-Policy: no-referrer` (`llmtool_board.py` `_handle_get_or_head`, `_send_page`). | Same (`office.html`; `ServerTests.test_page_and_files_need_the_token`). | Same (`board.html`). |

## 6. Code properties

### P1. Reachable only from this machine; no access value or a foreign Host gets no board data
**Holds** on the server side (`docs/architecture/gui-monitor-boundary-board.md` §9 P1; `llmtool_board.py` `BoardRequestHandler._route`, `make_board_server`). The three pages make only same-origin relative requests (`board_fields.json`, `board.json`).

### P2. Read-only towards Task records and GitHub; changes no Task, dispatch, review or merge state
**Holds for the three pages:** `home.js`, `office.js`, and `board.js` issue only `GET` fetches to `board_fields.json` and `board.json`, have no forms (`form-action 'none'` in `BOARD_CSP`), and send no mutations. Server side: `_AskSource` and `CiSource._read_asks` read GitHub via `monitor.GitHubSource.refresh(force=True)` (outside this record, not examined).

### P3. A fact the code cannot establish shows as unknown; a bad record does not stop the server or leak into an error page
**Holds in the main paths via `board_check.js` + `board_fields.json`; open shortfalls and edge cases are S1–S7 below.**
- Every `board.json` response is validated against `board_fields.json` by `BoardCheck.check(d)` before rendering; invalid shapes are rejected and the previous view is kept (`home.js`, `office.js`, `board.js` `poll`).
- Nullable top-level fields (`stats`, `issues_open`, `asks`, `host.load`, `host.cores`, `host.disk`, `host.free_gb`) and nullable card fields (`started`, `work_seconds`, `dev_seconds`, `last`, `waiting_seconds`) are rendered as `UNKNOWN` (via `BoardCheck.shown`, `dur`, `clock`, `hours`, `setBig`) when `null`.
- Unreadable `asks` on the server sets `CiSource.asks = None` (never `[]`), and all three pages distinguish `null` from `[]`.

### P4. A browser on another site cannot read board data or make the server act
**Holds for the server and page scripts read:** `BOARD_CSP` sets `default-src 'none'; frame-ancestors 'self'; form-action 'none'; script-src 'self'; style-src 'self'; connect-src 'self'`, `Referrer-Policy: no-referrer` prevents leaking the access token when following GitHub links in `board.js`, and none of the three pages has an HTML-injection sink (`innerHTML` etc.) or makes cross-origin requests.

## 7. Shortfalls and missing-value cases

Every item below was found by reading the code at `eaad0812` (not by running tests or a browser).

| # | Property | Place | Finding |
|---|---|---|---|
| S1 | P3 | `board.js` `render` | When `d.asks` is `null` (`asksUnknown` is true), `asksBox` shows `"★ 等你決定的事：UNKNOWN（讀不到）"` and `#blocked-empty` stays hidden, **but** `cols.blocked.count.textContent` remains the integer count of blocked Task cards (e.g. `0`) rather than showing `UNKNOWN` (unlike `home.js` `drawFrames` and `office.js` `drawWall`). |
| S2 | P3 | `home.js` `drawWall`; `office.js` `drawHost` | `board_fields.json` allows any `integer` (or `null`) for `host.cores`. Both functions compute `cores = typeof h.cores === "number" && h.cores > 0 ? h.cores : null` and then `cores ? cores + " 核" : BoardCheck.shown(h.cores)`. If `h.cores` were `0`, `BoardCheck.shown(0)` would display `0` rather than `UNKNOWN` (server `os.cpu_count()` returns `None` or `>= 1`). |
| S3 | P3 | `home.js` `drawDuty` | When `pm.line` is `""`, `office.js` `drawPm` shows `"PM " + (pm.line || "UNKNOWN")`, whereas `home.js` `drawDuty` renders `"PM " + (pm.line || "")` (`"PM "`, without `UNKNOWN`), while its status text shows `PM_SAY[UNKNOWN]` (`"狀態不明"`). |
| S4 | P3 | `board.js` `fillDetail` | On a non-issue card, `fillDetail` renders `c.line === "UNKNOWN" ? c.line : "session " + c.line`, and `c.dev_seconds ? dur(c.dev_seconds) : "UNKNOWN"`. Because `board_fields.json` allows `""` for `card.line` (`unknown: true`), an empty `c.line` would display `"session "` (mitigated by `llmtool_board.py` `build_cards` setting `line: lead.get("line") or UNKNOWN`). A literal `0` in `c.dev_seconds` displays `"UNKNOWN"`. |
| S5 | P3 | `office.js` `showInfo` (`owner`) | When `a.title` is `""`, `board.js` `openAsk` displays `"UNKNOWN"`, whereas `office.js` `showInfo` passes `q.title || ""` (empty subtitle), while `q.text` uses `q.text || "UNKNOWN"`. |
| S6 | P3 | `home.js`, `office.js`, `board.js` `poll` | When `BoardCheck.check(d)` rejects a `board.json` response, `poll` returns early without updating `stamp` and without entering `.catch()`. If the server persistently returns HTTP 200 with a shape that fails `BoardCheck.check`, the page keeps the previous view and never marks `#stamp` stale (`"連不到白板服務"`). |
| S7 | P1–P4 | `test_llmtool_board.py`; CSS files; `llmtool_monitor.py` | `test_llmtool_board.py` tests HTML serving and script/table order, but runs no JavaScript or browser tests for `board_check.js`, `home.js`, `office.js`, or `board.js`. `board.css`, `office.css`, `home.css`, and `llmtool_monitor.py` at `eaad0812` (`_AskSource` base class and `owner_pending`) are outside this record, not examined. |
