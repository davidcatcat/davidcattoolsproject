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
import subprocess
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


def private_temp_dir(state_dir: str | None = None) -> str:
    """A temporary-directory root only this user can open."""
    path = os.path.join(STATE_DIR if state_dir is None else state_dir, "tmp")
    _private_dir(path)
    return path


def clean_env(tmp_dir: str | None = None) -> dict:
    """The environment a fresh macOS Terminal window would start from: the
    login shell's own profile builds the rest. Nothing of the process that
    started the board (an AI session, a drive) is passed on, including its
    temporary directory; the terminal gets a private one instead."""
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
        "TMPDIR": tmp_dir or private_temp_dir(),
    }
    return env


def _process_children() -> dict[int, list[int]] | None:
    """The live process tree from ``ps``; None where the platform has no ps."""
    try:
        result = subprocess.run(["ps", "-A", "-o", "pid=,ppid="],
                                capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    children: dict[int, list[int]] = {}
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) != 2:
            continue
        try:
            pid, ppid = int(parts[0]), int(parts[1])
        except ValueError:
            continue
        children.setdefault(ppid, []).append(pid)
    return children


def _descendants(pid: int) -> list[int]:
    """Every live process below ``pid``, including one in another process group."""
    children = _process_children()
    if children is None:
        return []
    found: list[int] = []
    seen = {pid}
    stack = [pid]
    while stack:
        for child in children.get(stack.pop(), []):
            if child not in seen:
                seen.add(child)
                found.append(child)
                stack.append(child)
    return found


def _process_ids() -> list[int] | None:
    """Every live pid from ``ps``; None where the platform has no ps."""
    try:
        result = subprocess.run(["ps", "-A", "-o", "pid="],
                                capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    pids = []
    for line in result.stdout.splitlines():
        text = line.strip()
        if text.isdigit():
            pids.append(int(text))
    return pids


def _session_pids(session_id: int) -> list[int]:
    """Processes still in the shell's session, wherever their process group is.

    ``forkpty`` makes the shell a session leader. A child that calls
    ``setpgrp()`` leaves the shell's process group but stays in the session,
    so this finds it even after it was reparented and the parent tree no
    longer shows it. A plain parent-tree walk misses that case.
    """
    pids = _process_ids()
    if pids is None:
        return []
    found = []
    for pid in pids:
        try:
            if os.getsid(pid) == session_id:
                found.append(pid)
        except OSError:
            continue
    return found


def _session_processes(pid: int) -> list[int]:
    """Everything the shell started: session members plus descendants.

    The shell itself is left out; its process group is signalled separately,
    and after it is reaped its pid may be reused.
    """
    found = set(_session_pids(pid)) | set(_descendants(pid))
    found.discard(pid)
    return sorted(found)


def _title(value, default: str) -> str:
    text = " ".join(str(value).split()) if isinstance(value, str) else ""
    text = "".join(ch for ch in text if ch.isprintable())
    return text[:TITLE_MAX] or default


class Session:
    def __init__(self, title: str, cols: int = 80, rows: int = 24, argv=None, env=None,
                 cwd: str | None = None, tmp_root: str | None = None):
        self.id = secrets.token_hex(4)
        self.title = title
        self.created = time.time()
        self.lock = threading.Lock()
        self.buffer = bytearray()
        self.clients: set = set()
        self.attached = False
        self.alive = True
        self.exit_code = None
        self.tracked: list[int] = []
        root = tmp_root or os.path.join(STATE_DIR, "tmp")
        _private_dir(root)
        session_tmp = os.path.join(root, self.id)
        _private_dir(session_tmp)
        if env is None:
            env = clean_env(session_tmp)
        else:
            env = dict(env)
            env["TMPDIR"] = session_tmp
        shell = login_shell()
        argv = argv or ["-" + os.path.basename(shell)]
        program = shell if argv[0].startswith("-") else argv[0]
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
        try:
            _, status = os.waitpid(self.pid, 0)
            self.exit_code = os.waitstatus_to_exitcode(status)
        except ChildProcessError:
            pass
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
        # The shell's own process group is not enough: a child that moved
        # itself to another group would stay alive, so record every process
        # the shell started (session members and descendants). Sweep even when
        # the shell is already gone, since such a child can outlive it.
        self.tracked = sorted(set(self.tracked) | set(_session_processes(self.pid)))
        self._signal(signal.SIGHUP)
        threading.Timer(3.0, self._kill).start()

    def _signal(self, sig: int) -> None:
        if self.alive:
            try:
                os.killpg(self.pid, sig)
            except OSError:
                pass
        for pid in set(self.tracked) | set(_session_processes(self.pid)):
            try:
                os.kill(pid, sig)
            except OSError:
                pass

    def _kill(self) -> None:
        # The shell may already be gone while a child it started still runs.
        self._signal(signal.SIGKILL)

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
    def __init__(self, tmp_root: str | None = None):
        self.lock = threading.Lock()
        self.sessions: dict[str, Session] = {}
        self.order: list[str] = []
        self.counter = 0
        self.empty_since = time.monotonic()
        self.tmp_root = tmp_root

    def list(self) -> list:
        with self.lock:
            return [self.sessions[i].info() for i in self.order]

    def new(self, title=None, cols=80, rows=24, **kw) -> Session:
        with self.lock:
            if len(self.sessions) >= MAX_SESSIONS:
                raise ValueError("TOO_MANY_SESSIONS")
            self.counter += 1
            default = f"終端 {self.counter}"
        session = Session(_title(title, default), cols, rows, tmp_root=self.tmp_root, **kw)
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
    os.environ["TMPDIR"] = private_temp_dir(state_dir)   # never the launcher's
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
        server = _Server(path, Host(os.path.join(state_dir, "tmp")))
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
    tmp_dir = private_temp_dir(state_dir)
    subprocess.Popen([sys.executable, os.path.abspath(__file__), "serve", "--state-dir", state_dir],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, close_fds=True, start_new_session=True,
                     env=clean_env(tmp_dir), cwd="/")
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
