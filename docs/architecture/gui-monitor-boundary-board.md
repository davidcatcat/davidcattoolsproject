# GUI board server: boundary record

Issue #3447, part 1. This record describes the GUI board server so that a formal Reviewer can check both this document and the code properties in section 9 at the PR head.

## 1. Scope and method

- Code described: `main` at `74701e99` (the Task's source SHA). The PR changes only this file, so the code at the PR head is the code at that SHA. This text replaces an earlier text of this file that described `ef3408f5`; some of that text no longer matched the code (for example, `term-list` now has its own cross-site check, and a malformed `developer` field now gives `UNKNOWN`).
- The board server is `scripts/llmtool_board.py`. It takes its server part from `scripts/llmtool_monitor.py` (`StateServer`, `StateRequestHandler`, the process table, the Claude CLI registry reader, the GitHub reader, `_state_redact`). Its Terminal routes are in `scripts/llmtool_board_term.py`, which talks to the terminal host `scripts/llmtool_term.py`.
- Each statement names the file and the function or constant it describes. Line numbers are left out on purpose.
- This record was written by reading the code. No test was run and no server was started. A statement marked **UNKNOWN** is one the files read cannot establish. Test names are given as pointers; that they pass is not claimed.
- Files read: `scripts/llmtool_board.py`, `scripts/llmtool_board_term.py`, `scripts/llmtool_term.py`, `scripts/llmtool_board_web/board.html`, `scripts/llmtool_board_web/board.js`, `scripts/llmtool_board_web/vendor/README.txt`, `scripts/test_llmtool_board.py`, and the parts of `scripts/llmtool_monitor.py` that the board calls (named below).
- Files not read, so nothing is said about their content:
  - `tools/llmtool/llmtool/idle_route_reminder.py` (the `task_step` reader the board loads) and `tools/llmtool/llmtool/github_identity.py` (loaded by `llmtool_monitor.py` at import);
  - the pages `home.html`, `office.html`, `terminal.html` and the scripts and styles `home.*`, `office.*`, `terminal.*`, `board.css` in `scripts/llmtool_board_web/`, and the four vendored files (section 11);
  - the parts of `llmtool_monitor.py` that the board does not call (for example `office_rows`, `process_cwd`, `process_cpu`, `process_user`, `process_isolation`, `parse_claude_agents`; the board's path through `collect`, `claude_sessions`, `_claude_registered`, `_job_state`, `_live_by_session` does not call them);
  - tests other than `scripts/test_llmtool_board.py`.

## 2. Address, caller and caller check

| Statement | File and function |
|---|---|
| The server binds `127.0.0.1` only. A bind to any other host raises `ValueError("SERVE_HOST_REFUSED")` before the socket is opened. No option sets the host. | `llmtool_monitor.py` `StateServer.__init__`; `llmtool_board.py` `make_board_server` passes `("127.0.0.1", port)`. |
| The port is `--port` (default 0, any free port). The printed URL is `http://127.0.0.1:<port>/<access value>/`. | `llmtool_board.py` `main`, `make_board_server`. |
| The access value ("token" in the code) is the first path segment. Without `--new-token` it is read from `~/.local/state/llmtool/gui-board-token` when that file has no group or other permission bits, is owned by the current user, and holds a value matching `[A-Za-z0-9_-]{22,64}`. Otherwise a new value (`secrets.token_urlsafe(16)`) is written to that file with mode 0600. | `llmtool_board.py` `board_token`, `TOKEN_FILE`, `TOKEN_SHAPE`. |
| `make_board_server` called without a token (tests) uses a fresh `secrets.token_urlsafe(16)`. | `llmtool_board.py` `make_board_server`. |
| Who may call: any process on this machine that can open a TCP connection to `127.0.0.1:<port>`, from any local account. Nothing in the code separates local accounts except the access value. | `StateServer.__init__` (bind), `BoardRequestHandler._route` (value check). |
| Every GET, HEAD and POST request first passes the Host check: the `Host` header must be present and, stripped and lower-cased, equal `127.0.0.1:<port>` or `localhost:<port>`. Otherwise the answer is 403 with the fixed body `Forbidden`. | `llmtool_monitor.py` `StateRequestHandler._check_host`, called first in `BoardRequestHandler._handle_get_or_head` and `BoardRequestHandler.do_POST`, and in the inherited `do_PUT`, `do_PATCH`, `do_DELETE`, `do_OPTIONS`. |
| After the Host check, the path must be `/<access value>/`, `/<access value>/<name>` or `/<access value>/vendor/<file>`. The value is compared with `hmac.compare_digest`. Any other path, a wrong or missing value, or a `vendor/` name not in `VENDOR` gets 404 with the fixed body `Not Found`. | `llmtool_board.py` `BoardRequestHandler._route`, `VENDOR`. |
| No cookie, login or per-user identity exists. A caller is authenticated only by knowing the access value. No `Set-Cookie` or `Access-Control-*` text appears in `llmtool_board.py`, `llmtool_board_term.py`, `llmtool_monitor.py` or `llmtool_term.py` (searched). | The four files named. |
| Terminal POST and WebSocket requests additionally need an `Origin` header equal to `http://127.0.0.1:<port>` or `http://localhost:<port>`. A missing or different `Origin` gets 403. | `llmtool_board_term.py` `same_origin`, used by `post` and `websocket`. |
| Terminal `term-list` (GET) additionally needs a same-site proof: a `Sec-Fetch-Site` header other than `same-origin` is refused; an `Origin` header, if present, must pass `same_origin`; with no `Origin`, `Sec-Fetch-Site: same-origin` is required. Anything else gets 403 before the terminal host is touched. | `llmtool_board_term.py` `_same_origin_get`, used by `list_sessions`. Test: `ServerTests.test_term_list_refuses_cross_site_and_accepts_same_origin`. |
| The terminal host listens on a Unix socket, not on TCP. Its directory is made mode 0700 (and is refused if not owned by the user), the socket is created under umask 077. The host does not check the identity of the connecting process: access is the directory and socket permissions. | `llmtool_term.py` `_private_dir`, `serve`, `handle`. |

## 3. Request methods and routes

All routes are under `/<access value>/`. The Host check comes first.

| Method | Route (name after the access value) | Answer | File and function |
|---|---|---|---|
| GET, HEAD | `` (empty), `home` | `home.html` | `BoardRequestHandler._handle_get_or_head`, `_send_page` |
| GET, HEAD | `board` | `board.html` | same |
| GET, HEAD | `office` | `office.html` | same |
| GET, HEAD | `terminal` | `terminal.html` with the Terminal CSP from `board_term.page_csp` | `_send_terminal_page` |
| GET, HEAD | `board.json` | the last built payload as `application/json` | `_handle_get_or_head`, `Board.get_bytes` through `StateServer.get_bytes` |
| GET, HEAD | `board.js`, `board.css`, `home.js`, `home.css`, `terminal.js`, `terminal.css`, `office.js`, `office.css` | the file from `scripts/llmtool_board_web/` | `STATIC`, `_static` |
| GET, HEAD | `vendor/xterm.js`, `vendor/xterm.css`, `vendor/addon-fit.js`, `vendor/addon-unicode11.js` | the file from `scripts/llmtool_board_web/vendor/` | `VENDOR`, `_static` |
| GET only (HEAD gets 404) | `term-list` | the terminal host's session list (id, title, created, alive, exit code of each session) | `llmtool_board_term.list_sessions` |
| GET only (HEAD gets 404) | `term-ws?id=&cols=&rows=` | WebSocket upgrade, then a two-way byte bridge to one terminal session | `llmtool_board_term.websocket` |
| POST | `term-new`, `term-rename`, `term-close` | a JSON body of at most 4096 bytes (`BODY_MAX`); the keys `id`, `title`, `cols`, `rows` are passed on as host request `new`, `rename` or `close` | `BoardRequestHandler.do_POST`, `llmtool_board_term.post` |
| POST | any other route | 405 with `Allow: GET, HEAD` | `do_POST` |
| PUT, PATCH, DELETE, OPTIONS | any path | 405 with `Allow: GET, HEAD` after the Host check (no access value needed, no data in the answer) | `llmtool_monitor.py` `StateRequestHandler.do_PUT` and the others |
| any other method | any path | `BaseHTTPRequestHandler` finds no handler and calls `send_error`, which is overridden to send `Error <code>` only (no Host check, no data) | `llmtool_monitor.py` `StateRequestHandler.send_error` |

Other facts about the handler:

- Page and file routes are a fixed list. `_static` is called only with a name from `STATIC`, `VENDOR` or the fixed page names in the `if` chain, so a request cannot choose a file path (`_handle_get_or_head`). The path is split on `/`, so a name cannot contain a separator.
- A request on the board, home, office, `board.json` and static routes never reads Task records, the process table or GitHub. It returns what `Board.refresh` last built (`Board.get_bytes`).
- Error answers have fixed text. `StateRequestHandler.send_error` sends `Error <code>` only, and `log_message` writes nothing, so the access value is not logged by the HTTP server.
- Headers set by `StateRequestHandler._send_reply` and `BoardRequestHandler._send_page`: `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, and a `Content-Security-Policy`. The WebSocket 101 answer in `llmtool_board_term.websocket` does not carry them.
- `StateServer` is a `ThreadingHTTPServer`; each connection runs on its own daemon thread (`StateServer.daemon_threads`). No connection limit and no socket timeout is set in the code read.

## 4. Processes and commands it starts

### 4.1 The board server process

- Threads (`llmtool_board.py` `main`): `Board.run_forever` (rebuilds the payload every `--interval` seconds, 2 to 60, default 3) and `CiSource.run_forever` (unless `--no-github`). Both are daemon threads. `llmtool_board_term.websocket` starts one more daemon thread per open terminal WebSocket (`host_to_page`).
- Code from this checkout is imported and run inside the server process:
  - `llmtool_monitor.py` `_checkout_llmtool_module("idle_route_reminder", "task_step")`, called by `llmtool_board.py` `_load_step_reader`, imports `llmtool.idle_route_reminder` from `tools/llmtool` of this checkout and refuses a module whose file is outside that folder. What that module imports and runs is UNKNOWN (not read);
  - `llmtool_monitor.py` `_load_github_logins` (through `_github_identity_state`) runs `tools/llmtool/llmtool/github_identity.py` at import. Its content is UNKNOWN;
  - `llmtool_board.py` imports `llmtool_term` through `llmtool_board_term.py` (section 4.2).

| Command | Started by | Condition |
|---|---|---|
| `/bin/ps -A -o pid=,ppid=,pgid=,etime=,stat=,command=` (timeout 4 s, `shell=False`) | `llmtool_monitor.py` `run_ps`, through `ProcessTable.rows`, called from `llmtool_board.py` `Board._processes` | At least every `PS_FULL_EVERY` (15 s) and on every call when the kernel read is unavailable (any platform but macOS, a failed `sysctl` call, or a failed layout check). Between runs the table is rebuilt from a `sysctl` read (`_Sysctl`, through `ctypes`). |
| `/bin/ps -U <uids> -o ...` (timeout 4 s, `shell=False`) | `llmtool_monitor.py` `run_ps_users`, through `ProcessTable.rows` | At most every `PS_MIN_GAP` (4 s), for a new process whose command the kernel read could not give. |
| `gh api graphql -f query=<query> [-f owner=... -f name=...]` (timeout `GITHUB_TIMEOUT` 20 s, no shell) | `llmtool_monitor.py` `GitHubSource._graphql`, called from `llmtool_board.py` `CiSource._graphql` | Every `CI_REFRESH` (60 s) for two queries and every `STATS_REFRESH` (600 s) for one, unless `--no-github`. `--once` and `--text` run one refresh. `gh` is found with `shutil.which`. |
| `<tools/llmtool/.venv/bin/python> -I -c <probe> <nonce>` (timeout 15 s, stdin from `/dev/null`), then `os.execv` of that interpreter with this script and the same arguments | `llmtool_monitor.py` `switch_to_checkout_venv`, `interpreter_loads_pyyaml`, called from `llmtool_board.py` under `if __name__ == "__main__"` | Only when this interpreter cannot load PyYAML, the mark `LLMTOOL_MONITOR_VENV_SWITCHED` is not set, the checkout's venv interpreter is inside the checkout, and it proves it loads PyYAML. |
| The platform browser launcher, through `webbrowser.open(url)` | `llmtool_board.py` `main` | Only with `--open`. How the launcher passes the URL (which contains the access value) is outside this code: UNKNOWN. |
| The terminal host process and, through it, login shells | `llmtool_board_term.py` `_ask` and `websocket` call `llmtool_term.ensure_host` | On `term-list`, `term-new`, `term-rename`, `term-close` and `term-ws`, after the route's origin check passes (section 4.2). |

Apart from the terminal host, the board starts no `git`, no `llmtool` command and no provider or model call. `llmtool_board.py` and `llmtool_board_term.py` contain no `subprocess`, `Popen` or `os.system` (searched); the `ps`, `gh` and interpreter commands above come from `llmtool_monitor.py`. Other `subprocess` uses in `llmtool_monitor.py` (`lsof`, `ps -o %cpu`, `ps -o user`, `claude agents --json`, `git`) are in functions the board does not call.

### 4.2 The terminal host (`scripts/llmtool_term.py`, `scripts/llmtool_board_term.py`)

| What is started | File and function | When |
|---|---|---|
| The host: `<sys.executable> <abs path of llmtool_term.py> serve --state-dir <dir>`, `stdin`, `stdout` and `stderr` to `/dev/null`, `close_fds`, `start_new_session=True`, `cwd="/"`, environment `clean_env()` | `llmtool_term.py` `ensure_host` | Only when a connection to `host.sock` (1 s) fails. The board then waits up to 5 s for the socket. If it does not appear, `OSError("TERMINAL_HOST_UNAVAILABLE")`, answered 503. The host runs on after the board stops, until it has had no sessions for `IDLE_EXIT` (60 s). |
| One login shell per session, on a new pseudo-terminal: `os.forkpty()`, the child does `os.chdir` to the user's home and `os.execve(<login shell>, ["-<shell name>"], clean_env())` | `llmtool_term.py` `Session.__init__`, `login_shell`, `clean_env` | On host request `new` (from `term-new`), at most `MAX_SESSIONS` (16) at once; a 17th gets `TOO_MANY_SESSIONS`. |
| Host threads: one per connection (`socketserver.ThreadingMixIn`, daemon), one output pump per session (`Session._pump`), one reaper (`serve`), a 3 s timer per closed session (`Session.close`) | `llmtool_term.py` | As the names say. |
| Signals to the shell's process group: `SIGHUP`, and `SIGKILL` 3 s later if the session is still alive | `llmtool_term.py` `Session.close`, `Session._kill` | When a session is closed (see "ends with its page" in section 7). |

- The shell's environment is only `HOME`, `USER`, `LOGNAME`, `SHELL`, `PATH=/usr/bin:/bin:/usr/sbin:/sbin`, `LANG`, `TERM`, `COLORTERM`, `TERM_PROGRAM=llmtool-gui`, and `TMPDIR` if the host's own `TMPDIR` is a directory (`clean_env`). Nothing else of the board's environment is passed on. The login shell's own profile may add more: UNKNOWN.
- What a session then runs is whatever the person types: it has the privileges of the user who started the board. The code puts no limit on it.
- `llmtool_term.py` starts no other program. Its only `subprocess` use is in `ensure_host` (searched).

## 5. Local records and remote services it reads

Local reads:

| What | Where | File and function | Bound |
|---|---|---|---|
| Task records `<32 hex>.json` in the Task store | `~/.local/state/llmtool/tasks` (`monitor.LLMTOOL_TASKS`) | `llmtool_board.py` `TaskScan.scan`, `TaskScan._read`, `TaskScan.step`; directory listing, `stat` and `open(..., "rb")` | `read(64 << 20)`; only files changed within the window (`--active-hours` and `--done-hours`, plus 24 h) are read; a read is repeated only when inode, size or mtime changed. |
| A repair Task's record named by a lead record | the same folder | `TaskScan._step` (`read_child`) | Only a name matching 32 lower-case hex digits is opened. |
| Next-step code of each unfinished lead Task | the same records, through `idle_route_reminder.task_step(record, read_child)` | `TaskScan._step`, called from `TaskScan.step` for cards shown only | What `task_step` itself does is UNKNOWN (not read). |
| Process table (every account's commands) | `ps` and `sysctl` | `Board._processes`, `llmtool_monitor.collect`, `ProcessTable.rows`, `snapshot_from` | The board keeps only `drive_task`, `llmtool_run` and `job` of each process (`live_tasks`) and the Claude CLI role (`running_clis`). `snapshot_from` stores sanitized facts, not command lines. |
| Local account list (`pwd.getpwall`) | the system | `llmtool_monitor.py` `_watched_uids`, from `ProcessTable.rows` | Account IDs only. |
| Claude CLI registry `<pid>.json`, and `jobs/<jobId>/state.json` next to it | `~/.claude/sessions`, `~/.claude-*/sessions` | `llmtool_board.py` `running_clis`; `llmtool_monitor.py` `claude_sessions`, `_claude_registered`, `_job_state`, `_live_by_session` | 64 KiB per file. The board keeps the first 8 characters of the session ID and a status word (`busy`, `idle`, `waiting`, else `running`). The monitor's registry cache (`_cli_registry_cache`) keeps the parsed entry in memory; it is never served. |
| Umbrella Issue list | `~/.local/state/llmtool/board-umbrella-issues.json` | `llmtool_board.py` `read_umbrellas` | 64 KiB; absent means none. |
| Access value | `~/.local/state/llmtool/gui-board-token` | `board_token` | 128 bytes. |
| Sub-PM lease file | `~/.local/state/llmtool/subpm-leases.json` | `GitHubSource.__init__` calls `_load_subpm_leases`; the board does not use the result | `O_NOFOLLOW`, regular file only, 1 MiB. |
| Web files | `scripts/llmtool_board_web/` | `_static` | none |
| Mac load and disk | `os.getloadavg`, `os.cpu_count`, `statfs` of `~` | `llmtool_board.py` `host_status`; `llmtool_monitor.py` `_disk_volume_stats` | none |
| Terminal host answers | the host's socket `~/.local/state/llmtool/gui-term/host.sock` | `llmtool_board_term.py` `list_sessions`, `post`, `websocket`; `llmtool_term.py` `request`, `read_line`, `read_frame` | Request answers up to 1 MiB; frames up to `FRAME_MAX` (4 MiB); page messages up to `WS_MESSAGE_MAX` (1 MiB). |

Remote services:

- GitHub only, through `gh api graphql`. The board makes no direct HTTPS connection: `llmtool_board.py` `CiSource._graphql` builds `GitHubSource` with its default `direct=False`, and `GitHubSource._graphql` runs only the `gh` runner. The repository is the constant `monitor.DEFAULT_GITHUB_REPO` (`davidcatcat/davidcattoolsproject`).
- Three query documents, each starting with `query`: `monitor.PR_CHECKS_QUERY` (open PRs' heads, changed paths, check runs), `llmtool_board.py` `GITHUB_EXTRA_QUERY` (100 recently closed PR numbers; open Issues, 100 newest, with number, title, creation time) and `stats_query` (counts of Issues opened and closed and PRs merged for the last 7 days, plus the open PR count). The word `mutation` does not appear in `llmtool_board.py` (searched) and appears in `llmtool_monitor.py` only in the module docstring.
- `gh` uses the signed-in account of the person who started the server. The board does not read or store that credential.
- With `--no-github` no GitHub read happens.
- No other remote service is read in the files read. `board.js` fetches only `board.json` from this server (`poll`). The other pages were not read.

## 6. What it writes

| What | Where | File and function | When |
|---|---|---|---|
| Access value | `~/.local/state/llmtool/gui-board-token`, mode 0600, by a temporary file in the same folder, then `os.replace` | `llmtool_board.py` `board_token` | At start, when the saved file is missing, readable by others, not owned by the user, badly shaped, or with `--new-token`. The folder is not created by this code. |
| Card list as TSV | `~/.local/state/llmtool/gui-board-latest.tsv` (`SNAPSHOT_FILE`), temporary file (mode 0600 from `mkstemp`) then `os.replace` | `Board.refresh`, `render_tsv`, `write_atomic` | When the text changes, in server mode only; not with `--once`, `--text` or `--no-snapshot`. A failed write (`OSError`) is ignored. The file is not removed when the board stops. No board code reads it back. |
| Terminal state directory `~/.local/state/llmtool/gui-term`, mode 0700 | `llmtool_term.py` `_private_dir` | By the board process (from `ensure_host`) and by the host (`serve`), the first time a terminal route needs the host. If it exists with group or other bits, it is changed to 0700; if it is not owned by the user, the call fails. |
| `host.lock` in that directory, opened for writing and held with `flock` while the host runs | `llmtool_term.py` `serve` | At host start. Not removed. |
| `host.sock` (Unix socket) in that directory, created under umask 077 | `llmtool_term.py` `serve` | At host start; an older file of that name is removed first; removed again when the host stops normally. |
| Whatever a shell session does | `llmtool_term.py` `Session` (shell started by `os.execve`) | While a terminal is open. Not bounded by this code. |
| Terminal output in memory | `llmtool_term.py` `Session.buffer` | Before the first page attaches, the last `EARLY_BYTES` (64 KiB) are kept in memory so the first prompt shows. No terminal byte is written to a file by the code read. |
| Standard output | the URL, `--once` JSON, `--text` table, the stop message | `main` | As the command line asks. |
| Standard error | Python tracebacks of an uncaught error in a request thread | `socketserver` default `handle_error` (this code does not override it) | See F8. |

The board code opens Task records, the umbrella file and the registry files only for reading. `llmtool_board.py` writes no Task record, dispatch file, review file or merge state and sends nothing to GitHub except the three read queries in section 5. Python may also write `__pycache__` files for modules it imports; this code does not control that.

## 7. The Terminal routes: the one deliberate exception

The board, home and office pages and their data (`board.json`) are read-only towards Task records and GitHub. The Terminal routes are not: they give the Owner an interactive login shell (`BoardRequestHandler` docstring: "the Terminal page ... is the one interactive part").

What the routes let a caller do (`llmtool_board_term.py` `post`, `websocket`, `list_sessions`; `llmtool_term.py` `handle`, `Host`, `Session`):

- create up to 16 login shells (`term-new`), rename them (`term-rename`, title cut to 40 printable characters by `_title`), close them (`term-close`), list them (`term-list`);
- attach to a session by its ID (`term-ws`), send bytes to its shell (`host.sendall(term.frame(b"d", message))`) and receive its output. Session IDs are 8 hex digits from `secrets.token_hex(4)` and `term-list` shows them, so a session is not protected from another page that has the access value;
- resize a session (`resize` control message, clamped to 2..1000 columns and 2..500 rows in `Session.resize`).

What a shell can then do is not bounded by this server: it runs as the user (section 4.2). This is why the start message "唯讀" and the stop message in `main` are not true of the server as a whole (F5).

Guards the code puts on this exception:

1. **Where the server listens:** `127.0.0.1` only (`StateServer.__init__`). The terminal host listens on a Unix socket in a 0700 directory (`llmtool_term.py` `_private_dir`, `serve`), not on TCP.
2. **Caller check:** Host check (`_check_host`), then the access value (`_route`), then `same_origin` for `post` and `websocket`, and `_same_origin_get` for `term-list`. A WebSocket upgrade also needs a 16-byte `Sec-WebSocket-Key`, `Upgrade: websocket` and `Sec-WebSocket-Version: 13`, else 403 (`websocket`).
3. **Refusal of requests from another site:** a page on another site cannot know the access value, and in addition its request carries an `Origin` (POST, WebSocket) or `Sec-Fetch-Site` (GET) that `same_origin` or `_same_origin_get` refuse. A refused request does not reach `ensure_host`, so it starts nothing (test: `ServerTests.test_term_list_refuses_cross_site_and_accepts_same_origin` for `term-list`; no test in `test_llmtool_board.py` covers the refusal in `post` or `websocket`; tests elsewhere are UNKNOWN).
4. **A terminal ends with its page** (Owner option C, `llmtool_term.py` module docstring):
   - when the last page connection of a session ends, `_attached` calls `Host.close`, which sends `SIGHUP` to the session's process group and `SIGKILL` 3 s later if it is alive (`Session.close`, `_kill`). A page connection ends when the page closes or reloads, or the board stops (the board's `websocket` closes its host socket in its `finally`);
   - a session that no page attached to within `ATTACH_GRACE` (30 s) of its creation is closed by `Host.reap`, checked every 5 s;
   - the host exits after `IDLE_EXIT` (60 s) with no sessions (`serve`, `Host.reap`).
   - Limit: only the shell's process group is signalled. A process the shell started in another process group or session may outlive the terminal. What the login shell does on `SIGHUP` is UNKNOWN (F11).
5. **Clean environment:** shells and the host start with `clean_env()`, not the board's environment (`ensure_host`, `Session.__init__`).

## 8. What the pages receive

- `board.json` is built by `Board.refresh` and holds, per card: IDs, step codes, route, model, PR and Issue numbers, times, work-log lines made from codes and numbers, and the free texts `title`, `goal` and GitHub Issue titles.
- Those free texts go through `llmtool_board.py` `_text`, which calls `monitor._state_redact` (the `SECRETISH` pattern, a screen for known credential-shaped text), collapses white space and cuts to a fixed length (`TITLE_MAX` 140, `GOAL_MAX` 600, `ISSUE_TITLE_MAX` 120). The screen is pattern based and does not remove other personal or local text. Other fields are checked against a fixed shape first (`CODE`, `ROUTE`, `MODEL`, `HEX32`); a value that does not match becomes `UNKNOWN` or empty (`_code`, `summarize`). The exception is `project` (F9).
- Problem lines in `board.json` carry fixed codes and the exception type name only (`Board.refresh`, `TaskScan.scan`, `CiSource.refresh`).
- `board.js` writes server data with `textContent` (through `el`) and `document.createTextNode`. A search for `innerHTML`, `outerHTML`, `insertAdjacentHTML`, `eval(`, `document.write`, `new Function`, `window.open`, `postMessage` and `WebSocket` found none in `board.js`. Its one link is built from an integer Issue number and the fixed repository URL, with `target="_blank"` and `rel="noopener noreferrer"`. It stores only theme and fold flags in `localStorage`. The file was searched by pattern, not read in full.
- `board.html` has only relative links, one script (`board.js`) and one stylesheet (`board.css`), no inline script or style attribute.
- Content-Security-Policy: `BOARD_CSP` for `home`, `board` and `office` (`default-src 'none'; frame-ancestors 'self'; form-action 'none'; script-src 'self'; style-src 'self'; connect-src 'self'`); `board_term.page_csp` for `terminal` (`frame-ancestors 'none'`, `style-src 'self' 'unsafe-inline'`, `img-src 'self' data:`, `frame-src 'self'`, `connect-src` own origin and `ws://127.0.0.1:<port>`, `ws://localhost:<port>`); and the monitor's policy (`frame-ancestors 'none'`) on JSON, files and errors. Scripts come only from this server in all three.

## 9. Code properties

### P1. Reachable only from this machine; no access value or a foreign Host gets no board data

**Holds**, with the limits in F6 and F10.

- Bind: `StateServer.__init__` refuses any address but `127.0.0.1`. Test: `ServerTests.test_only_loopback_binds`.
- Foreign Host: `_check_host` answers 403 before any route is looked at. Test: `ServerTests.test_read_only_and_loopback_host`.
- No or wrong access value: `_route` answers 404 for every route, including the home page, files and `board.json`. Test: `ServerTests.test_page_and_files_need_the_token` (paths `/`, `/board.json`, a changed value, `..`, `board.html/x`).
- Static and vendor names are fixed lists, so there is no path traversal through the URL (section 3).
- A request with a method the handler does not define gets `Error 501` and no data (`send_error`).

### P2. Read-only towards Task records and GitHub; changes no Task, dispatch, review or merge state

**Holds for the board, home and office data path as far as the files read show.** The Terminal routes are the deliberate exception (section 7). **Not established** for `task_step` (F11).

- The data path opens records only for reading (`TaskScan._read`, `read_umbrellas`, `running_clis`), writes only the access value and the card-list file (section 6), and sends GitHub only `query` documents (section 5).
- The reader passed to `task_step` (`read_child`) can only read a repair Task's record by a 32-hex ID.

### P3. A fact the code cannot establish shows as unknown; a bad record does not stop the server or leak into an error page

**Holds in the main paths; gaps are F1 to F4, F7 to F9 and F15.**

- A record that cannot be read or is not a JSON object becomes a card with step `RECORD_UNREADABLE` and no content from the file (`TaskScan.scan`, `TaskScan.step`; `except Exception` also covers `RecursionError` and a file over 64 MiB). Tests: `ScanTests.test_unreadable_record_is_a_blocked_card`, `ScanTests.test_non_value_parse_error_is_unreadable_and_board_still_builds`.
- A missing or failing step reader gives `UNKNOWN` (`TaskScan._step`, `_load_step_reader`); the page shows `STEP_READER_UNAVAILABLE`. A step code that is not an upper-case code is `UNKNOWN`. A `developer` field that is not an object gives `UNKNOWN`, and only a missing or null one gives `QUEUED` (`TaskScan._step`). Tests: `ColumnTests.test_malformed_developer_is_unknown_never_queued`, `ColumnTests.test_missing_step_reader_is_unknown_never_guessed`. A step code not listed in `STEP_COLUMN` is a blocked card that shows its code (`build_cards`).
- An unreadable Task store gives `TASK_STORE_UNREADABLE (<type>)` (`TaskScan.scan`; test `ScanTests.test_missing_store_is_reported`).
- Unreadable GitHub data leaves `badges`, `closed_prs`, `issues` and `stats` as `None`, and no card moves because of them (`CiSource.refresh`, `ci_badges`, `place_external`, `apply_github`). Tests: `CiTests.test_read_failure_is_a_problem_not_a_guess`, `GitHubExtraTests.test_unknown_github_changes_nothing`.
- An unreadable process table gives `PROCESS_TABLE_UNAVAILABLE`; an unreadable CLI registry gives PM state `UNKNOWN` (`pm_status`; test `PmStatusTests.test_payload_carries_the_pm_and_a_failed_registry_read_is_unknown`); an unreadable load or disk gives `None` (`host_status`).
- An unreadable or malformed umbrella file gives `UMBRELLA_LIST_UNREADABLE` for `OSError` or `ValueError` (`read_umbrellas`; test `GitHubExtraTests.test_umbrella_list_file`); see F2 for what it does not catch.
- A malformed access-value file is replaced, not trusted (`board_token`; tests `TokenTests.test_token_is_saved_private_and_reused`, `TokenTests.test_readable_by_others_or_bad_shape_is_replaced`).
- `Board.run_forever` catches `Exception` around `Board.refresh` and keeps the last payload. `board.js` shows its age after 30 s. The handler threads only call `get_bytes`, so a failed rebuild cannot stop a request.
- Error pages are the fixed texts in section 3. No record content reaches a page other than through `board.json` fields in section 8.

### P4. A browser on another site cannot read board data or make the server act

**Holds for the code read; not established for page scripts not read (F14).**

- Another site does not know the access value, so every route is 404 for it (P1). This is the main protection; the checks below are a second layer on the Terminal routes.
- No CORS header is sent (searched, section 2), so a cross-origin page cannot read a response. A cross-origin preflight (`OPTIONS`) gets 405.
- The terminal POST and WebSocket routes require an `Origin` of this same loopback page (`same_origin`); `term-list` requires `Origin` or `Sec-Fetch-Site: same-origin` and refuses a conflicting header (`_same_origin_get`). A DNS-rebound host name is refused by the Host check first.
- A request that makes the server act (start the host, create or close a session, send input) exists only on the Terminal routes; each is behind the access value and the origin check, and a refused request does not start the host.
- `Referrer-Policy: no-referrer` is on every answer made by `_send_reply` and `_send_page`, so following the GitHub link or another navigation does not send the access value in `Referer`.
- CSP allows scripts only from this server, forbids form posts, and `frame-ancestors` is `'none'` or `'self'`, so another site cannot frame a page.
- The Origin and `Sec-Fetch-Site` checks stop browsers only: a local program can set any header (F6).

## 10. Places that fall short of a code property, and other findings

No finding was reproduced by running code; each was found by reading.

| # | Property | Place | Finding |
|---|---|---|---|
| F1 | P3 | `llmtool_board.py` `TaskScan._read`, `read_umbrellas` | Both open a path with `open(path, "rb")` and do not check that it is a regular file. `_load_subpm_leases` in `llmtool_monitor.py` does (`O_NOFOLLOW`, `O_NONBLOCK`, `S_ISREG`). A named pipe called `<32 hex>.json` in the Task store, or as the umbrella file, would block the rebuild thread in `open`; a symlink with such a name is followed. The server would stay up and serve the last payload, whose age the page shows; no problem line says why. Needs write access to the user's own state folder. |
| F2 | P3 | `llmtool_board.py` `read_umbrellas`, `Board.refresh`, `Board.run_forever` | `read_umbrellas` catches `OSError` and `ValueError`, but a deeply nested JSON list raises `RecursionError`, which is neither. `Board.refresh` then raises on every rebuild after the first, `Board.run_forever` swallows it with no problem line, and the board stays on its last payload (or the `loading` payload if it never built one). With `--once` or `--text` the error ends the command with a traceback. The Task-record paths catch `Exception` and do not have this gap. |
| F3 | P3 | `llmtool_board.py` `wait_reason`, `place_external`, `_review_now`; `board.html` lane note | Some texts say what will happen without evidence that anything will make it happen. A card whose step is one of `WAIT_STEPS` reads "等 drive …" or "審查進行中" from the claim state in the record, without checking that a drive or reviewer process exists (a running process is appended only when seen). A card at `RUN_REMOTE_TEST` with no recorded unsent attempt and no running process goes to the 等外部 lane as "等 EC2 測試", and the lane note in `board.html` says that lane "會自己往下走，不需要處理". The step code itself is read from the record; the claim about what happens next is not. |
| F4 | P3 | `llmtool_board.py` module docstring | It says "Columns never depend on GitHub". The code does use GitHub data: `apply_github` removes cards whose PR is closed and fills 待建任務 from open Issues, `build_cards(closed_prs=...)` changes which Task leads a card, and `place_external` moves cards to 等外部 or, on a failed check, to blocked (`CI_FAILED`). When GitHub is unread, these do nothing. |
| F5 | P2 | `llmtool_board.py` `main`; `board.html` | The start message "任務白板（唯讀，只開在本機）", the "唯讀" label in `board.html`, and the stop message "白板已停止；沒有修改任何任務。" (printed whatever happened) are true of the board data path. They are not true of the server as a whole, since a terminal session can change anything the user can (section 7). The `BoardRequestHandler` docstring states the split correctly. |
| F6 | P1, P4 | `board_token`, `StateRequestHandler._check_host`, `same_origin`, `main` | (a) The loopback address is reachable by every local account and process; the access value is the only separation between them, and the Origin checks stop browsers only. (b) The value is kept across restarts until `--new-token`, appears in the URL that `main` prints to standard output, and so in browser history, and is passed to `webbrowser.open` with `--open`. (c) A person or program that learns it can read all board data and use the Terminal routes (with a matching `Origin` header, which a non-browser can set). |
| F7 | P3 | `board_token`, `main` | `board_token` does not create its folder. If `~/.local/state/llmtool` is missing, `tempfile.mkstemp` raises and `main` stops with a traceback before the server starts. A missing folder for the card-list file is ignored (`Board.refresh`). |
| F8 | P3 | `llmtool_board.py` `_static`; `llmtool_board_term.py` `post`, `websocket` | An error not caught in a request thread ends that connection without an answer, and `socketserver`'s default `handle_error` prints a traceback to the server's standard error. Cases: `_static` cannot open a web file; `post` calls `json.loads` on a body of up to 4096 bytes and catches `ValueError` only, so a deeply nested body raises `RecursionError`; `websocket` does the same for a page's text message (the `finally` still closes the host connection, so the terminal ends). The server stays up and no content goes into a page. Reaching `post` or `websocket` needs the access value and a same-origin `Origin`. |
| F9 | P3 | `llmtool_board.py` `summarize` | `project` is taken from the folder name in `completion.evidence.common_dir` with no shape check, no length bound and no `_text` screen. It goes into `board.json` as is (`board.js` shows it as text). |
| F10 | P1 | `StateServer`, `StateRequestHandler`, `llmtool_board_term.py` `post` | No connection limit and no socket timeout is set. A local client can hold a connection thread open before any check runs (a slow request), and `post` reads `Content-Length` bytes with no timeout. This is availability on the same machine only; no data is exposed. |
| F11 | P2 | `llmtool_board.py` `_load_step_reader`, `TaskScan._step`; `llmtool_term.py` `Session.close` | (a) The board runs `idle_route_reminder.task_step` and imports from this checkout inside the server, and runs `github_identity.py` at import. Whether any of that writes or starts anything is UNKNOWN: the files were not read. (b) "A terminal ends with its page" is true of the shell's process group (`SIGHUP`, then `SIGKILL` after 3 s). A process started in another group or session is not signalled by this code, and what a login shell does on `SIGHUP` is not in the files read: UNKNOWN. |
| F12 | P1 | `llmtool_term.py` `handle`, `serve` | The host does not check which process connected to `host.sock`. Access rests on the 0700 directory and the 0600 socket, so any process of the same user (or root) can create and attach sessions without the board. This gives that process nothing it did not have, since it already runs as the user. |
| F13 | P2 | `llmtool_board_term.py`, `board.html` | The Terminal routes are the deliberate exception (section 7), recorded here so the list is complete. Not a shortfall. |
| F14 | P4 | `home.*`, `office.*`, `terminal.*` (not read); `BOARD_CSP`, `page_csp`, the monitor policy | The scripts of these pages were not read, so that they write server data as text, and make no request but to this server, is not established (UNKNOWN). None of the three policies sets `base-uri`; no HTML injection path was found in `board.js`, so this has no effect on that page. The Terminal policy allows inline styles (`style-src 'unsafe-inline'`), by design for xterm.js. |
| F15 | P3 | `llmtool_monitor.py` `GitHubSource._graphql`; `llmtool_board.py` `render_text`, `build_cards` | The `gh` output cap (`GITHUB_LIMIT`, 16 MiB) is checked after the whole output was captured, so it does not bound memory. `build_cards` counts old queued Tasks in `counts["stale_queued"]` and hides them, but `render_text` does not print that count. |

## 11. Vendored third-party files

The four files served under `vendor/` are named in `llmtool_board.py` `VENDOR`: `xterm.js`, `xterm.css`, `addon-fit.js`, `addon-unicode11.js`. The comment next to `VENDOR` says they are xterm.js "vendored unchanged (#3416; see vendor/README.txt)". `scripts/llmtool_board_web/vendor/README.txt` records their source and version:

| Package | Version | Files | Source (README) |
|---|---|---|---|
| `@xterm/xterm` | 6.0.0 | `xterm.js` (from `lib/xterm.js`), `xterm.css` (from `css/xterm.css`) | npm registry, 2026-12-04, #3416, MIT |
| `@xterm/addon-fit` | 0.11.0 | `addon-fit.js` | npm registry, 2026-12-04, #3416, MIT |
| `@xterm/addon-unicode11` | 0.9.0 | `addon-unicode11.js` | npm registry, 2026-12-04, #3416, MIT |

The README also lists a SHA-256 digest for each of the four files and refers to `LICENSES.txt`. This record did not compute those digests, did not read the vendored files, and did not check that `LICENSES.txt` exists: whether the files match the README is UNKNOWN here, and nothing is said about their content.

## 12. Not covered

- `idle_route_reminder.task_step` and `github_identity.py` (F11).
- `home.*`, `office.*`, `terminal.*`, `board.css` and the vendored files (sections 8 and 11, F14).
- What a login shell does on `SIGHUP`, and what a terminal session runs (section 7, F11).
- Tests other than `scripts/test_llmtool_board.py`.
- Behaviour at run time. No finding in this record was reproduced by running code.
