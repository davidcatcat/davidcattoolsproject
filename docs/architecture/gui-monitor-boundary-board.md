# GUI board server: boundary record

Issue #3447, part 1. This record describes the GUI board server so that a formal Reviewer can check both this document and the code properties in section 8 at the PR head.

## 1. Scope and method

- Code described: `main` at `ef3408f5` (the Task's source SHA). The PR adds only this file, so the code at the PR head is the same code.
- The board server is `scripts/llmtool_board.py`. It takes its server part from `scripts/llmtool_monitor.py` (`StateServer`, `StateRequestHandler`, the process table, the Claude CLI registry reader, the GitHub reader, `_state_redact`). Its Terminal routes are in `scripts/llmtool_board_term.py`.
- Each statement names the file and the function or constant it describes. Line numbers are left out on purpose.
- This record was written by reading the code. No test was run and no server was started. A statement marked **UNKNOWN** is one the code in the read scope cannot establish.
- Files this record did not read, so nothing is said about their content:
  - `scripts/llmtool_term.py` (the terminal host that `llmtool_board_term.py` imports as `term`);
  - `tools/llmtool/llmtool/idle_route_reminder.py` (the `task_step` reader the board loads) and `tools/llmtool/llmtool/github_identity.py` (loaded by `llmtool_monitor.py` at import);
  - `scripts/llmtool_board_web/` pages other than `board.html` and `board.js` (that is `home.*`, `office.*`, `terminal.*`, `board.css`) and everything under its `vendor/` folder;
  - the parts of `llmtool_monitor.py` that the board does not call.

## 2. Address, caller and caller check

| Statement | File and function |
|---|---|
| The server binds `127.0.0.1` only. A bind to any other host raises `ValueError("SERVE_HOST_REFUSED")`. | `llmtool_monitor.py` `StateServer.__init__`; `llmtool_board.py` `make_board_server` passes `("127.0.0.1", port)`. |
| The port is `--port` (default 0, any free port). The printed URL is `http://127.0.0.1:<port>/<access value>/`. | `llmtool_board.py` `main`, `make_board_server`. |
| The access value ("token" in the code) is a path segment. Without `--new-token` it is read from `~/.local/state/llmtool/gui-board-token` when that file is owned by the current user, has no group or other permission bits, and matches `[A-Za-z0-9_-]{22,64}`. Otherwise a new value (`secrets.token_urlsafe(16)`) is written to that file with mode 0600. | `llmtool_board.py` `board_token`, `TOKEN_FILE`, `TOKEN_SHAPE`. |
| `make_board_server` called without a token (tests) uses a fresh `secrets.token_urlsafe(16)`. | `llmtool_board.py` `make_board_server`. |
| Every request first passes the Host check: the `Host` header must be present and, lower-cased and stripped, equal `127.0.0.1:<port>` or `localhost:<port>`. Otherwise the answer is 403 with the fixed body `Forbidden`. | `llmtool_monitor.py` `StateRequestHandler._check_host`, called first in `BoardRequestHandler._handle_get_or_head` and `BoardRequestHandler.do_POST`, and in the inherited `do_PUT`, `do_PATCH`, `do_DELETE`, `do_OPTIONS`. |
| After the Host check, the path must be `/<access value>/`, `/<access value>/<name>` or `/<access value>/vendor/<file>`. The value is compared with `hmac.compare_digest`. Any other path, a wrong value, or a `vendor/` name not in `VENDOR` gets 404 with the fixed body `Not Found`. | `llmtool_board.py` `BoardRequestHandler._route`, `VENDOR`. |
| No cookie, login or per-user identity exists. A caller is authenticated only by knowing the access value. | No `Set-Cookie` or similar header is set in `llmtool_board.py`, `llmtool_board_term.py` or `llmtool_monitor.py` (searched). |
| Terminal POST and WebSocket requests additionally need an `Origin` header equal to `http://127.0.0.1:<port>` or `http://localhost:<port>`. A missing or different Origin gets 403. | `llmtool_board_term.py` `same_origin`, used by `post` and `websocket`. |

## 3. Request methods and routes

All routes are under `/<access value>/`. The Host check comes first.

| Method | Route (name after the access value) | Answer | File and function |
|---|---|---|---|
| GET, HEAD | `` (empty), `home` | `home.html` | `BoardRequestHandler._handle_get_or_head`, `_send_page` |
| GET, HEAD | `board` | `board.html` | same |
| GET, HEAD | `office` | `office.html` | same |
| GET, HEAD | `terminal` | `terminal.html` with the Terminal CSP `board_term.page_csp` | `_send_terminal_page` |
| GET, HEAD | `board.json` | the last built payload (`Board.get_bytes`) as `application/json` | `_handle_get_or_head` |
| GET, HEAD | `board.js`, `board.css`, `home.js`, `home.css`, `terminal.js`, `terminal.css`, `office.js`, `office.css` | the file from `scripts/llmtool_board_web/` | `STATIC`, `_static` |
| GET, HEAD | `vendor/xterm.js`, `vendor/xterm.css`, `vendor/addon-fit.js`, `vendor/addon-unicode11.js` | the file from `scripts/llmtool_board_web/vendor/` | `VENDOR`, `_static` |
| GET only (HEAD gets 404) | `term-list` | the terminal host's session list | `llmtool_board_term.list_sessions` |
| GET only (HEAD gets 404) | `term-ws?id=&cols=&rows=` | WebSocket upgrade, then a two-way byte bridge to a terminal session | `llmtool_board_term.websocket` |
| POST | `term-new`, `term-rename`, `term-close` | a JSON body of at most 4096 bytes (`BODY_MAX`) is passed to the terminal host as `new`, `rename` or `close` with the keys `id`, `title`, `cols`, `rows` | `BoardRequestHandler.do_POST`, `llmtool_board_term.post` |
| POST | any other route | 405 with `Allow: GET, HEAD` | `do_POST` |
| PUT, PATCH, DELETE, OPTIONS | any | 405 with `Allow: GET, HEAD` after the Host check | `llmtool_monitor.py` `StateRequestHandler.do_PUT` and the others |

Other facts about the handler:

- Page and file routes are a fixed list. A name is served only when it is in `STATIC`, `VENDOR` or the `if` chain above, so a request cannot choose a file path (`_handle_get_or_head`).
- A request on the board, home, office, `board.json` and static routes never reads Task records, the process table or GitHub. It returns the payload that `Board.refresh` last built, through `Board.get_bytes`.
- Error answers have fixed text. `StateRequestHandler.send_error` is overridden to send `Error <code>` only, and `log_message` writes nothing, so the access value is not logged.
- Response headers set by `_send_reply` and `_send_page`: `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, and a `Content-Security-Policy`. No `Access-Control-*` header is set anywhere in the three files (searched).
- `ThreadingHTTPServer` runs each connection on its own daemon thread (`StateServer.daemon_threads`). No connection limit or socket timeout is set in this code.

## 4. Processes and commands it starts

In the server process:

- Threads (`llmtool_board.py` `main`): `Board.run_forever` (rebuilds the payload every `--interval` seconds, 2 to 60, default 3) and `CiSource.run_forever` (unless `--no-github`). Both are daemon threads. `llmtool_board_term.websocket` starts one more daemon thread per open terminal WebSocket (`host_to_page`).
- Code from this checkout is imported and run inside the server process:
  - `llmtool_monitor.py` `_checkout_llmtool_module("idle_route_reminder", "task_step")` imports `llmtool.idle_route_reminder` from `tools/llmtool` of this checkout (`llmtool_board.py` `_load_step_reader`), after checking that the module file is under that folder;
  - `llmtool_monitor.py` `_load_github_logins` loads `tools/llmtool/llmtool/github_identity.py` at import;
  - `llmtool_board.py` imports `llmtool_term` through `llmtool_board_term.py`. Its content is UNKNOWN.

Other processes started by code in the read scope:

| Command | Started by | Condition |
|---|---|---|
| `/bin/ps -A -o pid=,ppid=,pgid=,etime=,stat=,command=` (timeout 4 s, `shell=False`) | `llmtool_monitor.py` `run_ps`, through `ProcessTable.rows`, called from `Board._processes` | At least every `PS_FULL_EVERY` (15 s) and whenever the kernel read is unavailable. Between runs the table is rebuilt from a `sysctl` read on macOS (`_Sysctl`). |
| `/bin/ps -U <uids> -o ...` (timeout 4 s, `shell=False`) | `llmtool_monitor.py` `run_ps_users` | At most every `PS_MIN_GAP` (4 s), for a new process whose command the kernel read could not give. |
| `gh api graphql -f query=<query> [-f owner=... -f name=...]` (timeout `GITHUB_TIMEOUT` 20 s, `shell=False`) | `llmtool_monitor.py` `GitHubSource._graphql`, called from `llmtool_board.py` `CiSource._graphql` | Every `CI_REFRESH` (60 s) for two queries and every `STATS_REFRESH` (600 s) for one, unless `--no-github`. `--once` and `--text` run one refresh. `gh` is found with `shutil.which`. |
| `<tools/llmtool/.venv/bin/python> -I -c <probe> <nonce>` (timeout 15 s), then `os.execv` of that interpreter with the same arguments | `llmtool_monitor.py` `switch_to_checkout_venv`, `interpreter_loads_pyyaml`, called from `llmtool_board.py` under `if __name__ == "__main__"` | Only when this interpreter cannot load PyYAML, the mark `LLMTOOL_MONITOR_VENV_SWITCHED` is not set, and the venv interpreter proves it loads PyYAML. |
| The platform browser launcher, through `webbrowser.open(url)` | `llmtool_board.py` `main` | Only with `--open`. How the launcher passes the URL (which contains the access value) is outside this code: UNKNOWN. |
| A terminal host process, and whatever it starts for a terminal session | `llmtool_board_term.py` `_ask` and `websocket` call `term.ensure_host(state_dir)` | On `term-list`, `term-new`, `term-rename`, `term-close` and `term-ws`. What `ensure_host` starts and what a session runs are in `llmtool_term.py`: UNKNOWN. |

Apart from the terminal host (UNKNOWN), the board starts no `git`, no `llmtool` command and no provider or model call. Nothing in `llmtool_board.py` or `llmtool_board_term.py` calls `subprocess`. The `ps`, `gh` and interpreter commands above come from `llmtool_monitor.py`.

## 5. Local records and remote services it reads

Local reads:

| What | Where | File and function | Bound |
|---|---|---|---|
| Task records `<32 hex>.json` in the Task store | `~/.local/state/llmtool/tasks` (`monitor.LLMTOOL_TASKS`) | `llmtool_board.py` `TaskScan.scan`, `_read`, `step`; the directory listing, `stat` and `open(..., "rb")` | `read(64 << 20)`; only files changed within the window (`--active-hours` and `--done-hours`, plus 24 h) are read; a read is repeated only when inode, size or mtime changed. |
| Next-step code of each unfinished lead Task | the same records, through `idle_route_reminder.task_step(record, read_child)` | `TaskScan._step` | `read_child` reads only a repair Task's record by its 32-hex ID. What `task_step` itself does is UNKNOWN (not read). |
| Process table (all accounts' commands) | `ps` and `sysctl` | `Board._processes`, `llmtool_monitor.collect` | The board keeps only `drive_task`, `llmtool_run` and `job` of each process (`live_tasks`) and the CLI role (`running_clis`). |
| Claude CLI registry `<pid>.json`, and `jobs/<jobId>/state.json` next to it | `~/.claude/sessions`, `~/.claude-*/sessions` | `llmtool_board.py` `running_clis`; `llmtool_monitor.py` `claude_sessions`, `_claude_registered`, `_job_state`, `_live_by_session` | 64 KiB per file; the board keeps the first 8 characters of the session ID and a status word (`busy`, `idle`, `waiting`, else `running`). |
| Umbrella Issue list | `~/.local/state/llmtool/board-umbrella-issues.json` | `llmtool_board.py` `read_umbrellas` | 64 KiB; absent means none. |
| Access value | `~/.local/state/llmtool/gui-board-token` | `board_token` | 128 bytes. |
| Sub-PM lease file | `~/.local/state/llmtool/subpm-leases.json` | `GitHubSource.__init__` calls `_load_subpm_leases`; the board does not use the result | `O_NOFOLLOW`, regular file, 1 MiB. |
| Web files | `scripts/llmtool_board_web/` | `_static` | none |
| Mac load and disk | `os.getloadavg`, `os.cpu_count`, statfs of `~` | `llmtool_board.py` `host_status`, `llmtool_monitor.py` `_disk_volume_stats` | none |
| Terminal host answers | the terminal host's socket in `board_term.term.STATE_DIR` | `llmtool_board_term.py` `list_sessions`, `post`, `websocket` | JSON, frames up to `WS_MESSAGE_MAX` (1 MiB). The host is UNKNOWN. |

Remote services:

- GitHub only, through `gh api graphql` (never a direct HTTPS connection from the board: `GitHubSource` is built with its default `direct=False`, and `_graphql` uses only the `gh` runner). The repository is the constant `monitor.DEFAULT_GITHUB_REPO` (`davidcatcat/davidcattoolsproject`).
- Three query documents, all starting with `query`: `monitor.PR_CHECKS_QUERY` (open PRs' heads, changed paths, check runs), `GITHUB_EXTRA_QUERY` (100 recently closed PR numbers; open Issues, 100 newest, with number, title, creation time) and `stats_query` (counts of Issues opened and closed and PRs merged for the last 7 days, plus the open PR count). No `mutation` document exists in `llmtool_board.py`.
- `gh` uses the signed-in account of the person who started the server. The board does not read or store that credential.
- With `--no-github` no GitHub read happens.
- No other remote service is read in the scope of this record. The browser pages fetch only `board.json` from this server (`board.js` `poll`); the other pages were not read.

## 6. What it writes

| What | Where | File and function | When |
|---|---|---|---|
| Access value | `~/.local/state/llmtool/gui-board-token`, mode 0600, by temporary file in the same folder then `os.replace` | `board_token` | At first start, when the saved file is missing, readable by others, not owned by the user, badly shaped, or with `--new-token`. The folder is not created by this code. |
| Card list as TSV | `~/.local/state/llmtool/gui-board-latest.tsv` (`SNAPSHOT_FILE`), temporary file then `os.replace` | `Board.refresh`, `render_tsv`, `write_atomic` | When the text changes, in server mode only; not with `--once`, `--text` or `--no-snapshot`. A failed write (`OSError`) is ignored. |
| Terminal host state and sessions | `board_term.term.STATE_DIR` and whatever a session does | `llmtool_board_term.py` | UNKNOWN (host not read). |
| Standard output | the URL, `--once` JSON, `--text` table, the stop message | `main` | Always as the command line asks. |

The board code opens Task records, the umbrella file and the registry files only for reading. It writes no Task record, dispatch file, review file or merge state in the code of `llmtool_board.py`. It sends nothing to GitHub except the three read queries above.

## 7. What the pages receive

- `board.json` is built by `Board.refresh` and holds, per card: IDs, step codes, route, model, PR and Issue numbers, times, work-log lines made from codes and numbers, and the free texts `title`, `goal` and GitHub Issue titles.
- Those three free texts go through `_text`, which calls `monitor._state_redact` (the `SECRETISH` pattern), collapses white space and cuts to a fixed length. The screen is pattern based. Other text fields are checked against a fixed shape first (`CODE`, `ROUTE`, `MODEL`, `HEX32`); a value that does not match becomes `UNKNOWN` or empty (`_code`, `summarize`). The exception is `project` (see the smaller observations in section 9).
- `board.js` writes server data with `textContent`, `createTextNode` and attributes. It has no `innerHTML`, `eval` or `document.write` (searched). Its one link is built from an integer Issue number and the fixed repository URL, with `target=_blank` and `rel="noopener noreferrer"`. It stores only theme and fold flags in `localStorage`.
- Content-Security-Policy: `BOARD_CSP` for `home`, `board` and `office` (`default-src 'none'; frame-ancestors 'self'; form-action 'none'; script-src 'self'; style-src 'self'; connect-src 'self'`); `board_term.page_csp` for `terminal` (`frame-ancestors 'none'`, `style-src 'self' 'unsafe-inline'`, `frame-src 'self'`, `connect-src` own origin and `ws://127.0.0.1:<port>`, `ws://localhost:<port>`); and the monitor's policy (`frame-ancestors 'none'`) on JSON, files and errors. Scripts come only from this server in all three.

## 8. Code properties and findings

### P1. Reachable only from this machine; no access value or a foreign Host gets no board data

Holds, with the limits in S3.

- Bind: `StateServer.__init__` refuses any address but `127.0.0.1` (`ValueError`). Test: `ServerTests.test_only_loopback_binds`.
- Foreign Host: `_check_host` answers 403 before any route is looked at. Test: `ServerTests.test_read_only_and_loopback_host`.
- No or wrong access value: `_route` answers 404 for every route, including the home page, files and `board.json`. Test: `ServerTests.test_page_and_files_need_the_token` (paths `/`, `/board.json`, a changed value, `..`, `board.html/x`).
- Static and vendor names are fixed lists, so there is no path traversal through the URL.

### P2. Read-only towards Task records and GitHub; changes no Task, dispatch, review or merge state

Holds for the board, home and office pages and their data path. Does **not** hold for the server as a whole (S1). Also UNKNOWN for `task_step` (S9).

- The data path opens records only for reading, writes only the two files in section 6 outside the terminal, and sends GitHub only `query` documents.
- `main` ends with the text "白板已停止；沒有修改任何任務。" whatever happened, and `board.html` shows a "唯讀" label next to a "終端機" link. See S1.

### P3. A fact the code cannot establish shows as unknown; a bad record does not stop the server or leak into an error page

Holds in the main paths, with S4, S5, S6, S7 and S8 as gaps.

- A record that cannot be read or is not a JSON object becomes a card with step `RECORD_UNREADABLE` and no content from the file (`TaskScan.scan`, `TaskScan.step`; `except Exception` also covers `RecursionError` and a file over 64 MiB). Test: `ScanTests.test_unreadable_record_is_a_blocked_card`.
- A missing or failing step reader gives `UNKNOWN` (`TaskScan._step`, `_load_step_reader`); the page says `STEP_READER_UNAVAILABLE`. A step code that is not an upper-case code is `UNKNOWN`. A step code not listed in `STEP_COLUMN` is a blocked card that shows its code.
- Unreadable GitHub data leaves `badges`, `closed_prs`, `issues` and `stats` as `None`, and nothing moves because of them (`CiSource.refresh`, `ci_badges`, `place_external`, `apply_github`); the home page then shows `UNKNOWN`. The problem line carries only the exception type name.
- Unreadable process table gives `PROCESS_TABLE_UNAVAILABLE`; unreadable CLI registry gives PM state `UNKNOWN` (`pm_status`); unreadable load or disk gives `None` (`host_status`).
- `Board.run_forever` catches `Exception` around `Board.refresh` and keeps the last payload. `board.js` shows its age after 30 s. The handler threads only call `get_bytes`, so a failed rebuild cannot stop a request.
- Error pages are the fixed texts in section 3. A failure to open a static file is not caught: it ends that connection without an answer and `socketserver`'s default `handle_error` prints a traceback to the server's standard error (this code does not override it).

### P4. A browser on another site cannot read board data or make the server act

Holds for everything except what S2 and S3 describe.

- Another site does not know the access value, so every route is 404 for it (P1).
- No CORS header is sent, so a cross-origin page cannot read a response. A cross-origin preflight (OPTIONS) gets 405.
- The terminal POST and WebSocket routes require an `Origin` of this same loopback page (`same_origin`), so a page on another site or a DNS-rebound host name is refused even if it had the value; the Host check refuses a rebound name first.
- `Referrer-Policy: no-referrer` is on every answer, so following the GitHub link or another navigation does not send the access value in `Referer`.
- CSP allows scripts only from this server, forbids form posts, and `frame-ancestors` is `'none'` or `'self'`, so another site cannot frame a page.
- The pages write server data as text (section 7).
- No test in `scripts/test_llmtool_board.py` covers `llmtool_board_term.py` (searched by name); tests elsewhere are UNKNOWN.

## 9. Places that fall short of a code property

| # | Property | Place | Finding |
|---|---|---|---|
| S1 | P2 | `llmtool_board_term.py` `websocket`, `post`; `llmtool_board.py` `BoardRequestHandler.do_POST`, `_handle_get_or_head` (`term-ws`, `term-new`, `term-rename`, `term-close`) | One caller with the access value (and, in a browser, the right Origin) can send input bytes to a terminal session (`host.sendall(term.frame(b"d", message))`) and create, rename and close sessions. What a session can do is set by `llmtool_term.py`, not read here (UNKNOWN). A session is not bounded by this server, so the server as a whole is **not** read-only. The "唯讀" label in `board.html` and in the start message, and the stop message "沒有修改任何任務", are not true of this route. The handler docstring ("The board itself is read-only … the Terminal page is the one interactive part") states the split correctly. |
| S2 | P4 | `llmtool_board_term.py` `list_sessions` | A GET with the access value has no Origin check and calls `term.ensure_host`. By name and use in `_ask`, that may start the terminal host (UNKNOWN: not read). A cross-site GET that knew the value could cause that. Protection is the access value only. POST and WebSocket do check Origin. |
| S3 | P1, P4 | `board_token`, `StateRequestHandler._check_host`, `same_origin`, `main` | (a) Loopback is reachable by every local account and process; the access value is the only separation between them. The Origin check stops browsers only, a local program can set any Origin. (b) The value is kept and reused across restarts until `--new-token`, appears in the printed URL (`main` prints it to standard output) and in browser history, and is passed to `webbrowser.open` with `--open`. (c) `board_token` does not create its folder, so a missing `~/.local/state/llmtool` makes `main` stop with a traceback before the server starts. |
| S4 | P3 | `TaskScan._step` | A record whose `developer` is not an object, including a malformed one, gets step `QUEUED` ("已建立，尚未派工") and not `UNKNOWN` or `RECORD_UNREADABLE`. That is a guess. |
| S5 | P3 | `TaskScan._read`, `read_umbrellas` | Both open a path without checking it is a regular file or a non-link (`open(path, "rb")`; `_load_subpm_leases` in the same program uses `O_NOFOLLOW`, `O_NONBLOCK` and `S_ISREG`). By reading the code, a named pipe called `<32 hex>.json` in the Task store, or as the umbrella file, would block the rebuild thread in `open`. The server would stay up and serve the last payload; the page shows its age. Not run. Needs write access to the user's own state folder. |
| S6 | P3 | `read_umbrellas` | It catches `OSError` and `ValueError`, but a deeply nested JSON list raises `RecursionError`, which is neither. By reading the code, `Board.refresh` then raises on every rebuild; `Board.run_forever` swallows it with no problem line, so the board stays on its last payload, or on the `loading` payload ("第一次讀取任務紀錄中…") if it never built one. The server stays up. Not run. The Task-record paths catch `Exception` and do not have this gap. |
| S7 | P3 | `build_cards`, `wait_reason`, `place_external`, `STEP_TEXT` | Some places state what will happen without evidence that anything will make it happen: a card in a `WAIT_STEPS` state reads "等 drive …" without checking that a drive process runs (a running process is appended only when seen); a card at `RUN_REMOTE_TEST` with no recorded unsent attempt and no running process goes to the 等外部 lane, whose note says it "會自己往下走，不需要處理". The step code itself is read from the record. |
| S8 | P3 | `llmtool_board.py` module docstring | It says "Columns never depend on GitHub". Code does use GitHub data for placement: `apply_github` removes cards whose PR is closed and fills 待建任務 from open Issues, `build_cards(closed_prs=...)` changes the lead Task, and `place_external` moves cards to 等外部 or to blocked (`CI_FAILED`) from CI. When GitHub is unread, these do nothing. |
| S9 | P2 | `llmtool_board.py` `_load_step_reader`, `TaskScan._step` | The board runs `idle_route_reminder.task_step` from this checkout inside the server and passes it a read-only reader. Whether `task_step` writes anything is UNKNOWN: its file is outside this record's read scope. |

Smaller observations, not shortfalls of a stated property:

- `summarize` sets `project` from the directory name in `completion.evidence.common_dir` with no shape check and no `_text` screen; it goes into `board.json` as is.
- None of `BOARD_CSP`, `page_csp` or the monitor policy sets `base-uri`. No HTML injection path was found in `board.js`, so this has no effect now.
- The `gh` output size cap (`GITHUB_LIMIT`, 16 MiB) is checked after the whole output was captured.
- `ThreadingHTTPServer` has no connection limit and no socket timeout in this code.

## 10. Vendored third-party files

The four files served under `vendor/` are named in `llmtool_board.py` `VENDOR`: `xterm.js`, `xterm.css`, `addon-fit.js`, `addon-unicode11.js`. The comment next to `VENDOR` says they are xterm.js "vendored unchanged (#3416; see vendor/README.txt)". Their source and version are recorded in `scripts/llmtool_board_web/vendor/README.txt`, which is outside this record's read scope, so the source and version are **UNKNOWN** here. The files were not read and nothing in this record states anything about their content. A Reviewer who needs the source and version should take them from that README.

## 11. Not covered

- `llmtool_term.py` and so what a terminal session runs and what the host writes (S1, S2).
- `idle_route_reminder.task_step` (S9) and `github_identity.py`.
- `home.*`, `office.*`, `terminal.*`, `board.css` and the vendored files (sections 7 and 10).
- Behaviour at run time. No finding in this record was reproduced by running code.
