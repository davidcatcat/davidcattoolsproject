# GUI monitor boundary record: Terminal page

Issue #3447. This record describes the GUI Terminal page, its routes in the board server and the terminal host, so that a formal Reviewer can check the code against it. It is a description, not an approval and not a test result.

- **Source commit:** `0119b39760055029d428b4e76aa9d4b450da773a` (merged `main`).
- **Files described:**
  - `scripts/llmtool_term.py` (the terminal host);
  - `scripts/llmtool_board_term.py` (the Terminal routes and the WebSocket bridge);
  - `scripts/llmtool_board.py` (examined for `STATIC`, `VENDOR`, `_static`, `BoardRequestHandler`, `TOKEN_FILE`, `TOKEN_SHAPE`, `board_token`, `make_board_server`, `main`);
  - `scripts/llmtool_monitor.py` (examined only for `StateRequestHandler._check_host`, `StateRequestHandler._send_reply`, `StateRequestHandler.do_GET`, `do_HEAD`, `do_PUT`, `do_PATCH`, `do_DELETE`, `do_OPTIONS` and `StateServer.__init__`);
  - `scripts/llmtool_board_web/terminal.html`, `terminal.js`, `terminal.css`;
  - `scripts/llmtool_board_web/vendor/README.txt`;
  - `scripts/test_llmtool_term.py`, `scripts/test_llmtool_board.py` (read for the test names given here).
- **Method:** written by reading the files; no test was run, no server was started. Test names are pointers to where a behaviour is exercised. That they pass is not claimed.
- **Outside this record, not examined:** the contents of the four vendored files and `vendor/LICENSES.txt`; `board.css`; the other functions of `scripts/llmtool_monitor.py`; the Python standard library; what the operating system and the login shell do. The board server as a whole is described in [gui-monitor-boundary-board.md](gui-monitor-boundary-board.md); this record repeats only what the Terminal page rests on.
- This record does not claim to be complete. It states what was read.

## 1. Processes: what starts, as which user, with which environment

### 1.1 Board server

- `llmtool_board.py` `main` builds the HTTP server with `make_board_server`. `make_board_server` calls `monitor.StateServer(("127.0.0.1", port), BoardRequestHandler, ...)`.
- `StateServer.__init__` raises `ValueError("SERVE_HOST_REFUSED")` for any address other than `127.0.0.1`. Test: `ServerTests.test_only_loopback_binds` in `scripts/test_llmtool_board.py`.
- The process runs as the user who started it. `llmtool_board.py`, `llmtool_board_term.py` and `llmtool_term.py` contain no call that changes the user (none of `setuid`, `seteuid`, `sudo`, `su` appears in them; searched).
- The board server keeps its own environment. Section 2 describes what it hands on.

### 1.2 Terminal host

- The host is started by `llmtool_term.py` `ensure_host`. `ensure_host` first tries `connect(state_dir, 1.0)`. If that succeeds it starts nothing.
- Otherwise `ensure_host` calls `_private_dir(state_dir)` and then `subprocess.Popen([sys.executable, <absolute path of llmtool_term.py>, "serve", "--state-dir", state_dir], ...)` with `stdin`, `stdout` and `stderr` on `subprocess.DEVNULL`, `close_fds=True`, `start_new_session=True`, `env=clean_env()` and `cwd="/"`.
- So the host runs as the same user as the board server, in its own session, with the environment of section 2.
- `ensure_host` is reached from `llmtool_board_term.py` `_ask` (used by `post`) and from `websocket`. In each of these the route's caller checks of section 4 come first.
- `serve` takes an exclusive, non-blocking `fcntl.flock` on `host.lock`. If another host holds it, `serve` returns 0. So one state directory has at most one serving host.
- `serve` sets `signal.signal(signal.SIGHUP, signal.SIG_IGN)` in the host process.
- `llmtool_term.py` has `Popen` only in `ensure_host`, and `os.forkpty` and `os.execve` only in `Session.__init__` (searched).

### 1.3 Shell of one terminal

`Session.__init__` runs once per terminal:

- `login_shell` returns the account's `pw_shell` from `pwd.getpwuid(os.getuid())` when it is an absolute path that `os.access(..., os.X_OK)` accepts. Otherwise it returns `/bin/sh`.
- The default `argv` is `["-" + os.path.basename(shell)]`, so the shell starts as a login shell. The program run is `shell`.
- `env` is `clean_env()` unless the caller gives one. `cwd` is `env["HOME"]`, else `/`.
- Under the lock `_SPAWN`, `os.forkpty()` makes the child and its pseudo-terminal. The child calls `os.chdir(cwd)` (errors ignored) and `os.execve(program, argv, env)`. If that fails it calls `os._exit(127)`.
- In the parent, `os.set_inheritable(fd, False)` is called on the host's end of the pseudo-terminal, and `os.pipe()` makes the wake pipe that `Session.close` uses.
- The shell runs as the same user as the host.
- `Session.__init__` accepts `argv`, `env` and `cwd`, but no browser route can set them. `handle` calls `host.new(request.get("title"), _int(request.get("cols"), 80), _int(request.get("rows"), 24))` and nothing else. Only tests pass `argv`, `env` and `cwd` (`HostTests.new`, `SessionEndTests.new` in `scripts/test_llmtool_term.py`).
- `Host.new` refuses more than `MAX_SESSIONS` (16) sessions with `TOO_MANY_SESSIONS`. Test: `HostTests.test_session_limit`.
- Between `os.forkpty` and `os.execve` the child calls `llmtool_term.py` `_default_signals` (#3664; before, PR #3514 reset a fixed list of ten signals). It sets every signal the system lets a process reset back to its default and empties the signal mask (shortfall 9.1). So the shell does not start with the hang-up signal ignored, although the host ignores it (`serve`), and no signal ignored or blocked by the host or its launcher is handed on. `SessionEndTests.test_the_hang_up_also_ends_programs_when_the_host_itself_ignores_hang_ups` closes a terminal while the test process ignores `SIGHUP`.

## 2. Environment of the host and of each shell

`llmtool_term.py` `clean_env` builds a new dictionary. It does not copy `os.environ`. `llmtool_term.py` contains no `os.environ` and no `getenv` (searched).

| Variable | Value | Source in the code |
| --- | --- | --- |
| `HOME` | the account's `pw_dir` | `pwd.getpwuid(os.getuid())` in `clean_env` |
| `USER`, `LOGNAME` | the account's `pw_name` | same |
| `SHELL` | the result of `login_shell` | `clean_env` |
| `PATH` | `/usr/bin:/bin:/usr/sbin:/sbin` | fixed text in `clean_env` |
| `LANG` | `en_US.UTF-8` | fixed text |
| `TERM` | `xterm-256color` | fixed text |
| `COLORTERM` | `truecolor` | fixed text |
| `TERM_PROGRAM` | `llmtool-gui` | fixed text |
| `TMPDIR` | the result of `user_tmp`, only when it is not `None` | `clean_env`, `user_tmp` |

`TMPDIR` is never taken from the environment:

- `user_tmp` returns `None` when `sys.platform` is not `darwin`. `clean_env` then sets no `TMPDIR`.
- On macOS, `user_tmp` asks the system with `os.confstr`, using the name `CS_DARWIN_USER_TEMP_DIR` from `os.confstr_names` (or the number 65537 when that name is missing).
- `user_tmp` returns `None` when `os.confstr` or `os.stat` raises `OSError` or `ValueError`, when the path is empty, or when the path is not absolute.
- `user_tmp` returns the path only when `stat.S_ISDIR` is true, `st_uid` equals `os.getuid()`, and `st_mode & 0o077` is zero. So the owner and the mode are checked.
- Tests: `TerminalEnvironmentTests.test_the_temporary_directory_is_never_the_launchers` and `HostTests.test_clean_env_passes_nothing_from_the_caller` in `scripts/test_llmtool_term.py`.

Where it is used:

- `ensure_host` passes `env=clean_env()` to the host process.
- `Session.__init__` uses `clean_env()` for the shell. This call runs in the host process, so `pwd` and `os.confstr` are asked again there.

Three things a new shell gets from its parent that are not environment variables, all from `Session.__init__` and `ensure_host`:

- the working directory (`cwd`, set by the code: `/` for the host, the home directory for the shell);
- the file-creation mask (the code sets none for the shell; `serve` changes it only around the socket creation and restores it);
- the signal settings (set by the code: every resettable signal at its default and an empty mask, section 1.3).

What the login shell's own start-up files add to the environment is outside this record, not examined.

## 3. How a browser connection reaches a terminal

### 3.1 Routes

All routes are under the page access value: `/<access value>/<name>` or `/<access value>/vendor/<file>` (`BoardRequestHandler._route`).

| Method | Name | What it does | Code |
| --- | --- | --- | --- |
| GET, HEAD | `terminal` | sends `terminal.html` with the policy from `page_csp` | `BoardRequestHandler._send_terminal_page`, `_send_page` |
| GET, HEAD | `terminal.js`, `terminal.css` | sends the file | `STATIC`, `_static` |
| GET, HEAD | `vendor/xterm.js`, `vendor/xterm.css`, `vendor/addon-fit.js`, `vendor/addon-unicode11.js` | sends the file | `VENDOR`, `_static` |
| GET | `term-ws?id=&cols=&rows=` | WebSocket upgrade, then a byte bridge to one session | `llmtool_board_term.websocket` |
| POST | `term-new`, `term-rename` | one host request `new` or `rename` | `BoardRequestHandler.do_POST`, `llmtool_board_term.post` |

- A HEAD request for `term-ws` gets 404. `BoardRequestHandler._handle_get_or_head` reaches that branch only when `send_body` is true.
- A POST to any other name gets 405 (`BoardRequestHandler.do_POST`). PUT, PATCH, DELETE and OPTIONS get 405 after the Host check (`StateRequestHandler.do_PUT`, `do_PATCH`, `do_DELETE`, `do_OPTIONS`).
- `terminal.js` calls `term-new` (`newTab`), `term-rename` (`rename`) and opens `term-ws` (`connect`). The former `term-list` and `term-close` routes are removed (#3664, section 4.3); a request to either gets the answer of an unknown name.

### 3.2 From the page to the shell

1. `terminal.html` loads `vendor/xterm.css`, `board.css`, `terminal.css`, the three vendored scripts and `terminal.js`. All are relative URLs under the access value.
2. `terminal.js` `newTab` sends `POST term-new` with `{cols, rows}` through `call`. `post` passes only the keys `id`, `title`, `cols`, `rows` to the host through `_ask`.
3. `_ask` calls `term.ensure_host` and `term.request`. After an `OSError` or `ValueError` it calls both once more. So one POST can send the same host request twice.
4. `terminal.js` `makeTab` builds the terminal view and calls `connect`. `connect` opens `ws://<location.host><page path>term-ws?id=<id>&cols=<cols>&rows=<rows>`.
5. `llmtool_board_term.py` `websocket` runs the checks of section 4. It reads `id`, `cols`, `rows` from the query; a non-integer size becomes 80 by 24. It calls `term.ensure_host` and `term.connect`, sends one JSON line `{"op": "attach", "id", "cols", "rows"}` and reads one JSON line.
6. If the host is unreachable the route answers 503. If the answer is not `ok` the route answers 404 `No such terminal`. Otherwise it sends the 101 answer with `Sec-WebSocket-Accept` from `accept_key`.
7. After the upgrade, `websocket` copies both ways:
   - a browser binary message becomes `term.frame(b"d", message)` to the host;
   - a browser text message is parsed as JSON; only an object with `type` equal to `resize` and `cols` and `rows` of exact type `int` becomes `term.frame(b"r", "<cols> <rows>")`; any other text message is dropped;
   - a host `b"d"` frame becomes a binary message to the browser (thread `host_to_page`);
   - a host `b"x"` frame becomes the text message `{"type": "exit", "code": ...}`.
8. In the host, `handle` with `op == "attach"` finds the session with `Host.get`, calls `Session.resize`, answers `{"ok": true}` and calls `_attached`.
9. `_attached` wraps the socket in `Client`, calls `Session.attach` and loops on `read_frame`. A `b"d"` frame goes to `Session.write`. A `b"r"` frame goes to `Session.resize`. Other frame kinds are ignored.
10. `Session._pump` reads the pseudo-terminal and sends `b"d"` frames to every attached `Client`. Output from before the first attach is kept in `Session.buffer`, at most `EARLY_BYTES` (64 KiB), and is sent once by `Session.attach`.

Tests: `ServerTests.test_websocket_round_trip_and_origin`, `HostTests.test_early_output_reaches_the_page_and_the_session_ends_with_it`, and the class `WebSocketFrameTests` in `scripts/test_llmtool_term.py`.

### 3.3 Host socket protocol

- The host listens on a Unix stream socket (`_Server`, a `socketserver.UnixStreamServer` with `ThreadingMixIn`). It does not listen on TCP.
- One connection carries one JSON line request, read by `read_line` up to `REQUEST_MAX` (4096 bytes), and one JSON line answer (`handle`).
- The operations are `list`, `new`, `rename`, `close`, `attach`. Anything else gets `{"ok": false, "error": "BAD_REQUEST"}` (`handle`).
- After a successful `attach` the same connection carries frames: one type byte, a 4-byte big-endian length, the payload (`frame`, `read_frame`). A frame longer than `FRAME_MAX` (4 MiB) raises `ValueError`.
- `handle` does not check who connects. Access to the host is what the directory and socket modes of section 6 give.

### 3.4 Limits on sizes

- WebSocket: a client frame must be masked; a frame or message over `WS_MESSAGE_MAX` (1 MiB) raises `ValueError`, which ends the bridge (`WebSocket._frame`, `WebSocket.recv`).
- POST body: `0 <= Content-Length <= BODY_MAX` (4096), else 400 (`post`).
- Board side of a host answer: `term.request` reads one line up to 1 MiB.

## 4. Caller check on every terminal route

### 4.1 The checks

- **Host header.** `StateRequestHandler._check_host` answers 403 unless the `Host` header, stripped and lower-cased, is `127.0.0.1:<port>` or `localhost:<port>`. `BoardRequestHandler.do_POST` and `BoardRequestHandler._handle_get_or_head` call it first. Test: `ServerTests.test_read_only_and_loopback_host` in `scripts/test_llmtool_board.py`.
- **Access value.** `BoardRequestHandler._route` answers 404 unless the path has the form above and the second path piece equals `self.server.token` under `monitor.hmac.compare_digest`. For a four-piece path the third piece must be `vendor` and the fourth must be a key of `VENDOR`. Tests: `ServerTests.test_page_vendor_and_token` in `scripts/test_llmtool_term.py`, `ServerTests.test_page_and_files_need_the_token` in `scripts/test_llmtool_board.py`.
- **Origin, strict form.** `llmtool_board_term.py` `same_origin` is true only when the `Origin` header, stripped and lower-cased, is `http://127.0.0.1:<port>` or `http://localhost:<port>`. A missing `Origin` is false.
- **Origin, GET form: removed (#3664).** `_same_origin_get` served only `term-list`. Both are gone from `llmtool_board_term.py` (section 4.3).

The order on every route is: Host check (403), access value (404), then the route's own check (403).

### 4.2 What each route runs

| Route | Host header | Access value | Origin | Other checks | Code |
| --- | --- | --- | --- | --- | --- |
| `GET`/`HEAD` `terminal` | yes | yes | **none** | none | `_handle_get_or_head`, `_send_terminal_page` |
| `GET`/`HEAD` `terminal.js`, `terminal.css` | yes | yes | **none** | name must be a key of `STATIC` | `_handle_get_or_head` |
| `GET`/`HEAD` `vendor/<file>` | yes | yes | **none** | file must be a key of `VENDOR` | `_route`, `_handle_get_or_head` |
| `GET` `term-ws` | yes | yes | **yes**, `same_origin` | `Sec-WebSocket-Key` decodes to 16 bytes; `Upgrade` contains `websocket`; `Connection` names `upgrade`; `Sec-WebSocket-Version` is `13` | `websocket` |
| `POST` `term-new`, `term-rename` | yes | yes | **yes**, `same_origin` | body size and JSON object | `post` |

### 4.3 `term-list` and `term-close` are removed (#3664)

- The terminal routes are only those `terminal.js` calls: `term-new` (`newTab`), `term-rename` (`rename`) and `term-ws` (`connect`). `terminal.js` never called `term-list` or `term-close`, and no planned caller of either is recorded in the GUI records ([gui-monitor-boundary-pages.md](gui-monitor-boundary-pages.md) names `term-list` only as a Terminal route, with no caller).
- `llmtool_board_term.py` has no `list_sessions` and no `_same_origin_get` any more. The POST routes are the keys of `llmtool_board_term.py` `POST_OPS` (`term-new` to host request `new`, `term-rename` to `rename`); `post` takes its host request from that table.
- `llmtool_board.py` `BoardRequestHandler.do_POST` passes a POST to `board_term.post` only when the name is a key of `POST_OPS`. Every other POST name, `term-close` included, gets 405 `Method Not Allowed` with `Allow: GET, HEAD`, the answer of any unknown name.
- `llmtool_board.py` `BoardRequestHandler._handle_get_or_head` has no `term-list` branch. A GET or HEAD of `term-list` reaches the final branch and gets 404 `Not Found`, the answer of any unknown name. In `mode="board"` the `term-` prefix already answers 404.
- Neither name reaches `_ask`, `ensure_host` or the terminal host.
- The page still opens a terminal (`term-new`), renames it (`term-rename`) and ends it by closing its WebSocket (`terminal.js` `removeTab`; section 5.1). None of that used either removed route.
- The terminal host keeps its own `list` and `close` requests (`llmtool_term.py` `handle`). `Host.close` is how the host ends a session when its last page connection goes and when `Host.reap` removes an unattached one; `list` serves `llmtool_term.py list` on the command line. Neither is reachable from the browser.
- Tests: `ServerTests.test_term_list_and_term_close_are_unknown_routes` in `scripts/test_llmtool_board.py` (each name, by GET, HEAD and POST from the page's own origin, gets the same status, type and body as an unknown `term-` name, and the host is never asked); `PhoneServerTests.test_no_terminal_and_no_write` and `TerminalServerModeTests.test_board_mode_has_no_terminal_route_and_names_the_terminal_only_when_it_is_ours` in the same file are unchanged.

### 4.4 What these checks do not cover

- The three kinds of GET route with no Origin check (`terminal`, the two static files, the vendored files) return fixed files of the repository. They start no process and send no host request (`_send_page`, `_static`). The vendored files are compared with their recorded SHA-256 values by a test only, not when they are served (section 9, item 12).
- `Origin` and `Sec-Fetch-Site` are request headers. A program that is not a browser can send any value. So the origin checks protect against another site open in a browser. They do not protect against a local program that already has the access value.
- The server has no cookie and no login. A caller is known only by the access value. The same statement and its search are in [gui-monitor-boundary-board.md](gui-monitor-boundary-board.md), section 2.
- A process of the same user can connect to `host.sock` directly and skip every check in this section (section 3.3, `handle`).

### 4.5 Page policy

- `page_csp` gives the Terminal page: `default-src 'none'`, `frame-ancestors 'none'`, `form-action 'none'`, `script-src 'self'`, `style-src 'self' 'unsafe-inline'`, `img-src 'self' data:`, `frame-src 'self'`, and `connect-src 'self' ws://127.0.0.1:<port> ws://localhost:<port>`.
- `_send_page` also sets `Cache-Control: no-store`, `X-Content-Type-Options: nosniff` and `Referrer-Policy: no-referrer`.
- The 101 answer in `websocket` carries none of these headers.
- Tests: `ServerTests.test_page_vendor_and_token`, `ServerTests.test_terminal_page_frames_the_board_and_nothing_else_can` in `scripts/test_llmtool_term.py`.

## 5. Lifetime of a terminal and of the host

### 5.1 A terminal ends with its page (Owner option C, #3416)

The Owner chose that a terminal lives only as long as its page (module docstring of `llmtool_term.py`; header comment of `terminal.js`). The code that does this:

- `_attached` loops until `read_frame` raises `EOFError`, `OSError` or `ValueError`, or until `Client.dead` is set. Its `finally` calls `Session.detach`. When `detach` returns true (no `Client` is left) and a host was given, it calls `Host.close(session.id)`.
- `websocket` ends its loop on a close frame, a read error or a protocol error. Its `finally` calls `host.shutdown(socket.SHUT_RDWR)` and `host.close()` on the host connection. That is the end of file `_attached` sees.
- `terminal.js` `removeTab` closes the WebSocket. `closeTab` calls `removeTab` after a confirmation. So closing a tab ends the terminal by closing its connection, not by `term-close`.
- `terminal.js` `ws.onclose` marks the tab as ended and does not reconnect.
- `terminal.js` registers `beforeunload`, which asks before the page is closed or reloaded while `live()` is not zero. The browser then closes the WebSockets; that step is browser behaviour, outside this record, not examined.
- `terminal.js` `view` shows the home, office and board pages in frames inside the Terminal page. It closes no WebSocket. So switching between these views does not end a terminal.
- More than one connection can attach to one session (`Session.clients` is a set; `handle` does not refuse a second `attach`). The session ends when the last one leaves (`Session.detach`).
- If the board server process ends, its host connections close. What `_attached` then does is the same as above.

Tests: `HostTests.test_early_output_reaches_the_page_and_the_session_ends_with_it`, `ServerTests.test_websocket_round_trip_and_origin`.

A page that is slow does not end its terminal. `_attached` sets `sock.settimeout(None)` and `Client.send` uses a blocking `sendall`. A page that stops reading pauses the shell's output. Test: `HostTests.test_a_page_that_stops_reading_is_not_cut_off`.

### 5.2 Sessions no page attached to

- `Host.reap` closes every session whose `attached` is false and whose age is over `ATTACH_GRACE` (30.0 seconds).
- `Session.attach` sets `attached` to true on the first attach and it is never set back.
- `serve` runs `Host.reap` in the thread `reaper`, every 5 seconds.
- Test: `HostTests.test_unattached_sessions_are_reaped_and_idle_host_may_exit`.

### 5.3 The host exits when idle

- `Host.reap` returns true when there are no sessions and `empty_since` is more than `IDLE_EXIT` (60.0 seconds) ago. `Host.close` sets `empty_since` when the last session is removed.
- `reaper` then calls `server.shutdown()`. `serve` calls `server.server_close()`, removes `host.sock` and returns 0.
- The host does not exit because the board server stops. It exits only by this rule.

### 5.4 How a session ends now (#3447, PR #3508)

`Host.close` calls `Session.close`, then removes the session from `Host.sessions` and `Host.order` at once. The end itself runs in the session's pump thread.

1. **`Session.close` only asks.** Under `Session.lock`, if `closing` is set or `alive` is false it returns. Otherwise it sets `closing` and writes one byte to the wake pipe (`os.write(self._wake_w, b"x")`). It then starts a `threading.Timer(HANGUP_WAIT, self._release_pages)` and returns. It sends no signal and closes no descriptor.
2. **The pump wakes.** `Session._pump` waits in `select.select([self.fd, self._wake_r], [], [])`. It leaves its loop when the wake pipe is readable, when a read of the pseudo-terminal returns no data or fails, or when `select` fails.
3. **The hang-up.** `Session._hang_up` sets `hung_up`, opens the null device (`os.open(os.devnull, os.O_RDWR)`) and calls `os.dup2(null, self.fd, inheritable=False)`. This closes the host's end of the pseudo-terminal while the descriptor number stays in use, pointing at the null device.
4. **First wait.** `Session._collect(HANGUP_WAIT)` polls `os.waitpid(self.pid, os.WNOHANG)` every 0.05 seconds for up to `HANGUP_WAIT` (3.0 seconds). If the shell has ended, `exit_code` is set and `_hang_up` returns.
5. **Kill of the shell only.** Otherwise `_hang_up` calls `os.kill(self.pid, signal.SIGKILL)`. `self.pid` is the shell that `os.forkpty` returned. At this point `_collect` has not collected it, so it is still the host's own uncollected child.
6. **Second wait.** `Session._collect(KILL_WAIT)` waits up to `KILL_WAIT` (5.0 seconds). If the shell is still not collected, a daemon thread runs `_collect(None)` and nothing more is signalled.
7. **Clean-up.** `Session._pump` then takes `Session.io`, sets `gone`, closes the descriptor, sets `alive` to false, closes the wake pipe and sends a `b"x"` frame with the exit code to every attached `Client`.

Facts about this path:

- `os.kill` appears once in `llmtool_term.py`, in `Session._hang_up`. `killpg`, `getpgid`, `setsid`, `SIGTERM` do not appear in the file. `SIGHUP` appears in code only in `serve`, where the host ignores it for itself; the shell gets it back at its default through `_default_signals` (searched).
- The host looks no process up by number. The only process ID it uses is `Session.pid`.
- `Session._pump` is the only caller of `Session._hang_up`, and `Session._collect` is the only place that calls `os.waitpid`. The docstring of `_pump` states the intent: the shell's process ID is used only while it is the host's uncollected child.
- The same path runs when the shell ends by itself. The pump reads no data, calls `_hang_up`, and `_collect` finds the shell ended.
- `Session.write` and `Session.resize` take `Session.io` and return when `gone` is set. Between the hang-up and `gone`, the descriptor number points at the null device, so page input in that window goes to the null device (docstring of `_hang_up`).
- A session whose shell has ended stays in `Host.sessions` with `alive` false until its page connection goes or, if no page ever attached, until `Host.reap` removes it (`Session.info`, `Host.close`, `Host.reap`).

**A page that stopped reading.** The pump can be held inside `Client.send` when a page does not read. `Session._release_pages`, run by the timer `HANGUP_WAIT` seconds after `Session.close`, calls `Client.drop` on every attached client when the session is still `alive` and `hung_up` is false. `Client.drop` sets `dead` and calls `sock.shutdown(socket.SHUT_RDWR)`, which frees a send in progress. Test: `SessionEndTests.test_a_page_that_stopped_reading_does_not_hold_the_close`.

**Time bounds from the code.** From `Session.close` to `alive` false: up to `HANGUP_WAIT` for the release of a held pump, then up to `HANGUP_WAIT` and `KILL_WAIT` in `_hang_up`. The session leaves `Host.list` at once (`Host.close`), before the shell has ended.

Tests in `SessionEndTests` (`scripts/test_llmtool_term.py`): `test_close_hangs_up_the_shell_and_the_program_in_the_foreground`, `test_background_jobs_end_when_the_shell_passes_the_hang_up_on`, `test_a_program_told_to_ignore_hang_ups_may_stay_and_does_not_hold_the_close`, `test_a_shell_that_stays_is_killed_within_the_bound`, `test_close_twice_and_use_after_the_end_are_harmless`. These tests build `term.Host()` inside the test process and do not go through `serve`.

### 5.5 Stated limits: what may keep running

The module docstring of `llmtool_term.py` states two limits, and the code matches them because the host signals only the shell:

- a job that was told to ignore hang-ups (for example with `nohup` or `disown`) may keep running;
- a program that began its own session may keep running.

`SessionEndTests.test_a_program_told_to_ignore_hang_ups_may_stay_and_does_not_hold_the_close` exercises the first limit.

What the operating system does when the host's end of a pseudo-terminal is closed, and what the login shell does on a hang-up (for example whether it passes it on to its background jobs), is outside this record, not examined. The host code relies on it and does not enforce it.

## 6. Files and sockets the Terminal code creates, and their access

| Object | Path | Made by | Access set by the code |
| --- | --- | --- | --- |
| State directory | `~/.local/state/llmtool/gui-term` (`STATE_DIR`) | `_private_dir`, called by `ensure_host` (in the board server, only when the probe connection fails) and by `serve` | `os.makedirs(path, mode=0o700, exist_ok=True)`. A directory not owned by the user raises `PermissionError`. If any group or other bit is set, `os.chmod(path, 0o700)`. Parent directories that `makedirs` creates get no mode from this code. |
| Host socket | `host.sock` in the state directory (`SOCKET_NAME`, `socket_path`) | `serve`, through `_Server` | `serve` removes an old socket, sets `os.umask(0o077)` around the construction of `_Server` and restores the old mask. The code calls no `chmod` on the socket. So the socket has no group or other bit because of that mask. `serve` removes the socket when it returns. |
| Lock file | `host.lock` in the state directory (`LOCK_NAME`) | `serve`, `open(..., "w")` | Opened before the `umask(0o077)` block, so its mode comes from the mask the host inherited. It holds no data. It lies inside the `0700` directory. The code never removes it. |
| Pseudo-terminal | made by the system | `Session.__init__`, `os.forkpty` | The host's end is made non-inheritable with `os.set_inheritable(fd, False)`. The access mode of the terminal device is set by the system: outside this record, not examined. |
| Wake pipe | none (a pipe) | `Session.__init__`, `os.pipe` | Not a file. Closed in `Session._pump`. |
| Page access value | `~/.local/state/llmtool/gui-board-token` (`TOKEN_FILE`) | `llmtool_board.py` `board_token` | Written through `tempfile.mkstemp`, `os.fchmod(fd, 0o600)` and `os.replace`. An existing file is reused only when it has no group or other bit, is owned by the user and matches `TOKEN_SHAPE`. Test: `TokenTests.test_token_is_saved_private_and_reused` in `scripts/test_llmtool_board.py`. |

- The Terminal code writes no log and no session record. In `llmtool_term.py` the text `open(` appears twice: the lock file in `serve` and the null device in `Session._hang_up` (`os.open(os.devnull, ...)`). `llmtool_board_term.py` has none (searched).
- The board server reads the page files and the vendored files through `_static`. The Terminal code does not change them.
- When the probe connection in `ensure_host` succeeds, the board server does not call `_private_dir`. It then uses the socket without checking the directory's owner or mode in that call.
- The page uses two display settings in the browser's `localStorage` (`terminal.js`): it reads and writes the layout setting (`setGrid`) and only reads the theme setting. They hold no terminal data.
- The board's other files (the card snapshot and others) are described in [gui-monitor-boundary-board.md](gui-monitor-boundary-board.md), section 6.

## 7. Vendored page libraries

From `scripts/llmtool_board_web/vendor/README.txt`: the files are "vendored unchanged from the npm registry (2026-12-04, #3416)", under the MIT licence, with `LICENSES.txt` beside them.

| Served file | Package and version (from `README.txt`) | Path inside the package (from `README.txt`) |
| --- | --- | --- |
| `vendor/xterm.js` | `@xterm/xterm` 6.0.0 | `lib/xterm.js` |
| `vendor/xterm.css` | `@xterm/xterm` 6.0.0 | `css/xterm.css` |
| `vendor/addon-fit.js` | `@xterm/addon-fit` 0.11.0 | not named in `README.txt` |
| `vendor/addon-unicode11.js` | `@xterm/addon-unicode11` 0.9.0 | not named in `README.txt` |

- `README.txt` also lists one SHA-256 value for each of the four files.
- The server serves exactly these four names (`VENDOR`). `README.txt` and `LICENSES.txt` are not served; `ServerTests.test_page_vendor_and_token` in `scripts/test_llmtool_term.py` asks for `vendor/README.txt` and expects 404.
- `terminal.html` loads the four files. `terminal.js` uses `window.Terminal`, `window.FitAddon.FitAddon` and `window.Unicode11Addon.Unicode11Addon` (`makeTab`).
- Not done for this record: the SHA-256 values were not recomputed, the files were not compared with the npm registry, and their contents were not read. These are outside this record, not examined.

## 8. Result against the code properties

Each result is taken from the code read for this record. No test was run.

### P1. No terminal route works without the page access value, from another machine, or from another site

**Met, with a stated limit.**

- **Access value: met for every route.** `BoardRequestHandler._route` runs before every route in section 3.1 and answers 404 without the value.
- **Another machine: met.** `StateServer.__init__` accepts only `127.0.0.1`, and `StateRequestHandler._check_host` refuses any other `Host` header. The host listens on a Unix socket only (`_Server`).
- **Another site, per route:**
  - `term-new`, `term-rename`: met. `post` requires `same_origin`. Test: `ServerTests.test_posts_need_the_page_origin`.
  - `term-ws`: met. `websocket` requires `same_origin`. Test: `ServerTests.test_websocket_round_trip_and_origin`.
  - `term-list`, `term-close`: removed (#3664, section 4.3); a request to either reaches no host.
  - `terminal`, `terminal.js`, `terminal.css`, `vendor/<file>`: no Origin check. These GET routes return fixed repository files, start no process and reach no terminal. `page_csp` sets `frame-ancestors 'none'` on the page.
- **Stated limits:**
  - The origin checks rest on headers that a browser sets. A local program that has the access value can send them (section 4.4).
  - A process of the same user can use `host.sock` directly, without the access value (section 3.3). Another user on the same machine can reach the loopback port; only the access value stops that caller.

### P2. A terminal starts with no environment taken from the launcher, and its files and sockets are usable only by this user

**Met, with a stated limit.**

- **Environment: met.** `clean_env` builds every value from `pwd`, fixed text and `user_tmp`. It reads no environment variable. `user_tmp` asks `os.confstr` and checks owner and mode. `ensure_host` and `Session.__init__` both use `clean_env`. No route can pass `env` (section 1.3).
- **Files and sockets: met for the state directory and the socket.** `_private_dir` sets and checks the directory; `serve` creates the socket under `os.umask(0o077)`. The access value file is `0600` (`board_token`).
- **Stated limits:**
  - Parent directories created by `os.makedirs` get no mode from this code. (`host.lock` is now owner-only by the code itself, `llmtool_term.py` `_take_lock`; shortfall 9.10.)
  - The file-creation mask of the host is not an environment variable and is handed on to the shell as it is. Signal settings are not handed on: every signal the system lets a process reset is set back to its default and the signal mask is emptied (`llmtool_term.py` `_default_signals`; shortfall 9.1).
  - "Only this user" means any process of this user (`handle` checks no caller).

### P3. Browser input reaches only the terminal it addresses, and titles, sizes and ids cannot start a program or reach a path

**Met.**

- **Input.** `websocket` opens one host connection per WebSocket and attaches it to the one session named by `id`. `_attached` holds that one `Session` and calls only its `write` and `resize`. During the end of a session, input goes to the null device (`Session._hang_up`, `Session.write`). `_SPAWN` and `os.set_inheritable(fd, False)` keep one terminal's end out of another shell.
- **Program.** The program is `login_shell()` and the arguments are fixed in `Session.__init__`. `handle` passes only a title and two sizes to `Host.new`.
- **Titles.** `_title` accepts only a string, joins its whitespace, removes non-printable characters and cuts it to `TITLE_MAX` (40). The title is stored in `Session.title` and returned by `Session.info`. The page puts it in the document with `textContent` (`el`, `rename` in `terminal.js`). Test: `HostTests.test_list_rename_close_and_exit`.
- **Sizes.** `_int` accepts only an exact `int`, else a default. `Session.resize` limits the values to 2..1000 columns and 2..500 rows and passes them to one `fcntl.ioctl` call. In `websocket`, a resize is passed on only for exact `int` values.
- **Ids.** A session id is `secrets.token_hex(4)`. `Host.get` requires a string and uses it only as a dictionary key. No id, title or size is joined into a path. The only paths taken from a request are the route name, checked against `STATIC`, and the vendored file name, checked against `VENDOR`.
- **Note, not a breach of P3.** A session is not tied to the page that made it. Any caller that passes section 4 and knows a session id can attach to or rename that session (`handle`). See shortfall 9.3.

### P4. A terminal ends with its page as #3416 option C requires, and what may remain after the end is exactly the stated limits

**Met, with a stated limit.**

- **Ends with its page: met.** `_attached` calls `Host.close` when the last connection of a session goes (section 5.1). A session no page attached to ends after `ATTACH_GRACE` (`Host.reap`). The host exits after `IDLE_EXIT` without sessions (`Host.reap`, `serve`).
- **The end itself.** The host closes its end of the pseudo-terminal, waits `HANGUP_WAIT`, sends `SIGKILL` to the shell only while it is its own uncollected child, and waits `KILL_WAIT` (`Session._hang_up`, `Session._collect`). A page that stopped reading cannot hold this (`Session._release_pages`, `Client.drop`).
- **What may remain:** the two limits of section 5.5. The host signals nothing but the shell, so it cannot reach them.
- **Stated limits of this result:**
  - That every other program of the terminal ends on the hang-up is done by the operating system and the shell, not by this code. It is outside this record, not examined. The word "exactly" in the property therefore rests on that behaviour and is not shown by the code alone.
  - The shell is started with default settings for the hang-up signal (section 1.3), so the limits above are the stated ones.
  - If the shell is not collected within `KILL_WAIT` after the kill, the code signals nothing more and waits in a thread (`Session._hang_up`).

## 9. Shortfalls and review notes

These are things the code does not do, or does in a way a Reviewer should weigh. None is claimed to be a defect by this record.

1. **Fixed (#3664): every signal is reset and the mask is emptied.** Before, `Session.__init__` set ten named signals back to their defaults in the child and handed on any other ignored signal and the host's signal mask. Now the child calls `llmtool_term.py` `_default_signals` between `os.forkpty` and `os.execve`. It sets every number of `signal.valid_signals()` except `SIGKILL` and `SIGSTOP` to `signal.SIG_DFL`, skipping a number the system refuses (`OSError`, `ValueError`), and then calls `signal.pthread_sigmask(signal.SIG_SETMASK, ())`. So the shell starts with every signal the system lets a process reset at its default and with an empty mask, whatever the host or its launcher ignored or blocked. A fork child has no pending signal, so the unblocking delivers nothing. Test: `SessionEndTests.test_the_shell_starts_with_default_signals_and_an_empty_mask` in `scripts/test_llmtool_term.py` ignores `SIGUSR1` and `SIGALRM` in the test process, blocks `SIGUSR2`, `SIGWINCH` and `SIGHUP` in the thread that starts the session (as the host's request threads do), and has the started program report how many of the ignored ones it still ignores and how many signals it has blocked; both must be 0.
2. **The host checks no caller.** `handle` serves any connection to `host.sock`. The access value, Host and Origin checks exist only in the board server. Protection of the host is the directory and socket modes of section 6.
3. **No tie between a session and its page.** Any caller that passes section 4 and knows a session id can attach to or rename that session, and a second attach to a live session is accepted (`handle`, `Session.attach`). Since #3664 the board server has no route that lists sessions or closes one by id: a page learns an id only from the answer to its own `term-new` (`llmtool_board_term.py` `post`). The host itself still answers the `list` and `close` requests on `host.sock` (`llmtool_term.py` `handle`, and the `list` command of `main`); only a process of the same user reaches that socket (item 2, section 6).
4. **Fixed (#3664): `term-list` and `term-close` are removed.** `terminal.js` called neither and no planned caller is recorded. A request to either now gets the answer of an unknown name and does not reach the host (section 4.3).
5. **The static GET routes have no Origin check.** `terminal`, `terminal.js`, `terminal.css` and `vendor/<file>` need the access value and the Host header only (section 4.2).
6. **Origin checks are browser checks.** They rest on request headers (section 4.4).
7. **`Connection` header.** `websocket` checks `Upgrade`, the key and the version, but not that the `Connection` header names `Upgrade`.
8. **A request can be sent twice.** `_ask` repeats `ensure_host` and `request` once after an error. For `term-new` this could create two sessions when the first answer was lost; the second one would end after `ATTACH_GRACE` if no page attaches (`Host.reap`).
9. **The session leaves the list before its shell has ended.** `Host.close` removes it at once; the end can take up to the bounds of section 5.4. A new session can be created in that time, so more than `MAX_SESSIONS` shells can exist for a short time.
10. **`host.lock` is never removed. Its mode is fixed (#3664).** `serve` now takes the lock through `llmtool_term.py` `_take_lock`. `_take_lock` opens `host.lock` through `llmtool_term.py` `_open_lock` with `os.open(..., O_RDWR | O_CREAT | O_NOFOLLOW | O_CLOEXEC, 0o600)`. The inherited file-creation mask can only take bits away from that `0600`; a restrictive mask such as `0o777` leaves a new file at mode `000`. So `_take_lock` then calls `os.fchmod(fd, 0o600)` whenever the opened file's mode is anything other than `0600`: the file ends up `0600` (owner read and write, nothing else) under any inherited mask, new or existing. When the open itself is refused (`PermissionError`) and the path is a regular file owned by this user (`os.lstat`), as with a mode `000` file left by an earlier start, `_open_lock` sets it to `0600` with `os.chmod` and opens it once more; anything else is raised as before. A link in place of the file is not followed. It then takes the exclusive, non-blocking `fcntl.flock`; only when another host holds it (`BlockingIOError`) does `_take_lock` close the descriptor and return `None`, and `serve` return 0 as before. Any other error, from `os.fstat`, `os.fchmod` or `fcntl.flock`, closes the descriptor and is raised, so `serve` fails instead of passing for a host that found another one running; a lock file whose mode could not be set to `0600` is never used. `serve` keeps the descriptor open while it serves (`_serve_locked`) and closes it when it returns. The file is still never removed. Tests: `LockFileTests.test_the_lock_file_is_owner_only_whatever_the_mask` (under `os.umask(0)` the new file is `0600` and owned by the user, and a second `_take_lock` is refused), `LockFileTests.test_the_lock_file_is_owner_only_under_a_restrictive_mask_and_reopens` (under `os.umask(0o777)` the new file is `0600`, and after the first descriptor is closed a second `_take_lock` under the same mask opens and locks it again), `LockFileTests.test_an_existing_lock_file_open_to_others_is_made_owner_only` (an existing `0666` file becomes `0600`) `LockFileTests.test_an_existing_lock_file_the_owner_cannot_open_is_made_owner_only` (an existing `000` file becomes `0600` and is locked), `LockFileTests.test_a_failed_mode_correction_is_raised_not_taken_for_another_host` (with `os.fchmod` made to fail, `_take_lock` and `serve` raise, and a later `_take_lock` still locks the file) and `LockFileTests.test_a_lock_error_other_than_contention_is_raised` (an `ENOLCK` from `fcntl.flock` is raised, not returned as `None`), all in `scripts/test_llmtool_term.py`.
11. **The directory is not rechecked when the socket answers.** `ensure_host` calls `_private_dir` only when its probe connection fails (section 6).
12. **Vendored files are compared with their recorded hashes by a test (#3664), not at run time.** `vendor/README.txt` lists one SHA-256 value per vendored file and states the rule. `VendorHashTests.test_every_vendored_file_matches_its_recorded_hash` in `scripts/test_llmtool_term.py` reads every entry of `scripts/llmtool_board_web/vendor` except `README.txt` and `LICENSES.txt` (this project's own notes), and fails when an entry is not a regular file, has no recorded value, or has a different SHA-256, when a recorded file is missing, when a file is recorded twice, or when the checked names differ from the served names (`llmtool_board.py` `VENDOR`). `_static` still only reads the file; no check runs when a file is served.

Not examined for this record, and so not covered by any statement above: browser behaviour (when a WebSocket is closed on reload or tab close, how `Sec-Fetch-Site` and `Origin` are set), the vendored libraries, the operating system's terminal handling, and the login shell.

## 10. Changes after this record

The record above describes `0119b397`. Changed since, by the review of the independent development line (#3447):

- **Shortfall 7 is fixed.** `llmtool_board_term.py` `websocket` also requires a `Connection` header that names `upgrade` (`test_an_upgrade_without_the_connection_header_is_refused` in `scripts/test_llmtool_term.py`).
- **Shortfall 11 is fixed.** `llmtool_term.py` `ensure_host` calls `_private_dir` before it probes the socket, every time.
- **Left as they are, by decision of that review:** 1 (the ten named signals cover what the host and the Python runtime ignore), 2 and 3 (the host trusts its directory, which only this user can open; a caller that passed the board's checks may use any session), 4, 5, 6 and 12 (stated facts, no defect), 8 (a repeated `term-new` leaves at most one unattached session, which ends after `ATTACH_GRACE`), 9 (a short overshoot of `MAX_SESSIONS` while a session ends), 10 (the lock file lives in the private directory).
- **Checked on the Mac (2026-12-05, after a board restart):** one terminal opened through the running host with the login shell; a background job and a foreground program both ended when the page connection closed.
- **PR #3535 (Issue #3286, `9e1196c0`):**
  - **Separate terminal port and server process (`scripts/llmtool_board.py`):** `make_board_server` now accepts `mode` (`"both"`, `"board"`, or `"terminal"`) and `terminal_port`. Without `--terminal-port` (`0`, default), `main` runs `mode="both"` as before. With `--terminal-port` (suggested `TERMINAL_PORT = 8764`), `main` calls `ensure_terminal_server` to start `sys.executable <llmtool_board.py> --terminal-only --port <port>` as a detached process (`subprocess.Popen`, `start_new_session=True`, `close_fds=True`, `stdin=DEVNULL`, `stdout`/`stderr` appended to `TERMINAL_LOG` `~/.local/state/llmtool/gui-terminal-server.log`) unless `terminal_server_running` is already true, and runs the board in `mode="board"`. `serve_terminal` binds `127.0.0.1:<port>` in `mode="terminal"` with `board_token()`, then acquires `fcntl.flock(LOCK_EX | LOCK_NB)` on `server-<port>.lock` in `term_state_dir` (ensured private via `board_term.term._private_dir`); if another process holds the lock it exits `1`. In `mode="terminal"`, `BoardRequestHandler` serves only `terminal`, `TERMINAL_STATIC` (`terminal.js`, `terminal.css`, `board.css`), `vendor/<file>`, `term-list`, `term-ws`, and POST `term-new`, `term-rename`, `term-close` (other paths get `404` or `405`).
  - **Board redirect / answer (`scripts/llmtool_board.py`):** in `mode="board"`, `vendor/*`, `term-*`, and `terminal.js` get `404`, and POST `term-new`, `term-rename`, and `term-close` get `405`; `GET`/`HEAD` `terminal` answers `302` with `Location: http://127.0.0.1:<terminal_port>/<token>/terminal` when `terminal_server_running` is true, and `503` (`終端機服務沒有在跑。\n`) otherwise (`_handle_get_or_head`, `do_POST`).
  - **What the terminal page frames (`scripts/llmtool_board_term.py`, `scripts/llmtool_board.py`):** `page_csp` in `scripts/llmtool_board_term.py` omits `frame-src 'self'`, so under `default-src 'none'` the terminal page frames no other page; `BOARD_CSP` in `scripts/llmtool_board.py` sets `frame-ancestors 'none'`. (See [gui-monitor-boundary-board.md](gui-monitor-boundary-board.md) and [gui-monitor-boundary-pages.md](gui-monitor-boundary-pages.md) for the board server and board/office/home pages.)
  - **Superseded earlier statements in this record:** section 1.1 (single board server process when `--terminal-port` is used), section 3.1 (terminal routes served on the board server itself in `mode="board"`), section 4.5 (`page_csp` `frame-src 'self'`), section 5.1 (the statement that the Terminal page shows `home`, `office`, and `board` in frames inside the Terminal page, and that ending the board server closes the terminal host connections when `--terminal-port` is used), and section 6 (new files `TERMINAL_LOG` and `server-<port>.lock` created by `scripts/llmtool_board.py`).
- **Issue #3664 (Advisor ruling on the #3447 records): shortfalls 1, 4, 10 and 12 are closed.** The decision above to leave them as they are is replaced for these four. What the page does is unchanged: it opens, renames and ends terminals as before.
  - **Signals (shortfall 1):** the shell starts with every signal the system lets a process reset at its default and with an empty signal mask (`llmtool_term.py` `_default_signals`, called by `Session.__init__` in the child). Section 9, item 1.
  - **Lock file (shortfall 10):** `host.lock` is set to exactly `0600` by the code under any inherited file-creation mask, including one that would leave it at `000`, and a `000` file left by an earlier start is reopened after its mode is set (`llmtool_term.py` `_take_lock` and `_open_lock`, used by `serve`). Only lock contention counts as another host running; a failed mode check or correction, or any other lock error, is raised and `serve` fails. It is still never removed. Section 9, item 10.
  - **Vendored files (shortfall 12):** a test compares every vendored file with the SHA-256 recorded beside it in `vendor/README.txt` and fails on a difference or on a file not recorded; nothing is checked at run time. Section 9, item 12.
  - **Routes (shortfall 4):** `term-list` and `term-close` are removed (`llmtool_board_term.py` `POST_OPS`, `post`; `llmtool_board.py` `BoardRequestHandler.do_POST`, `BoardRequestHandler._handle_get_or_head`). A request to either gets the answer of an unknown name: 404 for GET and HEAD, 405 for POST. No planned caller of either is recorded. Sections 4.2, 4.3 and section 9, item 4.
  - **Superseded earlier statements in this record:** section 1.2 (`_ask` is used only by `post`; there is no `list_sessions`); section 1.3, last bullet (the ten named signals; the mask is no longer handed on); section 2, last list (signal settings); section 3.1 (the `term-list` row, `term-close` in the POST row, and the note that the two exist on the server); section 3.2 step 2 and section 5.1 (`term-close` is no longer a route); section 6 (the `host.lock` row: its mode is now set by the code); section 7 (the hashes are now checked by a test); section 8, P1 (`term-list` and `term-close` per-route lines) and P2 (the `host.lock` and signal limits).
  - **Tests changed:** `ServerTests.test_term_list_refuses_cross_site_and_accepts_same_origin` in `scripts/test_llmtool_board.py` is replaced by `ServerTests.test_term_list_and_term_close_are_unknown_routes`. `ServerTests.test_websocket_round_trip_and_origin` in `scripts/test_llmtool_term.py` reads the session list from the host (`term.request({"op": "list"}, ...)`) instead of the removed route; its checks are the same.
  - **Not in this change:** the real Mac terminal run (open, foreground and background job, close the page, both end) is a PM step after merge. [gui-monitor-boundary-board.md](gui-monitor-boundary-board.md) and [gui-monitor-boundary-pages.md](gui-monitor-boundary-pages.md) still name `term-list`, `term-close` and `_same_origin_get`; they were outside this change.

- **Owner 2026-12-08: a terminal outlives a lost connection for 60 minutes.** The GUI terminal dropped several times a day and every program in it ended (option C). The Mac did not sleep at those times and the terminal server did not restart; Microsoft Edge recorded tabs it froze and then discarded (its sleeping-tab feature). The Owner chose all three remedies: the Owner adds the terminal address to the browser's never-sleep list; the page holds a Web Lock while a terminal is open; and the host keeps a terminal without a page for 60 minutes (the Owner's figure). This replaces option C in sections 5.1, 5.2 and P4 and item 4 of section 9:
  - **Host (`scripts/llmtool_term.py`):** `_attached` no longer calls `Host.close` when the last page leaves. `Session.detach` records `detached_at`; `Host.reap` also ends a session whose `detached_at` is more than `DETACH_KEEP` (3600.0 seconds) ago, and an ended session (`alive` false) with no page. While no page is attached, `Session._pump` keeps the newest `KEEP_BYTES` (256 KiB) of output in `Session.buffer` (before: `EARLY_BYTES`, 64 KiB, only before the first attach); `Session.attach` sends it to the next page. A page that returns to a session that had a page before gets `Session.redraw`: the size goes one row smaller and back, so a full-screen program draws its screen again.
  - **Routes (`scripts/llmtool_board_term.py`):** `term-list` and `term-close` are back, as POSTs in `POST_OPS`, so `same_origin` applies as for `term-new` and `term-rename`; a GET or HEAD of either still gets the answer of an unknown name. This reverses shortfall 4 (section 9) and section 4.3: the page now calls both.
  - **Page (`terminal.js`):** on load it calls `term-list` and attaches to every listed terminal. When a connection drops it marks the tab (orange dot) and connects again after 1, 2, 4, 8 and then every 10 seconds, and at once when the page becomes visible or resumes; before each try `term-list` says whether the terminal still exists, else the tab is shown as ended. The × calls `term-close` before it removes the tab. The `beforeunload` question is removed, since closing the page no longer ends a terminal. While at least one terminal is open the page holds a shared Web Lock `llmtool-terminal-open` (`keepAwake`); that browsers do not freeze a page holding one is browser behaviour, not examined here.
  - **Tests:** `HostTests.test_early_output_reaches_the_page_and_the_session_outlives_it`, `HostTests.test_kept_output_is_bounded_and_a_returning_page_gets_a_redraw`, `HostTests.test_an_ended_session_without_a_page_is_reaped`, `ServerTests.test_websocket_round_trip_and_origin` and `ServerTests.test_posts_need_the_page_origin` in `scripts/test_llmtool_term.py`; `test_term_list_and_term_close_are_same_origin_posts` in `scripts/test_llmtool_board.py` replaces `test_term_list_and_term_close_are_unknown_routes`.
  - **Limit:** a terminal nobody returns to keeps running, with its programs, for up to 60 minutes after its page left.
