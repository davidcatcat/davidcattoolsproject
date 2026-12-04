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
KILL_GRACE = 3.0                     # SIGHUP, then SIGKILL for anything left
REAP_GRACE = 1.0                     # bound on reaping after SIGKILL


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


def _title(value, default: str) -> str:
    text = " ".join(str(value).split()) if isinstance(value, str) else ""
    text = "".join(ch for ch in text if ch.isprintable())
    return text[:TITLE_MAX] or default


# ---------------------------------------------------------------------------
# Ending a terminal: signal only what this host can prove is its own
# ---------------------------------------------------------------------------

_SUBREAPER = False
_SHELLS: set[int] = set()
_SHELLS_LOCK = threading.Lock()


def _enable_subreaper() -> bool:
    """Linux: adopt orphaned descendants so close can end them too.

    The forkpty child starts a new session, so a descendant that calls setsid
    leaves it. With this process as a child subreaper such an orphan is
    reparented here rather than to init, which makes it a process the host can
    prove is its own."""
    global _SUBREAPER
    if _SUBREAPER:
        return True
    if not sys.platform.startswith("linux"):
        return False
    try:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        prctl = libc.prctl
        prctl.argtypes = [ctypes.c_int] + [ctypes.c_ulong] * 4
        prctl.restype = ctypes.c_int
        if prctl(36, 1, 0, 0, 0) != 0:   # PR_SET_CHILD_SUBREAPER
            return False
    except Exception:
        return False
    _SUBREAPER = True
    return True


def _register_shell(pid: int) -> None:
    with _SHELLS_LOCK:
        _SHELLS.add(pid)


def _forget_shell(pid: int) -> None:
    with _SHELLS_LOCK:
        _SHELLS.discard(pid)


def _linux_processes() -> dict[int, tuple[int, int, int]]:
    """pid -> (ppid, pgrp, session) from /proc; unreadable processes omitted."""
    out: dict[int, tuple[int, int, int]] = {}
    try:
        names = os.listdir("/proc")
    except OSError:
        return out
    for name in names:
        if not name.isdigit():
            continue
        pid = int(name)
        try:
            with open(f"/proc/{pid}/stat", "rb") as handle:
                data = handle.read()
            tail = data[data.rindex(b")") + 2:].split()
            ppid, pgrp, session = int(tail[1]), int(tail[2]), int(tail[3])
        except (OSError, ValueError, IndexError):
            continue
        out[pid] = (ppid, pgrp, session)
    return out


def _darwin_pids() -> list[int]:
    """Every process id, from libproc's proc_listallpids()."""
    try:
        import ctypes
        import ctypes.util
        libproc = ctypes.CDLL(ctypes.util.find_library("proc") or "/usr/lib/libproc.dylib")
        listpids = libproc.proc_listallpids
        listpids.restype = ctypes.c_int
        listpids.argtypes = [ctypes.c_void_p, ctypes.c_int]
        count = listpids(None, 0)
        if count <= 0:
            return []
        buffer = (ctypes.c_int * count)()
        used = listpids(buffer, ctypes.sizeof(buffer))
        if used <= 0:
            return []
        if used > count:            # some SDKs answer in bytes
            used //= ctypes.sizeof(ctypes.c_int)
        return [buffer[i] for i in range(min(used, count)) if buffer[i] > 0]
    except Exception:
        return []


def _pid_exists(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _descendants(roots, children: dict[int, list[int]]) -> set[int]:
    found: set[int] = set()
    stack = list(roots)
    while stack:
        for child in children.get(stack.pop(), ()):
            if child not in found:
                found.add(child)
                stack.append(child)
    return found


def _target_pids(session_pid: int) -> set[int]:
    """Pids that can be proven to belong to the terminal whose session is
    ``session_pid``.

    Linux: the session, the shell's descendants (a child that moved to another
    process group, or began its own session, is still a descendant), and, when
    the subreaper is on, the orphans this host has adopted. macOS: every
    process still in the terminal's session; a process that began a session of
    its own is outside that guarantee and is neither signalled nor waited for.
    """
    targets = {session_pid}
    if sys.platform.startswith("linux"):
        table = _linux_processes()
        children: dict[int, list[int]] = {}
        for pid, (ppid, _pgrp, _sid) in table.items():
            children.setdefault(ppid, []).append(pid)
        targets |= {pid for pid, (_ppid, _pgrp, sid) in table.items() if sid == session_pid}
        targets |= _descendants({session_pid}, children)
        if _SUBREAPER:
            with _SHELLS_LOCK:
                live_shells = set(_SHELLS)
            adopted = [pid for pid, (ppid, _pgrp, _sid) in table.items()
                       if ppid == os.getpid() and pid not in live_shells]
            targets |= set(adopted)
            targets |= _descendants(adopted, children)
        targets.discard(os.getpid())
        targets.discard(1)
        return {pid for pid in targets
                if pid in table or (not table and pid == session_pid)}
    if sys.platform == "darwin":
        for pid in _darwin_pids():
            if pid in (1, os.getpid()):
                continue
            try:
                if os.getsid(pid) == session_pid:
                    targets.add(pid)
            except (ProcessLookupError, PermissionError, OSError):
                continue
        return targets
    return targets


def _signal_pids(pids, sig: int) -> set[int]:
    """Signal the given pids; return those the signal reached."""
    signalled: set[int] = set()
    for pid in pids:
        if pid in (1, os.getpid()):
            continue
        try:
            os.kill(pid, sig)
            signalled.add(pid)
        except OSError:
            pass
    return signalled


def _signal_targets(session_pid: int, sig: int) -> set[int]:
    """Signal every process proven to belong to the terminal; return them."""
    signalled = _signal_pids(_target_pids(session_pid), sig)
    # The shell's own process group was created by forkpty and its leader is
    # the session id, so its members are provably ours too.
    try:
        os.killpg(session_pid, sig)
        signalled.add(session_pid)
    except OSError:
        pass
    return signalled


def _reap(signalled: set[int], session_pid: int) -> set[int]:
    """Non-blocking reap of adopted children; return the pids still alive."""
    alive: set[int] = set()
    for pid in signalled:
        if pid in (session_pid, os.getpid()):
            continue
        try:
            done, _status = os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            done = 0
        except OSError:
            continue
        if done == 0 and _pid_exists(pid):
            alive.add(pid)
    return alive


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
        self._closing = False
        self.exit_code = None
        shell = login_shell()
        argv = argv or ["-" + os.path.basename(shell)]
        program = shell if argv[0].startswith("-") else argv[0]
        env = env if env is not None else clean_env()
        cwd = cwd or env.get("HOME") or "/"
        _enable_subreaper()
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
        _register_shell(pid)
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
        try:
            _, status = os.waitpid(self.pid, 0)
            self.exit_code = os.waitstatus_to_exitcode(status)
        except ChildProcessError:
            pass
        _forget_shell(self.pid)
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

    def close(self) -> None:
        if self._closing:
            return
        self._closing = True
        # Signal only processes this host can prove are its own. The targets
        # are fixed now, so a later timer can never reach a process that was
        # not already part of this terminal. The wait is bounded: SIGHUP now,
        # SIGKILL from a timer after KILL_GRACE.
        targets = _target_pids(self.pid)
        if not self.alive:
            targets.discard(self.pid)      # a reaped shell's pid may be reused
        _signal_pids(targets, signal.SIGHUP)
        if self.alive:
            try:
                os.killpg(self.pid, signal.SIGHUP)
            except OSError:
                pass
        timer = threading.Timer(KILL_GRACE, self._kill, args=(targets,))
        timer.daemon = True
        timer.start()

    def _kill(self, targets=None) -> None:
        if targets is None:
            targets = _target_pids(self.pid)
        # Re-check against the current process table: a target that is no
        # longer part of this terminal is not signalled, and a reaped shell's
        # pid (which could now belong to another process) is never reused.
        try:
            current = _target_pids(self.pid)
        except OSError:
            current = set(targets)
        if not self.alive:
            current.discard(self.pid)
        remaining = _signal_pids(current & set(targets), signal.SIGKILL)
        if self.alive:
            try:
                os.killpg(self.pid, signal.SIGKILL)
            except OSError:
                pass
        deadline = time.monotonic() + REAP_GRACE
        while remaining and time.monotonic() < deadline:
            remaining = _reap(remaining, self.pid)
            if remaining:
                time.sleep(0.05)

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
