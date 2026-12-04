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
import shutil
import signal
import socket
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

    @staticmethod
    def buffered(session) -> bytes:
        """The session's early output, read under its lock: never between the send and the clear in attach."""
        with session.lock:
            return bytes(session.buffer)

    def test_early_output_reaches_the_page_and_the_session_ends_with_it(self):
        session = self.new("t")
        session.write(b"echo early-$((1+1))\n")
        deadline = time.monotonic() + 5
        while b"early-2" not in self.buffered(session) and time.monotonic() < deadline:
            time.sleep(0.05)
        page, thread = self.attach(session, self.host)
        self.assertIn(b"early-2", read_until(page, b"early-2"))
        self.assertEqual(self.buffered(session), b"")       # nothing kept after the first attach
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

    def test_an_upgrade_without_the_connection_header_is_refused(self):
        session = json.loads(self.http("POST", f"/{self.token}/term-new", {"title": "c"})[2])["session"]
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        self.addCleanup(sock.close)
        key = base64.b64encode(os.urandom(16)).decode()
        sock.sendall((f"GET /{self.token}/term-ws?id={session['id']}&cols=80&rows=24 HTTP/1.1\r\n"
                      f"Host: 127.0.0.1:{self.port}\r\nUpgrade: websocket\r\n"
                      f"Sec-WebSocket-Key: {key}\r\n"
                      f"Sec-WebSocket-Version: 13\r\nOrigin: {self.origin}\r\n\r\n").encode())
        self.assertIn(b" 403 ", read_until(sock, b"\r\n").split(b"\r\n")[0])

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


def gone(pid: int, timeout: float = 10.0) -> bool:
    """True when no running process has this id any more (a dead, uncollected one counts as gone)."""
    end = time.monotonic() + timeout
    while True:
        try:
            os.kill(pid, 0)                 # a probe: signal 0 is never delivered
        except ProcessLookupError:
            return True
        except PermissionError:
            return True
        try:
            with open(f"/proc/{pid}/stat") as handle:
                if handle.read().rsplit(")", 1)[1].split()[0] == "Z":
                    return True
        except (OSError, IndexError):
            pass
        if time.monotonic() >= end:
            return False
        time.sleep(0.1)


class SessionEndTests(unittest.TestCase):
    """How a terminal ends (#3447): by a hang-up, as a real terminal does. The
    host signals nothing but its own shell, so no test here needs a process to
    be found by number; the programs started here end by themselves."""

    BOUND = 4.0     # added to the module's own waits

    def setUp(self):
        self.host = term.Host()
        self.addCleanup(self.cleanup)

    def cleanup(self):
        for info in self.host.list():
            try:
                self.host.close(info["id"])
            except KeyError:
                pass

    def new(self, argv=None):
        return self.host.new(None, 80, 24, argv=argv or [SH],
                             env={"PATH": "/usr/bin:/bin", "PS1": "$ "}, cwd="/")

    def attach(self, session):
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        threading.Thread(target=term._attached, args=(session, b, self.host), daemon=True).start()
        return a

    def number(self, session, name: str, timeout: float = 15.0) -> int:
        """The number a program printed as name=<digits>; the typed line itself has no digits there."""
        pattern, end = re.compile(name.encode() + rb"=(\d+)\r?\n"), time.monotonic() + timeout
        while time.monotonic() < end:
            with session.lock:
                found = pattern.search(bytes(session.buffer))
            if found:
                return int(found.group(1))
            time.sleep(0.05)
        self.fail(f"{name} was not printed")

    def ended(self, session, timeout: float) -> bool:
        end = time.monotonic() + timeout
        while session.alive and time.monotonic() < end:
            time.sleep(0.05)
        return not session.alive

    def close_at_once(self, session):
        start = time.monotonic()
        session.close()
        self.assertLess(time.monotonic() - start, 1.0)      # the caller never waits for the end

    def test_close_hangs_up_the_shell_and_the_program_in_the_foreground(self):
        session = self.new()
        session.write(b"sh -c 'echo fg=$$; exec sleep 60'\n")
        program = self.number(session, "fg")
        self.assertFalse(gone(program, 0))
        self.close_at_once(session)
        self.assertTrue(self.ended(session, term.HANGUP_WAIT + term.KILL_WAIT + self.BOUND))
        self.assertTrue(gone(session.pid))
        self.assertTrue(gone(program))

    def test_the_hang_up_also_ends_programs_when_the_host_itself_ignores_hang_ups(self):
        # The running host ignores the hang-up signal (serve). A shell must not
        # inherit that, or no program in a terminal would ever be told to end.
        before = signal.signal(signal.SIGHUP, signal.SIG_IGN)
        self.addCleanup(signal.signal, signal.SIGHUP, before)
        session = self.new()
        session.write(b"sh -c 'echo fg=$$; exec sleep 60'\n")
        program = self.number(session, "fg")
        self.close_at_once(session)
        self.assertTrue(self.ended(session, term.HANGUP_WAIT + term.KILL_WAIT + self.BOUND))
        self.assertTrue(gone(program))

    @unittest.skipUnless(shutil.which("bash"), "needs bash")
    def test_background_jobs_end_when_the_shell_passes_the_hang_up_on(self):
        session = self.new([shutil.which("bash"), "--noprofile", "--norc", "-i"])
        session.write(b"sleep 60 &\n")
        session.write(b"echo bg=$!\n")
        job = self.number(session, "bg")
        time.sleep(0.5)                                     # the shell is back at its prompt
        self.assertFalse(gone(job, 0))
        self.close_at_once(session)
        self.assertTrue(self.ended(session, term.HANGUP_WAIT + term.KILL_WAIT + self.BOUND))
        self.assertTrue(gone(job))

    def test_a_program_told_to_ignore_hang_ups_may_stay_and_does_not_hold_the_close(self):
        # The stated limit, the same as in the system Terminal. The program
        # ends by itself after 20 seconds; nothing here signals it.
        session = self.new()
        session.write(b"sh -c 'trap \"\" HUP; echo ig=$$; exec sleep 20'\n")
        program = self.number(session, "ig")
        self.close_at_once(session)
        self.assertTrue(self.ended(session, term.HANGUP_WAIT + term.KILL_WAIT + self.BOUND))
        self.assertTrue(gone(session.pid))
        time.sleep(0.5)
        self.assertFalse(gone(program, 0))

    def test_a_shell_that_stays_is_killed_within_the_bound(self):
        with mock.patch.object(term, "HANGUP_WAIT", 0.5):
            session = self.new([SH, "-c", "trap '' HUP; echo up=$$; while :; do sleep 1; done"])
            self.assertEqual(self.number(session, "up"), session.pid)
            self.close_at_once(session)
            self.assertTrue(self.ended(session, 0.5 + term.KILL_WAIT + self.BOUND))
        self.assertEqual(session.exit_code, -signal.SIGKILL)
        self.assertTrue(gone(session.pid))

    def test_close_twice_and_use_after_the_end_are_harmless(self):
        session = self.new()
        session.write(b"exit 3\n")
        self.assertTrue(self.ended(session, 10))
        self.assertEqual(session.exit_code, 3)
        session.close()
        session.close()
        session.write(b"echo nobody-reads-this\n")
        session.resize(100, 30)
        other = self.new()
        other.close()
        other.close()
        self.assertTrue(self.ended(other, term.HANGUP_WAIT + term.KILL_WAIT + self.BOUND))

    def test_a_page_that_stopped_reading_does_not_hold_the_close(self):
        session = self.new()
        page = self.attach(session)
        page.sendall(term.frame(b"d", b"yes xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx\n"))
        time.sleep(2)                                       # the page reads nothing: the pump is held
        self.host.close(session.id)
        self.assertTrue(self.ended(session, 2 * term.HANGUP_WAIT + term.KILL_WAIT + self.BOUND))
        self.assertTrue(gone(session.pid))


class TerminalEnvironmentTests(unittest.TestCase):
    def test_the_temporary_directory_is_never_the_launchers(self):
        poison = short_tmp(self)
        with mock.patch.dict(os.environ, {"TMPDIR": poison, "TEMP": poison, "TMP": poison}):
            env = term.clean_env()
        self.assertNotIn(poison, env.values())
        if sys.platform != "darwin":
            self.assertNotIn("TMPDIR", env)                 # the system default, as in a fresh login
        elif "TMPDIR" in env:
            st = os.stat(env["TMPDIR"])
            self.assertEqual((st.st_uid, st.st_mode & 0o077), (os.getuid(), 0))


if __name__ == "__main__":
    unittest.main()
