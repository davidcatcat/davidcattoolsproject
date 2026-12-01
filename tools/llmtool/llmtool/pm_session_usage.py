"""#1019 A11c G2: PM session usage from a Claude Code session JSONL file.

``summarize_session_usage`` reads one session transcript and returns only the
numeric token usage, summed per model, plus the count of malformed lines. It
never returns, logs or prints message content: only the model name and the
usage fields are read. Wiring to a PM session id stays out of scope.
"""

import json

# The numeric token usage fields Claude Code records on an assistant message.
USAGE_FIELDS = ('input_tokens', 'output_tokens',
                'cache_creation_input_tokens', 'cache_read_input_tokens')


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
            try:
                line = raw_line.decode('utf-8')
            except UnicodeDecodeError:
                skipped_lines += 1
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                skipped_lines += 1
                continue
            if type(entry) is not dict:
                skipped_lines += 1
                continue
            message = entry.get('message')
            if entry.get('type') == 'assistant' and type(message) is not dict:
                # A malformed assistant message shape, not a usage-less entry.
                skipped_lines += 1
                continue
            source = message if type(message) is dict else entry
            model = source.get('model')
            usage = source.get('usage')
            if usage is None and model is None:
                continue
            if type(usage) is not dict or type(model) is not str or not model:
                skipped_lines += 1
                continue
            totals = {}
            for field in USAGE_FIELDS:
                value = usage.get(field)
                if type(value) is int:
                    totals[field] = value
            if not totals:
                skipped_lines += 1
                continue
            message_id = message.get('id') if type(message) is dict else None
            if type(message_id) is str and message_id:
                if message_id in seen_message_ids:
                    continue
                seen_message_ids.add(message_id)
            model_totals = models.setdefault(
                model, {field: 0 for field in USAGE_FIELDS})
            for field, value in totals.items():
                model_totals[field] += value
    return {'models': models, 'skipped_lines': skipped_lines}
