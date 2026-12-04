# GUI monitor boundary record: Terminal page

Task #3447 part 2. Source commit `ef3408f5e8dc5fcb1d383af81d6ce99eda703f1e`.
This record describes the GUI Terminal page and its host as they are in this
tree. It is a description for formal review, not an approval or a test result.
Statements about code name the file and function they describe.

Files read for this record: `scripts/llmtool_board.py`,
`scripts/llmtool_board_term.py`, `scripts/llmtool_term.py`,
`scripts/llmtool_board_web/terminal.html`,
`scripts/llmtool_board_web/terminal.js`, and
`scripts/test_llmtool_term.py`.

Vendored third-party files: the page loads `vendor/xterm.js`,
`vendor/xterm.css`, `vendor/addon-fit.js` and `vendor/addon-unicode11.js`
(`scripts/llmtool_board_web/terminal.html`, the `<link>` and `<script>` tags;
`scripts/llmtool_board.py`, `VENDOR`). Their source is the xterm.js project
(core, fit addon and Unicode 11 addon). The `VENDOR` comment points to
`scripts/llmtool_board_web/vendor/README.txt` for their provenance; that file
is outside this Task's read_paths, so this record gives the source and marks
the exact version UNKNOWN rather than guessing it. This record makes no
statement about their internals.

## 1. Processes: what starts, as which user, with which environment

### Board server

`scripts/llmtool_board.py`, `main`, creates the HTTP server with
`make_board_server`. `make_board_server` calls
`monitor.StateServer(("127.0.0.1", port), BoardRequestHandler, ...)`, so the
server listens on the IPv4 loopback address only. The process runs as the OS
user who started `llmtool_board.py`; there is no privilege change, no `sudo`
and no other account.

### Terminal host

`scripts/llmtool_board.py`, `BoardRequestHandler.do_POST` and
`_handle_get_or_head`, calls `board_term.post`, `board_term.list_sessions` or
`board_term.websocket` (`scripts/llmtool_board_term.py`). `board_term.post` and
`board_term.list_sessions` use `_ask`; `board_term.websocket` calls
`term.ensure_host` and `term.connect` directly. Both paths reach
`term.ensure_host` when the host is absent (`scripts/llmtool_term.py`,
`ensure_host`).

`ensure_host` starts one host process with
`subprocess.Popen([sys.executable, .../llmtool_term.py, "serve",
"--state-dir", state_dir], ...)`, with `stdin`/`stdout`/`stderr` on
`DEVNULL`, `close_fds=True`, `start_new_session=True`, `cwd="/"` and
`env=clean_env()`. The host therefore runs as the same OS user as the board,
in its own session, with the cleaned environment described in §2. The board
serves each state directory with at most one host: `scripts/llmtool_term.py`,
`serve` takes an exclusive `flock` on `host.lock` and returns 0 if another host
already holds it.

### Shell session

`scripts/llmtool_term.py`, `Session.__init__`, runs for each terminal:

* `login_shell` returns the account's `pw_shell` when it is an absolute,
  executable path, else `/bin/sh`;
* the default `argv` is `["-" + basename(shell)]`, so the shell starts as a
  login shell;
* `env` defaults to `clean_env()`; `cwd` defaults to `env["HOME"]` (or `/`);
* `os.forkpty` creates the child and its pseudo-terminal, and the child calls
  `os.execve(program, argv, env)`; on failure it calls `os._exit(127)`.

The shell and everything the user runs in it are the same OS user as the board.
`Session.__init__` accepts `argv` and `env` parameters, but the browser routes
never pass them: `Host.new` (`scripts/llmtool_term.py`) is called from `handle`
with only title, cols and rows, and, apart from `op`, `handle` reads only
`title`, `cols`, `rows` and `id` from the host request. Tests pass their own
`argv`/`env` through
`Host.new` in `scripts/test_llmtool_term.py`, not through the page.

The module docstring of `scripts/llmtool_term.py` records the Owner decision
(2026-12-04, option C) that a terminal lives only as long as its page, like a
macOS Terminal window.

## 2. Environment of the host and of each shell

`scripts/llmtool_term.py`, `clean_env`, builds a new dictionary rather than
copying the caller's environment. It sets these fixed keys:

| Variable | Value |
| --- | --- |
| `HOME` | the account's `pw_dir` from `pwd.getpwuid(os.getuid())` |
| `USER`, `LOGNAME` | the account's `pw_name` |
| `SHELL` | `login_shell()` |
| `PATH` | `/usr/bin:/bin:/usr/sbin:/sbin` |
| `LANG` | `en_US.UTF-8` |
| `TERM` | `xterm-256color` |
| `COLORTERM` | `truecolor` |
| `TERM_PROGRAM` | `llmtool-gui` |

`clean_env` copies one value from the process that launched the board: if
`os.environ["TMPDIR"]` exists and `os.path.isdir` accepts it, the same path is
put in `TMPDIR`. The code does not check that directory's owner or mode; it
relies on the macOS per-user temporary directory. This is the only value taken
from the launcher's environment.

`ensure_host` uses this same `clean_env()` for the host process, and
`Session.__init__` uses it for the shell, so neither inherits the board
process's other variables. `scripts/test_llmtool_term.py`,
`test_clean_env_passes_nothing_from_the_caller`, asserts that an extra
launcher variable is absent and that the key set is within the fixed keys above
plus `TMPDIR`.

## 3. How a browser connection reaches a terminal

1. `scripts/llmtool_board_web/terminal.html` loads `terminal.js` and the
   vendored xterm files.
2. `scripts/llmtool_board_web/terminal.js`, `newTab`, sends `POST term-new`
   with `{cols, rows}` through `call`, and `makeTab` builds the xterm instance
   and calls `connect`.
3. `scripts/llmtool_board_web/terminal.js`, `connect`, opens
   `ws://<location.host><page-path>term-ws?id=<id>&cols=<cols>&rows=<rows>`.
   `send` writes terminal input bytes to that socket; `onResize` sends a text
   JSON `{"type":"resize","cols":...,"rows":...}`.
4. `scripts/llmtool_board.py`, `BoardRequestHandler._handle_get_or_head`,
   maps `term-ws` to `board_term.websocket`, and maps `term-list` to
   `board_term.list_sessions`.
5. `scripts/llmtool_board_term.py`, `websocket`, validates the upgrade, calls
   `term.ensure_host` and `term.connect`, sends one JSON line
   `{"op":"attach","id":...,"cols":...,"rows":...}` and reads the JSON answer.
   On success it sends the HTTP 101 answer and copies frames both ways:
   browser binary frames become `term.frame(b"d", message)` to the host; host
   `b"d"` frames become binary WebSocket frames; host `b"x"` frames become a
   text JSON `{"type":"exit","code":...}`; browser text JSON `resize` frames
   become host `b"r"` frames after `type(c) is int` and `type(r) is int` checks.
6. `scripts/llmtool_term.py`, `handle` with `op == "attach"`, looks up the
   session with `Host.get`, resizes it, answers `{"ok": true}` on the same
   socket, and calls `_attached`.
7. `scripts/llmtool_term.py`, `_attached`, wraps the socket in `Client`,
   attaches it to exactly that `Session`, and loops on frames from the board:
   a `b"d"` frame calls `Session.write`, a `b"r"` frame parses `cols rows` and
   calls `Session.resize`. `Session._pump` reads the pseudo-terminal and sends
   `b"d"` frames to attached clients, then `b"x"` when the shell ends.

Tab actions use separate JSON-line requests:

* `term-new` -> `board_term.post` -> `_ask` ->
  `term.request({"op":"new",...})` -> `handle` -> `Host.new` ->
  `Session.__init__`;
* `term-rename` -> `board_term.post` -> `_ask` -> `handle` -> `Host.rename` ->
  `_title`;
* `term-close` -> `board_term.post` -> `_ask` -> `handle` -> `Host.close` ->
  `Session.close`.

`term-list` -> `board_term.list_sessions` -> `Host.list` returns the session
metadata only (`Session.info`: id, title, created, alive, exit_code).

## 4. Caller check on every terminal route

There is no terminal route outside the page-token path.

* `scripts/llmtool_board.py`, `BoardRequestHandler._route`, accepts a request
  only when the path is `/<token>/`, `/<token>/<file>` or
  `/<token>/vendor/<file>` and the token is compared with
  `monitor.hmac.compare_digest`; otherwise it sends 404. This applies to the
  HTML page (`terminal`), `term-list`, `term-ws`, `term-new`, `term-rename`,
  `term-close` and the vendored files. For `/<token>/vendor/<file>`, `_route`
  also requires the file name to be one of the `VENDOR` keys, so the browser
  cannot name an arbitrary path.
* `scripts/llmtool_board.py`, `BoardRequestHandler.do_POST` and
  `_handle_get_or_head`, first call `self._check_host`, inherited from
  `monitor.StateRequestHandler`; this is the monitor's Host check on top of the
  loopback-only bind made by `make_board_server`. A request that fails that
  check is rejected before routing.
* `scripts/llmtool_board_term.py`, `post`, rejects with 403 unless
  `same_origin(handler)` is true, and also limits the body to
  `0 <= Content-Length <= BODY_MAX` (4096), parses a JSON object, and copies
  only `id`, `title`, `cols` and `rows` into the host request.
* `scripts/llmtool_board_term.py`, `websocket`, rejects with 403 unless
  `same_origin(handler)` is true, the `Sec-WebSocket-Key` decodes to 16 bytes,
  the `Upgrade` header contains `websocket`, and the version is `13`.
* `scripts/llmtool_board_term.py`, `same_origin`, accepts only
  `http://127.0.0.1:<server_port>` and `http://localhost:<server_port>`; the
  Origin of another site, another port or another host is refused.
* `scripts/llmtool_board_term.py`, `page_csp`, applied by
  `BoardRequestHandler._send_terminal_page`, sets `default-src 'none'`,
  `script-src 'self'`, `frame-ancestors 'none'`, and
  `connect-src 'self' ws://127.0.0.1:<port> ws://localhost:<port>`.

`term-list` is a GET under the token path; it has no separate Origin check, so
its defensive check is the page token plus the inherited Host check. It returns
session metadata; like the other terminal routes it can start the idle host
through `_ask`/`ensure_host`.

## 5. Lifetime of a terminal and of the host

* `scripts/llmtool_term.py`, `Session._pump`, waits for the pseudo-terminal to
  end, calls `os.waitpid`, records `exit_code`, sets `alive = False`, sends a
  `b"x"` frame to every attached client, and closes the file descriptor.
* `scripts/llmtool_term.py`, `_attached`, on any read error or end of file
  calls `Session.detach`. When that returns true (no attached client remains)
  and a host is present, it calls `Host.close`. This is the code that makes a
  terminal end with its last page connection (option C).
* `scripts/llmtool_term.py`, `Session.close`, sends `SIGHUP` to the session's
  process group with `os.killpg` and schedules `Session._kill` after 3.0
  seconds; `_kill` sends `SIGKILL` to the same process group if the session is
  still alive. `Host.close` removes the session from `Host.sessions` and
  `Host.order` immediately.
* `scripts/llmtool_term.py`, `Host.reap`, closes every session to which no
  page has ever attached by `ATTACH_GRACE` (30.0 seconds) after creation, and
  reports that the host may exit when there are no sessions and the host has been
  empty for `IDLE_EXIT` (60.0 seconds). `serve` runs this in its `reaper`
  thread and calls `server.shutdown` when it returns true.
* `scripts/llmtool_board_web/terminal.js`, `removeTab`, closes the WebSocket,
  disposes the xterm instance and removes the tab; `ws.onclose` marks a tab
  ended and does not reconnect; `beforeunload` warns while a live terminal
  exists. `view` only shows or hides same-origin iframes and does not close a
  terminal socket, so switching to the home, office or board view inside the
  Terminal page does not end a terminal.

When a session's shell exits by itself, the `_pump` path reaps it. When the
page goes away, `_attached` closes the session; the session is removed from the
host list at once and its process group gets `SIGHUP` immediately and `SIGKILL`
after 3 seconds if it is still alive. Normal reaping therefore leaves no child
process behind for a shell and its descendants that stay in the shell's process
group; for up to about 3 seconds after `Host.close` an ended session may still
have a process that is finishing, and §8.6 describes a detached descendant that
can escape the group kill.

## 6. Files and sockets the Terminal code creates, and their access

* `scripts/llmtool_term.py`, `STATE_DIR`, is
  `~/.local/state/llmtool/gui-term` by default. `_private_dir` creates it with
  `mode=0o700`, verifies `st_uid == os.getuid()`, and applies `chmod 0700` if
  any group or other bit is set. It raises `PermissionError` for a directory
  owned by another user.
* `scripts/llmtool_term.py`, `socket_path`, is `host.sock` inside that
  directory. `serve` sets `os.umask(0o077)` around `_Server(path, Host())`, so
  the Unix socket node is created without group or other permission; the
  containing directory is already 0700. Only the same user can connect.
* `scripts/llmtool_term.py`, `serve`, also opens `host.lock` in that directory
  and holds `fcntl.flock`. That file is opened before the `umask(0o077)` block,
  so its own mode is whatever the host process's umask gives (commonly 0644),
  but it is inside the 0700 directory and contains no data; no other user can
  reach it.
* `scripts/llmtool_term.py`, `Session.__init__`, creates a pseudo-terminal with
  `os.forkpty`; the pty device is allocated by the kernel for the same user.
  The code creates no other session files.
* `scripts/llmtool_board.py`, `board_token`, saves the page access value in
  `~/.local/state/llmtool/gui-board-token` with `fchmod(0o600)` and an atomic
  replace; an existing file is reused only when it has no group or other bits,
  is owned by this user, and matches `TOKEN_SHAPE`. This token is the secret
  path segment that `_route` checks.
* The board's periodic card snapshot, `scripts/llmtool_board.py`,
  `write_atomic`, is written with `tempfile.mkstemp` (default 0600) and
  `os.replace`; it is board data, not Terminal session state.

The board server reads the vendored files under
`scripts/llmtool_board_web/vendor/` through `_static`; the Terminal code does
not modify them.

## 7. Result against the required code properties

### Property 1: no terminal route works without the page access value, from another machine, or from another site

Met by the code read here.

* Every route is under `/<token>/` and is checked by
  `BoardRequestHandler._route` with `monitor.hmac.compare_digest`; the page,
  `term-list`, `term-ws` and the three POST actions all go through it.
* The server binds only `127.0.0.1` (`make_board_server`), and
  `BoardRequestHandler.do_POST`/`_handle_get_or_head` call the inherited
  `_check_host`.
* `board_term.post` and `board_term.websocket` require `same_origin`, which
  accepts only the same loopback port; `page_csp` restricts scripts and
  WebSocket targets.

### Property 2: a terminal starts with no environment leaked from the launcher, and its files/sockets are not usable by other users

Met apart from one qualification.

* `clean_env` builds the whitelist in §2 and is used by both `ensure_host` and
  `Session.__init__`; no arbitrary launcher variable is passed.
* `_private_dir` makes the state directory 0700 and checks its owner;
  `serve` creates `host.sock` under `umask 0o077`.
* Qualification: `clean_env` copies the launcher's `TMPDIR` value when it is a
  directory and does not verify that the directory is private to this user.
  The code relies on the macOS per-user `TMPDIR`; it does not enforce that
  property itself.

### Property 3: browser input reaches only the terminal it addresses, and names/sizes cannot start anything or reach a path outside the Terminal state

Met by the code read here.

* `board_term.websocket` attaches the socket to the one session named by the
  `id` query value; `_attached` writes binary payloads only to that session.
* `term.frame(b"r", ...)` is sent only for a text JSON object whose `type` is
  `"resize"` and whose `cols` and `rows` are exact `int`; `Session.resize`
  clamps them to 2..1000 columns and 2..500 rows.
* `board_term.post` copies only `id`, `title`, `cols` and `rows`; `Host.new` /
  `Session.__init__` choose the program (`login_shell`) and `clean_env`, not
  the browser. `_title` collapses whitespace, removes non-printable
  characters and limits the title to `TITLE_MAX` (40); the title is only
  display text.
* The session id is `secrets.token_hex(4)` (8 hex characters) and is used as a
  dictionary key by `Host.get`, never as a filesystem path; the only path the
  page names is the token-checked route and the `VENDOR` allowlist for static
  files.

### Property 4: a terminal's life is separate from the browser connection as #3416 requires, and ended terminals leave no process behind

Not met as worded; this is the main shortfall in this record.

* `scripts/llmtool_term.py`, `_attached`, ends the session when its last page
  detaches (`Session.detach` then `Host.close`). The same result is visible in
  `scripts/llmtool_board_web/terminal.js`, `ws.onclose` and `removeTab`, and in
  the tests `test_early_output_reaches_the_page_and_the_session_ends_with_it`
  and `test_websocket_round_trip_and_origin`.
* That is the behaviour recorded as Owner option C in the module docstring of
  `scripts/llmtool_term.py` (a terminal lives only as long as its page), not a
  terminal that survives a browser connection. A Reviewer must reconcile the
  property's "separate from the browser connection" wording with that recorded
  Owner decision.
* Ended terminals do leave no process behind in normal operation:
  `Session._pump` reaps the child; `Session.close` sends `SIGHUP` and
  `Session._kill` sends `SIGKILL` after 3 seconds; `Host.close` removes the
  session record immediately. As noted in §5, the record can disappear up to
  about 3 seconds before the process group is certainly gone.
* The kill uses `os.killpg(self.pid, ...)` in `Session.close`/`Session._kill`,
  so it reaches the shell's process group. A program that has moved itself to
  another session or process group (for example by calling `setsid`) is no
  longer in that group and is not guaranteed to be killed by this code.

## 8. Shortfalls and review notes

1. **Terminal life is tied to the page connection** (property 4): see §7. This
   is deliberate option C behaviour in `Session._attached`/`Host.close`, but it
   is not "separate from the browser connection" as the property is worded.
2. **`TMPDIR` is taken from the launcher** (property 2): `clean_env` checks
   only that the path is a directory, not that it is owned by this user or
   private. No other launcher variable is passed.
3. **Vendor version**: the reviewed files name the xterm.js source and the
   `VENDOR` allowlist, but the vendored provenance record is
   `scripts/llmtool_board_web/vendor/README.txt`, which is outside this
   Task's read_paths; this record marks the exact pinned version UNKNOWN rather
   than asserting one.
4. **`term-list` has no separate Origin check**: it is a GET that returns only
   session metadata but can start the idle host, and it still requires the page
   token and the inherited Host check. This is noted for defence-in-depth, not
   as a breach of property 1.
5. **Asynchronous close window**: `Host.close` removes a session from the list
   immediately, while `Session._kill` runs after 3 seconds. A page can show the
   terminal as ended slightly before the child process group is certainly
   gone; normal `_pump` reaping still prevents a leftover process.
6. **A detached descendant can escape the kill**: `Session.close` and
   `Session._kill` signal the shell's process group with `os.killpg`. A child
   program that starts a new session or process group (for example with
   `setsid`) is outside that group, so the Terminal code does not guarantee
   killing it when the terminal ends.

No other place in the read code was found where a route works without the
token, cross-origin, from another machine, or where browser-supplied names or
sizes can choose a program or a path.
