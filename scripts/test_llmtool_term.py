"""Tests for the GUI Terminal page (#3416): terminal host, WebSocket and routes.

Run: python3 -B -m unittest discover -s scripts -p 'test_llmtool_term.py'
"""
from __future__ import annotations

import base64
import errno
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

    def wait_buffered(self, session, text: bytes) -> None:
        deadline = time.monotonic() + 5
        while text not in self.buffered(session) and time.monotonic() < deadline:
            time.sleep(0.05)

    def wait_for(self, condition, what: str, timeout: float = 30.0) -> None:
        """Wait on an observable condition with a bounded deadline; a miss names what was missing."""
        end = time.monotonic() + timeout
        while not condition():
            if time.monotonic() >= end:
                self.fail(f"not observed within {timeout}s: {what}")
            time.sleep(0.05)

    def wait_page_gone(self, thread, session) -> None:
        self.wait_for(lambda: not thread.is_alive(), "the attached page's handler ended")
        self.wait_for(lambda: session.detached_at is not None, "the session marked detached")

    def test_early_output_reaches_the_page_and_the_session_outlives_it(self):
        session = self.new("t")
        session.write(b"echo early-$((1+1))\n")
        self.wait_for(lambda: b"early-2" in self.buffered(session), "early output kept for the page")
        page, thread = self.attach(session, self.host)
        early = read_until(page, b"early-2", timeout=30.0)
        self.assertIn(b"early-2", early, "outcome missing: early output did not reach the page")
        self.wait_for(lambda: self.buffered(session) == b"",
                      "nothing kept while a page is attached")
        page.sendall(term.frame(b"d", b"echo hi-$((40+2))\n"))
        self.assertIn(b"hi-42", read_until(page, b"hi-42", timeout=30.0))
        before = time.time()
        page.close()                    # Owner 2026-12-08: the page goes, the terminal stays
        self.wait_page_gone(thread, session)
        self.assertEqual([s["id"] for s in self.host.list()], [session.id],
                         "outcome missing: the session did not outlive the page")
        self.assertTrue(session.alive, "outcome missing: the session ended with the page")
        self.assertGreaterEqual(session.detached_at, before)
        # Output while no page is attached is kept and reaches the page that comes back.
        session.write(b"echo away-$((2+3))\n")
        self.wait_for(lambda: b"away-5" in self.buffered(session), "output kept while detached")
        back, thread = self.attach(session, self.host)
        self.assertIn(b"away-5", read_until(back, b"away-5", timeout=30.0))
        self.wait_for(lambda: session.detached_at is None, "the session marked attached again")
        back.sendall(term.frame(b"d", b"echo back-$((3*3))\n"))
        self.assertIn(b"back-9", read_until(back, b"back-9", timeout=30.0))
        back.close()
        self.wait_page_gone(thread, session)
        self.assertFalse(self.host.reap(now=session.detached_at + term.DETACH_KEEP - 1))
        self.assertEqual([s["id"] for s in self.host.list()], [session.id])
        self.host.reap(now=session.detached_at + term.DETACH_KEEP + 1)
        self.assertEqual(self.host.list(), [])
        self.wait_for(lambda: not session.alive, "the closed session's shell ended")

    def test_kept_output_is_bounded_and_a_returning_page_gets_a_redraw(self):
        self.assertEqual(term.DETACH_KEEP, 3600.0)          # the Owner's 60 minutes
        session = self.new()
        page, thread = self.attach(session, self.host)
        page.sendall(term.frame(b"d", b"stty size\n"))
        read_until(page, b"24 80")
        page.close()
        thread.join(10)
        session.write(b"i=0; while [ $i -lt 6000 ]; do echo kept-$i-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx; "
                      b"i=$((i+1)); done; echo end-$((7*6))\n")
        self.wait_buffered(session, b"end-42")
        self.assertLessEqual(len(self.buffered(session)), term.KEEP_BYTES)
        sizes = []
        real = session.resize
        session.resize = lambda c, r: (sizes.append((c, r)), real(c, r))
        back, thread = self.attach(session, self.host)
        self.assertIn(b"end-42", read_until(back, b"end-42"))
        deadline = time.monotonic() + 5                     # the redraw follows the kept output
        while len(sizes) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(sizes, [(80, 23), (80, 24)])       # one row smaller and back: a redraw

    def test_an_ended_session_without_a_page_is_reaped(self):
        session = self.new()
        page, thread = self.attach(session, self.host)
        page.sendall(term.frame(b"d", b"exit 4\n"))
        read_until(page, b"x\x00\x00\x00\x014")
        deadline = time.monotonic() + 5
        while session.alive and time.monotonic() < deadline:
            time.sleep(0.05)
        self.host.reap()
        self.assertEqual([s["id"] for s in self.host.list()], [session.id])   # a page still shows it
        page.close()
        thread.join(10)
        self.host.reap()
        self.assertEqual(self.host.list(), [])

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

    def test_no_page_frames_another_and_none_can_be_framed(self):
        # #3286: the terminal is a page of its own; it no longer shows the
        # other pages in frames, so no page needs to frame or to be framed.
        _, csp, body = self.http("GET", f"/{self.token}/terminal")
        self.assertNotIn("frame-src", csp)
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertNotIn(b"<iframe", body)
        _, office_csp, _ = self.http("GET", f"/{self.token}/office")
        self.assertIn("frame-ancestors 'none'", office_csp)
        self.assertIn("script-src 'self';", office_csp)
        _, board_csp, _ = self.http("GET", f"/{self.token}/")
        self.assertIn("frame-ancestors 'none'", board_csp)
        self.assertIn("script-src 'self';", board_csp)
        _, json_csp, _ = self.http("GET", f"/{self.token}/board.json")
        self.assertIn("frame-ancestors 'none'", json_csp)

    def test_posts_need_the_page_origin(self):
        for name in ("term-list", "term-close", "term-rename"):
            self.assertEqual(self.http("POST", f"/{self.token}/{name}", {}, origin=False)[0], 403, name)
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
        listed = self.http("POST", f"/{self.token}/term-list", {})
        self.assertEqual(listed[0], 200)
        self.assertEqual([s["title"] for s in json.loads(listed[2])["sessions"]], ["w"])
        sock.close()                    # the page goes; the terminal stays (Owner 2026-12-08)
        time.sleep(1.0)
        sessions = term.request({"op": "list"}, self.state)["sessions"]
        self.assertEqual([s["id"] for s in sessions], [session_id])
        sock, line, _, _ = self.ws(session_id)              # the page comes back
        self.assertEqual(line, b"HTTP/1.1 101 Switching Protocols")
        sock.sendall(bt.encode_frame(bt.OP_BINARY, b"echo again-$((5*5))\n", mask=b"pqrs"))
        self.assertIn(b"again-25", read_until(sock, b"again-25", timeout=5.0))
        # Closing the tab ends the terminal by name; it needs the page's own origin.
        path = f"/{self.token}/term-close"
        self.assertEqual(self.http("POST", path, {"id": session_id}, origin=False)[0], 403)
        self.assertEqual(self.http("POST", path, {"id": session_id}, origin="http://evil.example")[0], 403)
        self.assertEqual(self.http("POST", path, {"id": session_id})[0], 200)
        self.assertEqual(term.request({"op": "list"}, self.state)["sessions"], [])
        self.assertEqual(self.http("POST", path, {"id": session_id})[0], 400)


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

    @unittest.skipUnless(hasattr(signal, "pthread_sigmask"), "needs a signal mask")
    def test_the_shell_starts_with_default_signals_and_an_empty_mask(self):
        # #3664: the host ignores and blocks signals outside the ten the code
        # once reset by name. The shell is started from a thread of its own,
        # as the host's request threads do, with those signals blocked there.
        ignored = (signal.SIGUSR1, signal.SIGALRM)
        blocked = (signal.SIGUSR2, signal.SIGWINCH, signal.SIGHUP)
        for number in ignored:
            self.addCleanup(signal.signal, number, signal.signal(number, signal.SIG_IGN))
        program = (
            "import signal, time\n"
            f"ign = sum(signal.getsignal(n) == signal.SIG_IGN for n in {[int(n) for n in ignored]})\n"
            "mask = signal.pthread_sigmask(signal.SIG_BLOCK, ())\n"
            "print('ign=%d' % ign)\n"
            "print('blk=%d' % len(mask), flush=True)\n"
            "time.sleep(60)\n"
        )
        started = {}

        def start():
            signal.pthread_sigmask(signal.SIG_BLOCK, blocked)
            seen = signal.pthread_sigmask(signal.SIG_BLOCK, ())
            started["blocked_here"] = set(blocked) <= set(seen)
            started["session"] = self.new([sys.executable, "-I", "-c", program])

        thread = threading.Thread(target=start)
        thread.start()
        thread.join(10)
        self.assertTrue(started.get("blocked_here"))          # the host side really blocked them
        self.assertEqual(signal.getsignal(signal.SIGUSR1), signal.SIG_IGN)
        session = started["session"]
        self.assertEqual(self.number(session, "ign"), 0)
        self.assertEqual(self.number(session, "blk"), 0)
        self.close_at_once(session)
        self.assertTrue(self.ended(session, term.HANGUP_WAIT + term.KILL_WAIT + self.BOUND))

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


class LockFileTests(unittest.TestCase):
    def take(self, state, mask=0):
        """_take_lock under the given file-creation mask (default: none at all)."""
        old = os.umask(mask)
        try:
            fd = term._take_lock(state)
        finally:
            os.umask(old)
        if fd is not None:
            self.addCleanup(os.close, fd)
        return fd

    def test_the_lock_file_is_owner_only_under_a_restrictive_mask_and_reopens(self):
        state = short_tmp(self)
        path = os.path.join(state, term.LOCK_NAME)
        old = os.umask(0o777)                               # the mask alone would leave mode 000
        try:
            fd = term._take_lock(state)
        finally:
            os.umask(old)
        self.assertIsNotNone(fd)
        try:
            st = os.stat(path)
            self.assertEqual((st.st_uid, st.st_mode & 0o777), (os.getuid(), 0o600))
        finally:
            os.close(fd)                                    # the first host ends
        again = self.take(state, mask=0o777)                # the next start reopens the file
        self.assertIsNotNone(again)
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)

    def test_an_existing_lock_file_the_owner_cannot_open_is_made_owner_only(self):
        state = short_tmp(self)
        path = os.path.join(state, term.LOCK_NAME)
        with open(path, "w"):
            pass
        os.chmod(path, 0o000)
        self.assertIsNotNone(self.take(state))
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)

    def test_the_lock_file_is_owner_only_whatever_the_mask(self):
        state = short_tmp(self)
        path = os.path.join(state, term.LOCK_NAME)
        self.assertIsNotNone(self.take(state))
        st = os.stat(path)
        self.assertEqual((st.st_uid, st.st_mode & 0o777), (os.getuid(), 0o600))
        self.assertIsNone(self.take(state))                 # a second host is refused

    def test_an_existing_lock_file_open_to_others_is_made_owner_only(self):
        state = short_tmp(self)
        path = os.path.join(state, term.LOCK_NAME)
        with open(path, "w"):
            pass
        os.chmod(path, 0o666)
        self.assertIsNotNone(self.take(state))
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)

    def test_a_failed_mode_correction_is_raised_not_taken_for_another_host(self):
        state = short_tmp(self)
        path = os.path.join(state, term.LOCK_NAME)
        with open(path, "w"):
            pass
        os.chmod(path, 0o666)
        with mock.patch.object(term.os, "fchmod", side_effect=PermissionError("fchmod refused")):
            with self.assertRaises(PermissionError):
                term._take_lock(state)
            with self.assertRaises(PermissionError):
                term.serve(state)                           # serve does not exit as "already running"
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o666)
        self.assertIsNotNone(self.take(state))              # the failed attempts left no lock held

    def test_a_lock_error_other_than_contention_is_raised(self):
        state = short_tmp(self)
        with mock.patch.object(term.fcntl, "flock", side_effect=OSError(errno.ENOLCK, "no locks")):
            with self.assertRaises(OSError) as caught:
                term._take_lock(state)
        self.assertNotIsInstance(caught.exception, BlockingIOError)
        self.assertEqual(caught.exception.errno, errno.ENOLCK)


class VendorHashTests(unittest.TestCase):
    """#3664: every vendored file matches the SHA-256 recorded beside it in
    vendor/README.txt. Checked here only; nothing is checked at run time."""

    VENDOR_DIR = os.path.join(HERE, "llmtool_board_web", "vendor")
    # This project's own notes in the directory, not vendored files.
    NOTES = {"README.txt", "LICENSES.txt"}

    def recorded(self) -> dict:
        with open(os.path.join(self.VENDOR_DIR, "README.txt"), encoding="utf-8") as handle:
            text = handle.read()
        found = re.findall(r"^([0-9a-f]{64})  (\S+)$", text, re.M)
        names = [name for _, name in found]
        self.assertEqual(len(names), len(set(names)), "a file is recorded twice")
        return {name: digest for digest, name in found}

    def test_every_vendored_file_matches_its_recorded_hash(self):
        import hashlib
        recorded = self.recorded()
        present = set()
        for entry in os.scandir(self.VENDOR_DIR):
            if entry.name in self.NOTES:
                continue
            present.add(entry.name)
            self.assertTrue(entry.is_file(follow_symlinks=False), entry.name)
            self.assertIn(entry.name, recorded, f"{entry.name} has no recorded hash")
            with open(entry.path, "rb") as handle:
                digest = hashlib.sha256(handle.read()).hexdigest()
            self.assertEqual(digest, recorded[entry.name], entry.name)
        self.assertEqual(set(recorded), present, "a recorded file is missing")
        self.assertEqual(present, set(board.VENDOR))        # the served names are the checked ones


if __name__ == "__main__":
    unittest.main()
