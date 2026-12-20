"""Read-only per-Task usage export as CSV for one UTC window.

Run as ``python -m llmtool.usage_export --start T --end T`` with each time in
``YYYY-MM-DDTHH:MM:SSZ``. The TaskStore is read only through its public scan
interface, and every stored usage entry whose own time lies in the window
(both bounds inclusive) becomes one CSV row. An entry with no time of its own
uses its Task record's update time.

The output carries only the UTC day, Task id, role, provider profile or
reviewer route, stored model, token counts, usage state and reason code, and
the entry's stored state. It never carries request or response text, review
text, reports, diffs, artifacts, paths, D6 roots, native session ids, account
names or emails. The command writes nothing to the store or anywhere else.
"""

import argparse
import csv
from datetime import timezone
import sys

# Fixed refusals: printed alone on stderr, with nothing on stdout.
ARGS_INVALID = 'USAGE_EXPORT_ARGS_INVALID'
WINDOW_TIME_INVALID = 'USAGE_EXPORT_WINDOW_TIME_INVALID'
WINDOW_ORDER_INVALID = 'USAGE_EXPORT_WINDOW_ORDER_INVALID'
TASK_STORE_UNREADABLE = 'USAGE_EXPORT_TASK_STORE_UNREADABLE'
REFUSALS = frozenset((ARGS_INVALID, WINDOW_TIME_INVALID,
                      WINDOW_ORDER_INVALID, TASK_STORE_UNREADABLE))

# Printed as one line on stderr when the store refuses a record.
SKIPPED_RECORDS_CODE = 'USAGE_EXPORT_SKIPPED_RECORDS'

ROLE_PM = 'pm'
ROLE_DEVELOPER = 'developer'
ROLE_REVIEWER = 'reviewer'
ROLE_HIGH_DEBUG = 'high_debug'
ROLES = (ROLE_PM, ROLE_DEVELOPER, ROLE_REVIEWER, ROLE_HIGH_DEBUG)

USAGE_TOKEN_FIELDS = (
    'prompt_tokens', 'completion_tokens', 'total_tokens',
    'cached_prompt_tokens', 'reasoning_tokens', 'tool_calls',
)

COLUMNS = (
    'day', 'task_id', 'role', 'provider_or_route', 'model',
    *USAGE_TOKEN_FIELDS,
    'usage_state', 'usage_reason', 'entry_state',
)


class Refusal(Exception):
    """A whole-command refusal; ``code`` is the only diagnostic detail."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


class _SilentArgumentError(Exception):
    """Raised when argument parsing fails, without echoing input."""


class _SilentArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        raise _SilentArgumentError()


def parse_window_time(value):
    """Return ``YYYY-MM-DDTHH:MM:SSZ`` as an aware UTC datetime, else None."""
    from .pm_usage_window_cli import parse_window_time as parse_cli_time
    return parse_cli_time(value)


def parse_window(start_text, end_text):
    """Return ``(start, end)``; refuse a malformed time or an end not after start."""
    start = parse_window_time(start_text)
    end = parse_window_time(end_text)
    if start is None or end is None:
        raise Refusal(WINDOW_TIME_INVALID)
    if end <= start:
        raise Refusal(WINDOW_ORDER_INVALID)
    return start, end


def _text(value):
    return value if type(value) is str else ''


def _parse_time(value):
    stamp = parse_window_time(value)
    return stamp if stamp is not None else None


def _model(usage, fallback):
    if type(usage) is dict:
        served = usage.get('served_model')
        if type(served) is str and served:
            return served
    return _text(fallback)


def _count(usage, field):
    if type(usage) is not dict:
        return ''
    value = usage.get(field)
    if value is None:
        return ''
    return value


def _make_row(when, task_id, role, provider_or_route, model, usage,
              usage_state, usage_reason, entry_state):
    row = {
        'day': when.astimezone(timezone.utc).strftime('%Y-%m-%d'),
        'task_id': task_id,
        'role': role,
        'provider_or_route': _text(provider_or_route),
        'model': _model(usage, model),
        'usage_state': usage_state,
        'usage_reason': _text(usage_reason),
        'entry_state': _text(entry_state),
    }
    for field in USAGE_TOKEN_FIELDS:
        row[field] = _count(usage, field)
    return row


def record_rows(record, task_id, start, end):
    """Return ``[(when, row), ...]`` for one Task record inside the window."""
    if type(record) is not dict:
        return []
    record_time = _parse_time(record.get('updated_at'))
    rows = []

    def add(when, role, provider_or_route, model, usage, usage_state,
            usage_reason, entry_state):
        if when is None or when < start or when > end:
            return
        rows.append((when, _make_row(
            when, task_id, role, provider_or_route, model, usage,
            usage_state, usage_reason, entry_state)))

    # The PM step's own usage has no timestamp of its own: the record's
    # update time places it.
    pm_usage = record.get('usage')
    add(record_time, ROLE_PM, record.get('pm_provider_profile'),
        record.get('pm_model'), pm_usage,
        'REPORTED' if type(pm_usage) is dict else 'UNKNOWN', '',
        record.get('state'))

    developer = record.get('developer')
    if type(developer) is dict:
        dev_usage = developer.get('usage')
        dev_time = _parse_time(developer.get('created_at')) or record_time
        add(dev_time, ROLE_DEVELOPER, developer.get('provider_profile'),
            developer.get('model'), dev_usage,
            'REPORTED' if type(dev_usage) is dict else 'UNKNOWN', '',
            developer.get('state'))

    claims = record.get('review_dispatch_claim')
    if type(claims) is dict:
        claims = [claims]
    elif type(claims) is not list:
        claims = []
    for item in claims:
        if type(item) is not dict:
            continue
        usage = item.get('usage')
        if type(usage) is dict:
            usage_state, usage_reason, row_usage = 'REPORTED', '', usage
        elif 'usage_unknown' in item:
            unknown = item.get('usage_unknown')
            usage_state = 'UNKNOWN'
            usage_reason = (unknown.get('reason')
                            if type(unknown) is dict else '')
            row_usage = None
        elif 'usage' in item:
            usage_state, usage_reason, row_usage = 'UNKNOWN', '', None
        else:
            continue
        claim_time = (_parse_time(item.get('updated_at')) or
                      _parse_time(item.get('claimed_at')) or record_time)
        route = (_text(item.get('reviewer_route')) or
                 _text(item.get('reviewer')))
        add(claim_time, ROLE_REVIEWER, route, '', row_usage,
            usage_state, usage_reason, item.get('state'))

    entries = record.get('high_debug')
    if type(entries) is list:
        for item in entries:
            if type(item) is not dict:
                continue
            usage = item.get('usage')
            if usage == 'UNKNOWN':
                usage_state = 'UNKNOWN'
                usage_reason = item.get('usage_reason')
                row_usage = None
            elif type(usage) is dict:
                usage_state, usage_reason, row_usage = 'REPORTED', '', usage
            else:
                continue
            entry_time = _parse_time(item.get('recorded_at')) or record_time
            fallback_model = (_text(item.get('model_observed')) or
                              _text(item.get('model_requested')))
            add(entry_time, ROLE_HIGH_DEBUG, '', fallback_model, row_usage,
                usage_state, usage_reason, item.get('status'))

    return rows


def build_rows(store, start, end):
    """Return ``(rows, skipped_count)`` from ``store.scan_records()``.

    A store read failure refuses the whole command; a record the store
    refuses to read is skipped and counted. Nothing is written.
    """
    try:
        entries = list(store.scan_records())
    except Exception:
        raise Refusal(TASK_STORE_UNREADABLE) from None
    collected = []
    skipped = 0
    for sequence, entry in enumerate(entries):
        if type(entry) is not tuple or len(entry) != 3:
            skipped += 1
            continue
        task_id, record, error = entry
        if error is not None or type(record) is not dict:
            skipped += 1
            continue
        for when, row in record_rows(record, task_id, start, end):
            collected.append((when, task_id, row['role'], sequence, row))
    collected.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
    return [item[4] for item in collected], skipped


def main(argv=None, *, store=None, stdout=None, stderr=None):
    """Print CSV rows and return 0, or print a refusal code and return 2."""
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    parser = _SilentArgumentParser(
        prog='python -m llmtool.usage_export',
        description='Read-only per-Task token usage CSV for one UTC window.',
        add_help=False, allow_abbrev=False)
    parser.add_argument('--start', required=True)
    parser.add_argument('--end', required=True)
    try:
        args = parser.parse_args(argv)
    except _SilentArgumentError:
        print(ARGS_INVALID, file=err)
        return 2
    try:
        start, end = parse_window(args.start, args.end)
    except Refusal as refusal:
        print(refusal.code, file=err)
        return 2
    if store is None:
        try:
            from .task_store import TaskStore
            store = TaskStore()
        except Exception:
            print(TASK_STORE_UNREADABLE, file=err)
            return 2
    try:
        rows, skipped = build_rows(store, start, end)
    except Refusal as refusal:
        print(refusal.code, file=err)
        return 2
    writer = csv.writer(out, lineterminator='\n')
    writer.writerow(COLUMNS)
    for row in rows:
        writer.writerow([row[column] for column in COLUMNS])
    if skipped:
        print(SKIPPED_RECORDS_CODE + '=' + str(skipped), file=err)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
