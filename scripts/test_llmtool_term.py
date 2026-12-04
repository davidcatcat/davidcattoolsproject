"""Tests for the GUI Terminal page (#3416): terminal host, WebSocket and routes.

Run: python3 -B -m unittest discover -s scripts -p 'test_llmtool_term.py'
"""
from __future__ import annotations

import base64
import http.client
import io
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import llmtool_board as board  # noqa: E402
import llmtool_board_term as bt  # noqa: E402
import llmtool_term as term  # noqa: E402

SH = shutil.which("sh") or "/bin/sh"


def short_tmp(test) -> str:
    """A short private directory: Unix socket paths are limited to ~100 bytes."""
    path = tempfile.mkdtemp(prefix="lt", dir="/tmp" if os.path.isdir("/tmp") else None)
    test.addCleanup(shutil.rmtree, path, True)
    return path


def read_until(sock, needle: bytes, timeout: float = 10.0) -> bytes:
    sock.settimeout(0.5)
    out, end = b"", time.monotonic() + timeout
    while needle not in out and time.monotonic() < end:
        try:
            chunk = sock.recv(65536)
        except socket.timeout:
            continue
        if not chunk:
            break
        out += chunk
    return out


class WebSocketFrameTests(unittest.TestCase):
    def ws(self, data: bytes):
        out = io.BytesIO()
        return bt.WebSocket(io.BufferedReader(io.BytesIO(data)), out), out

    def test_accept_key_matches_rfc_example(self):
        self.assertEqual(bt.accept_key("dGhlIHNhbXBsZSBub25jZQ=="), "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")

    def test_masked_text_binary_and_large_frames(self):
        big = os.urandom(70000)
        data = (bt.encode_frame(bt.OP_TEXT, "中文".encode(), mask=b"abcd")
                + bt.encode_frame(bt.OP_BINARY, big, mask=b"\x01\x02\x03\x04"))
        ws, _ = self.ws(data)
        self.assertEqual(ws.recv(), (bt.OP_TEXT, "中文".encode()))
        self.assertEqual(ws.recv(), (bt.OP_BINARY, big))

    def test_fragments_and_ping_inside(self):
        first = bytearray(bt.encode_frame(bt.OP_BINARY, b"ab", mask=b"wxyz"))
        first[0] &= 0x7F                     # not final
        cont = bt.encode_frame(bt.OP_CONT, b"cd", mask=b"wxyz")
        ping = bt.encode_frame(bt.OP_PING, b"p", mask=b"wxyz")
        ws, out = self.ws(bytes(first) + ping + cont)
        self.assertEqual(ws.recv(), (bt.OP_BINARY, b"abcd"))
        self.assertEqual(out.getvalue(), bt.encode_frame(bt.OP_PONG, b"p"))

    def test_unmasked_client_frame_is_refused(self):
        ws, _ = self.ws(bt.encode_frame(bt.OP_TEXT, b"x"))
        with self.assertRaises(ValueError):
            ws.recv()

    def test_close_is_answered(self):
        ws, out = self.ws(bt.encode_frame(bt.OP_CLOSE, b"\x03\xe8", mask=b"abcd"))
        self.assertEqual(ws.recv(), (bt.OP_CLOSE, b""))
        self.assertTrue(out.getvalue().startswith(b"\x88\x02"))


class HostTests(unittest.TestCase):
    def setUp(self):
        self.host = term.Host()
        self.addCleanup(self.cleanup)

    def cleanup(self):
        for info in self.host.list():
            try:
                self.host.close(info["id"])
            except KeyError:
                pass

    def new(self, title=None):
        return self.host.new(title, 80, 24, argv=[SH], env={"PATH": "/usr/bin:/bin", "PS1": "$ "},
                             cwd="/")

    def attach(self, session, host=None):
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        thread = threading.Thread(target=term._attached, args=(session, b, host), daemon=True)
        thread.start()
        return a, thread

    def test_early_output_reaches_the_page_and_the_session_ends_with_it(self):
        session = self.new("t")
        session.write(b"echo early-$((1+1))\n")
        deadline = time.monotonic() + 5
        while b"early-2" not in session.buffer and time.monotonic() < deadline:
            time.sleep(0.05)
        page, thread = self.attach(session, self.host)
        self.assertIn(b"early-2", read_until(page, b"early-2"))
        self.assertEqual(session.buffer, bytearray())      # nothing kept after the first attach
        page.sendall(term.frame(b"d", b"echo hi-$((40+2))\n"))
        self.assertIn(b"hi-42", read_until(page, b"hi-42"))
        page.close()                                        # Owner option C: page gone, terminal ends
        thread.join(10)
        self.assertEqual(self.host.list(), [])
        deadline = time.monotonic() + 8
        while session.alive and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(session.alive)

    def test_a_page_that_stops_reading_is_not_cut_off(self):
        session = self.new()
        page, thread = self.attach(session, self.host)
        page.sendall(term.frame(b"d", b"i=0; while [ $i -lt 4000 ]; do echo line-$i-xxxxxxxxxxxxxxxx; "
                                     b"i=$((i+1)); done; echo done-$((5*5))\n"))
        time.sleep(8)                     # the page reads nothing for longer than any old timeout
        self.assertTrue(thread.is_alive())
        self.assertEqual([s["id"] for s in self.host.list()], [session.id])
        self.assertIn(b"done-25", read_until(page, b"done-25", timeout=20))

    def test_unattached_sessions_are_reaped_and_idle_host_may_exit(self):
        session = self.new()
        self.assertFalse(self.host.reap())
        self.assertFalse(self.host.reap(now=session.created + term.ATTACH_GRACE + 1))
        self.assertEqual(self.host.list(), [])
        self.assertFalse(self.host.reap())                  # empty, but not idle long enough
        self.host.empty_since -= term.IDLE_EXIT + 1
        self.assertTrue(self.host.reap())

    def test_list_rename_close_and_exit(self):
        a, b = self.new(), self.new("  two \n words ")
        self.assertEqual([s["title"] for s in self.host.list()], [a.title, "two words"])
        self.assertTrue(a.title.startswith("終端"))
        self.host.rename(a.id, "x" * 99)
        self.assertEqual(self.host.list()[0]["title"], "x" * term.TITLE_MAX)
        page, _ = self.attach(b)
        page.sendall(term.frame(b"d", b"exit 3\n"))
        self.assertIn(b"x\x00\x00\x00\x013", read_until(page, b"x\x00\x00\x00\x013"))
        deadline = time.monotonic() + 5
        while b.alive and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual((b.alive, b.exit_code), (False, 3))
        self.host.close(a.id)
        self.assertEqual([s["id"] for s in self.host.list()], [b.id])
        with self.assertRaises(KeyError):
            self.host.get(a.id)

    def test_session_limit(self):
        for _ in range(term.MAX_SESSIONS):
            self.new()
        with self.assertRaises(ValueError):
            self.new()

    def test_clean_env_passes_nothing_from_the_caller(self):
        state, poison = short_tmp(self), short_tmp(self)
        leak = {"LLMTOOL_TERM_LEAK_CHECK": "1", "TMPDIR": poison, "TEMP": poison, "TMP": poison}
        with mock.patch.dict(os.environ, leak):
            env = term.clean_env(state)
        self.assertNotIn("LLMTOOL_TERM_LEAK_CHECK", env)
        self.assertEqual(env["TERM"], "xterm-256color")
        # The temporary directory is the terminal's own, never the launcher's.
        self.assertEqual(env["TMPDIR"], os.path.join(state, term.TMP_NAME))
        self.assertNotEqual(env["TMPDIR"], poison)
        self.assertTrue(set(env) <= {"HOME", "USER", "LOGNAME", "SHELL", "PATH", "LANG", "TERM",
                                     "COLORTERM", "TERM_PROGRAM", "TMPDIR"})


# Helper run as the shell of a terminal (and its children). It needs only the
# interpreter itself: no shell, no PATH, no HOME. Every child reports its pid by
# writing a file named after its mode into the directory given as argument 1.
HELPER = r'''
import os, signal, sys, time

out, modes = sys.argv[1], sys.argv[2:]


def note(name):
    path = os.path.join(out, name)
    with open(path + ".tmp", "w") as handle:
        handle.write(str(os.getpid()))
    os.rename(path + ".tmp", path)


def sleep_forever():
    while True:
        time.sleep(60)


def mark(signum, frame):
    with open(os.path.join(out, "signalled"), "a") as handle:
        handle.write(str(signum) + "\n")


leader_group = os.getpgrp()
if "leader-ignore" in modes:
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
for mode in modes:
    if mode == "leader-ignore" or os.fork() != 0:
        continue
    if mode in ("moved", "former"):
        # what a job-controlling shell does for a job: a group of its own,
        # made the foreground group of the terminal
        signal.signal(signal.SIGTTOU, signal.SIG_IGN)
        os.setpgid(0, 0)
        os.tcsetpgrp(0, os.getpgrp())
        note(mode)
        if mode == "former":
            time.sleep(0.8)
            os.tcsetpgrp(0, leader_group)
            note("back")
    elif mode == "session":
        os.setsid()
        for signum in (signal.SIGHUP, signal.SIGTERM, signal.SIGCONT, signal.SIGINT):
            signal.signal(signum, mark)
        note(mode)
    elif mode == "stubborn":
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        note(mode)
    else:
        note(mode)
    sleep_forever()
note("leader")
sleep_forever()
'''
HELPER_NOTES = ("leader", "plain", "moved", "former", "back", "session", "stubborn")


def process_alive(pid: int) -> bool:
    """True for a running process; a zombie (killed, not yet collected) is gone."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        with open(f"/proc/{pid}/stat") as handle:
            return handle.read().rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError):
        pass
    try:
        done = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True,
                              text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return True
    state = done.stdout.strip()
    return bool(state) and not state.startswith("Z")


@unittest.skipUnless(hasattr(os, "forkpty") and hasattr(os, "killpg") and hasattr(os, "tcgetpgrp"),
                     "needs forkpty, killpg and tcgetpgrp")
class SessionEndTests(unittest.TestCase):
    """Real processes: what closing a terminal ends and what it leaves alone (#3447).

    What these tests need from the environment: an interpreter at sys.executable
    that starts with an empty environment (no PATH, HOME or TMPDIR needed), a
    writable /tmp (a short path for the helper's pid files), and the ability to
    open a pseudo-terminal. They need no controlling terminal and no shell. The
    pid files are written by the helper itself, never by a shell."""

    def setUp(self):
        self.dir = short_tmp(self)
        self.script = os.path.join(self.dir, "helper.py")
        with open(self.script, "w") as handle:
            handle.write(HELPER)
        self.sessions = []
        self.addCleanup(self.cleanup)       # runs before the directory is removed, also on failure

    def cleanup(self):
        for session in self.sessions:
            try:
                session.close()
            except Exception:       # cleanup must go on
                pass
        sessions = {s.pid for s in self.sessions}
        for name in HELPER_NOTES:
            try:
                with open(os.path.join(self.dir, name)) as handle:
                    pid = int(handle.read())
            except (OSError, ValueError):
                continue
            try:       # only a process this test started: in one of its sessions, or its own
                if process_alive(pid) and os.getsid(pid) in sessions | {pid}:
                    os.kill(pid, signal.SIGKILL)
            except OSError:
                pass

    def spawn(self, *modes):
        session = term.Session("t", 80, 24, argv=[sys.executable, "-I", self.script, self.dir, *modes],
                               env={"PATH": "/usr/bin:/bin"}, cwd="/")
        self.sessions.append(session)
        for name in ["leader", *[m for m in modes if m != "leader-ignore"]]:
            self.note(session, name)
        return session

    def note(self, session, name, timeout=20.0):
        path = os.path.join(self.dir, name)
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                with open(path) as handle:
                    return int(handle.read())
            except (OSError, ValueError):
                time.sleep(0.05)
        self.fail(f"the helper never reported {name!r}; terminal output "
                  f"{bytes(session.buffer)[-400:]!r}; alive={session.alive}")

    def timed_close(self, session):
        """Close with every signal and wait recorded; returns (seconds, calls)."""
        calls = []
        real_killpg, real_kill = os.killpg, os.kill

        def killpg(group, sig):
            calls.append(("killpg", group, sig))
            return real_killpg(group, sig)

        def kill(pid, sig):
            calls.append(("kill", pid, sig))
            return real_kill(pid, sig)

        start = time.monotonic()
        with mock.patch.object(os, "killpg", killpg), mock.patch.object(os, "kill", kill):
            session.close()
        return time.monotonic() - start, calls

    def test_close_ends_the_whole_session_also_a_process_that_moved_group(self):
        session = self.spawn("plain", "moved")
        plain, moved = self.note(session, "plain"), self.note(session, "moved")
        self.assertEqual(os.getpgid(moved), moved)                 # it did move to a group of its own
        self.assertNotEqual(moved, session.pid)
        self.assertEqual(os.getsid(moved), session.pid)           # ... inside the terminal's session
        self.assertEqual(os.tcgetpgrp(session.fd), moved)         # and is the foreground group
        elapsed, calls = self.timed_close(session)
        self.assertLess(elapsed, term.CLOSE_BOUND)
        for pid in (session.pid, plain, moved):
            self.assertFalse(process_alive(pid), pid)
        self.assertTrue({c[1] for c in calls} <= {session.pid, moved}, calls)
        self.assertTrue(any(c[1] == moved for c in calls), calls)

    def test_a_group_seen_as_foreground_earlier_is_still_ended(self):
        session = self.spawn("former")
        former = self.note(session, "former")
        self.note(session, "back")                                 # the foreground group is the shell's again
        self.assertEqual(os.tcgetpgrp(session.fd), session.pid)
        self.assertEqual(os.getpgid(former), former)
        elapsed, _ = self.timed_close(session)
        self.assertLess(elapsed, term.CLOSE_BOUND)
        for pid in (session.pid, former):
            self.assertFalse(process_alive(pid), pid)

    def test_a_process_in_its_own_session_is_neither_signalled_nor_waited_for(self):
        session = self.spawn("plain", "session")
        plain, outsider = self.note(session, "plain"), self.note(session, "session")
        self.assertEqual(os.getsid(outsider), outsider)           # it began its own session
        elapsed, calls = self.timed_close(session)
        self.assertLess(elapsed, term.CLOSE_BOUND)
        self.assertFalse(process_alive(plain))
        self.assertFalse(process_alive(session.pid))
        # the only targets are the terminal's own groups; never the outsider, never a bare pid
        self.assertTrue({c[1] for c in calls} <= {session.pid}, calls)
        self.assertEqual([c for c in calls if c[0] == "kill"], [])
        time.sleep(0.5)                                            # a late signal would show now
        self.assertTrue(process_alive(outsider))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "signalled")))
        # It still holds the terminal open; the session ends all the same.
        deadline = time.monotonic() + 5
        while session.alive and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(session.alive)

    def test_a_process_that_ignores_the_first_signal_does_not_hold_the_close(self):
        session = self.spawn("stubborn", "leader-ignore")
        stubborn = self.note(session, "stubborn")
        elapsed, calls = self.timed_close(session)
        self.assertLess(elapsed, term.CLOSE_BOUND)
        self.assertGreaterEqual(elapsed, term.TERM_WAIT * 0.9)     # the hang-up was ignored; the kill ended it
        self.assertIn(signal.SIGKILL, {c[2] for c in calls})
        for pid in (session.pid, stubborn):
            self.assertFalse(process_alive(pid), pid)
        again = time.monotonic()
        session.close()                                            # a second close does not start over
        self.assertLess(time.monotonic() - again, 0.5)

    def test_every_wait_of_a_close_is_bounded(self):
        session = self.spawn()
        # A group that never goes away, whatever is sent to it.
        with mock.patch.object(term, "TERM_WAIT", 0.3), mock.patch.object(term, "KILL_WAIT", 0.3), \
                mock.patch.object(term.Session, "_exists", staticmethod(lambda group: True)):
            start = time.monotonic()
            session.close()
            elapsed = time.monotonic() - start
        self.assertLess(elapsed, 0.3 + 0.3 + 0.5)
        self.assertGreaterEqual(elapsed, 0.5)                      # both waits ran their course
        self.assertTrue(term.CLOSE_BOUND >= term.TERM_WAIT + term.KILL_WAIT)


@unittest.skipUnless(hasattr(os, "forkpty"), "needs forkpty")
class TerminalTempDirTests(unittest.TestCase):
    """The host and its shells carry no temporary directory of the launcher's (#3447).

    Needs from the environment: a writable /tmp, a login shell that does not set
    TMPDIR itself, and a Python that can run the host from sys.executable. No
    controlling terminal."""

    def setUp(self):
        self.state = short_tmp(self)
        self.poison = short_tmp(self)
        self.addCleanup(self.stop_host)

    def stop_host(self):
        try:
            for info in term.request({"op": "list"}, self.state)["sessions"]:
                term.request({"op": "close", "id": info["id"]}, self.state)
        except OSError:
            pass
        subprocess.run(["pkill", "-f", f"llmtool_term.py serve --state-dir {self.state}"], check=False)

    def private(self, path):
        info = os.stat(path)
        self.assertEqual(path, os.path.join(self.state, term.TMP_NAME))
        self.assertTrue(os.path.isdir(path))
        self.assertEqual(info.st_uid, os.getuid())
        self.assertEqual(info.st_mode & 0o077, 0)

    def test_a_running_host_and_its_shell_have_a_private_temporary_directory(self):
        leak = {"TMPDIR": self.poison, "TEMP": self.poison, "TMP": self.poison}
        with mock.patch.dict(os.environ, leak):
            term.ensure_host(self.state)                           # the launcher's environment is the poisoned one
        answer = term.request({"op": "host"}, self.state)
        self.assertNotEqual(answer["tmpdir"], self.poison)
        self.private(answer["tmpdir"])
        session = term.request({"op": "new", "cols": 80, "rows": 24}, self.state)["session"]
        sock = term.connect(self.state, 15.0)
        self.addCleanup(sock.close)
        sock.sendall(json.dumps({"op": "attach", "id": session["id"], "cols": 80, "rows": 24}).encode() + b"\n")
        self.assertTrue(json.loads(term.read_line(sock))["ok"])
        sock.sendall(term.frame(b"d", b"echo ttmp=[$TMPDIR]\n"))
        expected = f"ttmp=[{os.path.join(self.state, term.TMP_NAME)}]".encode()
        seen = b""
        while expected not in seen:                                # the timeout of the socket ends a failure
            kind, payload = term.read_frame(sock)
            if kind == b"d":
                seen += payload
            elif kind == b"x":
                break
        self.assertIn(expected, seen)
        self.assertNotIn(self.poison.encode(), seen)

    def test_a_shell_of_a_host_without_an_environment_of_its_own_gets_one(self):
        host = term.Host(self.state)
        self.addCleanup(lambda: [host.close(i["id"]) for i in host.list()])
        with mock.patch.dict(os.environ, {"TMPDIR": self.poison}):
            session = host.new("t", 80, 24, argv=[SH], cwd="/")    # no env given: the host's own
        page, b = socket.socketpair()
        self.addCleanup(page.close)
        self.addCleanup(b.close)
        threading.Thread(target=term._attached, args=(session, b, host), daemon=True).start()
        page.sendall(term.frame(b"d", b"echo ttmp=[$TMPDIR]\n"))
        expected = f"ttmp=[{os.path.join(self.state, term.TMP_NAME)}]".encode()
        self.assertIn(expected, read_until(page, expected))


class ServerTests(unittest.TestCase):
    """The real host process and the board server, end to end."""

    def setUp(self):
        self.state = short_tmp(self)
        term.ensure_host(self.state)
        self.addCleanup(self.stop_host)
        self.server, self.url = board.make_board_server(lambda: b'{"cards":[]}',
                                                        term_state_dir=self.state)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_port
        self.token = self.server.token
        self.origin = f"http://127.0.0.1:{self.port}"

    def stop_host(self):
        try:
            for info in term.request({"op": "list"}, self.state)["sessions"]:
                term.request({"op": "close", "id": info["id"]}, self.state)
        except OSError:
            pass
        import subprocess
        subprocess.run(["pkill", "-f", f"llmtool_term.py serve --state-dir {self.state}"],
                       check=False)

    def http(self, method, path, body=None, origin=True):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Content-Type": "application/json"}
        if origin:
            headers["Origin"] = origin if isinstance(origin, str) else self.origin
        conn.request(method, path, json.dumps(body) if body is not None else None, headers)
        response = conn.getresponse()
        return response.status, response.getheader("Content-Security-Policy"), response.read()

    def ws(self, session_id, origin=None):
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        self.addCleanup(sock.close)
        key = base64.b64encode(os.urandom(16)).decode()
        sock.sendall((f"GET /{self.token}/term-ws?id={session_id}&cols=80&rows=24 HTTP/1.1\r\n"
                      f"Host: 127.0.0.1:{self.port}\r\nUpgrade: websocket\r\n"
                      f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                      f"Sec-WebSocket-Version: 13\r\nOrigin: {origin or self.origin}\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = sock.recv(1)
            if not chunk:
                break
            head += chunk
        return sock, head.split(b"\r\n")[0], key, head

    def test_page_vendor_and_token(self):
        status, csp, body = self.http("GET", f"/{self.token}/terminal")
        self.assertEqual(status, 200)
        self.assertIn(b"vendor/xterm.js", body)
        self.assertIn("script-src 'self';", csp)
        self.assertIn(f"ws://127.0.0.1:{self.port}", csp)
        self.assertEqual(self.http("GET", f"/{self.token}/vendor/xterm.js")[0], 200)
        self.assertEqual(self.http("GET", f"/{self.token}/vendor/README.txt")[0], 404)
        self.assertEqual(self.http("GET", f"/{self.token}/vendor/../board.py")[0], 404)
        self.assertEqual(self.http("GET", "/wrong-token/terminal")[0], 404)
        self.assertEqual(self.http("POST", "/wrong-token/term-new", {})[0], 404)
        self.assertEqual(self.http("POST", f"/{self.token}/board.json", {})[0], 405)

    def test_terminal_page_frames_the_board_and_nothing_else_can(self):
        _, csp, body = self.http("GET", f"/{self.token}/terminal")
        self.assertIn("frame-src 'self'", csp)
        self.assertIn(b'id="board-frame"', body)
        self.assertIn(b'id="office-frame"', body)
        self.assertIn(b'id="home-frame"', body)
        self.assertIn(b'title="\xe8\xbe\xa6\xe5\x85\xac\xe5\xae\xa4" allowfullscreen', body)   # its full-screen button
        _, office_csp, _ = self.http("GET", f"/{self.token}/office")
        self.assertIn("frame-ancestors 'self'", office_csp)
        self.assertIn("script-src 'self';", office_csp)
        _, board_csp, _ = self.http("GET", f"/{self.token}/")
        self.assertIn("frame-ancestors 'self'", board_csp)
        self.assertIn("script-src 'self';", board_csp)
        _, json_csp, _ = self.http("GET", f"/{self.token}/board.json")
        self.assertIn("frame-ancestors 'none'", json_csp)

    def test_posts_need_the_page_origin(self):
        path = f"/{self.token}/term-new"
        self.assertEqual(self.http("POST", path, {}, origin=False)[0], 403)
        self.assertEqual(self.http("POST", path, {}, origin="http://evil.example")[0], 403)
        self.assertEqual(self.http("POST", path, {}, origin=f"http://127.0.0.1:{self.port + 1}")[0], 403)
        status, _, body = self.http("POST", path, {"title": "a"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["session"]["title"], "a")

    def test_websocket_round_trip_and_origin(self):
        status, _, body = self.http("POST", f"/{self.token}/term-new", {"title": "w"})
        session_id = json.loads(body)["session"]["id"]
        _, line, _, _ = self.ws(session_id, origin="http://evil.example")
        self.assertIn(b"403", line)
        _, line, _, _ = self.ws("nope")
        self.assertIn(b"404", line)
        sock, line, key, head = self.ws(session_id)
        self.assertEqual(line, b"HTTP/1.1 101 Switching Protocols")
        self.assertIn(bt.accept_key(key).encode(), head)
        # A resize sent while the login shell is still starting showed 24 80 once
        # on the hosted Mac runner (main FULL run 47192928798), so the size is
        # asked again after the shell has settled. A resize that never reaches
        # the PTY still fails here.
        out = b""
        for _ in range(5):
            sock.sendall(bt.encode_frame(bt.OP_TEXT, json.dumps({"type": "resize", "cols": 100,
                                                                  "rows": 30}).encode(), mask=b"abcd"))
            sock.sendall(bt.encode_frame(bt.OP_BINARY, b"echo ws-$((6*7)); stty size\n", mask=b"wxyz"))
            out += read_until(sock, b"30 100", timeout=4.0)
            if b"30 100" in out:
                break
        self.assertIn(b"ws-42", out)
        self.assertIn(b"30 100", out)
        status, _, body = self.http("GET", f"/{self.token}/term-list")
        self.assertEqual([s["title"] for s in json.loads(body)["sessions"]], ["w"])
        sock.close()                                        # the page goes: the terminal ends
        deadline, sessions = time.monotonic() + 10, None
        while time.monotonic() < deadline:
            sessions = json.loads(self.http("GET", f"/{self.token}/term-list")[2])["sessions"]
            if not sessions:
                break
            time.sleep(0.2)
        self.assertEqual(sessions, [])


if __name__ == "__main__":
    unittest.main()
