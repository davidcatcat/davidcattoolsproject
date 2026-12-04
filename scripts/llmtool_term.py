#!/usr/bin/env python3
"""GUI terminal host (#3416): the shell sessions behind the GUI Terminal page.

Owner request 2026-12-04: several interactive terminals in the browser.
Owner 2026-12-04 (option C): a terminal lives only as long as its page, like a
macOS Terminal window; closing or reloading the page ends it, so nothing keeps
using the machine unseen.

This small process owns the sessions. Each session is a pseudo-terminal running
the user's login shell with a minimal environment. A session ends when its page
connection ends, or when no page attaches within ATTACH_GRACE seconds of its
creation. The host itself exits after IDLE_EXIT seconds without sessions; the
board starts it again on demand.

The board server (scripts/llmtool_board.py) is its only client. It talks over a
Unix socket in a directory only this user can open:

* one JSON line request: {"op": "list" | "new" | "rename" | "close" | "attach", ...}
* one JSON line answer;
* after a successful "attach", frames both ways: 1 type byte, 4-byte big-endian
  length, payload. b"d" terminal bytes, b"r" resize ("cols rows", page to
  host), b"x" the shell ended (host to page).

Usage:
    python3 scripts/llmtool_term.py serve     # normally started by the board
    python3 scripts/llmtool_term.py list
"""
from __future__ import annotations

import fcntl
import json
import os
import pwd
import secrets
import select
import signal
import socket
import socketserver
import struct
import sys
import termios
import threading
import time

STATE_DIR = os.path.join(os.path.expanduser("~"), ".local", "state", "llmtool", "gui-term")
SOCKET_NAME = "host.sock"
LOCK_NAME = "host.lock"
EARLY_BYTES = 64 << 10              # output before the page attaches (the first prompt)
ATTACH_GRACE = 30.0                  # a session no page attached to by then is ended
IDLE_EXIT = 60.0                     # the host exits after this long without sessions
MAX_SESSIONS = 16
TITLE_MAX = 40
FRAME_MAX = 4 << 20                  # upper bound for one frame either way
REQUEST_MAX = 4096
KILL_DELAY = 3.0                     # close sends SIGHUP; what is left is killed after this long
SWEEP_LIMIT = 3.0                    # the final clean-up never takes longer than this
CLOSE_SCAN_LIMIT = 0.25              # close() looks for session members for at most this long
SESSION_ENV = "LLMTOOL_TERM_SESSION"  # marks every process a session starts (Linux adoption)

_ADOPTING = False                    # this process is a child subreaper (Linux)
_HAS_WAITID = hasattr(os, "waitid") and hasattr(os, "WNOWAIT")


# ---------------------------------------------------------------------------
# Frames
# ---------------------------------------------------------------------------

def frame(kind: bytes, payload: bytes = b"") -> bytes:
    return kind + struct.pack(">I", len(payload)) + payload


def _read_exact(sock: socket.socket, size: int) -> bytes:
    out = bytearray()
    while len(out) < size:
        chunk = sock.recv(size - len(out))
        if not chunk:
            raise EOFError("closed")
        out += chunk
    return bytes(out)


def read_frame(sock: socket.socket) -> tuple[bytes, bytes]:
    head = _read_exact(sock, 5)
    size = struct.unpack(">I", head[1:])[0]
    if size > FRAME_MAX:
        raise ValueError("frame too large")
    return head[:1], _read_exact(sock, size)


def read_line(sock: socket.socket, limit: int = REQUEST_MAX) -> bytes:
    out = bytearray()
    while not out.endswith(b"\n"):
        chunk = sock.recv(1)
        if not chunk:
            raise EOFError("closed")
        out += chunk
        if len(out) > limit:
            raise ValueError("line too long")
    return bytes(out)


# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------

def login_shell() -> str:
    shell = pwd.getpwuid(os.getuid()).pw_shell or "/bin/sh"
    return shell if os.path.isabs(shell) and os.access(shell, os.X_OK) else "/bin/sh"


def clean_env() -> dict:
    """The environment a fresh macOS Terminal window would start from: the
    login shell's own profile builds the rest. Nothing of the process that
    started the board (an AI session, a drive) is passed on."""
    user = pwd.getpwuid(os.getuid())
    env = {
        "HOME": user.pw_dir,
        "USER": user.pw_name,
        "LOGNAME": user.pw_name,
        "SHELL": login_shell(),
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "LANG": "en_US.UTF-8",
        "TERM": "xterm-256color",
        "COLORTERM": "truecolor",
        "TERM_PROGRAM": "llmtool-gui",
    }
    tmp = os.environ.get("TMPDIR")
    if tmp and os.path.isdir(tmp):
        env["TMPDIR"] = tmp      # macOS gives each user a private one
    return env


# ---------------------------------------------------------------------------
# Ending a session (#3447 fix A)
#
# The host signals only what it can prove is its own:
#  * its own child, the shell, only while that child is unreaped (a zombie keeps
#    its pid and process group id reserved, so the id cannot be a stranger);
#  * the process group the shell leads (the group id is the shell's pid);
#  * Linux: processes the host adopted. The host is a child subreaper, so a
#    process whose parent died becomes the host's own child. Those that belong to
#    the session (same session id, or the session marker in their environment)
#    are killed and reaped by the host;
#  * macOS has no subreaper. The shell is the leader of the terminal's session
#    and stays unreaped until close ends, so the session id cannot be reused;
#    every process whose session is that one is signalled. A process that began
#    its own session is outside the guarantee: it is neither signalled nor
#    waited for. A signal is sent to a non-child only through _signal_member,
#    which holds a kernel watch (kqueue NOTE_EXIT) on that very process while it
#    checks the session and signals, and sends nothing once the watch has fired.
#    Between the last watch check and kill(2) the process could in principle
#    exit, be reaped and its pid be reissued; macOS has no pid handle that closes
#    this, so that single window (microseconds, against a pid space that must
#    first wrap) is the one residual the platform leaves.
# Every wait and every scan is bounded by a deadline.
# ---------------------------------------------------------------------------

def enable_adoption(on: bool = True) -> bool:
    """Make this process adopt orphaned descendants (Linux PR_SET_CHILD_SUBREAPER)."""
    global _ADOPTING
    if not sys.platform.startswith("linux"):
        return False
    try:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        ok = libc.prctl(36, 1 if on else 0, 0, 0, 0) == 0     # 36 = PR_SET_CHILD_SUBREAPER
    except (OSError, AttributeError):
        return False
    if ok:
        _ADOPTING = bool(on)
    return ok


def _proc_stat(pid: int):
    """(ppid, pgrp, session, state) of a Linux process, or None."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as handle:
            data = handle.read()
        rest = data[data.rindex(b")") + 2:].split()
        return int(rest[1]), int(rest[2]), int(rest[3]), rest[0].decode("ascii", "replace")
    except (OSError, ValueError, IndexError):
        return None


def _environ_marker(pid: int):
    try:
        with open(f"/proc/{pid}/environ", "rb") as handle:
            data = handle.read()
    except OSError:
        return None
    key = (SESSION_ENV + "=").encode()
    for item in data.split(b"\0"):
        if item.startswith(key):
            return item[len(key):].decode("ascii", "replace")
    return None


def _session_procs(session_id: str, session_pid: int, deadline: float):
    """Linux: (mine, pending) for the session, other than the shell.

    mine: children of this process that belong to the session (same session id,
    or the session marker in the environment): ours to kill and reap.
    pending: processes that belong to the session but are not our children yet.
    Their parent is still alive; once it ends they are adopted and become `mine`.
    The sweep must keep going while any are pending."""
    me, mine, pending = os.getpid(), [], []
    try:
        names = os.listdir("/proc")
    except OSError:
        return mine, pending
    for name in names:
        if time.monotonic() >= deadline:
            break
        if not name.isdigit() or int(name) in (session_pid, me):
            continue
        pid = int(name)
        stat = _proc_stat(pid)
        if stat is None:
            continue
        if stat[0] != me and stat[3] in ("Z", "X"):
            continue         # ended, only waiting for its own parent to reap it: nothing to wait for
        if stat[2] == session_pid or _environ_marker(pid) == session_id:
            (mine if stat[0] == me else pending).append(pid)
    return mine, pending


def _kill_adopted(pid: int) -> None:
    """pid is this process's own unreaped child (it was found by its parent id)."""
    try:
        if os.getpgid(pid) == pid:
            os.killpg(pid, signal.SIGKILL)       # a group led by our own child
        else:
            os.kill(pid, signal.SIGKILL)
    except OSError:
        pass


def _reap_child(pid: int, deadline: float) -> bool:
    while True:
        try:
            done, _ = os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            return True
        if done:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.01)


def list_pids():
    """Every process id on macOS (libproc), or None where the call is missing."""
    if sys.platform != "darwin":
        return None
    try:
        import ctypes
        lib = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
        need = lib.proc_listpids(1, 0, None, 0)           # 1 = PROC_ALL_PIDS
        if need <= 0:
            return None
        buf = (ctypes.c_int * (need // 4 + 256))()
        got = lib.proc_listpids(1, 0, buf, ctypes.sizeof(buf))
        if got <= 0:
            return None
        return [p for p in buf[:got // 4] if p > 0]
    except (OSError, AttributeError):
        return None


def _session_members(sid: int, skip: int, deadline: float) -> list:
    """macOS: processes in session sid. Stops looking when the deadline passes."""
    me, out = os.getpid(), []
    for pid in list_pids() or []:
        if time.monotonic() >= deadline:
            break
        if pid in (skip, me):
            continue
        try:
            if os.getsid(pid) == sid:
                out.append(pid)
        except OSError:
            pass
    return out


def _signal_member(pid: int, sig: int, sid: int) -> bool:
    """Signal pid only if it is, now, a live member of session sid. True if signalled.

    A kernel watch (kqueue NOTE_EXIT) is registered on the process first. If the
    process had already ended, or ends before the check below, the watch reports
    it and nothing is sent; the session check and the signal are therefore about
    the process the watch holds, not about a stranger that was issued the same pid."""
    try:
        queue = select.kqueue()
    except (AttributeError, OSError):
        return False
    try:
        watch = select.kevent(pid, select.KQ_FILTER_PROC, select.KQ_EV_ADD, select.KQ_NOTE_EXIT)
        if queue.control([watch], 1, 0):         # ended already, or refused: send nothing
            return False
        if os.getsid(pid) != sid:                # not in the session of our unreaped shell
            return False
        if queue.control(None, 1, 0):            # it ended while we looked
            return False
        os.kill(pid, sig)
        return True
    except (AttributeError, OSError, ValueError):
        return False
    finally:
        queue.close()


def _title(value, default: str) -> str:
    text = " ".join(str(value).split()) if isinstance(value, str) else ""
    text = "".join(ch for ch in text if ch.isprintable())
    return text[:TITLE_MAX] or default


class Session:
    def __init__(self, title: str, cols: int = 80, rows: int = 24, argv=None, env=None,
                 cwd: str | None = None):
        self.id = secrets.token_hex(4)
        self.title = title
        self.created = time.time()
        self.lock = threading.Lock()
        self.buffer = bytearray()
        self.clients: set = set()
        self.attached = False
        self.alive = True
        self.exit_code = None
        self.plock = threading.Lock()    # guards reaped / closing: a signal needs an unreaped shell
        self.reaped = False
        self.closing = False
        self.finishing = False
        self._timer = None
        shell = login_shell()
        argv = argv or ["-" + os.path.basename(shell)]
        program = shell if argv[0].startswith("-") else argv[0]
        env = dict(env if env is not None else clean_env())
        env[SESSION_ENV] = self.id
        cwd = cwd or env.get("HOME") or "/"
        pid, fd = os.forkpty()
        if pid == 0:     # child: the shell
            try:
                os.chdir(cwd)
            except OSError:
                pass
            try:
                os.execve(program, argv, env)
            finally:
                os._exit(127)
        self.pid, self.fd = pid, fd
        self.resize(cols, rows)
        threading.Thread(target=self._pump, name=f"term-{self.id}", daemon=True).start()

    def resize(self, cols: int, rows: int) -> None:
        cols = max(2, min(int(cols), 1000))
        rows = max(2, min(int(rows), 500))
        try:
            fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        except OSError:
            pass

    def write(self, data: bytes) -> None:
        view = memoryview(data)
        while view and self.alive:
            try:
                sent = os.write(self.fd, view)
            except InterruptedError:
                continue
            except OSError:
                return
            view = view[sent:]

    def _pump(self) -> None:
        while True:
            try:
                data = os.read(self.fd, 65536)
            except InterruptedError:
                continue
            except OSError:
                data = b""
            if not data:
                break
            with self.lock:
                if not self.attached:
                    self.buffer += data
                    del self.buffer[:-EARLY_BYTES]
                clients = list(self.clients)
            for client in clients:
                client.send(frame(b"d", data))
        code = self._wait_exit()
        if code is not None and self.exit_code is None:
            self.exit_code = code
        with self.lock:
            self.alive = False
            clients = list(self.clients)
        for client in clients:
            client.send(frame(b"x", str(self.exit_code).encode()))
        try:
            os.close(self.fd)
        except OSError:
            pass

    def attach(self, client) -> None:
        """Send the output from before the first attach (the prompt), then every new byte."""
        with self.lock:
            client.send(frame(b"d", bytes(self.buffer)))
            self.buffer = bytearray()
            self.attached = True
            if self.alive:
                self.clients.add(client)
            else:
                client.send(frame(b"x", str(self.exit_code).encode()))

    def detach(self, client) -> bool:
        """True when no page is attached any more."""
        with self.lock:
            self.clients.discard(client)
            return not self.clients

    def _wait_exit(self):
        """Wait for the shell to end WITHOUT reaping it, so its pid and group id stay
        ours until close has finished. Returns the exit code, or None."""
        if _HAS_WAITID:
            try:
                info = os.waitid(os.P_PID, self.pid, os.WEXITED | os.WNOWAIT)
            except ChildProcessError:
                return None
            if info is None:
                return None
            killed = (getattr(os, "CLD_KILLED", -1), getattr(os, "CLD_DUMPED", -1))
            return -info.si_status if info.si_code in killed else info.si_status
        while True:                       # no waitid here: the shell is reaped when it ends
            with self.plock:
                if self._try_reap():
                    return self.exit_code
            time.sleep(0.05)

    def _try_reap(self) -> bool:
        """Reap the shell if it has ended (plock held). True once it is reaped."""
        if self.reaped:
            return True
        try:
            done, status = os.waitpid(self.pid, os.WNOHANG)
        except ChildProcessError:
            self.reaped = True
            return True
        if not done:
            return False
        self.reaped = True
        if self.exit_code is None:
            self.exit_code = os.waitstatus_to_exitcode(status)
        return True

    def _leader_gone(self) -> bool:
        """The shell has ended (it may still be unreaped)."""
        if self.reaped:
            return True
        if _HAS_WAITID:
            try:
                info = os.waitid(os.P_PID, self.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            except ChildProcessError:
                return True
            return info is not None
        return False

    def _signal_all(self, sig: int, deadline: float) -> None:
        """Signal the shell's group and, on macOS, every process of its session
        (looking no longer than the deadline).
        Caller holds plock and has checked that the shell is unreaped."""
        try:
            os.killpg(self.pid, sig)
        except OSError:
            pass
        if sys.platform == "darwin":
            for pid in _session_members(self.pid, self.pid, deadline):
                _signal_member(pid, sig, self.pid)

    def close(self) -> None:
        """End the session. Returns at once: SIGHUP now, the rest after KILL_DELAY."""
        with self.plock:
            if self.closing or self.reaped:
                return
            self.closing = True
            self._signal_all(signal.SIGHUP, time.monotonic() + CLOSE_SCAN_LIMIT)
        self._timer = threading.Timer(KILL_DELAY, self._finish)
        self._timer.daemon = True
        self._timer.start()

    def _finish(self) -> None:
        """Kill what is left and reap it, within SWEEP_LIMIT."""
        with self.plock:
            if self.finishing:
                return
            self.finishing = True
        if self._timer is not None:
            self._timer.cancel()
        deadline = time.monotonic() + SWEEP_LIMIT
        with self.plock:
            if not self.reaped:
                self._signal_all(signal.SIGKILL, deadline)
        while not self._leader_gone() and time.monotonic() < deadline:
            time.sleep(0.01)
        if sys.platform == "darwin":
            self._sweep_session(deadline)
        elif _ADOPTING:
            self._sweep_adopted(deadline)
        while time.monotonic() < deadline:
            with self.plock:
                if self._try_reap():
                    break
            time.sleep(0.01)

    def _sweep_session(self, deadline: float) -> None:
        """macOS: kill session members until a pass finds none left to signal."""
        while time.monotonic() < deadline:
            sent = 0
            with self.plock:
                if self.reaped:
                    return
                for pid in _session_members(self.pid, self.pid, deadline):
                    if _signal_member(pid, signal.SIGKILL, self.pid):
                        sent += 1
            if not sent:                 # none left (an ended one waiting to be reaped is not a target)
                return
            time.sleep(0.02)

    def _sweep_adopted(self, deadline: float) -> None:
        """Linux: kill and reap adopted session processes. Keep going while any
        session process is still pending adoption (its parent is alive and may yet
        end and hand it to us), until none is left or the deadline passes."""
        while time.monotonic() < deadline:
            mine, pending = _session_procs(self.id, self.pid, deadline)
            if not mine and not pending:
                return
            for pid in mine:
                _kill_adopted(pid)
            for pid in mine:
                _reap_child(pid, deadline)
            time.sleep(0.01)

    def info(self) -> dict:
        return {"id": self.id, "title": self.title, "created": self.created,
                "alive": self.alive, "exit_code": self.exit_code}


class Client:
    """One attached page; a send error (the page went away) marks it dead."""

    def __init__(self, sock: socket.socket):
        self.sock = sock
        self.lock = threading.Lock()
        self.dead = False

    def send(self, data: bytes) -> None:
        if self.dead:
            return
        with self.lock:
            try:
                self.sock.sendall(data)
            except OSError:
                self.dead = True
                try:
                    self.sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass


class Host:
    def __init__(self):
        self.lock = threading.Lock()
        self.sessions: dict[str, Session] = {}
        self.order: list[str] = []
        self.counter = 0
        self.empty_since = time.monotonic()

    def list(self) -> list:
        with self.lock:
            return [self.sessions[i].info() for i in self.order]

    def new(self, title=None, cols=80, rows=24, **kw) -> Session:
        with self.lock:
            if len(self.sessions) >= MAX_SESSIONS:
                raise ValueError("TOO_MANY_SESSIONS")
            self.counter += 1
            default = f"終端 {self.counter}"
        session = Session(_title(title, default), cols, rows, **kw)
        with self.lock:
            self.sessions[session.id] = session
            self.order.append(session.id)
        return session

    def get(self, session_id) -> Session:
        with self.lock:
            session = self.sessions.get(session_id) if isinstance(session_id, str) else None
        if session is None:
            raise KeyError("NO_SUCH_SESSION")
        return session

    def rename(self, session_id, title) -> None:
        session = self.get(session_id)
        session.title = _title(title, session.title)

    def close(self, session_id) -> None:
        session = self.get(session_id)
        session.close()
        with self.lock:
            self.sessions.pop(session.id, None)
            self.order = [i for i in self.order if i != session.id]
            if not self.sessions:
                self.empty_since = time.monotonic()

    def reap(self, now: float | None = None) -> bool:
        """End sessions no page attached to in time; True when the host may exit."""
        now = time.time() if now is None else now
        with self.lock:
            late = [s.id for s in self.sessions.values()
                    if not s.attached and now - s.created > ATTACH_GRACE]
        for session_id in late:
            try:
                self.close(session_id)
            except KeyError:
                pass
        with self.lock:
            return not self.sessions and time.monotonic() - self.empty_since > IDLE_EXIT


def _int(value, default: int) -> int:
    return value if type(value) is int else default


def handle(host: Host, sock: socket.socket) -> None:
    """Serve one connection from the board server."""
    try:
        request = json.loads(read_line(sock))
        if not isinstance(request, dict):
            raise ValueError("BAD_REQUEST")
        op = request.get("op")
        if op == "list":
            answer = {"ok": True, "sessions": host.list()}
        elif op == "new":
            session = host.new(request.get("title"), _int(request.get("cols"), 80),
                               _int(request.get("rows"), 24))
            answer = {"ok": True, "session": session.info()}
        elif op == "rename":
            host.rename(request.get("id"), request.get("title"))
            answer = {"ok": True}
        elif op == "close":
            host.close(request.get("id"))
            answer = {"ok": True}
        elif op == "attach":
            session = host.get(request.get("id"))
            session.resize(_int(request.get("cols"), 80), _int(request.get("rows"), 24))
            sock.sendall(json.dumps({"ok": True}).encode() + b"\n")
            _attached(session, sock, host)
            return
        else:
            raise ValueError("BAD_REQUEST")
    except (KeyError, ValueError) as exc:
        answer = {"ok": False, "error": str(exc.args[0]) if exc.args else "BAD_REQUEST"}
    except (EOFError, OSError):
        return
    try:
        sock.sendall(json.dumps(answer, ensure_ascii=False).encode() + b"\n")
    except OSError:
        pass


def _attached(session: Session, sock: socket.socket, host: Host | None = None) -> None:
    """Copy frames until the page goes; then the session ends with it (Owner option C)."""
    sock.settimeout(None)
    client = Client(sock)
    session.attach(client)
    # Blocking both ways: a page that stops reading (a sleeping browser tab)
    # only pauses the shell's output, like a real terminal; it is never cut
    # off, since under option C a lost connection ends the terminal.
    try:
        while not client.dead:
            kind, payload = read_frame(sock)
            if kind == b"d":
                session.write(payload)
            elif kind == b"r":
                cols, rows = payload.decode("ascii").split()
                session.resize(int(cols), int(rows))
    except (EOFError, OSError, ValueError):
        pass
    finally:
        if session.detach(client) and host is not None:
            try:
                host.close(session.id)
            except KeyError:
                pass


# ---------------------------------------------------------------------------
# Server process and the board's client side
# ---------------------------------------------------------------------------

def socket_path(state_dir: str = STATE_DIR) -> str:
    return os.path.join(state_dir, SOCKET_NAME)


def _private_dir(path: str) -> None:
    os.makedirs(path, mode=0o700, exist_ok=True)
    st = os.stat(path)
    if st.st_uid != os.getuid():
        raise PermissionError("state directory is not ours")
    if st.st_mode & 0o077:
        os.chmod(path, 0o700)


class _Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def __init__(self, path: str, host: Host):
        self.host = host

        class _Handler(socketserver.BaseRequestHandler):
            def handle(inner):
                handle(self.host, inner.request)

        super().__init__(path, _Handler)


def serve(state_dir: str = STATE_DIR) -> int:
    _private_dir(state_dir)
    lock = open(os.path.join(state_dir, LOCK_NAME), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return 0         # another host already runs
    path = socket_path(state_dir)
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    old = os.umask(0o077)
    try:
        server = _Server(path, Host())
    finally:
        os.umask(old)
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    enable_adoption()        # Linux: orphaned descendants of a terminal become ours to end

    def reaper():
        while not server.host.reap():
            time.sleep(5.0)
        server.shutdown()

    threading.Thread(target=reaper, daemon=True).start()
    server.serve_forever(poll_interval=1.0)
    server.server_close()
    try:
        os.unlink(path)
    except OSError:
        pass
    return 0


def connect(state_dir: str = STATE_DIR, timeout: float = 5.0) -> socket.socket:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    sock.connect(socket_path(state_dir))
    return sock


def request(payload: dict, state_dir: str = STATE_DIR) -> dict:
    with connect(state_dir) as sock:
        sock.sendall(json.dumps(payload, ensure_ascii=False).encode() + b"\n")
        return json.loads(read_line(sock, 1 << 20))


def ensure_host(state_dir: str = STATE_DIR, wait: float = 5.0) -> None:
    """Start the host if no one answers on its socket."""
    try:
        connect(state_dir, 1.0).close()
        return
    except OSError:
        pass
    _private_dir(state_dir)
    import subprocess
    subprocess.Popen([sys.executable, os.path.abspath(__file__), "serve", "--state-dir", state_dir],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, close_fds=True, start_new_session=True,
                     env=clean_env(), cwd="/")
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        try:
            connect(state_dir, 1.0).close()
            return
        except OSError:
            time.sleep(0.1)
    raise OSError("TERMINAL_HOST_UNAVAILABLE")


def main(argv=None) -> int:
    import argparse
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("serve", "list"))
    parser.add_argument("--state-dir", default=STATE_DIR)
    args = parser.parse_args(argv)
    if args.command == "serve":
        return serve(args.state_dir)
    print(json.dumps(request({"op": "list"}, args.state_dir), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
