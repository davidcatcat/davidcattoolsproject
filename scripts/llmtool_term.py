#!/usr/bin/env python3
"""GUI terminal host (#3416): the shell sessions behind the GUI Terminal page.

Owner request 2026-12-04: several interactive terminals in the browser.
Owner 2026-12-04 (option C) had a terminal live only as long as its page.
Owner 2026-12-08 replaced that: the browser itself sometimes dropped the page
connection (a sleeping tab), and every terminal in it ended with the programs
in it. Now a terminal whose last page left is kept for DETACH_KEEP seconds (60
minutes, the Owner's figure); a page that comes back within that time attaches
to it again and gets the output it missed (up to KEEP_BYTES). A terminal ends
when the page closes it (the "close" request), when its shell leaves, or when
no page has been attached for DETACH_KEEP seconds.

This small process owns the sessions. Each session is a pseudo-terminal running
the user's login shell with a minimal environment. A session no page attaches
to within ATTACH_GRACE seconds of its creation is ended. The host itself exits
after IDLE_EXIT seconds without sessions; the board starts it again on demand.

How a session ends (#3447, Owner 2026-12-05): as a real terminal does, by a
hang-up. The host closes its end of the pseudo-terminal. The system then
tells the shell, and the program in the foreground, that the terminal is gone;
an interactive shell passes that on to its background jobs before it leaves.
A shell that does not leave within HANGUP_WAIT seconds is killed: it is this
host's own child, not yet collected, so its process id is still its own. The
host sends no other signal. It never looks a process up by number, so it
cannot hit a program that has nothing to do with the terminal. A shell starts
with every signal at its default action and none blocked, whatever this host
ignores or blocks (_default_signals). Known limits,
the same as in the system Terminal: a job that was told to ignore hang-ups
(nohup, disown) and a program that detached itself into its own session may
keep running after the terminal is closed.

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
import stat
import struct
import sys
import termios
import threading
import time

STATE_DIR = os.path.join(os.path.expanduser("~"), ".local", "state", "llmtool", "gui-term")
SOCKET_NAME = "host.sock"
LOCK_NAME = "host.lock"
KEEP_BYTES = 256 << 10              # output kept while no page is attached (the newest bytes)
ATTACH_GRACE = 30.0                  # a session no page attached to by then is ended
DETACH_KEEP = 3600.0                 # Owner 2026-12-08: a session without a page is kept this long
IDLE_EXIT = 60.0                     # the host exits after this long without sessions
HANGUP_WAIT = 3.0                    # after the hang-up, how long the shell may take to leave
KILL_WAIT = 5.0                      # after the kill of a shell that stayed, how long to wait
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


def clean_env() -> dict:
    """The environment a fresh macOS Terminal window would start from: the
    login shell's own profile builds the rest. Nothing of the process that
    started the board (an AI session, a drive) is passed on, its temporary
    directory included."""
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
    tmp = user_tmp()
    if tmp:
        env["TMPDIR"] = tmp
    return env


def user_tmp() -> str | None:
    """The per-user temporary directory macOS itself names for this user, when
    it is a directory of this user that nobody else can open. It is asked of
    the system, never taken from the environment. Elsewhere there is none and
    programs use the system default, as in a fresh login."""
    if sys.platform != "darwin":
        return None
    name = os.confstr_names.get("CS_DARWIN_USER_TEMP_DIR", 65537)
    try:
        path = os.confstr(name)
        st = os.stat(path) if path else None
    except (OSError, ValueError):
        return None
    if st is None or not os.path.isabs(path):
        return None
    import stat
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        return None
    return path


def _title(value, default: str) -> str:
    text = " ".join(str(value).split()) if isinstance(value, str) else ""
    text = "".join(ch for ch in text if ch.isprintable())
    return text[:TITLE_MAX] or default


_SPAWN = threading.Lock()            # one shell is started at a time: no terminal end leaks into another shell


def _default_signals() -> None:
    """In the child, before the shell starts: every signal the system lets a
    process reset goes back to its default action, and no signal is blocked.

    A signal ignored or blocked here (this host ignores the hang-up, see
    serve; whatever started the host may have ignored or blocked others)
    would stay so in the shell and in every program it starts, since a new
    program keeps ignored signals and the signal mask; the hang-up that ends
    the terminal could then end nothing (#3447, #3664). The system refuses
    SIGKILL and SIGSTOP, whose action is fixed; they are skipped. A fork child
    has no pending signal, so nothing is delivered by the unblocking."""
    fixed = {getattr(signal, name, None) for name in ("SIGKILL", "SIGSTOP")}
    for number in signal.valid_signals():
        if number in fixed:
            continue
        try:
            signal.signal(number, signal.SIG_DFL)
        except (OSError, ValueError):
            pass                         # a number the system does not let a process set
    try:
        signal.pthread_sigmask(signal.SIG_SETMASK, ())
    except (AttributeError, OSError):
        pass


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
        self.detached_at = None              # when the last page left (None: a page is attached, or none ever was)
        self.alive = True
        self.exit_code = None
        self.closing = False
        self.hung_up = False                 # the pump has begun the end
        self.gone = False                    # the terminal's descriptor number is given back
        self.io = threading.Lock()           # guards every use of self.fd outside the pump
        shell = login_shell()
        argv = argv or ["-" + os.path.basename(shell)]
        program = shell if argv[0].startswith("-") else argv[0]
        env = env if env is not None else clean_env()
        cwd = cwd or env.get("HOME") or "/"
        with _SPAWN:
            pid, fd = os.forkpty()
            if pid == 0:     # child: the shell
                _default_signals()
                try:
                    os.chdir(cwd)
                except OSError:
                    pass
                try:
                    os.execve(program, argv, env)
                finally:
                    os._exit(127)
            os.set_inheritable(fd, False)        # only this host holds the terminal's own end
            self._wake_r, self._wake_w = os.pipe()   # not inherited: close() wakes the pump with it
        self.pid, self.fd = pid, fd
        self.resize(cols, rows)
        threading.Thread(target=self._pump, name=f"term-{self.id}", daemon=True).start()

    def resize(self, cols: int, rows: int) -> None:
        cols = max(2, min(int(cols), 1000))
        rows = max(2, min(int(rows), 500))
        with self.io:
            if self.gone:
                return
            try:
                fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
            except OSError:
                pass

    def write(self, data: bytes) -> None:
        view = memoryview(data)
        while view and self.alive:
            with self.io:
                if self.gone:
                    return
                try:
                    sent = os.write(self.fd, view)
                except InterruptedError:
                    continue
                except OSError:
                    return
            view = view[sent:]

    def _pump(self) -> None:
        """The only thread that reads the terminal, closes it and collects the
        shell. So the shell's process id is used only while it is still this
        host's uncollected child."""
        while True:
            try:
                ready, _, _ = select.select([self.fd, self._wake_r], [], [])
            except InterruptedError:
                continue
            except (OSError, ValueError):
                break
            if self._wake_r in ready:
                break                            # close() asked for the end
            try:
                data = os.read(self.fd, 65536)
            except InterruptedError:
                continue
            except OSError:
                data = b""
            if not data:
                break                            # the shell left, or no program holds the terminal
            with self.lock:
                if not self.clients:             # no page now: keep the newest output for the next one
                    self.buffer += data
                    del self.buffer[:-KEEP_BYTES]
                clients = list(self.clients)
            for client in clients:
                client.send(frame(b"d", data))
        self._hang_up()
        with self.io:                            # no write or resize is in progress any more
            self.gone = True
            try:
                os.close(self.fd)
            except OSError:
                pass
        with self.lock:
            self.alive = False
            clients = list(self.clients)
            for fd in (self._wake_r, self._wake_w):
                try:
                    os.close(fd)
                except OSError:
                    pass
        for client in clients:
            client.send(frame(b"x", str(self.exit_code).encode()))

    def _hang_up(self) -> None:
        """Close the host's end of the terminal (the hang-up), then collect the shell.

        The descriptor number is kept, pointing at the null device, until every
        other thread has stopped using it: page input that arrives during the
        end can then never reach a terminal opened in the meantime."""
        self.hung_up = True
        try:
            null = os.open(os.devnull, os.O_RDWR)
            try:
                os.dup2(null, self.fd, inheritable=False)    # the terminal's own end is closed here
            finally:
                os.close(null)
        except OSError:
            pass
        if self._collect(HANGUP_WAIT):
            return
        try:
            os.kill(self.pid, signal.SIGKILL)    # our own child, not collected yet: the id is its own
        except OSError:
            pass
        if not self._collect(KILL_WAIT):
            # Never seen in practice; nothing more is signalled. A thread waits
            # so that the shell does not stay as a dead entry of this host.
            threading.Thread(target=self._collect, args=(None,), daemon=True).start()

    def _collect(self, wait: float | None) -> bool:
        """True when the shell has ended and was collected within `wait` seconds (None: no limit)."""
        deadline = None if wait is None else time.monotonic() + wait
        while True:
            try:
                pid, status = os.waitpid(self.pid, 0 if deadline is None else os.WNOHANG)
            except InterruptedError:
                continue
            except ChildProcessError:
                return True
            if pid:
                self.exit_code = os.waitstatus_to_exitcode(status)
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.05)

    def attach(self, client) -> bool:
        """Send the output kept while no page was attached, then every new byte.
        True when a page had been attached before (a return, not the first attach)."""
        with self.lock:
            again = self.attached
            client.send(frame(b"d", bytes(self.buffer)))
            self.buffer = bytearray()
            self.attached = True
            self.detached_at = None
            if self.alive:
                self.clients.add(client)
            else:
                client.send(frame(b"x", str(self.exit_code).encode()))
        return again

    def detach(self, client) -> bool:
        """True when no page is attached any more; the time is kept for Host.reap."""
        with self.lock:
            self.clients.discard(client)
            if not self.clients and self.detached_at is None:
                self.detached_at = time.time()
            return not self.clients

    def redraw(self) -> None:
        """Make a full-screen program draw its screen again for a page that came
        back: the size goes one row smaller and back, so it gets the size-change
        signal twice. Bytes it drew while no page was there may be cut off."""
        with self.io:
            if self.gone:
                return
            try:
                rows, cols, _, _ = struct.unpack(
                    "HHHH", fcntl.ioctl(self.fd, termios.TIOCGWINSZ, b"\0" * 8))
            except OSError:
                return
        if rows < 3:
            return
        self.resize(cols, rows - 1)
        time.sleep(0.1)
        self.resize(cols, rows)

    def close(self) -> None:
        """Ask for the end and return at once; the pump thread does the hang-up."""
        with self.lock:
            if self.closing or not self.alive:
                return
            self.closing = True
            try:
                os.write(self._wake_w, b"x")
            except OSError:
                pass
        # A page that stopped reading holds the pump in a send. If the end has
        # not come by then, the pages are let go so that the pump is free.
        timer = threading.Timer(HANGUP_WAIT, self._release_pages)
        timer.daemon = True
        timer.start()

    def _release_pages(self) -> None:
        with self.lock:
            clients = list(self.clients) if self.alive and not self.hung_up else []
        for client in clients:
            client.drop()

    def info(self) -> dict:
        return {"id": self.id, "title": self.title, "created": self.created,
                "alive": self.alive, "exit_code": self.exit_code}


class Client:
    """One attached page; a send error (the page went away) marks it dead."""

    def __init__(self, sock: socket.socket):
        self.sock = sock
        self.lock = threading.Lock()
        self.dead = False

    def drop(self) -> None:
        """End the connection without waiting for a send in progress."""
        self.dead = True
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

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
        """End sessions no page attached to in time, sessions without a page for
        DETACH_KEEP seconds, and ended sessions no page is attached to any more;
        True when the host may exit."""
        now = time.time() if now is None else now
        with self.lock:
            late = [s.id for s in self.sessions.values()
                    if (not s.attached and now - s.created > ATTACH_GRACE)
                    or (s.detached_at is not None
                        and (now - s.detached_at > DETACH_KEEP or not s.alive))]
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
    """Copy frames until the page goes. The session stays (Owner 2026-12-08):
    Host.reap ends it after DETACH_KEEP seconds without a page."""
    sock.settimeout(None)
    client = Client(sock)
    if session.attach(client):
        session.redraw()
    # Blocking both ways: a page that stops reading (a sleeping browser tab)
    # only pauses the shell's output, like a real terminal; it is never cut off.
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
        session.detach(client)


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


def _open_lock(path: str) -> int:
    """Open (or create) the lock file read-write without following a link.

    When this user owns the regular file at path but its mode refuses the open,
    the mode is set to 0600 and the open is tried once more; anything else is
    raised as it is."""
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        return os.open(path, flags, 0o600)
    except PermissionError:
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
            raise
        os.chmod(path, 0o600)
        return os.open(path, flags, 0o600)


def _take_lock(state_dir: str) -> int | None:
    """The open, exclusively locked host.lock, or None when another host holds it.

    The file's mode is set to exactly 0600 by this code, whatever file-creation
    mask the host inherited: a mask can only take bits away from the 0600 given
    to os.open (a mask such as 0777 leaves mode 000), so the opened file is set
    to 0600 with os.fchmod whenever its mode is anything else. A file this user
    owns but cannot open (for example mode 000 left by an earlier start) is set
    to 0600 and opened once more. A link in its place is not followed.

    Only lock contention (the lock is held elsewhere) gives None. Any other
    error, including a failed mode check or mode correction, is raised, so a
    host that could not make its lock file owner-only does not pass for one
    that found another host already running."""
    fd = _open_lock(os.path.join(state_dir, LOCK_NAME))
    try:
        if os.fstat(fd).st_mode & 0o7777 != 0o600:
            os.fchmod(fd, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            return None
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass
        raise
    return fd


def serve(state_dir: str = STATE_DIR) -> int:
    _private_dir(state_dir)
    lock = _take_lock(state_dir)
    if lock is None:
        return 0         # another host already runs
    try:
        return _serve_locked(state_dir)
    finally:
        os.close(lock)


def _serve_locked(state_dir: str) -> int:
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
    """Start the host if no one answers on its socket.

    The directory is checked every time, also when a host answers: a socket in
    a directory that is not this user's alone is not talked to (#3447)."""
    _private_dir(state_dir)
    try:
        connect(state_dir, 1.0).close()
        return
    except OSError:
        pass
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
