"""Command evidence from OpenCode JSONL tool events on a named host."""

from . import claude_run_commands as commands

# The shared command evidence shape lives in claude_run_commands; re-export its
# ends so a reader of this module's items can name what collect_commands returns.
END_SUCCEEDED = commands.END_SUCCEEDED
END_FAILED = commands.END_FAILED
END_ENDED = commands.END_ENDED
END_NO_RESULT = commands.END_NO_RESULT
ENDS = commands.ENDS

# #4139: the permission action and tool name the installed CLI's version 2
# settings document for running a command, and the name the event stream used
# before it. The documentation does not say which name the stream carries, so
# both are recognised; only a real run shows it.
COMMAND_ACTION = 'shell'
COMMAND_TOOL = 'shell'
EARLIER_COMMAND_TOOL = 'bash'
COMMAND_TOOLS = (COMMAND_TOOL, EARLIER_COMMAND_TOOL)

# The one command evidence shape kept from either tool name, the same as on
# main: the earlier name, so a stream under either name is kept identically.
KEPT_COMMAND_TOOL = EARLIER_COMMAND_TOOL


def _end(state):
    status = state.get('status')
    if status in ('error', 'failed'):
        return commands.END_FAILED
    if status != 'completed':
        return commands.END_NO_RESULT
    metadata = state.get('metadata')
    code = metadata.get('exit') if type(metadata) is dict else None
    if type(code) is int:
        return commands.END_SUCCEEDED if code == 0 else commands.END_FAILED
    return commands.END_ENDED


def collect_commands(events):
    """Keep the first bounded calls in order, updating running calls by id."""
    result = []
    calls = {}
    for event in events:
        if event.get('type') != 'tool_use':
            continue
        part = event.get('part')
        if type(part) is not dict or part.get('tool') not in COMMAND_TOOLS:
            continue
        state = part.get('state')
        if type(state) is not dict or state.get('status') not in (
                'running', 'completed', 'error', 'failed'):
            continue
        call = part.get('callID')
        if type(call) is str and 0 < len(call) <= commands.MAX_TOOL_USE_ID_CHARS:
            if call in calls:
                if calls[call]['end'] == commands.END_NO_RESULT:
                    calls[call]['end'] = _end(state)
                continue
        else:
            call = None
        if len(result) >= commands.MAX_COMMANDS:
            continue
        inputs = state.get('input')
        command = inputs.get('command') if type(inputs) is dict else None
        item = {'command': commands.kept_command_text(command), 'end': _end(state)}
        result.append(item)
        if call is not None:
            calls[call] = item
    return result
