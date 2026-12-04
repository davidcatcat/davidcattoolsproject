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

Ending a terminal (#3447). Each shell is the leader of its own session, so
the processes that belong to a terminal are the processes of that session.
Closing signals the session's process groups and nothing else:

* the groups it may signal are the shell's own group, and every group seen as
  the foreground group of the terminal (sampled while the terminal runs and
  once more when it is closed; a job-controlling shell and the jobs it runs put
  each job into a group of its own and make it the foreground group). A group
  is signalled only while it is still in the terminal's session;
* the shell is the host's own child; the host reaps it itself;
* nothing scans the process table or the terminal device, and no orphan is
  adopted. A process that began its own session (setsid) is outside the
  guarantee: it is neither signalled nor waited for. A process that moved into
  a group of its own and was never the foreground group is not known to the
  host either; an interactive shell hangs up its own jobs when it gets SIGHUP;
* order: SIGHUP and SIGCONT, wait up to TERM_WAIT, then SIGKILL, wait up to
  KILL_WAIT. Every wait of a close is bounded; a close returns within
  CLOSE_BOUND whatever the processes do.

The temporary-directory variable is never taken from the process that started
the host: the host and each shell get a private directory in the state
directory (mode 0700).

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
TMP_NAME = "tmp"                     # private temporary directory, inside the state directory
TERM_WAIT = 2.0                      # seconds to wait after SIGHUP/SIGCONT
KILL_WAIT = 2.0                      # seconds to wait after SIGKILL
CLOSE_BOUND = TERM_WAIT + KILL_WAIT + 1.0   # a close returns within this, whatever the processes do
POLL = 0.02                          # step of every bounded wait
SAMPLE_EVERY = 0.1                   # how often the foreground group is noted
PUMP_TICK = 0.25                     # the pump looks at its stop flag at least this often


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


def private_tmp(state_dir: str = STATE_DIR) -> str:
    """A temporary directory only this user can open, never one of the launcher's."""
    _private_dir(state_dir)
    path = os.path.join(state_dir, TMP_NAME)
    _private_dir(path)
    return path


def clean_env(state_dir: str = STATE_DIR) -> dict:
    """The environment a fresh macOS Terminal window would start from: the
    login shell's own profile builds the rest. Nothing of the process that
    started the board (an AI session, a drive) is passed on, the temporary
    directory included: it is a private one of the state directory."""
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
        "TMPDIR": private_tmp(state_dir),
    }
    return env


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
        self.stop = False                    # set once the session is over: the pump ends
        self.closing = False
        self.ended = threading.Event()       # set when a close has finished
        self.reaped = False
        self.reap_lock = threading.Lock()
        self.fd_lock = threading.Lock()
        self.group_lock = threading.Lock()
        shell = login_shell()
        argv = argv or ["-" + os.path.basename(shell)]
        program = shell if argv[0].startswith("-") else argv[0]
        env = env if env is not None else clean_env()
        cwd = cwd or env.get("HOME") or "/"
        pid, fd = os.forkpty()
        if pid == 0:     # child: the shell
            # Dispositions the host set (SIGHUP ignored, Python's SIGPIPE) survive
            # exec; the shell starts with the defaults of a fresh terminal.
            for sig in (signal.SIGHUP, signal.SIGINT, signal.SIGQUIT, signal.SIGTERM,
                        signal.SIGPIPE, signal.SIGXFSZ):
                try:
                    signal.signal(sig, signal.SIG_DFL)
                except (OSError, ValueError):
                    pass
            try:
                os.chdir(cwd)
            except OSError:
                pass
            try:
                os.execve(program, argv, env)
            finally:
                os._exit(127)
        self.pid, self.fd = pid, fd
        self.groups = {pid}                  # process groups of this session that may be signalled
        self.resize(cols, rows)
        threading.Thread(target=self._pump, name=f"term-{self.id}", daemon=True).start()

    def resize(self, cols: int, rows: int) -> None:
        cols = max(2, min(int(cols), 1000))
        rows = max(2, min(int(rows), 500))
        with self.fd_lock:
            if self.fd < 0:
                return
            try:
                fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
            except OSError:
                pass

    def write(self, data: bytes) -> None:
        view = memoryview(data)
        while view and self.alive:
            fd = self.fd
            if fd < 0:
                return
            try:
                sent = os.write(fd, view)
            except InterruptedError:
                continue
            except OSError:
                return
            view = view[sent:]

    # -- the session's process groups ------------------------------------

    @staticmethod
    def _exists(group: int) -> bool:
        try:
            os.killpg(group, 0)
        except ProcessLookupError:
            return False
        except OSError:
            return True        # exists, not ours to signal: still counts as there
        return True

    def _ours(self, group: int) -> bool:
        """True while `group` is a process group of this terminal's session.

        A process number is not reused while it names a live group or session,
        so a group whose leader is gone but which still has members is still
        the one seen before. A leader that is reaped and whose number is held by
        another process is a recycled number: never ours."""
        try:
            sid = os.getsid(group)
        except ProcessLookupError:
            return self._exists(group)
        except OSError:
            return False
        return sid == self.pid and not (group == self.pid and self.reaped)

    def _sample(self) -> int | None:
        """Note the terminal's foreground group; returns it when it is new."""
        with self.fd_lock:
            if self.fd < 0:
                return None
            try:
                group = os.tcgetpgrp(self.fd)
            except OSError:
                return None
        with self.group_lock:
            if group <= 1 or group in self.groups:
                return None
        if not self._ours(group):
            return None
        with self.group_lock:
            self.groups.add(group)
        return group

    def _send(self, group: int, sigs) -> None:
        if not self._ours(group):
            with self.group_lock:
                self.groups.discard(group)
            return
        for sig in sigs:
            try:
                os.killpg(group, sig)
            except OSError:
                pass

    def _reap(self) -> bool:
        """Collect the shell, the host's own child, without waiting."""
        with self.reap_lock:
            if self.reaped:
                return True
            try:
                pid, status = os.waitpid(self.pid, os.WNOHANG)
            except ChildProcessError:
                self.reaped = True
                return True
            if pid == 0:
                return False
            self.exit_code = os.waitstatus_to_exitcode(status)
            self.reaped = True
            return True

    def _wait_gone(self, deadline: float, sigs) -> bool:
        """Wait, at most until `deadline`, for the session's groups to be gone.
        A group seen meanwhile gets the same signals. True when none is left."""
        while True:
            self._reap()
            fresh = self._sample()
            if fresh is not None:
                self._send(fresh, sigs)
            with self.group_lock:
                groups = list(self.groups)
            live = [g for g in groups if self._ours(g) and self._exists(g)]
            with self.group_lock:
                self.groups.difference_update(set(groups) - set(live))
            if not live:
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(POLL)

    def _end_session(self) -> None:
        self._sample()
        with self.group_lock:
            groups = list(self.groups)
        for group in groups:
            self._send(group, (signal.SIGHUP,))
        for group in groups:
            self._send(group, (signal.SIGCONT,))
        if self._wait_gone(time.monotonic() + TERM_WAIT, (signal.SIGHUP, signal.SIGCONT)):
            return
        with self.group_lock:
            groups = list(self.groups)
        for group in groups:
            self._send(group, (signal.SIGKILL,))
        self._wait_gone(time.monotonic() + KILL_WAIT, (signal.SIGKILL,))

    def _pump(self) -> None:
        fd, last = self.fd, 0.0
        while not self.stop:
            try:
                ready, _, _ = select.select([fd], [], [], PUMP_TICK)
            except (OSError, ValueError):
                break
            now = time.monotonic()
            if now - last >= SAMPLE_EVERY:
                last = now
                self._sample()
            if not ready:
                continue
            try:
                data = os.read(fd, 65536)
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
        # Every slave side is closed, or the session is over: collect the shell
        # (the host's own child) without ever blocking on it.
        while not self._reap() and not self.stop:
            time.sleep(POLL)
        with self.lock:
            self.alive = False
            clients = list(self.clients)
        for client in clients:
            client.send(frame(b"x", str(self.exit_code).encode()))
        with self.fd_lock:
            self.fd = -1
            try:
                os.close(fd)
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

    def close(self) -> None:
        """End the terminal: every process of its session, within CLOSE_BOUND.
        A second caller waits for the first, also at most CLOSE_BOUND."""
        with self.group_lock:
            first = not self.closing
            self.closing = True
        if not first:
            self.ended.wait(CLOSE_BOUND)
            return
        try:
            self._end_session()
        finally:
            self.stop = True      # the pump ends even if a process outside the session holds the terminal
            self.ended.set()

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
    def __init__(self, state_dir: str = STATE_DIR):
        self.state_dir = state_dir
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
        if kw.get("env") is None:
            kw["env"] = clean_env(self.state_dir)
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
        with self.lock:
            self.sessions.pop(session.id, None)
            self.order = [i for i in self.order if i != session.id]
            if not self.sessions:
                self.empty_since = time.monotonic()
        session.close()          # bounded by CLOSE_BOUND, outside the host lock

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
        elif op == "host":
            answer = {"ok": True, "pid": os.getpid(), "tmpdir": os.environ.get("TMPDIR")}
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
    # Also a host started by hand: its temporary directory is the private one.
    os.environ["TMPDIR"] = private_tmp(state_dir)
    os.environ.pop("TEMP", None)
    os.environ.pop("TMP", None)
    old = os.umask(0o077)
    try:
        server = _Server(path, Host(state_dir))
    finally:
        os.umask(old)
    signal.signal(signal.SIGHUP, signal.SIG_IGN)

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
                     env=clean_env(state_dir), cwd="/")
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
