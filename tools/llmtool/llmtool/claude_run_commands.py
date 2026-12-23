"""#4139: the command tool of a Claude Developer run on a remote host.

Owner 2026-12-12 (#4139, relay c7648178479, decision 2): Developers may run
commands and tests themselves, tests only on a remote host (EC2) or GitHub
Actions and never on the Owner's Mac, and the PM is told what was run.

* The route configuration reader refuses the former ``remote_commands`` key
  on the Claude route like any other unknown key. Runtime command permissions
  come from deployment.json and the proof for the selected place in
  places.json; the settings converter is retired.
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

# #4950: two optional facts next to developer.commands. Neither holds a text.
# The run had a practice repository: only True; absent without one.
PRACTICE_FIELD = 'practice_repository'
PRACTICE_INVALID = 'DEVELOPER_PRACTICE_REPOSITORY_INVALID'
# The number of started commands that the full list does not hold.
NOT_LISTED_FIELD = 'commands_not_listed'
MAX_NOT_LISTED = 1_000_000
NOT_LISTED_INVALID = 'DEVELOPER_COMMANDS_NOT_LISTED_INVALID'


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


def _screened(command):
    # A command that crossed from the host as WITHHELD stays WITHHELD.
    return WITHHELD if command_withheld(command) else command


def _started_command(block):
    # The one rule for a started command, given a block of an assistant event.
    return (type(block) is dict and block.get('type') == 'tool_use' and
            block.get('name') == COMMAND_TOOL)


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
                if not _started_command(block):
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


def count_not_listed(events):
    """#4950: how many started commands collect_commands leaves out of its list.

    Takes the same ``events`` and the same rule for a started command, so the
    list and this number together are every started command; 0 when the list
    holds them all. Reads no command text. Never raises: a value of a wrong
    shape counts as no command.
    """
    count = 0
    try:
        for event in events:
            if type(event) is not dict or event.get('type') != 'assistant':
                continue
            message = event.get('message')
            content = message.get('content') if type(message) is dict else None
            if type(content) is list:
                count += sum(1 for block in content if _started_command(block))
    except Exception:
        pass
    return max(0, count - MAX_COMMANDS)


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
