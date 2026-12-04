"""Terminal page routes of the GUI board server (#3416).

The board server (scripts/llmtool_board.py) serves the page and bridges each
browser WebSocket to a session of the terminal host (scripts/llmtool_term.py).

Access control, on top of the board's loopback-only bind, Host check and
secret page token:

* every terminal route sits under the token path;
* a WebSocket upgrade or a POST must carry an Origin of this same loopback
  page, and ``term-list`` (GET) requires either that same Origin or
  ``Sec-Fetch-Site: same-origin`` (with no foreign Origin), so another web
  site open in the browser cannot reach the terminal (cross-site WebSocket
  hijacking, CSRF);
* the page keeps a strict Content-Security-Policy: scripts only from this server.

WebSocket (RFC 6455) is the small server side the page needs: masked client
frames, fragmentation, ping/pong and close; no extensions.
"""
from __future__ import annotations

import base64
import hashlib
import json
import socket
import struct
import threading

import llmtool_term as term

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
WS_MESSAGE_MAX = 1 << 20
BODY_MAX = 4096

OP_CONT, OP_TEXT, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA


def accept_key(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + WS_GUID).encode("ascii")).digest()).decode("ascii")


def encode_frame(opcode: int, payload: bytes = b"", mask: bytes | None = None) -> bytes:
    """One final frame. The server sends unmasked frames; ``mask`` is for tests."""
    head = bytearray([0x80 | opcode])
    size = len(payload)
    flag = 0x80 if mask else 0
    if size < 126:
        head.append(flag | size)
    elif size < 1 << 16:
        head.append(flag | 126)
        head += struct.pack(">H", size)
    else:
        head.append(flag | 127)
        head += struct.pack(">Q", size)
    if mask:
        head += mask
        payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return bytes(head) + payload


class WebSocket:
    """Server side of one upgraded connection (``rfile``/``wfile`` of the handler)."""

    def __init__(self, rfile, wfile):
        self.rfile = rfile
        self.wfile = wfile
        self.lock = threading.Lock()
        self.closed = False

    def _read(self, size: int) -> bytes:
        data = self.rfile.read(size)
        if data is None or len(data) < size:
            raise EOFError("closed")
        return data

    def _frame(self) -> tuple[bool, int, bytes]:
        b1, b2 = self._read(2)
        fin, opcode = bool(b1 & 0x80), b1 & 0x0F
        if b1 & 0x70:
            raise ValueError("reserved bits")
        if not b2 & 0x80:
            raise ValueError("client frames must be masked")
        size = b2 & 0x7F
        if size == 126:
            size = struct.unpack(">H", self._read(2))[0]
        elif size == 127:
            size = struct.unpack(">Q", self._read(8))[0]
        if size > WS_MESSAGE_MAX:
            raise ValueError("frame too large")
        mask = self._read(4)
        data = self._read(size)
        payload = _unmask(data, mask)
        if opcode >= 0x8 and (not fin or size > 125):
            raise ValueError("bad control frame")
        return fin, opcode, payload

    def recv(self) -> tuple[int, bytes]:
        """(OP_TEXT or OP_BINARY, message), or (OP_CLOSE, b"") when the page closed."""
        message, kind = bytearray(), None
        while True:
            fin, opcode, payload = self._frame()
            if opcode == OP_PING:
                self.send(OP_PONG, payload)
                continue
            if opcode == OP_PONG:
                continue
            if opcode == OP_CLOSE:
                self.close()
                return OP_CLOSE, b""
            if opcode in (OP_TEXT, OP_BINARY):
                if kind is not None:
                    raise ValueError("new message inside a fragmented one")
                kind = opcode
            elif opcode != OP_CONT or kind is None:
                raise ValueError("bad opcode")
            message += payload
            if len(message) > WS_MESSAGE_MAX:
                raise ValueError("message too large")
            if fin:
                return kind, bytes(message)

    def send(self, opcode: int, payload: bytes = b"") -> None:
        with self.lock:
            if self.closed and opcode != OP_CLOSE:
                return
            self.wfile.write(encode_frame(opcode, payload))
            self.wfile.flush()

    def close(self) -> None:
        if not self.closed:
            try:
                self.send(OP_CLOSE, struct.pack(">H", 1000))
            except OSError:
                pass
            self.closed = True


def _unmask(data: bytes, mask: bytes) -> bytes:
    size = len(data)
    key = int.from_bytes((mask * (size // 4 + 1))[:size], "big")
    return (int.from_bytes(data, "big") ^ key).to_bytes(size, "big")


# ---------------------------------------------------------------------------
# Routes, called by the board's request handler after its Host and token checks
# ---------------------------------------------------------------------------

def same_origin(handler) -> bool:
    origin = (handler.headers.get("Origin") or "").strip().lower()
    port = handler.server.server_port
    return origin in (f"http://127.0.0.1:{port}", f"http://localhost:{port}")


def _same_origin_get(handler) -> bool:
    """True for a GET started by this server's own pages.

    Browsers omit ``Origin`` on same-origin GETs, sending ``Sec-Fetch-Site:
    same-origin`` instead (and ``Referrer-Policy: no-referrer`` hides
    ``Referer``). Accept either a matching ``Origin`` or ``Sec-Fetch-Site:
    same-origin`` when ``Origin`` is absent, and reject any conflicting header.
    """
    fetch_site = (handler.headers.get("Sec-Fetch-Site") or "").strip().lower()
    if fetch_site and fetch_site != "same-origin":
        return False
    if handler.headers.get("Origin") is not None:
        return same_origin(handler)
    return fetch_site == "same-origin"


def page_csp(port: int) -> str:
    # xterm.js adds its own <style> elements, so styles may be inline; scripts
    # still come only from this server.
    return ("default-src 'none'; frame-ancestors 'none'; form-action 'none'; "
            "script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "frame-src 'self'; "
            f"connect-src 'self' ws://127.0.0.1:{port} ws://localhost:{port}")


def _json(handler, status: int, value) -> None:
    handler._send_reply(status, json.dumps(value, ensure_ascii=False).encode("utf-8"),
                        "application/json")


def _ask(payload: dict, state_dir: str) -> dict:
    """One host request; once more if the idle host exited just as we asked."""
    try:
        term.ensure_host(state_dir)
        return term.request(payload, state_dir)
    except (OSError, ValueError):
        term.ensure_host(state_dir)
        return term.request(payload, state_dir)


def list_sessions(handler, state_dir: str = term.STATE_DIR) -> None:
    if not _same_origin_get(handler):
        handler._send_reply(403, b"Forbidden\n")
        return
    try:
        answer = _ask({"op": "list"}, state_dir)
    except (OSError, ValueError):
        _json(handler, 503, {"ok": False, "error": "TERMINAL_HOST_UNAVAILABLE"})
        return
    _json(handler, 200, answer)


def post(handler, name: str, state_dir: str = term.STATE_DIR) -> None:
    """term-new, term-rename, term-close: a small JSON body, same-origin only."""
    if not same_origin(handler):
        handler._send_reply(403, b"Forbidden\n")
        return
    try:
        size = int(handler.headers.get("Content-Length") or 0)
    except ValueError:
        size = -1
    if not 0 <= size <= BODY_MAX:
        handler._send_reply(400, b"Bad Request\n")
        return
    try:
        body = json.loads(handler.rfile.read(size) or b"{}")
    except ValueError:
        body = None
    if not isinstance(body, dict):
        handler._send_reply(400, b"Bad Request\n")
        return
    op = {"term-new": "new", "term-rename": "rename", "term-close": "close"}[name]
    payload = {"op": op}
    for key in ("id", "title", "cols", "rows"):
        if key in body:
            payload[key] = body[key]
    try:
        answer = _ask(payload, state_dir)
    except (OSError, ValueError):
        _json(handler, 503, {"ok": False, "error": "TERMINAL_HOST_UNAVAILABLE"})
        return
    _json(handler, 200 if answer.get("ok") else 400, answer)


def websocket(handler, query: dict, state_dir: str = term.STATE_DIR) -> None:
    """Upgrade, attach to the session, and copy bytes both ways until one side ends."""
    headers = handler.headers
    key = (headers.get("Sec-WebSocket-Key") or "").strip()
    try:
        key_ok = len(base64.b64decode(key.encode("ascii"), validate=True)) == 16
    except (ValueError, UnicodeEncodeError):
        key_ok = False
    if (not same_origin(handler) or not key_ok
            or "websocket" not in (headers.get("Upgrade") or "").lower()
            or "upgrade" not in (headers.get("Connection") or "").lower()
            or headers.get("Sec-WebSocket-Version") != "13"):
        handler._send_reply(403, b"Forbidden\n")
        return
    session_id = query.get("id", "")
    try:
        cols = int(query.get("cols", "80"))
        rows = int(query.get("rows", "24"))
    except ValueError:
        cols, rows = 80, 24
    try:
        term.ensure_host(state_dir)
        host = term.connect(state_dir)
        host.sendall(json.dumps({"op": "attach", "id": session_id, "cols": cols,
                                 "rows": rows}).encode() + b"\n")
        answer = json.loads(term.read_line(host))
    except (OSError, ValueError, EOFError):
        handler._send_reply(503, b"Terminal host unavailable\n")
        return
    if not answer.get("ok"):
        host.close()
        handler._send_reply(404, b"No such terminal\n")
        return
    handler.close_connection = True
    handler.protocol_version = "HTTP/1.1"   # browsers require it on the 101 answer
    handler.send_response(101, "Switching Protocols")
    handler.send_header("Upgrade", "websocket")
    handler.send_header("Connection", "Upgrade")
    handler.send_header("Sec-WebSocket-Accept", accept_key(key))
    handler.end_headers()
    handler.wfile.flush()
    ws = WebSocket(handler.rfile, handler.wfile)
    host.settimeout(None)

    def host_to_page():
        try:
            while True:
                kind, payload = term.read_frame(host)
                if kind == b"d":
                    ws.send(OP_BINARY, payload)
                elif kind == b"x":
                    ws.send(OP_TEXT, json.dumps({"type": "exit",
                                                 "code": payload.decode("ascii", "replace")}).encode())
        except (EOFError, OSError, ValueError):
            pass
        finally:
            ws.close()
            try:
                handler.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    threading.Thread(target=host_to_page, daemon=True).start()
    try:
        while True:
            opcode, message = ws.recv()
            if opcode == OP_CLOSE:
                break
            if opcode == OP_BINARY:
                host.sendall(term.frame(b"d", message))
            else:
                try:
                    control = json.loads(message)
                except ValueError:
                    continue
                if isinstance(control, dict) and control.get("type") == "resize":
                    c, r = control.get("cols"), control.get("rows")
                    if type(c) is int and type(r) is int:
                        host.sendall(term.frame(b"r", f"{c} {r}".encode("ascii")))
    except (EOFError, OSError, ValueError):
        pass
    finally:
        try:
            host.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        host.close()
