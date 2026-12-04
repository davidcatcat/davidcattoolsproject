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
        os.environ["LLMTOOL_TERM_LEAK_CHECK"] = "1"
        self.addCleanup(os.environ.pop, "LLMTOOL_TERM_LEAK_CHECK", None)
        env = term.clean_env()
        self.assertNotIn("LLMTOOL_TERM_LEAK_CHECK", env)
        self.assertEqual(env["TERM"], "xterm-256color")
        self.assertTrue(set(env) <= {"HOME", "USER", "LOGNAME", "SHELL", "PATH", "LANG", "TERM",
                                     "COLORTERM", "TERM_PROGRAM", "TMPDIR"})


PRELUDE = """
import os, signal, sys, time
D = sys.argv[1]
def note(name):
    tmp = os.path.join(D, name + ".tmp")
    with open(tmp, "w") as handle:
        handle.write(str(os.getpid()))
    os.rename(tmp, os.path.join(D, name))
START = time.monotonic()
def sleep():
    # Ends by itself when the test's directory is removed (the test's cleanup does
    # that), or after two minutes at the latest: no test needs to signal a process
    # it cannot prove is its own.
    while os.path.isdir(D) and time.monotonic() - START < 120:
        time.sleep(0.1)
    os._exit(0)
"""


def pid_exists(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class RealProcessTests(unittest.TestCase):
    """Ending a terminal with real processes (#3447 fix A).

    Needs from the environment: the ability to open a pseudo-terminal
    (os.forkpty), a writable temporary directory (the default one, made with
    tempfile.mkdtemp; its path is passed to the children and used as their HOME),
    and the running interpreter (sys.executable, started with -I). Nothing is read
    from the real HOME or the caller's environment, so the tests pass under the
    completion step's environment (isolated mode, temporary HOME).

    A failing test leaves nothing behind without any signal to a bare PID (a PID
    can be reused once its process is reaped): each session is closed through the
    host, which signals only what it can prove is its own, and then the test
    directory is removed. Every process the tests start polls that directory and
    ends by itself when it is gone (or after two minutes), so a process that was
    never recorded, such as one that began its own session, ends too."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="ltp")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.sessions: list = []
        self.host = term.Host()
        self.addCleanup(self.cleanup)
        patch = mock.patch.object(term, "KILL_DELAY", 0.3)
        patch.start()
        self.addCleanup(patch.stop)

    def cleanup(self):
        """Whatever the test left running is ended here, so a failing test leaves nothing."""
        for session in self.sessions:
            try:
                session.close()
                session._finish()
            except Exception:
                pass
        shutil.rmtree(self.dir, True)        # every test process sees this and ends itself

    def spawn(self, code: str):
        env = {"PATH": "/usr/bin:/bin", "HOME": self.dir}
        session = self.host.new("p", 80, 24, argv=[sys.executable, "-I", "-c", PRELUDE + code, self.dir],
                                env=env, cwd=self.dir)
        self.sessions.append(session)
        return session

    def noted(self, name: str, timeout: float = 15.0) -> int:
        path, end = os.path.join(self.dir, name), time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                with open(path) as handle:
                    return int(handle.read())
            except (OSError, ValueError):
                time.sleep(0.05)
        self.fail(f"{name} never started")

    def wait_gone(self, pid: int, timeout: float = 15.0) -> bool:
        end = time.monotonic() + timeout
        while pid_exists(pid) and time.monotonic() < end:
            time.sleep(0.05)
        return not pid_exists(pid)

    def test_close_returns_at_once_and_a_shell_that_ignores_hangup_is_killed(self):
        session = self.spawn("signal.signal(signal.SIGHUP, signal.SIG_IGN)\nnote('shell')\nsleep()\n")
        shell = self.noted("shell")
        started = time.monotonic()
        self.host.close(session.id)
        self.assertLess(time.monotonic() - started, 1.0)       # never waits for the shell
        self.assertTrue(pid_exists(shell))                      # SIGHUP alone did not end it
        self.assertTrue(self.wait_gone(shell))                  # the later SIGKILL did
        deadline = time.monotonic() + 10
        while not session.reaped and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(session.reaped)

    def test_no_signal_is_sent_once_the_shell_is_reaped(self):
        session = self.spawn("note('shell')\nsys.exit(0)\n")
        self.noted("shell")
        deadline = time.monotonic() + 10
        while session.alive and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(session.alive)
        self.host.close(session.id)
        session._finish()
        self.assertTrue(session.reaped)
        with mock.patch.object(os, "killpg") as killpg, mock.patch.object(os, "kill") as kill:
            session.close()
            session._finish()
            self.assertEqual((killpg.call_count, kill.call_count), (0, 0))

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux adoption")
    def test_linux_children_in_another_group_or_session_are_gone_after_close(self):
        if not term.enable_adoption():
            self.skipTest("this kernel refuses PR_SET_CHILD_SUBREAPER")
        self.addCleanup(term.enable_adoption, False)
        stranger = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(300)"],
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, cwd=self.dir,
                                    env={"HOME": self.dir, "PATH": "/usr/bin:/bin"})
        self.addCleanup(stranger.wait)
        self.addCleanup(stranger.kill)
        session = self.spawn(
            "if os.fork() == 0:\n"                              # moved to another process group
            "    os.setpgid(0, 0)\n"
            "    note('moved')\n"
            "    sleep()\n"
            "if os.fork() == 0:\n"                              # will begin its own session, then lose its parent
            "    if os.fork() == 0:\n"
            "        os.setsid()\n"
            "        note('orphan')\n"
            "        sleep()\n"
            "    while os.path.isdir(D) and not os.path.exists(os.path.join(D, 'orphan')):\n"
            "        time.sleep(0.05)\n"
            "    os._exit(0)\n"
            "note('shell')\n"
            "sleep()\n")
        shell, moved, orphan = self.noted("shell"), self.noted("moved"), self.noted("orphan")
        end = time.monotonic() + 10                              # the orphan is now this process's own child
        while (term._proc_stat(orphan) or (None,))[0] != os.getpid() and time.monotonic() < end:
            time.sleep(0.05)
        self.assertEqual(term._proc_stat(orphan)[0], os.getpid())
        self.assertNotEqual(term._proc_stat(orphan)[2], shell)   # its own session
        self.assertNotEqual(term._proc_stat(moved)[1], shell)    # its own group
        self.host.close(session.id)
        for pid in (shell, moved, orphan):
            self.assertTrue(self.wait_gone(pid), f"{pid} is still running")
        self.assertIsNone(stranger.poll())                       # nothing of another origin was touched

    @unittest.skipUnless(sys.platform == "darwin" and term.list_pids() is not None,
                         "needs macOS libproc")
    def test_macos_session_members_are_gone_and_a_new_session_is_left_alone(self):
        session = self.spawn(
            "if os.fork() == 0:\n"                              # another group, same session
            "    os.setpgid(0, 0)\n"
            "    note('group')\n"
            "    sleep()\n"
            "if os.fork() == 0:\n"                              # its own session: outside the guarantee
            "    os.setsid()\n"
            "    def caught(number, frame):\n"
            "        with open(os.path.join(D, 'signalled'), 'a') as handle:\n"
            "            handle.write(str(number))\n"
            "    for number in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT, signal.SIGQUIT):\n"
            "        signal.signal(number, caught)\n"
            "    note('session')\n"
            "    sleep()\n"
            "note('shell')\n"
            "sleep()\n")
        shell, group, other = self.noted("shell"), self.noted("group"), self.noted("session")
        self.assertEqual(os.getsid(group), shell)
        self.assertNotEqual(os.getsid(other), shell)
        with mock.patch.object(term, "KILL_DELAY", 600.0):
            self.host.close(session.id)                          # the timer is far away
        started = time.monotonic()
        session._finish()                                        # ...so finish runs here, timed
        self.assertLess(time.monotonic() - started, term.SWEEP_LIMIT - 0.5)   # it did not wait for `other`
        for pid in (shell, group):
            self.assertTrue(self.wait_gone(pid), f"{pid} is still running")
        self.assertTrue(pid_exists(other))                       # never killed
        time.sleep(0.5)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "signalled")))   # never signalled


class _FakeQueue:
    """A kqueue stand-in: each control() call returns the next prepared event list."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.closed = False

    def control(self, changes, count, timeout):
        return self.answers.pop(0) if self.answers else []

    def close(self):
        self.closed = True


class SignalTargetTests(unittest.TestCase):
    """The checks around a signal sent to a process that is not the host's child.

    Needs from the environment: nothing (no terminal, HOME or temporary
    directory); the kernel calls are replaced, so these run on every platform."""

    def watch(self, answers):
        queue = _FakeQueue(answers)
        fake = mock.Mock(kqueue=mock.Mock(return_value=queue), kevent=mock.Mock(return_value=object()),
                         KQ_FILTER_PROC=-5, KQ_EV_ADD=1, KQ_NOTE_EXIT=0x80000000)
        patch = mock.patch.object(term, "select", fake)
        patch.start()
        self.addCleanup(patch.stop)
        return queue

    def signal(self, getsid):
        with mock.patch.object(os, "getsid", return_value=getsid), \
                mock.patch.object(os, "kill") as kill:
            sent = term._signal_member(4242, signal.SIGKILL, 77)
        return sent, kill

    def test_a_signal_is_sent_when_the_watch_is_quiet_and_the_session_matches(self):
        queue = self.watch([[], []])
        sent, kill = self.signal(77)
        self.assertTrue(sent)
        kill.assert_called_once_with(4242, signal.SIGKILL)
        self.assertTrue(queue.closed)

    def test_nothing_is_sent_when_the_process_had_already_ended(self):
        queue = self.watch([[object()]])
        sent, kill = self.signal(77)
        self.assertFalse(sent)
        self.assertEqual(kill.call_count, 0)
        self.assertTrue(queue.closed)

    def test_nothing_is_sent_when_it_is_in_another_session(self):
        self.watch([[], []])
        sent, kill = self.signal(78)
        self.assertFalse(sent)
        self.assertEqual(kill.call_count, 0)

    def test_nothing_is_sent_when_it_ended_while_the_session_was_checked(self):
        self.watch([[], [object()]])
        sent, kill = self.signal(77)
        self.assertFalse(sent)
        self.assertEqual(kill.call_count, 0)

    def test_nothing_is_sent_when_the_session_cannot_be_read(self):
        self.watch([[], []])
        with mock.patch.object(os, "getsid", side_effect=ProcessLookupError), \
                mock.patch.object(os, "kill") as kill:
            self.assertFalse(term._signal_member(4242, signal.SIGKILL, 77))
        self.assertEqual(kill.call_count, 0)

    def test_the_session_scan_stops_at_its_deadline(self):
        with mock.patch.object(term, "list_pids", return_value=list(range(100, 1100))), \
                mock.patch.object(os, "getsid", return_value=77) as getsid:
            self.assertEqual(term._session_members(77, 5, time.monotonic() - 1.0), [])
            self.assertEqual(getsid.call_count, 0)
            seen = {"n": 0}

            def slow(pid):
                seen["n"] += 1
                return 77

            getsid.side_effect = slow
            ticks = iter([0.0] * 3 + [10.0] * 5000)
            with mock.patch.object(term.time, "monotonic", lambda: next(ticks)):
                found = term._session_members(77, 5, 5.0)
        self.assertEqual(len(found), 3)                  # stopped part-way, not after the whole list

    def test_the_sweep_keeps_going_while_a_session_process_waits_to_be_adopted(self):
        scans = [([], [901]), ([], [901]), ([902], []), ([], [])]
        killed, reaped = [], []
        with mock.patch.object(term, "_session_procs", side_effect=scans) as scan, \
                mock.patch.object(term, "_kill_adopted", side_effect=killed.append), \
                mock.patch.object(term, "_reap_child", side_effect=lambda pid, d: reaped.append(pid)):
            session = term.Session.__new__(term.Session)
            session.id, session.pid = "abc", 1
            session._sweep_adopted(time.monotonic() + 5.0)
        self.assertEqual(scan.call_count, 4)
        self.assertEqual((killed, reaped), ([902], [902]))

    def test_the_sweep_ends_at_its_deadline_when_a_process_never_arrives(self):
        with mock.patch.object(term, "_session_procs", return_value=([], [901])):
            session = term.Session.__new__(term.Session)
            session.id, session.pid = "abc", 1
            started = time.monotonic()
            session._sweep_adopted(started + 0.2)
        self.assertLess(time.monotonic() - started, 1.0)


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
