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
    non-boolean integer; any other value is ignored. A line that is blank, not
    JSON, not a JSON object, or carries a malformed usage/model shape is
    counted in ``skipped_lines``. A valid line with no usage (a user or system
    entry) is ignored without counting as skipped. Message content is never
    read into the result, logged or printed.
    """
    models = {}
    skipped_lines = 0
    with open(path, 'r', encoding='utf-8') as handle:
        for line in handle:
            try:
                entry = json.loads(line)
            except ValueError:
                skipped_lines += 1
                continue
            if type(entry) is not dict:
                skipped_lines += 1
                continue
            message = entry.get('message')
            source = message if type(message) is dict else entry
            model = source.get('model')
            usage = source.get('usage')
            if usage is None and model is None:
                continue
            if type(usage) is not dict or type(model) is not str or not model:
                skipped_lines += 1
                continue
            totals = models.setdefault(model, {field: 0 for field in USAGE_FIELDS})
            for field in USAGE_FIELDS:
                value = usage.get(field)
                if type(value) is int:
                    totals[field] += value
    return {'models': models, 'skipped_lines': skipped_lines}
