#!/usr/bin/env python3
"""#5086 Read-only token usage per wake for Claude Code session transcripts.

The script reads one or more transcript files over one inclusive UTC window.
Every user entry that is not a tool result starts a wake; assistant answers
after it belong to that wake until the next wake. Usage and entry time come
from ``llmtool.pm_session_usage``, which is never modified. The output holds
only fixed kind labels and numbers: never message text, a path, a session id
or an account.
"""

import argparse
import json
from pathlib import Path
import re
import sys

# Sibling-script bootstrap: make the llmtool package beside scripts/ importable.
_PACKAGE_ROOT = str(Path(__file__).resolve().parents[1])
if _PACKAGE_ROOT not in sys.path:
    sys.path.insert(0, _PACKAGE_ROOT)

from llmtool import pm_session_usage  # noqa: E402

SCHEMA = 'llmtool.session_wake_usage.v1'

# Fixed wake kinds in report order.
SCHEDULED_SWEEP = 'scheduled_sweep'
OTHER_SESSION = 'other_session'
BACKGROUND_TASK_ENDED = 'background_task_ended'
CONTEXT_SUMMARISED = 'context_summarised'
OTHER = 'other'
KINDS = (SCHEDULED_SWEEP, OTHER_SESSION, BACKGROUND_TASK_ENDED,
         CONTEXT_SUMMARISED, OTHER)

# The one fixed refusal code for an unreadable input or an invalid window.
REFUSAL = 'SESSION_WAKE_USAGE_REFUSED'

_SKIP = pm_session_usage._SKIP
_IGNORE = pm_session_usage._IGNORE
_USAGE = pm_session_usage._USAGE

# A wake kind is chosen by how its text begins; only these fixed labels are
# ever returned.
_KIND_PATTERNS = (
    (SCHEDULED_SWEEP, re.compile(
        r'^(?:[^A-Za-z0-9]*)?(?:an?\s+)?'
        r'(?:(?:run|running|start|starting)\s+)?(?:the\s+)?'
        r'(?:scheduled[\s_-]*sweep|sweep\b|periodic\s+sweep)'
        r'|^(?:[^A-Za-z0-9]*)?<(?:scheduled|sweep)[\s_-]*'
        r'(?:sweep|task|wake)\b'
        r'|^(?:[^A-Za-z0-9]*)?(?:/loop|loop\s+\d)',
        re.IGNORECASE)),
    (OTHER_SESSION, re.compile(
        r'^(?:[^A-Za-z0-9]*)?(?:an?\s+)?'
        r'(?:(?:incoming|new)\s+)?message\s+(?:from|of)\s+'
        r'(?:another|other)\s+(?:claude\s+)?session\b'
        r'|^(?:[^A-Za-z0-9]*)?<(?:cross[\s_-]*session|teammate|agent)'
        r'[\s_-]*message\b'
        r'|^(?:[^A-Za-z0-9]*)?another\s+(?:claude\s+)?session\b'
        r'|^(?:[^A-Za-z0-9]*)?session\s+message\b',
        re.IGNORECASE)),
    (BACKGROUND_TASK_ENDED, re.compile(
        r'^(?:[^A-Za-z0-9]*)?(?:an?\s+)?'
        r'(?:notice(?:\s+that)?[\s:,;-]+)?'
        r'(?:an?\s+)?background[\s_-]*task\b'
        r'|^(?:[^A-Za-z0-9]*)?<task[\s_-]*notification\b'
        r'|^(?:[^A-Za-z0-9]*)?(?:task[\s_-]*notification|'
        r'background[\s_-]*notification)\b',
        re.IGNORECASE)),
    (CONTEXT_SUMMARISED, re.compile(
        r'^(?:[^A-Za-z0-9]*)?(?:an?\s+)?'
        r'(?:restart|resume|resumed|continued)\s+after\s+'
        r'(?:the\s+)?context(?:\s+(?:was|has\s+been))?\s+'
        r'summari[sz]ed\b'
        r'|^(?:[^A-Za-z0-9]*)?context\s+(?:was|has\s+been)\s+'
        r'summari[sz]ed\b'
        r'|^(?:[^A-Za-z0-9]*)?this\s+session\s+is\s+being\s+'
        r'continued\s+from\s+a\s+previous\s+conversation\b'
        r'|^(?:[^A-Za-z0-9]*)?(?:session\s+)?restarted\s+after\s+'
        r'(?:the\s+)?context\b'
        r'|^(?:[^A-Za-z0-9]*)?<(?:compact|compacted|summary)'
        r'[\s_-]*(?:summary|boundary|restart)?\b'
        r'|^(?:[^A-Za-z0-9]*)?compact(?:ed)?\s+(?:context|session)\b',
        re.IGNORECASE)),
)


class Refusal(Exception):
    """A whole-command refusal; its only diagnostic is the fixed code."""


class _SilentArgumentError(Exception):
    """Raised when argument parsing fails, without echoing input."""


class _SilentArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        raise _SilentArgumentError()


def classify_wake(text):
    """Return the fixed kind for one wake text, or ``other``."""
    if not isinstance(text, str):
        return OTHER
    for kind, pattern in _KIND_PATTERNS:
        if pattern.match(text):
            return kind
    return OTHER


def _wake_text(entry):
    """Return wake text for a user entry that is no tool result, else None."""
    if type(entry) is not dict or entry.get('type') != 'user':
        return None
    message = entry.get('message')
    if type(message) is not dict:
        return None
    content = message.get('content')
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return None
    texts = []
    saw_non_tool = False
    for block in content:
        if isinstance(block, dict) and block.get('type') == 'tool_result':
            continue
        saw_non_tool = True
        if (isinstance(block, dict) and block.get('type') == 'text'
                and isinstance(block.get('text'), str)):
            texts.append(block['text'])
        elif isinstance(block, str):
            texts.append(block)
    if not saw_non_tool:
        return None
    return '\n'.join(texts)


def parse_window_time(value):
    """Return a UTC window bound through ``pm_session_usage.entry_time``."""
    return pm_session_usage.entry_time(value)


def _empty_kind():
    totals = {'wakes': 0, 'answers': 0}
    for field in pm_session_usage.USAGE_FIELDS:
        totals[field] = 0
    return totals


def _median(values):
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2


def _context_size(totals):
    return (totals.get('input_tokens', 0)
            + totals.get('cache_creation_input_tokens', 0)
            + totals.get('cache_read_input_tokens', 0))


def summarize_file(path, start, end):
    """Return the fixed usage report for one transcript file and UTC window."""
    kinds = {kind: _empty_kind() for kind in KINDS}
    contexts = []
    skipped_lines = 0
    untimed_lines = 0
    entries_outside = 0
    seen_message_ids = set()
    current_kind = None
    try:
        handle = open(path, 'rb')
    except (OSError, ValueError):
        raise Refusal() from None
    with handle:
        try:
            for raw_line in handle:
                line_kind, parsed = pm_session_usage._parse_line(raw_line)
                if line_kind == _SKIP:
                    skipped_lines += 1
                    continue
                if line_kind == _USAGE:
                    entry, _model, totals, message_id = parsed
                    when = pm_session_usage.entry_time(entry.get('timestamp'))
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
                    if current_kind is None:
                        continue
                    bucket = kinds[current_kind]
                    bucket['answers'] += 1
                    for field in pm_session_usage.USAGE_FIELDS:
                        bucket[field] += totals.get(field, 0)
                    contexts.append(_context_size(totals))
                    continue
                if line_kind != _IGNORE:
                    continue
                try:
                    entry = json.loads(raw_line.decode('utf-8'))
                except (UnicodeDecodeError, ValueError):
                    continue
                text = _wake_text(entry)
                if text is None:
                    continue
                when = pm_session_usage.entry_time(entry.get('timestamp'))
                if when is None:
                    untimed_lines += 1
                    continue
                current_kind = classify_wake(text)
                if start <= when <= end:
                    kinds[current_kind]['wakes'] += 1
        except OSError:
            raise Refusal() from None
    return {
        'schema': SCHEMA,
        'kinds': kinds,
        'context_size_median': _median(contexts),
        'context_size_max': max(contexts) if contexts else None,
        'skipped_lines': skipped_lines,
        'untimed_lines': untimed_lines,
        'entries_outside_window': entries_outside,
    }


def _resolve_arguments(args):
    start_text = args.start
    end_text = args.end
    files = list(args.files)
    if start_text is None and end_text is None and len(files) >= 3:
        # Also accept the positional form START END FILE...
        if (parse_window_time(files[0]) is not None
                and parse_window_time(files[1]) is not None):
            start_text, end_text = files[0], files[1]
            files = files[2:]
    if not start_text or not end_text or not files:
        raise Refusal()
    return start_text, end_text, files


def main(argv=None, *, stdout=None, stderr=None):
    """Print one JSON object per file and return 0, or the fixed refusal and 2."""
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    parser = _SilentArgumentParser(
        prog='session_wake_usage.py',
        description='Read-only token usage per wake for session transcripts.',
        add_help=False, allow_abbrev=False)
    parser.add_argument('--start')
    parser.add_argument('--end')
    parser.add_argument('files', nargs='*')
    try:
        args = parser.parse_args(argv)
    except _SilentArgumentError:
        print(REFUSAL, file=err)
        return 2
    try:
        start_text, end_text, files = _resolve_arguments(args)
        start = parse_window_time(start_text)
        end = parse_window_time(end_text)
        if start is None or end is None or end <= start:
            raise Refusal()
        reports = [summarize_file(path, start, end) for path in files]
    except Refusal:
        print(REFUSAL, file=err)
        return 2
    for report in reports:
        out.write(json.dumps(report, sort_keys=True) + '\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
