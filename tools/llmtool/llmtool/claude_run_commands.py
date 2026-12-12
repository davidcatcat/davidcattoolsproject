"""#4139: the command tool of a Claude Developer run on a remote host.

Owner 2026-12-12 (#4139, relay c7648178479, decision 2): Developers may run
commands and tests themselves, tests only on a remote host (EC2) or GitHub
Actions and never on the Owner's Mac, and the PM is told what was run.

* The Claude route's ``remote_commands`` setting in developer-routes.json is
  the plain word ``"on"`` or ``"off"``; the route configuration reader
  refuses any other value. Absent, off, or a configuration that cannot be
  read means the file tools of main (remote_commands_on).
* #4159: the user's own Claude route setting (claude-route.json) may carry the
  same value with the same two plain words. When it does, it decides; when it
  does not, the route configuration decides as above (command_tool_wanted).
* Only a run that executes on a named remote host gets the command tool. The
  remote run sets REQUEST_KEY on the request it hands to run_route, from
  inside its own run step, so a run on the Mac (also one that a full host
  sent to the Mac) never carries it.
* The Developer record keeps ``commands``: the commands the run started and
  how each ended, in order, taken only from the CLI's own event stream
  (tool_use and tool_result blocks), never from the model's reply. It is
  bounded (MAX_COMMANDS items of at most MAX_COMMAND_CHARS characters) and
  holds no command output. A command text that the sensitive screen flags is
  kept only as WITHHELD. The host script carries the same screen
  (host_screen_source) and sends WITHHELD in place of such a text, so it
  never leaves the host; the Mac keeps that marker in the command's place.

This module imports nothing from llmtool at load time.
"""

from __future__ import annotations

import json

SETTING_KEY = 'remote_commands'
SETTING_ON = 'on'
SETTING_OFF = 'off'
SETTING_VALUES = (SETTING_ON, SETTING_OFF)

# The Claude CLI's command tool, added to the file tools of main.
COMMAND_TOOL = 'Bash'
FILE_TOOLS = 'Read,Edit,Write,Glob,Grep'
FILE_AND_COMMAND_TOOLS = FILE_TOOLS + ',' + COMMAND_TOOL

# The run request key the remote run sets (True) when the setting is on.
REQUEST_KEY = 'remote_command_tool'

# developer.commands
FIELD = 'commands'
MAX_COMMANDS = 64
MAX_COMMAND_CHARS = 256
MAX_TOOL_USE_ID_CHARS = 128
WITHHELD = '[withheld]'
NO_COMMAND = '[none]'
END_SUCCEEDED = 'SUCCEEDED'      # tool_result with is_error false
END_FAILED = 'FAILED'            # tool_result with is_error true
END_ENDED = 'ENDED'              # tool_result without an is_error flag
END_NO_RESULT = 'NO_RESULT'      # no tool_result in the stream
ENDS = (END_SUCCEEDED, END_FAILED, END_ENDED, END_NO_RESULT)
COMMANDS_INVALID = 'DEVELOPER_COMMANDS_INVALID'


def setting_value_ok(value):
    """True only for the plain words ``"on"`` and ``"off"``."""
    return type(value) is str and value in SETTING_VALUES


def remote_commands_on(config):
    """True only when a loaded route configuration says ``"on"`` for Claude.

    ``config`` is a load_route_config() result. Anything else (None, a
    malformed mapping, a missing route, a missing or other value) is False,
    so the run keeps the file tools of main. Never raises.
    """
    try:
        routes = config.get('routes') if type(config) is dict else None
        claude = routes.get('claude') if type(routes) is dict else None
        return type(claude) is dict and claude.get(SETTING_KEY) == SETTING_ON
    except Exception:
        return False


def command_tool_wanted(stated, config):
    """Whether the user's setting or, failing it, the route configuration says on.

    ``stated`` is the user route setting's own remote_commands value
    (select_claude_hosts_and_commands): True or False decides; anything else
    (None: not stated) leaves the decision to remote_commands_on(config).
    Only a run sent to a named host may use the answer. Never raises.
    """
    if type(stated) is bool:
        return stated
    return remote_commands_on(config)


def bounded_command(value):
    """One printable line of at most MAX_COMMAND_CHARS characters."""
    if type(value) is not str:
        return NO_COMMAND
    text = ' '.join(''.join(char if char.isprintable() else ' ' for char in value).split())
    text = text[:MAX_COMMAND_CHARS].rstrip()
    return text or NO_COMMAND


def _tool_use_id(value):
    if type(value) is str and 1 <= len(value) <= MAX_TOOL_USE_ID_CHARS:
        return value
    return None


def command_withheld(text):
    """True when the Developer record would withhold this command text.

    The Mac's own screen (test_output_excerpts._emitted_sensitive). A screen
    that fails withholds. The host script carries the same screen
    (host_screen_source), so a withheld command never leaves the host as text.
    """
    try:
        from .test_output_excerpts import _emitted_sensitive
        return bool(_emitted_sensitive(text))
    except Exception:
        return True


def kept_command_text(command, withheld=None):
    """The bounded command, or WITHHELD when the decision withholds it.

    ``withheld`` is the decision (command_withheld when None); a decision
    that fails withholds.
    """
    text = bounded_command(command)
    decide = command_withheld if withheld is None else withheld
    try:
        hidden = bool(decide(text))
    except Exception:
        hidden = True
    return WITHHELD if hidden else text


# The Mac screen's patterns and functions the host script carries, by name.
_HOST_SCREEN_PATTERNS = ('_SENSITIVE', '_JWT_SEGMENT', '_JWT_START', '_JWT_END',
                         '_JWT_END_NON_ASCII', '_URL_SCHEME', '_URL_AUTHORITY')
_HOST_SCREEN_FUNCTIONS = ('_sensitive_jwt', '_sensitive_url', '_sensitive',
                          '_emitted_sensitive')
# Used only when the screen's source cannot be read: every command is withheld.
_HOST_SCREEN_FALLBACK = 'def _emitted_sensitive(text):\n    return True\n'


def host_screen_source():
    """Python source of the Mac's command screen, for the host script.

    Defines ``_emitted_sensitive`` and the names it uses, built from the
    patterns and function sources of test_output_excerpts (comment lines
    left out), so the host decides exactly as command_withheld does. When the
    source cannot be read, a screen that withholds every command. Never
    raises.
    """
    try:
        import inspect
        from . import test_output_excerpts as screen
        lines = []
        for name in _HOST_SCREEN_PATTERNS:
            pattern = getattr(screen, name)
            lines.append('%s = re.compile(%r, %d)' % (name, pattern.pattern, int(pattern.flags)))
        for name in _HOST_SCREEN_FUNCTIONS:
            source = inspect.getsource(getattr(screen, name))
            lines.append('')
            lines.extend(line for line in source.splitlines()
                         if line.strip() and not line.lstrip().startswith('#'))
        source = '\n'.join(lines) + '\n'
        compile(source, '<host-screen>', 'exec')
        return source
    except Exception:
        return _HOST_SCREEN_FALLBACK


def kept_tool_use(block, command_ids, withheld=None):
    """The compact form of one command tool_use block, else None.

    Only the call id and the bounded command are kept; the id is added to
    ``command_ids`` so the matching tool_result can be kept. A command the
    decision ``withheld`` (command_withheld when None) withholds keeps only
    WITHHELD as its text.
    """
    if (type(block) is not dict or block.get('type') != 'tool_use' or
            block.get('name') != COMMAND_TOOL):
        return None
    tool_input = block.get('input')
    command = tool_input.get('command') if type(tool_input) is dict else None
    kept = {'type': 'tool_use', 'name': COMMAND_TOOL,
            'input': {'command': kept_command_text(command, withheld)}}
    tool_id = _tool_use_id(block.get('id'))
    if tool_id is not None:
        kept['id'] = tool_id
        command_ids.add(tool_id)
    return kept


def kept_result_line(item, command_ids):
    """A compact JSONL line of the command results of one user event, else None.

    Only ``tool_use_id`` and ``is_error`` of a tool_result answering a kept
    command call are kept: never its content (the command's output).
    """
    if not command_ids:
        return None
    message = item.get('message') if type(item) is dict else None
    content = message.get('content') if type(message) is dict else None
    if type(content) is not list:
        return None
    kept = []
    for block in content:
        if type(block) is not dict or block.get('type') != 'tool_result':
            continue
        tool_id = block.get('tool_use_id')
        if type(tool_id) is not str or tool_id not in command_ids:
            continue
        entry = {'type': 'tool_result', 'tool_use_id': tool_id}
        if type(block.get('is_error')) is bool:
            entry['is_error'] = block['is_error']
        kept.append(entry)
    if not kept:
        return None
    compact = {'type': 'user', 'message': {'content': kept}}
    return json.dumps(compact, ensure_ascii=False, separators=(',', ':')).encode('utf-8') + b'\n'


class _CommandResultLineScan:
    """#4151: bounded incremental scan of one oversized command-result line.

    Reads the JSON line as it arrives and keeps only the tool_result entries
    that answer one of the run's command calls: each entry's tool_use_id and,
    when readable, its boolean is_error. A result's content, and every other
    value, is skipped as it arrives and never held, so memory stays small
    however long the line is. Only a tool_result block that is a direct
    element of the event's ``message.content`` array can be kept.
    """

    MAX_DEPTH = 64
    MAX_RESULTS = 64
    MAX_ID_CHARS = 128
    MAX_KEY_CHARS = 32

    def __init__(self, command_ids):
        self._command_ids = command_ids
        self._stack = []
        self._results = []
        self._mode = None
        self._buf = None
        self._cap = 0
        self._truncated = False
        self._escape = False
        self._is_key = False
        self._word = None
        self._invalid = False
        self._done = False

    def feed(self, data):
        if self._invalid or self._done:
            return
        for byte in data:
            self._consume(byte)
            if self._invalid or self._done:
                return

    def kept_line(self):
        if self._invalid or not self._done or not self._results:
            return None
        compact = {'type': 'user', 'message': {'content': self._results}}
        return json.dumps(compact, ensure_ascii=False,
                          separators=(',', ':')).encode('utf-8') + b'\n'

    def _consume(self, c):
        if self._mode == 'string':
            self._string_byte(c)
            return
        if self._mode == 'number':
            if c in b' \t\r\n,:]}':
                self._mode = None
                self._token('num', None)
                self._consume(c)
            return
        if self._mode == 'word':
            if c in b' \t\r\n,:]}':
                word = bytes(self._word).decode('ascii', 'replace')
                self._mode = None
                self._word = None
                self._token('lit', word)
                self._consume(c)
            elif len(self._word) >= 5:
                self._invalid = True
            else:
                self._word.append(c)
            return
        if c in b' \t\r\n':
            return
        if c == 0x7b:
            self._token('{', None)
        elif c == 0x7d:
            self._token('}', None)
        elif c == 0x5b:
            self._token('[', None)
        elif c == 0x5d:
            self._token(']', None)
        elif c == 0x2c:
            self._token(',', None)
        elif c == 0x3a:
            self._token(':', None)
        elif c == 0x22:
            self._start_string()
        elif c in (0x74, 0x66, 0x6e):
            self._mode = 'word'
            self._word = bytearray((c,))
        elif c == 0x2d or 0x30 <= c <= 0x39:
            self._mode = 'number'
        else:
            self._invalid = True

    def _start_string(self):
        top = self._stack[-1] if self._stack else None
        if top is not None and top['kind'] == 'object' and top['mode'] == 'key':
            self._is_key = True
            self._buf = bytearray()
            self._cap = self.MAX_KEY_CHARS
        elif top is not None and (
                (top['kind'] == 'object' and top['mode'] == 'value') or
                (top['kind'] == 'array' and top['mode'] == 'value')):
            self._is_key = False
            key = top.get('key') if top['kind'] == 'object' else None
            if key in ('type', 'tool_use_id'):
                self._buf = bytearray()
                self._cap = (self.MAX_ID_CHARS if key == 'tool_use_id'
                             else self.MAX_KEY_CHARS)
            else:
                self._buf = None
                self._cap = 0
        else:
            self._invalid = True
            return
        self._truncated = False
        self._escape = False
        self._mode = 'string'

    def _string_byte(self, c):
        if self._escape:
            self._escape = False
            self._hold(c)
            return
        if c == 0x5c:
            self._escape = True
            return
        if c == 0x22:
            value = (bytes(self._buf).decode('utf-8', 'replace')
                     if self._buf is not None and not self._truncated else None)
            self._mode = None
            if self._is_key:
                if not self._stack or value is None:
                    self._invalid = True
                    return
                top = self._stack[-1]
                top['key'] = value
                top['mode'] = 'colon'
            else:
                self._token('str', value)
            return
        self._hold(c)

    def _hold(self, c):
        if self._buf is None:
            return
        if len(self._buf) < self._cap:
            self._buf.append(c)
        else:
            self._truncated = True

    def _token(self, kind, value):
        if self._invalid:
            return
        if not self._stack:
            if kind == '{':
                self._push('object', None)
            else:
                self._invalid = True
            return
        top = self._stack[-1]
        if top['kind'] == 'object':
            mode = top['mode']
            if mode == 'key':
                if kind == 'str' and value is not None:
                    top['key'] = value
                    top['mode'] = 'colon'
                elif kind == '}':
                    self._close()
                else:
                    self._invalid = True
            elif mode == 'colon':
                if kind == ':':
                    top['mode'] = 'value'
                else:
                    self._invalid = True
            elif mode == 'value':
                self._value(kind, value)
            else:
                if kind == ',':
                    top['mode'] = 'key'
                elif kind == '}':
                    self._close()
                else:
                    self._invalid = True
        else:
            if top['mode'] == 'value':
                if kind == ']':
                    self._close()
                else:
                    self._value(kind, value)
            else:
                if kind == ',':
                    top['mode'] = 'value'
                elif kind == ']':
                    self._close()
                else:
                    self._invalid = True

    def _value(self, kind, value):
        top = self._stack[-1]
        key = top.get('key') if top['kind'] == 'object' else None
        if kind == '{':
            self._push('object', key)
        elif kind == '[':
            self._push('array', key)
        elif top['kind'] == 'object':
            if key in ('type', 'tool_use_id', 'is_error'):
                if kind == 'str':
                    if value is not None:
                        top['fields'][key] = value
                elif kind == 'lit' and value in ('true', 'false'):
                    top['fields'][key] = value == 'true'
            top['mode'] = 'comma'
            top['key'] = None
        else:
            top['mode'] = 'comma'

    def _push(self, kind, key):
        if len(self._stack) >= self.MAX_DEPTH:
            self._invalid = True
            return
        if self._stack:
            parent = self._stack[-1]
            parent['mode'] = 'comma'
            parent['key'] = None
        frame = {'kind': kind, 'mode': 'key' if kind == 'object' else 'value',
                 'key': None, 'open_key': key, 'fields': {}}
        self._stack.append(frame)
        if (kind == 'object' and len(self._stack) == 4 and
                self._stack[1].get('kind') == 'object' and
                self._stack[1].get('open_key') == 'message' and
                self._stack[2].get('kind') == 'array' and
                self._stack[2].get('open_key') == 'content'):
            frame['block'] = True

    def _close(self):
        if not self._stack:
            self._invalid = True
            return
        frame = self._stack.pop()
        if frame.get('block') is True:
            self._keep_block(frame['fields'])
        if not self._stack:
            self._done = True

    def _keep_block(self, fields):
        tool_id = fields.get('tool_use_id')
        if (fields.get('type') != 'tool_result' or type(tool_id) is not str or
                tool_id not in self._command_ids):
            return
        entry = {'type': 'tool_result', 'tool_use_id': tool_id}
        if type(fields.get('is_error')) is bool:
            entry['is_error'] = fields['is_error']
        # A command run keeps at most MAX_COMMANDS ends; any further result
        # in one event is not needed, and is never held.
        if len(self._results) < self.MAX_RESULTS:
            self._results.append(entry)


def result_scan_source():
    """Python source of the oversized command-result scanner, for the host.

    The host script carries this exact class so it keeps the same result
    entries as the Mac filter. When the source cannot be read, a scanner that
    keeps nothing (the line is discarded, as on main). Never raises.
    """
    try:
        import inspect
        source = inspect.getsource(_CommandResultLineScan)
        compile(source, '<result-scan>', 'exec')
        return source
    except Exception:
        return ('class _CommandResultLineScan:\n'
                '    def __init__(self, command_ids):\n'
                '        self._command_ids = command_ids\n'
                '\n'
                '    def feed(self, data):\n'
                '        del data\n'
                '\n'
                '    def kept_line(self):\n'
                '        return None\n')


def _screened(command):
    # A command that crossed from the host as WITHHELD stays WITHHELD.
    return WITHHELD if command_withheld(command) else command


def collect_commands(events):
    """The run's started commands and their ends, in start order, bounded.

    ``events`` are the parsed stream-json events. A command is an assistant
    tool_use block of COMMAND_TOOL; its end is the first tool_result naming
    its id in a later user event. Returns a list of at most MAX_COMMANDS
    ``{'command', 'end'}`` dicts; a run that started none gives ``[]``.
    """
    started = []
    ends = {}
    seen_ids = set()
    for event in events:
        if type(event) is not dict:
            continue
        message = event.get('message')
        content = message.get('content') if type(message) is dict else None
        if type(content) is not list:
            continue
        if event.get('type') == 'assistant':
            for block in content:
                if (type(block) is not dict or block.get('type') != 'tool_use' or
                        block.get('name') != COMMAND_TOOL):
                    continue
                tool_id = _tool_use_id(block.get('id'))
                if tool_id is not None and tool_id in seen_ids:
                    tool_id = None
                if tool_id is not None:
                    seen_ids.add(tool_id)
                tool_input = block.get('input')
                command = tool_input.get('command') if type(tool_input) is dict else None
                if len(started) < MAX_COMMANDS:
                    started.append((tool_id, bounded_command(command)))
        elif event.get('type') == 'user':
            for block in content:
                if type(block) is not dict or block.get('type') != 'tool_result':
                    continue
                tool_id = block.get('tool_use_id')
                if type(tool_id) is not str or tool_id not in seen_ids or tool_id in ends:
                    continue
                flag = block.get('is_error')
                ends[tool_id] = (END_FAILED if flag is True else
                                 END_SUCCEEDED if flag is False else END_ENDED)
    return [{'command': _screened(command),
             'end': ends.get(tool_id, END_NO_RESULT) if tool_id is not None
             else END_NO_RESULT}
            for tool_id, command in started]


def valid_commands(value):
    """True only for the stated bounded shape of developer.commands."""
    if type(value) is not list or len(value) > MAX_COMMANDS:
        return False
    from .test_output_excerpts import _emitted_sensitive
    for item in value:
        if type(item) is not dict or set(item) != {'command', 'end'}:
            return False
        command, end = item['command'], item['end']
        if (type(command) is not str or not 1 <= len(command) <= MAX_COMMAND_CHARS or
                not command.isprintable() or command != command.strip() or
                type(end) is not str or end not in ENDS):
            return False
        if command != WITHHELD and _emitted_sensitive(command):
            return False
    return True
