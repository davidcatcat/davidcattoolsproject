"""#1019 A11c G2: PM session usage from a Claude Code session JSONL file.

``summarize_session_usage`` reads one session transcript and returns only the
numeric token usage, summed per model, plus the count of malformed lines. It
never returns, logs or prints message content: only the model name and the
usage fields are read. ``summarize_window_usage`` does the same for lines
already read, counting only entries whose own timestamp lies inside a window;
``pm_usage_window_cli`` wires it to the PM sessions the TaskStore records.
"""

from datetime import datetime, timezone
import json
import re

# The numeric token usage fields Claude Code records on an assistant message.
USAGE_FIELDS = ('input_tokens', 'output_tokens',
                'cache_creation_input_tokens', 'cache_read_input_tokens')

# A transcript entry's own time: UTC, seconds, optional fraction, 'Z'.
_ENTRY_TIME = re.compile(
    r'(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?Z')
# A model name that may appear in a window report; any other model string is
# counted under MODEL_NAME_INVALID so no free text reaches the output.
MODEL_NAME = re.compile(r'[A-Za-z0-9<>._:@\[\]-]{1,128}')
MODEL_NAME_INVALID = 'MODEL_NAME_INVALID'

_SKIP = 'skip'
_IGNORE = 'ignore'
_USAGE = 'usage'


def _parse_line(raw_line):
    """Classify one raw transcript line as skipped, ignored or a usage entry.

    Returns ``(kind, None)`` or ``(_USAGE, (entry, model, totals, message_id))``.
    Message content is never read.
    """
    try:
        line = raw_line.decode('utf-8')
    except UnicodeDecodeError:
        return _SKIP, None
    try:
        entry = json.loads(line)
    except ValueError:
        return _SKIP, None
    if type(entry) is not dict:
        return _SKIP, None
    message = entry.get('message')
    if entry.get('type') == 'assistant' and type(message) is not dict:
        # A malformed assistant message shape, not a usage-less entry.
        return _SKIP, None
    source = message if type(message) is dict else entry
    model = source.get('model')
    usage = source.get('usage')
    if usage is None and model is None:
        return _IGNORE, None
    if type(usage) is not dict or type(model) is not str or not model:
        return _SKIP, None
    totals = {}
    for field in USAGE_FIELDS:
        value = usage.get(field)
        if type(value) is int:
            totals[field] = value
    if not totals:
        return _SKIP, None
    message_id = message.get('id') if type(message) is dict else None
    if type(message_id) is not str or not message_id:
        message_id = None
    return _USAGE, (entry, model, totals, message_id)


def _add(models, model, totals):
    model_totals = models.setdefault(model, {field: 0 for field in USAGE_FIELDS})
    for field, value in totals.items():
        model_totals[field] += value


def summarize_session_usage(path):
    """Sum numeric token usage per model in one Claude Code session JSONL file.

    Returns ``{'models': {model: {field: total}}, 'skipped_lines': count}``.
    Only the usage fields above are summed, and only when their value is a
    non-boolean integer; any other value is ignored. A line that is not valid
    UTF-8, is blank, not JSON, not a JSON object, or carries a malformed
    usage/model shape is counted in ``skipped_lines``; usage is malformed when
    none of the usage fields holds a non-boolean integer, and an assistant
    record whose ``message`` is not a JSON object is malformed too. A valid
    line with no usage at all (a user or system entry) is ignored without
    counting as skipped. Repeated assistant records that share a message id are
    counted once, after their usage is validated, as an existing transcript
    counts each message id once. Message content is never read into the result,
    logged or printed.
    """
    models = {}
    skipped_lines = 0
    seen_message_ids = set()
    with open(path, 'rb') as handle:
        for raw_line in handle:
            kind, parsed = _parse_line(raw_line)
            if kind == _SKIP:
                skipped_lines += 1
                continue
            if kind == _IGNORE:
                continue
            _entry, model, totals, message_id = parsed
            if message_id is not None:
                if message_id in seen_message_ids:
                    continue
                seen_message_ids.add(message_id)
            _add(models, model, totals)
    return {'models': models, 'skipped_lines': skipped_lines}


def entry_time(value):
    """Return a transcript entry's UTC ``timestamp`` as an aware datetime, else None."""
    if type(value) is not str:
        return None
    match = _ENTRY_TIME.fullmatch(value)
    if match is None:
        return None
    try:
        stamp = datetime.strptime(match.group(1), '%Y-%m-%dT%H:%M:%S')
    except ValueError:
        return None
    fraction = match.group(2)
    if fraction:
        stamp = stamp.replace(microsecond=int(fraction[:6].ljust(6, '0')))
    return stamp.replace(tzinfo=timezone.utc)


def summarize_window_usage(lines, start, end):
    """Sum token usage per model over raw transcript lines timed inside a window.

    ``lines`` is an iterable of raw ``bytes`` lines; ``start`` and ``end`` are
    aware UTC datetimes and both bounds are inclusive. A line is skipped as in
    ``summarize_session_usage``. A valid usage entry without a well-formed UTC
    ``timestamp`` is counted in ``untimed_lines`` and never summed. A message
    id is decided by its first timed occurrence: a repeat is never counted
    again, whether the first one fell inside the window or not. An entry
    timed before ``start`` or after ``end`` is counted only in
    ``entries_outside_window``. A model name outside ``MODEL_NAME`` is summed
    under ``MODEL_NAME_INVALID``. Only model names and counts are returned;
    message content is never read into the result, logged or printed.
    """
    models = {}
    skipped_lines = 0
    untimed_lines = 0
    entries_counted = 0
    entries_outside = 0
    seen_message_ids = set()
    for raw_line in lines:
        kind, parsed = _parse_line(raw_line)
        if kind == _SKIP:
            skipped_lines += 1
            continue
        if kind == _IGNORE:
            continue
        entry, model, totals, message_id = parsed
        when = entry_time(entry.get('timestamp'))
        if when is None:
            untimed_lines += 1
            continue
        if message_id is not None:
            if message_id in seen_message_ids:
                continue
            seen_message_ids.add(message_id)
        if when < start or when > end:
            entries_outside += 1
            continue
        if MODEL_NAME.fullmatch(model) is None:
            model = MODEL_NAME_INVALID
        _add(models, model, totals)
        entries_counted += 1
    return {'models': models, 'entries_counted': entries_counted,
            'entries_outside_window': entries_outside,
            'untimed_lines': untimed_lines, 'skipped_lines': skipped_lines}
