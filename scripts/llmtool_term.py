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
import stat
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
TERM_MARKER = "LLMTOOL_TERM_SESSION"   # marks every process started from a session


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


def private_tmpdir(base: str | None = None) -> str:
    """A temporary directory only this user can use; never the caller's TMPDIR."""
    path = os.path.abspath(base or os.path.join(STATE_DIR, "tmp"))
    os.makedirs(path, mode=0o700, exist_ok=True)
    st = os.stat(path)
    if st.st_uid != os.getuid():
        raise PermissionError("temporary directory is not ours")
    if st.st_mode & 0o077:
        os.chmod(path, 0o700)
    return path


def clean_env(tmpdir: str | None = None) -> dict:
    """The environment a fresh macOS Terminal window would start from: the
    login shell's own profile builds the rest. Nothing of the process that
    started the board (an AI session, a drive) is passed on, including its
    TMPDIR; the terminal gets a private one instead."""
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
    env["TMPDIR"] = private_tmpdir(tmpdir)
    return env


def _has_marker(environment, marker: str) -> bool:
    needle = f"{TERM_MARKER}={marker}"
    if isinstance(environment, bytes):
        return needle.encode() in environment.split(b"\0")
    return needle in environment.split()


def _proc_stat(pid: int) -> tuple[int, str] | None:
    """(parent pid, start time) from Linux /proc, or None."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            data = fh.read()
    except OSError:
        return None
    try:
        fields = data.rsplit(b")", 1)[1].split()
        return int(fields[1]), fields[19].decode("ascii", "replace")
    except (IndexError, ValueError):
        return None


_DARWIN_PIDINFO = None


def _darwin_pidinfo():
    """Load libproc once; None when this platform cannot report start times."""
    global _DARWIN_PIDINFO
    if _DARWIN_PIDINFO is not None:
        return _DARWIN_PIDINFO or None
    import ctypes

    class ProcBsdInfo(ctypes.Structure):
        _fields_ = [
            ("pbi_flags", ctypes.c_uint32),
            ("pbi_status", ctypes.c_uint32),
            ("pbi_xstatus", ctypes.c_uint32),
            ("pbi_pid", ctypes.c_uint32),
            ("pbi_ppid", ctypes.c_uint32),
            ("pbi_uid", ctypes.c_uint32),
            ("pbi_gid", ctypes.c_uint32),
            ("pbi_ruid", ctypes.c_uint32),
            ("pbi_rgid", ctypes.c_uint32),
            ("pbi_svuid", ctypes.c_uint32),
            ("pbi_svgid", ctypes.c_uint32),
            ("rfu_1", ctypes.c_uint32),
            ("pbi_comm", ctypes.c_char * 16),
            ("pbi_name", ctypes.c_char * 32),
            ("pbi_nfiles", ctypes.c_uint32),
            ("pbi_pgid", ctypes.c_uint32),
            ("pbi_pjobc", ctypes.c_uint32),
            ("e_tdev", ctypes.c_uint32),
            ("e_tpgid", ctypes.c_uint32),
            ("pbi_nice", ctypes.c_int32),
            ("pbi_start_tvsec", ctypes.c_uint64),
            ("pbi_start_tvusec", ctypes.c_uint64),
        ]

    try:
        try:
            libc = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
        except OSError:
            libc = ctypes.CDLL(None, use_errno=True)
        proc_pidinfo = libc.proc_pidinfo
        proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64,
                                 ctypes.c_void_p, ctypes.c_int]
        proc_pidinfo.restype = ctypes.c_int
        _DARWIN_PIDINFO = (ctypes, proc_pidinfo, ProcBsdInfo)
    except (AttributeError, OSError, ValueError):
        _DARWIN_PIDINFO = False
    return _DARWIN_PIDINFO or None


def _darwin_start_time(pid: int) -> str | None:
    """A process identity with microsecond start time from libproc.

    ``ps -o lstart`` has only second resolution on macOS, so a process that
    reused a pid within the same second looked identical to the old one."""
    setup = _darwin_pidinfo()
    if setup is None:
        return None
    ctypes, proc_pidinfo, ProcBsdInfo = setup
    info = ProcBsdInfo()
    filled = proc_pidinfo(pid, 3, 0, ctypes.byref(info), ctypes.sizeof(info))
    if filled != ctypes.sizeof(info):
        return None
    return f"{info.pbi_start_tvsec}.{info.pbi_start_tvusec:06d}"


def _start_time(pid: int) -> str | None:
    """A process identity that changes when its pid is reused."""
    if os.path.isdir("/proc"):
        stat = _proc_stat(pid)
        return stat[1] if stat is not None else None
    if sys.platform == "darwin":
        start = _darwin_start_time(pid)
        if start is not None:
            return start
    import subprocess
    try:
        output = subprocess.run(["ps", "-p", str(pid), "-o", "lstart="],
                                capture_output=True, text=True, errors="replace",
                                timeout=5.0)
    except (OSError, subprocess.SubprocessError):
        return None
    return " ".join(output.stdout.split()) or None


def _process_state(pid: int) -> str | None:
    """``stopped``, ``zombie``, ``running`` or None when this platform cannot say.

    A stopped process cannot exit, so its pid cannot be reused while it is
    signalled; a zombie can still be reaped, so it must not be signalled."""
    if os.path.isdir("/proc"):
        try:
            with open(f"/proc/{pid}/stat", "rb") as fh:
                data = fh.read()
        except OSError:
            return None
        try:
            state = data.rsplit(b")", 1)[1].split()[0]
        except IndexError:
            return None
        if state in (b"T", b"t"):
            return "stopped"
        if state == b"Z":
            return "zombie"
        return "running"
    if sys.platform == "darwin":
        setup = _darwin_pidinfo()
        if setup is not None:
            ctypes, proc_pidinfo, ProcBsdInfo = setup
            info = ProcBsdInfo()
            filled = proc_pidinfo(pid, 3, 0, ctypes.byref(info), ctypes.sizeof(info))
            if filled == ctypes.sizeof(info):
                if info.pbi_status == 4:
                    return "stopped"
                if info.pbi_status == 5:
                    return "zombie"
                return "running"
    import subprocess
    try:
        output = subprocess.run(["ps", "-p", str(pid), "-o", "stat="],
                                capture_output=True, text=True, errors="replace",
                                timeout=5.0)
    except (OSError, subprocess.SubprocessError):
        return None
    state = output.stdout.strip()[:1]
    if state in ("T", "t"):
        return "stopped"
    if state == "Z":
        return "zombie"
    return "running" if state else None


def _process_table() -> dict:
    """Each process's (parent pid, start time, environment) by pid."""
    if os.path.isdir("/proc"):
        table = {}
        for name in os.listdir("/proc"):
            if not name.isdigit():
                continue
            pid = int(name)
            stat = _proc_stat(pid)
            if stat is None:
                continue
            try:
                with open(f"/proc/{pid}/environ", "rb") as fh:
                    environment = fh.read()
            except OSError:
                continue
            table[pid] = (stat[0], stat[1], environment)
        return table
    import subprocess
    try:
        if sys.platform == "darwin":
            command = ["ps", "axeww", "-o", "pid=,ppid=,lstart=,command="]
        else:
            command = ["ps", "eww", "-ax", "-o", "pid=,ppid=,lstart=,command="]
        output = subprocess.run(command, capture_output=True, text=True, errors="replace",
                                timeout=5.0)
    except (OSError, subprocess.SubprocessError):
        return {}
    table = {}
    for line in output.stdout.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) < 3 or not parts[0].isdigit() or not parts[1].isdigit():
            continue
        rest = parts[2].split(None, 5)
        if len(rest) < 6:
            continue
        pid = int(parts[0])
        start = " ".join(rest[:5])
        if sys.platform == "darwin":
            start = _darwin_start_time(pid) or start
        table[pid] = (int(parts[1]), start, rest[5])
    return table


def _terminal_device(pid: int, master: int) -> tuple[str | None, int | None]:
    """The pty slave this session's shell uses: (path, device number), or None.

    The shell and everything it starts inherits this pty. Unlike the marker or
    parentage, that link survives a new session, a dropped environment and an
    ended parent, so a process that raced the tracker can still be found."""
    candidates: list[str] = []
    if os.path.isdir("/proc"):
        try:
            candidates.append(os.readlink(f"/proc/{pid}/fd/0"))
        except OSError:
            pass
    if sys.platform == "darwin":
        import subprocess
        try:
            output = subprocess.run(["ps", "-p", str(pid), "-o", "tty="],
                                    capture_output=True, text=True, errors="replace",
                                    timeout=5.0)
            name = output.stdout.strip()
            if name and name not in ("??", "-"):
                candidates.append("/dev/" + name)
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        candidates.append(os.ttyname(master))
    except OSError:
        pass
    try:
        master_dev = os.fstat(master).st_rdev
    except OSError:
        master_dev = None
    for path in candidates:
        try:
            info = os.stat(path)
        except OSError:
            continue
        if stat.S_ISCHR(info.st_mode) and info.st_rdev != master_dev:
            return os.path.realpath(path), info.st_rdev
    return None, None


def _title(value, default: str) -> str:
    text = " ".join(str(value).split()) if isinstance(value, str) else ""
    text = "".join(ch for ch in text if ch.isprintable())
    return text[:TITLE_MAX] or default


class Session:
    def __init__(self, title: str, cols: int = 80, rows: int = 24, argv=None, env=None,
                 cwd: str | None = None, tmpdir: str | None = None):
        self.id = secrets.token_hex(4)
        self.marker = secrets.token_hex(16)
        self.title = title
        self.created = time.time()
        self.lock = threading.Lock()
        self.buffer = bytearray()
        self.clients: set = set()
        self.attached = False
        self.alive = True
        self.exit_code = None
        self.pids: set[int] = set()
        self.identities: dict[int, str] = {}
        self.identity_lock = threading.Lock()
        self.pty_lock = threading.Lock()
        shell = login_shell()
        argv = argv or ["-" + os.path.basename(shell)]
        program = shell if argv[0].startswith("-") else argv[0]
        env = dict(env) if env is not None else clean_env(tmpdir)
        env[TERM_MARKER] = self.marker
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
        self.tty_path, self.tty_dev = _terminal_device(pid, fd)
        start = _start_time(pid)
        if start is not None:
            self.identities[pid] = start
            self.pids.add(pid)
        self.resize(cols, rows)
        threading.Thread(target=self._pump, name=f"term-{self.id}", daemon=True).start()
        threading.Thread(target=self._track, name=f"term-track-{self.id}", daemon=True).start()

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
        with self.pty_lock:
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = -1

    def _track(self) -> None:
        """Remember descendants while they are still linked to the shell.

        A process can start its own session, lose its parent and drop the
        marker before the terminal closes; recording its identity while the
        link or marker still exists keeps it discoverable and endable then."""
        while self.alive:
            try:
                self._collect_pids()
            except OSError:
                pass
            time.sleep(0.5)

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

    def _tty_pids(self) -> set:
        """Processes that still hold this session's pty.

        The pty survives a new process group or session, a dropped marker and
        an ended parent, so it finds a process the sampler missed."""
        path, device = self.tty_path, self.tty_dev
        if not path or device is None:
            return set()
        # Hold the master fd open across the scan: while it is open the pty
        # device cannot be freed and reused by another terminal.
        with self.pty_lock:
            try:
                os.fstat(self.fd)
            except OSError:
                return set()
            if os.path.isdir("/proc"):
                found = set()
                for name in os.listdir("/proc"):
                    if not name.isdigit():
                        continue
                    pid = int(name)
                    directory = f"/proc/{pid}/fd"
                    try:
                        entries = os.listdir(directory)
                    except OSError:
                        continue
                    for entry in entries:
                        try:
                            info = os.stat(os.path.join(directory, entry))
                        except OSError:
                            continue
                        if info.st_rdev == device:
                            found.add(pid)
                            break
                return found
            if sys.platform == "darwin":
                import subprocess
                try:
                    output = subprocess.run(["lsof", "-n", "-P", "-t", path],
                                            capture_output=True, text=True, errors="replace",
                                            timeout=5.0)
                except (OSError, subprocess.SubprocessError):
                    return set()
                return {int(value) for value in output.stdout.split() if value.isdigit()}
            return set()

    def _collect_pids(self, table=None, include_tty: bool = False) -> set:
        """Processes started from this session: marked ones, and descendants of
        the shell, even those that dropped the marker or changed process group."""
        table = _process_table() if table is None else table
        with self.identity_lock:
            found = {pid for pid, entry in table.items()
                     if pid != os.getpid() and _has_marker(entry[2], self.marker)}
            if include_tty:
                found |= self._tty_pids()
            roots = set(found)
            for pid, start in self.identities.items():
                entry = table.get(pid)
                if entry is not None and entry[1] == start:
                    roots.add(pid)
            shell = table.get(self.pid)
            if shell is not None and self.identities.get(self.pid, shell[1]) == shell[1]:
                roots.add(self.pid)
            children: dict = {}
            for pid, entry in table.items():
                children.setdefault(entry[0], set()).add(pid)
            stack = list(roots)
            seen = set(roots)
            while stack:
                parent = stack.pop()
                for child in children.get(parent, ()):
                    if child not in seen:
                        seen.add(child)
                        stack.append(child)
            seen.discard(os.getpid())
            self.pids |= seen
            for pid in seen:
                entry = table.get(pid)
                if entry is not None:
                    self.identities.setdefault(pid, entry[1])
            return seen

    def _signal_pid(self, pid: int, start: str, sig: int) -> None:
        """Signal one process only while it is still the process we found.

        A pid can be reused after the snapshot. A Linux pidfd keeps the found
        process alive until the signal is sent; elsewhere the process is frozen
        so its identity cannot change before the signal, and a pid already
        reused is resumed without being signalled."""
        pidfd_open = getattr(os, "pidfd_open", None)
        pidfd_send = getattr(signal, "pidfd_send_signal", None)
        fd = None
        if pidfd_open is not None and pidfd_send is not None:
            try:
                fd = pidfd_open(pid)
            except OSError:
                fd = None
        if fd is not None:
            try:
                if _start_time(pid) != start:
                    return
                try:
                    pidfd_send(fd, sig)
                except OSError:
                    pass
            finally:
                os.close(fd)
            return
        if _start_time(pid) != start:
            return
        # There is no atomic "signal this exact process" call without a pidfd.
        # Freeze it first: a stopped process cannot exit, so its pid cannot be
        # reused while the identity is read again and the signal is sent. A
        # zombie is skipped, since its parent can still reap it and free the
        # pid; if the pid was already reused, the unrelated process is resumed.
        if _process_state(pid) == "zombie":
            return
        try:
            os.kill(pid, signal.SIGSTOP)
        except OSError:
            return
        after = _process_state(pid)
        if _start_time(pid) != start:
            if after == "stopped":
                try:
                    os.kill(pid, signal.SIGCONT)
                except OSError:
                    pass
            return
        if after != "stopped":
            return
        try:
            os.kill(pid, sig)
        except OSError:
            pass
        finally:
            if sig not in (signal.SIGKILL, signal.SIGSTOP):
                try:
                    os.kill(pid, signal.SIGCONT)
                except OSError:
                    pass

    def _signal(self, sig: int) -> None:
        """Signal only processes that still are the ones this session started.

        The marker survives a new process group or session and an ended parent;
        descendants are also found by parentage, by the pty they still hold,
        and remembered by the tracker, so a child that dropped the marker and
        lost its parent is still ended. A pid remembered from an earlier step
        is checked by its start time before it is signalled, so a reused pid is
        never touched."""
        table = _process_table()
        self._collect_pids(table, include_tty=True)
        with self.identity_lock:
            known = list(self.identities.items())
        for pid, start in sorted(known):
            entry = table.get(pid)
            if entry is None or entry[1] != start:
                continue
            self._signal_pid(pid, start, sig)

    def close(self) -> None:
        self._signal(signal.SIGHUP)
        timer = threading.Timer(3.0, self._kill)
        timer.daemon = True
        timer.start()

    def _kill(self) -> None:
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
        kw.setdefault("tmpdir", os.path.join(self.state_dir, "tmp"))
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
    os.environ["TMPDIR"] = private_tmpdir(os.path.join(state_dir, "tmp"))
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
                     env=clean_env(os.path.join(state_dir, "tmp")), cwd="/")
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
