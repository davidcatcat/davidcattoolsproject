"""#4151: bounded streaming JSON scanner for oversized Claude ``user`` lines.

Reads the UTF-8 bytes of a single ``user`` stream-json line in pieces of any
size and returns the matching ``tool_result`` blocks (``tool_use_id`` and
optional ``is_error`` bool) with fixed upper-bound memory regardless of line
length. Uses the Python standard library only and imports no ``llmtool``
module so a host script can carry its source directly.
"""

from __future__ import annotations

# --- HOST_SCANNER_BEGIN ---
import codecs
import json

MAX_SCAN_DEPTH = 64
MAX_SCAN_TOKEN_BYTES = 256
MAX_TOOL_USE_ID_CHARS = 128

_LEX_STRUCT = 0
_LEX_STRING = 1
_LEX_LITERAL = 2
_LEX_NUMBER = 3

_NUM_SIGN = 0
_NUM_ZERO = 1
_NUM_INT = 2
_NUM_DOT = 3
_NUM_FRAC = 4
_NUM_EXP_SIGN = 5
_NUM_EXP_FIRST = 6
_NUM_EXP = 7

_SIMPLE_ESCAPES = {
    '"': '"',
    '\\': '\\',
    '/': '/',
    'b': '\b',
    'f': '\f',
    'n': '\n',
    'r': '\r',
    't': '\t',
}
_HEX_DIGITS = frozenset('0123456789abcdefABCDEF')
_WHITESPACE = frozenset(' \t\r\n')
_DELIMITERS = frozenset(' \t\r\n,}]')
_TOP_READ_KEYS = frozenset(('type', 'message'))
_BLOCK_READ_KEYS = frozenset(('type', 'tool_use_id', 'is_error'))


class OversizedResultTooLarge(Exception):
    """Raised when compact kept result entries exceed ``max_kept_bytes``."""


class _Frame:
    __slots__ = ('kind', 'expect', 'role', 'key')

    def __init__(self, kind, expect, role):
        self.kind = kind
        self.expect = expect
        self.role = role
        self.key = None


def _compact_line_bytes(kept):
    payload = {'type': 'user', 'message': {'content': kept}}
    return len(json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')) + 1


class OversizedUserResultScanner:
    """Bounded streaming scanner for one oversized Claude ``user`` stream line."""

    def __init__(self, command_ids, max_kept_bytes=None):
        self._command_ids = command_ids if command_ids is not None else ()
        self._max_kept_bytes = max_kept_bytes
        self._decoder = codecs.getincrementaldecoder('utf-8')('strict')

        self._stack = []
        self._token_buf = bytearray()
        self._token_overflow = False
        self._kept = []

        self._lex_mode = _LEX_STRUCT
        self._str_escape = False
        self._str_u_rem = 0
        self._str_u_acc = 0
        self._str_high_surrogate = None
        self._str_capture = False
        self._str_is_key = False

        self._lit_target = ''
        self._lit_pos = 0
        self._num_state = _NUM_INT

        self._aborted = False
        self._top_done = False
        self._top_type_is_user = False
        self._top_seen_keys = set()
        self._message_seen_keys = set()

        self._block_seen_keys = set()
        self._block_type_ok = False
        self._block_tool_id = None
        self._block_is_error = None

    def _abort(self):
        self._aborted = True
        self._kept.clear()
        self._stack.clear()
        self._token_buf.clear()
        self._top_seen_keys.clear()
        self._message_seen_keys.clear()
        self._block_seen_keys.clear()
        self._block_tool_id = None

    def _reset_block(self):
        self._block_seen_keys.clear()
        self._block_type_ok = False
        self._block_tool_id = None
        self._block_is_error = None

    def _append_token_char(self, ch):
        if not self._str_capture:
            return
        encoded = ch.encode('utf-8', 'surrogatepass')
        if len(self._token_buf) + len(encoded) > MAX_SCAN_TOKEN_BYTES:
            self._token_overflow = True
            self._str_capture = False
            self._token_buf.clear()
            return
        self._token_buf.extend(encoded)

    def _flush_high_surrogate(self):
        if self._str_high_surrogate is not None:
            self._append_token_char(chr(self._str_high_surrogate))
            self._str_high_surrogate = None

    def _finish_string(self):
        self._flush_high_surrogate()
        if self._str_capture and not self._token_overflow:
            text = self._token_buf.decode('utf-8', 'surrogatepass')
        else:
            text = None
        self._token_buf.clear()
        overflow = self._token_overflow
        self._token_overflow = False
        self._lex_mode = _LEX_STRUCT

        if self._str_is_key:
            self._on_key(text, overflow)
        else:
            self._on_scalar('str', text, overflow)

    def _on_key(self, text, overflow):
        top = self._stack[-1]
        role = top.role
        if role == 'top':
            if not overflow and text in _TOP_READ_KEYS:
                if text in self._top_seen_keys:
                    self._abort()
                    return
                self._top_seen_keys.add(text)
                top.key = text
            else:
                top.key = None
        elif role == 'message':
            if not overflow and text == 'content':
                if 'content' in self._message_seen_keys:
                    self._abort()
                    return
                self._message_seen_keys.add('content')
                top.key = 'content'
            else:
                top.key = None
        elif role == 'block':
            if not overflow and text in _BLOCK_READ_KEYS:
                if text in self._block_seen_keys:
                    self._abort()
                    return
                self._block_seen_keys.add(text)
                top.key = text
            else:
                top.key = None
        else:
            top.key = None
        top.expect = 'colon'

    def _on_scalar(self, kind, val, overflow=False):
        top = self._stack[-1]
        role = top.role
        key = top.key
        if role == 'top' and key == 'type':
            if kind == 'str' and not overflow and val == 'user':
                self._top_type_is_user = True
            else:
                self._abort()
                return
        elif role == 'block':
            if key == 'type':
                self._block_type_ok = (kind == 'str' and not overflow and val == 'tool_result')
            elif key == 'tool_use_id':
                if (kind == 'str' and not overflow and val is not None and
                        1 <= len(val) <= MAX_TOOL_USE_ID_CHARS and
                        val in self._command_ids):
                    self._block_tool_id = val
                else:
                    self._block_tool_id = None
            elif key == 'is_error':
                self._block_is_error = val if kind == 'bool' else None
        top.expect = 'comma_or_end'
        top.key = None

    def _open_container(self, kind):
        if not self._stack:
            if self._top_done or kind != 'obj':
                self._abort()
                return
            self._stack.append(_Frame('obj', 'key_or_end', 'top'))
            return

        top = self._stack[-1]
        if top.expect not in ('val', 'val_or_end'):
            self._abort()
            return
        if len(self._stack) >= MAX_SCAN_DEPTH:
            self._abort()
            return

        if top.role == 'top' and top.key == 'type':
            self._abort()
            return
        if top.role == 'block':
            if top.key == 'type':
                self._block_type_ok = False
            elif top.key == 'tool_use_id':
                self._block_tool_id = None
            elif top.key == 'is_error':
                self._block_is_error = None

        child_role = 'skip'
        if top.role == 'top' and top.key == 'message' and kind == 'obj':
            child_role = 'message'
        elif top.role == 'message' and top.key == 'content' and kind == 'arr':
            child_role = 'content'
        elif top.role == 'content' and kind == 'obj':
            child_role = 'block'
            self._reset_block()

        expect = 'key_or_end' if kind == 'obj' else 'val_or_end'
        self._stack.append(_Frame(kind, expect, child_role))

    def _close_container(self, kind):
        if not self._stack:
            self._abort()
            return
        top = self._stack[-1]
        valid_expect = ('key_or_end', 'comma_or_end') if kind == 'obj' else ('val_or_end', 'comma_or_end')
        if top.kind != kind or top.expect not in valid_expect:
            self._abort()
            return

        if top.role == 'block':
            if self._block_type_ok and self._block_tool_id is not None:
                entry = {'type': 'tool_result', 'tool_use_id': self._block_tool_id}
                if self._block_is_error is not None:
                    entry['is_error'] = self._block_is_error
                self._kept.append(entry)
                if (self._max_kept_bytes is not None and
                        _compact_line_bytes(self._kept) > self._max_kept_bytes):
                    raise OversizedResultTooLarge('kept oversized result exceeds max_kept_bytes')
            self._reset_block()

        self._stack.pop()
        if self._stack:
            self._stack[-1].expect = 'comma_or_end'
            self._stack[-1].key = None
        else:
            self._top_done = True

    def _step_string(self, ch):
        if self._str_u_rem > 0:
            if ch not in _HEX_DIGITS:
                self._abort()
                return
            self._str_u_acc = (self._str_u_acc << 4) | int(ch, 16)
            self._str_u_rem -= 1
            if self._str_u_rem == 0:
                code = self._str_u_acc
                if self._str_high_surrogate is not None:
                    if 0xDC00 <= code <= 0xDFFF:
                        hi = self._str_high_surrogate
                        self._str_high_surrogate = None
                        combined = 0x10000 + ((hi - 0xD800) << 10) + (code - 0xDC00)
                        self._append_token_char(chr(combined))
                        return
                    self._flush_high_surrogate()
                if 0xD800 <= code <= 0xDBFF:
                    self._str_high_surrogate = code
                else:
                    self._append_token_char(chr(code))
            return

        if self._str_escape:
            self._str_escape = False
            if ch == 'u':
                self._str_u_rem = 4
                self._str_u_acc = 0
                return
            self._flush_high_surrogate()
            mapped = _SIMPLE_ESCAPES.get(ch)
            if mapped is None:
                self._abort()
                return
            self._append_token_char(mapped)
            return

        if ch == '\\':
            self._str_escape = True
            return

        self._flush_high_surrogate()
        if ch == '"':
            self._finish_string()
            return
        if ord(ch) < 0x20:
            self._abort()
            return
        self._append_token_char(ch)

    def _step_literal(self, ch):
        if self._lit_pos < len(self._lit_target):
            if ch == self._lit_target[self._lit_pos]:
                self._lit_pos += 1
                return
            self._abort()
            return
        if ch in _DELIMITERS:
            if self._lit_target == 'true':
                self._on_scalar('bool', True)
            elif self._lit_target == 'false':
                self._on_scalar('bool', False)
            else:
                self._on_scalar('null', None)
            self._lex_mode = _LEX_STRUCT
            if not self._aborted:
                self._step_struct(ch)
            return
        self._abort()

    def _step_number(self, ch):
        state = self._num_state
        if state == _NUM_SIGN:
            if ch == '0':
                self._num_state = _NUM_ZERO
            elif '1' <= ch <= '9':
                self._num_state = _NUM_INT
            else:
                self._abort()
            return
        if state == _NUM_ZERO:
            if ch == '.':
                self._num_state = _NUM_DOT
            elif ch in ('e', 'E'):
                self._num_state = _NUM_EXP_SIGN
            elif ch in _DELIMITERS:
                self._on_scalar('number', None)
                self._lex_mode = _LEX_STRUCT
                if not self._aborted:
                    self._step_struct(ch)
            else:
                self._abort()
            return
        if state == _NUM_INT:
            if '0' <= ch <= '9':
                return
            if ch == '.':
                self._num_state = _NUM_DOT
            elif ch in ('e', 'E'):
                self._num_state = _NUM_EXP_SIGN
            elif ch in _DELIMITERS:
                self._on_scalar('number', None)
                self._lex_mode = _LEX_STRUCT
                if not self._aborted:
                    self._step_struct(ch)
            else:
                self._abort()
            return
        if state == _NUM_DOT:
            if '0' <= ch <= '9':
                self._num_state = _NUM_FRAC
            else:
                self._abort()
            return
        if state == _NUM_FRAC:
            if '0' <= ch <= '9':
                return
            if ch in ('e', 'E'):
                self._num_state = _NUM_EXP_SIGN
            elif ch in _DELIMITERS:
                self._on_scalar('number', None)
                self._lex_mode = _LEX_STRUCT
                if not self._aborted:
                    self._step_struct(ch)
            else:
                self._abort()
            return
        if state == _NUM_EXP_SIGN:
            if ch in ('+', '-'):
                self._num_state = _NUM_EXP_FIRST
            elif '0' <= ch <= '9':
                self._num_state = _NUM_EXP
            else:
                self._abort()
            return
        if state == _NUM_EXP_FIRST:
            if '0' <= ch <= '9':
                self._num_state = _NUM_EXP
            else:
                self._abort()
            return
        if state == _NUM_EXP:
            if '0' <= ch <= '9':
                return
            if ch in _DELIMITERS:
                self._on_scalar('number', None)
                self._lex_mode = _LEX_STRUCT
                if not self._aborted:
                    self._step_struct(ch)
            else:
                self._abort()

    def _step_struct(self, ch):
        if ch in _WHITESPACE:
            return
        if self._top_done:
            self._abort()
            return
        if ch == '{':
            self._open_container('obj')
            return
        if ch == '[':
            self._open_container('arr')
            return
        if ch == '}':
            self._close_container('obj')
            return
        if ch == ']':
            self._close_container('arr')
            return
        if not self._stack:
            self._abort()
            return
        top = self._stack[-1]
        if ch == ':':
            if top.kind != 'obj' or top.expect != 'colon':
                self._abort()
                return
            top.expect = 'val'
            return
        if ch == ',':
            if top.expect != 'comma_or_end':
                self._abort()
                return
            top.expect = 'key' if top.kind == 'obj' else 'val'
            return
        if ch == '"':
            if top.kind == 'obj' and top.expect in ('key_or_end', 'key'):
                self._str_is_key = True
                self._str_capture = top.role in ('top', 'message', 'block')
            elif top.expect in ('val', 'val_or_end'):
                self._str_is_key = False
                self._str_capture = (
                    (top.role == 'top' and top.key == 'type') or
                    (top.role == 'block' and top.key in ('type', 'tool_use_id'))
                )
            else:
                self._abort()
                return
            self._token_buf.clear()
            self._token_overflow = False
            self._str_escape = False
            self._str_u_rem = 0
            self._str_u_acc = 0
            self._str_high_surrogate = None
            self._lex_mode = _LEX_STRING
            return
        if top.expect not in ('val', 'val_or_end'):
            self._abort()
            return
        if ch == 't':
            self._lit_target = 'true'
            self._lit_pos = 1
            self._lex_mode = _LEX_LITERAL
            return
        if ch == 'f':
            self._lit_target = 'false'
            self._lit_pos = 1
            self._lex_mode = _LEX_LITERAL
            return
        if ch == 'n':
            self._lit_target = 'null'
            self._lit_pos = 1
            self._lex_mode = _LEX_LITERAL
            return
        if ch == '-':
            self._num_state = _NUM_SIGN
            self._lex_mode = _LEX_NUMBER
            return
        if ch == '0':
            self._num_state = _NUM_ZERO
            self._lex_mode = _LEX_NUMBER
            return
        if '1' <= ch <= '9':
            self._num_state = _NUM_INT
            self._lex_mode = _LEX_NUMBER
            return
        self._abort()

    def feed(self, chunk):
        """Feed a piece of bytes from the single stream line."""
        if self._aborted or not chunk:
            return
        try:
            text = self._decoder.decode(chunk)
        except UnicodeDecodeError:
            self._abort()
            return
        for ch in text:
            if self._aborted:
                return
            mode = self._lex_mode
            if mode == _LEX_STRUCT:
                self._step_struct(ch)
            elif mode == _LEX_STRING:
                self._step_string(ch)
            elif mode == _LEX_LITERAL:
                self._step_literal(ch)
            else:
                self._step_number(ch)

    def finish(self):
        """Finalize the line and return the kept ``tool_result`` entries."""
        if not self._aborted:
            try:
                tail = self._decoder.decode(b'', final=True)
            except UnicodeDecodeError:
                self._abort()
                return []
            if tail:
                self._abort()
                return []
        if (self._aborted or self._lex_mode != _LEX_STRUCT or
                not self._top_done or not self._top_type_is_user):
            return []
        return list(self._kept)
# --- HOST_SCANNER_END ---


OversizedUserResultScanner._root_seen_keys = property(lambda self: self._top_seen_keys)


def host_scanner_source():
    """Python source of OversizedUserResultScanner and its helpers, for the host script."""
    from pathlib import Path

    text = Path(__file__).read_text(encoding='utf-8')
    begin = '# --- HOST_SCANNER_BEGIN ---\n'
    end = '# --- HOST_SCANNER_END ---\n'
    start = text.index(begin) + len(begin)
    stop = text.index(end, start)
    source = text[start:stop]
    compile(source, '<host-scanner>', 'exec')
    return source
