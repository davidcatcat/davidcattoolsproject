"""Tests for the GUI Terminal page (#3416): terminal host, WebSocket and routes.

Run: python3 -B -m unittest discover -s scripts -p 'test_llmtool_term.py'
"""
from __future__ import annotations

import base64
import http.client
import io
import json
import os
import re
import shlex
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

HELPER = """\
import os, signal, sys, time
mode, pidfile = sys.argv[1], sys.argv[2]
if mode in ("pgroup", "pgroup-nohup"):
    os.setpgid(0, 0)
elif mode == "session":
    os.setsid()
if mode == "pgroup-nohup":
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
with open(pidfile, "w") as fh:
    fh.write(f"{os.getpid()} {os.getppid()}")
    fh.flush()
while True:
    time.sleep(1)
"""


def wait_for_pid(path, timeout: float = 10.0) -> tuple[int, int]:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            with open(path) as fh:
                parts = fh.read().split()
            if len(parts) == 2:
                return int(parts[0]), int(parts[1])
        except (OSError, ValueError):
            pass
        time.sleep(0.05)
    raise AssertionError(f"no pid in {path}")


def wait_gone(pid: int, timeout: float = 10.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            os.kill(pid, 0)
        except OSError:
            return True
        time.sleep(0.05)
    return False


def kill_quietly(pid: int) -> None:
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass


def env_value(environment: str, name: str) -> str:
    for entry in re.split(r"[\0\s]+", environment):
        if entry.startswith(name + "="):
            return entry[len(name) + 1:]
    return ""


def process_env(pid: int) -> str:
    try:
        with open(f"/proc/{pid}/environ", "rb") as fh:
            return fh.read().decode("utf-8", "replace")
    except OSError:
        pass
    try:
        output = subprocess.run(["ps", "eww", "-p", str(pid), "-o", "command="],
                                capture_output=True, text=True, errors="replace", timeout=5.0)
    except (OSError, subprocess.SubprocessError):
        return ""
    return output.stdout


def host_pids(state: str) -> list[int]:
    pattern = re.escape(f"llmtool_term.py serve --state-dir {state}") + "$"
    try:
        output = subprocess.run(["pgrep", "-f", pattern],
                                capture_output=True, text=True, timeout=5.0)
    except (OSError, subprocess.SubprocessError):
        return []
    return [int(value) for value in output.stdout.split() if value.isdigit()]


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
        self.dir = short_tmp(self)
        self.helper = os.path.join(self.dir, "helper.py")
        with open(self.helper, "w") as fh:
            fh.write(HELPER)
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

    def start_from_terminal(self, session, mode="pgroup", orphan=False, unmarked=False,
                            orphan_delay=0.0):
        pidfile = os.path.join(self.dir, f"pid-{time.time_ns()}")
        command = (f"{shlex.quote(sys.executable)} {shlex.quote(self.helper)} "
                   f"{mode} {shlex.quote(pidfile)}")
        if unmarked:
            command = f"env -u {term.TERM_MARKER} {command}"
        if orphan:
            tail = command + " &"
            if orphan_delay:
                tail += f" sleep {orphan_delay:g}"
            command = f"{shlex.quote(SH)} -c {shlex.quote(tail)}"
        else:
            command += " &"
        session.write((command + "\n").encode())
        return wait_for_pid(pidfile)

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

    @unittest.skipUnless(hasattr(os, "getpgid") and hasattr(os, "getsid"),
                         "needs POSIX process groups")
    def test_close_ends_a_process_in_another_process_group(self):
        session = self.new()
        pid, _ = self.start_from_terminal(session, "pgroup")
        self.addCleanup(kill_quietly, pid)
        self.assertNotEqual(os.getpgid(pid), session.pid)
        self.host.close(session.id)
        self.assertTrue(wait_gone(pid), "a process in another group survived the close")

    @unittest.skipUnless(hasattr(os, "getpgid") and hasattr(os, "getsid"),
                         "needs POSIX process groups")
    def test_close_ends_a_process_that_dropped_the_marker(self):
        session = self.new()
        pid, _ = self.start_from_terminal(session, "pgroup", unmarked=True)
        self.addCleanup(kill_quietly, pid)
        self.assertNotEqual(os.getpgid(pid), session.pid)
        self.host.close(session.id)
        self.assertTrue(wait_gone(pid), "a process that dropped the marker survived the close")

    @unittest.skipUnless(hasattr(os, "getpgid") and hasattr(os, "getsid"),
                         "needs POSIX sessions")
    def test_close_ends_an_orphaned_process_in_its_own_session(self):
        session = self.new()
        pid, parent = self.start_from_terminal(session, "session", orphan=True)
        self.addCleanup(kill_quietly, pid)
        self.assertNotEqual(os.getsid(pid), os.getsid(session.pid))
        self.assertTrue(wait_gone(parent, timeout=5.0), "the parent did not end before the close")
        self.host.close(session.id)
        self.assertTrue(wait_gone(pid), "an orphaned session process survived the close")

    @unittest.skipUnless(hasattr(os, "getpgid") and hasattr(os, "getsid"),
                         "needs POSIX sessions")
    def test_close_ends_a_quick_unmarked_orphan_in_its_own_session(self):
        session = self.new()
        pid, parent = self.start_from_terminal(session, "session", orphan=True,
                                               unmarked=True)
        self.addCleanup(kill_quietly, pid)
        self.assertNotEqual(os.getsid(pid), os.getsid(session.pid))
        self.assertTrue(wait_gone(parent, timeout=8.0), "the parent did not end before the close")
        # The process drops the marker and loses its parent between tracker
        # samples, so neither the marker nor parentage can find it at close.
        # Forget any identity the sampler happened to record, leaving only the
        # pty it still holds as the link to the terminal.
        with session.identity_lock:
            session.identities.pop(pid, None)
            session.pids.discard(pid)
        self.host.close(session.id)
        self.assertTrue(wait_gone(pid), "a quick unmarked orphan in its own session survived the close")

    @unittest.skipUnless(hasattr(os, "getpgid") and hasattr(os, "getsid"),
                         "needs POSIX process groups")
    def test_later_kill_step_never_signals_a_reused_pid(self):
        session = self.new()
        pid, _ = self.start_from_terminal(session, "pgroup-nohup")
        self.addCleanup(kill_quietly, pid)
        session._signal(signal.SIGHUP)              # first ending step; this process ignores HUP
        self.assertFalse(wait_gone(pid, timeout=0.3), "the process died on the first step")
        unrelated = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(unrelated.wait, 5)
        self.addCleanup(kill_quietly, unrelated.pid)
        session.pids.add(unrelated.pid)             # as if its pid had been reused
        session._kill()                             # later ending step
        self.assertTrue(wait_gone(pid), "the terminal process survived the later step")
        time.sleep(0.2)
        self.assertIsNone(unrelated.poll(), "an unrelated process was signalled")

    def test_a_pid_reused_between_ending_steps_is_never_signalled(self):
        session = self.new()
        session.identities = {100001: "start-old"}
        session.pids = {100001}
        first = {100001: (1, "start-old", b"LLMTOOL_TERM_SESSION=" + session.marker.encode())}
        later = {100001: (1, "start-new", b"OTHER=1")}
        sent = []

        def record(pid, sig):
            sent.append((pid, sig))

        with mock.patch.object(term, "_process_table", return_value=first), \
                mock.patch.object(term, "_start_time", return_value="start-old"), \
                mock.patch.object(term, "_process_state", side_effect=["running", "stopped"]), \
                mock.patch.object(term.os, "kill", side_effect=record), \
                mock.patch.object(term.os, "pidfd_open", None, create=True):
            session._signal(signal.SIGHUP)              # first ending step
        self.assertEqual(sent, [(100001, signal.SIGSTOP), (100001, signal.SIGHUP),
                                (100001, signal.SIGCONT)])
        sent.clear()
        with mock.patch.object(term, "_process_table", return_value=later), \
                mock.patch.object(term, "_start_time", return_value="start-new"), \
                mock.patch.object(term.os, "kill", side_effect=record), \
                mock.patch.object(term.os, "pidfd_open", None, create=True):
            session._kill()                             # later ending step
        self.assertEqual(sent, [], "a reused pid was signalled")

    def test_a_pid_reused_at_the_signal_step_is_never_signalled(self):
        session = self.new()
        session.identities = {100002: "start-old"}
        session.pids = {100002}
        table = {100002: (1, "start-old", b"OTHER=1")}
        sent = []

        def record(pid, sig):
            sent.append((pid, sig))

        with mock.patch.object(term, "_process_table", return_value=table), \
                mock.patch.object(term, "_start_time", side_effect=["start-old", "start-new"]), \
                mock.patch.object(term, "_process_state", side_effect=["running", "stopped"]), \
                mock.patch.object(term.os, "kill", side_effect=record), \
                mock.patch.object(term.os, "pidfd_open", None, create=True):
            session._signal(signal.SIGHUP)
        self.assertEqual(sent, [(100002, signal.SIGSTOP), (100002, signal.SIGCONT)],
                         "a pid reused after the last identity read was signalled")
        self.assertEqual([sig for _, sig in sent if sig in (signal.SIGHUP, signal.SIGKILL)], [],
                         "a reused pid received an ending signal")

    def test_the_process_is_frozen_while_it_is_signalled(self):
        session = self.new()
        session.identities = {100004: "start-old"}
        session.pids = {100004}
        table = {100004: (1, "start-old", b"OTHER=1")}
        sent = []

        def record(pid, sig):
            sent.append((pid, sig))

        with mock.patch.object(term, "_process_table", return_value=table), \
                mock.patch.object(term, "_start_time", side_effect=["start-old", "start-old"]), \
                mock.patch.object(term, "_process_state", side_effect=["running", "stopped"]), \
                mock.patch.object(term.os, "kill", side_effect=record), \
                mock.patch.object(term.os, "pidfd_open", None, create=True):
            session._signal(signal.SIGHUP)
        self.assertEqual(sent, [(100004, signal.SIGSTOP), (100004, signal.SIGHUP),
                                (100004, signal.SIGCONT)],
                         "the process was not frozen across the identity check and signal")

    def test_clean_env_passes_nothing_from_the_caller(self):
        launcher = short_tmp(self)
        old_tmp = os.environ.get("TMPDIR")
        os.environ["TMPDIR"] = launcher

        def restore_tmp():
            if old_tmp is None:
                os.environ.pop("TMPDIR", None)
            else:
                os.environ["TMPDIR"] = old_tmp
        self.addCleanup(restore_tmp)
        os.environ["LLMTOOL_TERM_LEAK_CHECK"] = "1"
        self.addCleanup(os.environ.pop, "LLMTOOL_TERM_LEAK_CHECK", None)
        env = term.clean_env(self.dir)
        self.assertNotIn("LLMTOOL_TERM_LEAK_CHECK", env)
        self.assertNotIn(launcher, env.values())
        self.assertEqual(env["TMPDIR"], self.dir)
        self.assertTrue(os.path.isdir(env["TMPDIR"]))
        self.assertEqual(env["TERM"], "xterm-256color")
        self.assertTrue(set(env) <= {"HOME", "USER", "LOGNAME", "SHELL", "PATH", "LANG", "TERM",
                                     "COLORTERM", "TERM_PROGRAM", "TMPDIR"})


class PrivateTempTests(unittest.TestCase):
    def stop_host(self, state: str) -> None:
        try:
            for info in term.request({"op": "list"}, state)["sessions"]:
                term.request({"op": "close", "id": info["id"]}, state)
        except (OSError, EOFError, ValueError):
            pass
        for pid in host_pids(state):
            kill_quietly(pid)

    @unittest.skipUnless(os.name == "posix", "needs a POSIX pty")
    def test_launcher_tmpdir_is_absent_from_a_running_host_and_shell(self):
        state = short_tmp(self)
        launcher = short_tmp(self)
        old_tmp = os.environ.get("TMPDIR")
        os.environ["TMPDIR"] = launcher

        def restore_tmp():
            if old_tmp is None:
                os.environ.pop("TMPDIR", None)
            else:
                os.environ["TMPDIR"] = old_tmp
        self.addCleanup(restore_tmp)
        term.ensure_host(state)
        self.addCleanup(self.stop_host, state)
        pids = host_pids(state)
        self.assertTrue(pids, "the terminal host process was not found")
        host_env = "\n".join(process_env(pid) for pid in pids)
        self.assertTrue(host_env, "the host environment is not visible on this platform")
        self.assertNotIn(launcher, host_env)
        host_tmp = env_value(host_env, "TMPDIR")
        self.assertTrue(host_tmp, "the host has no TMPDIR")
        self.assertNotEqual(host_tmp, launcher)
        self.assertTrue(os.path.isdir(host_tmp), "the host TMPDIR is not usable")
        self.assertFalse(os.stat(host_tmp).st_mode & 0o077, "the host TMPDIR is not private")

        session_id = term.request({"op": "new", "title": "env"}, state)["session"]["id"]
        sock = term.connect(state)
        self.addCleanup(sock.close)
        sock.sendall(json.dumps({"op": "attach", "id": session_id, "cols": 80,
                                 "rows": 24}).encode() + b"\n")
        self.assertTrue(json.loads(term.read_line(sock)).get("ok"))
        sock.sendall(term.frame(b"d", b'printf "TMPDIR=<%s>\\n" "$TMPDIR"; '
                                      b'[ -d "$TMPDIR" ] && echo tmp-ok-$((6*7))\n'))
        out = read_until(sock, b"tmp-ok-42", timeout=10.0)
        self.assertIn(b"tmp-ok-42", out)
        self.assertNotIn(launcher.encode(), out)
        found = re.findall(rb"TMPDIR=<([^>\r\n]*)>", out)
        self.assertTrue(found, out)
        shell_tmp = found[-1].decode()
        self.assertNotEqual(shell_tmp, launcher)
        self.assertTrue(os.path.isdir(shell_tmp), "the shell TMPDIR is not usable")
        self.assertFalse(os.stat(shell_tmp).st_mode & 0o077, "the shell TMPDIR is not private")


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
