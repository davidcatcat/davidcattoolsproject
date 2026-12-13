"""Command evidence from OpenCode JSONL tool events on a named host."""

from . import claude_run_commands as commands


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
        if type(part) is not dict or part.get('tool') != 'bash':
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
