"""Read-only report of EC2 TIMEOUT remote test receipts in the llmtool state dir."""

import argparse
from collections import Counter
import json
import math
from pathlib import Path
import re
import sys


_TASK_ID_RE = re.compile(r'[0-9a-f]{32}')
_TIMESTAMP_RE = re.compile(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ')
_MODULE_NAME_RE = re.compile(r'test_[a-z0-9_]{1,80}')
_FINAL_WORD_RE = re.compile(
    r'OK|TIMEOUT|NO_FINAL|FAILED|ERROR|'
    r'OK \((?:skipped|expected failures)=[0-9]+'
    r'(?:, (?:skipped|expected failures)=[0-9]+)*\)|'
    r'FAILED \((?:failures|errors|skipped|expected failures|unexpected successes)=[0-9]+'
    r'(?:, (?:failures|errors|skipped|expected failures|unexpected successes)=[0-9]+)*\)'
)


ELAPSED_BANDS = (
    ('<60s', 0, 60),
    ('60s-299s', 60, 300),
    ('300s-599s', 300, 600),
    ('600s-1199s', 600, 1200),
    ('>=1200s', 1200, math.inf),
)


def default_state_dir():
    """Return the default llmtool task state directory."""
    return Path.home() / '.local' / 'state' / 'llmtool' / 'tasks'


def elapsed_band(elapsed_s):
    """Map an elapsed-seconds value to its reporting band."""
    if (isinstance(elapsed_s, bool) or
            not isinstance(elapsed_s, (int, float)) or
            not math.isfinite(elapsed_s) or elapsed_s < 0):
        return 'unknown'
    for label, low, high in ELAPSED_BANDS:
        if low <= elapsed_s < high:
            return label
    return 'unknown'


def _normalize_final_word(word):
    """Return a safe, structured final word or None when malformed."""
    if type(word) is not str or not word or len(word) > 512:
        return None
    if _FINAL_WORD_RE.fullmatch(word) is not None:
        return word
    if word.startswith('ERROR'):
        return 'ERROR'
    if word.endswith('FAILED'):
        return 'FAILED'
    if word.endswith('OK'):
        return 'OK'
    return None


def _split_finished_and_running(modules, final):
    """Return ``(finished, running_module)`` for a TIMEOUT receipt."""
    for index, word in enumerate(final):
        if word == 'TIMEOUT' and index < len(modules):
            return list(zip(modules[:index], final[:index])), modules[index]
    if final and final[-1] == 'NO_FINAL' and len(final) <= len(modules):
        running_index = len(final) - 1
        return list(zip(modules[:running_index], final[:running_index])), modules[running_index]
    finished = list(zip(modules, final))
    if len(final) < len(modules):
        return finished, modules[len(final)]
    return finished, 'UNKNOWN'


def _extract_timeout_receipt(record, receipt):
    """Validate and extract safe, structured fields from a TIMEOUT receipt.

    Returns None when any extracted field is missing or malformed.
    """
    task_id = receipt.get('task_id')
    record_task_id = record.get('task_id')
    if (type(task_id) is not str or
            _TASK_ID_RE.fullmatch(task_id) is None or
            type(record_task_id) is not str or
            _TASK_ID_RE.fullmatch(record_task_id) is None or
            task_id != record_task_id):
        return None

    started_at = receipt.get('started_at')
    ended_at = receipt.get('ended_at')
    if (type(started_at) is not str or
            _TIMESTAMP_RE.fullmatch(started_at) is None or
            type(ended_at) is not str or
            _TIMESTAMP_RE.fullmatch(ended_at) is None):
        return None

    raw_elapsed = receipt.get('elapsed_s')
    if (type(raw_elapsed) not in (int, float) or
            not math.isfinite(raw_elapsed) or raw_elapsed < 0):
        return None

    raw_modules = receipt.get('modules')
    if (type(raw_modules) is not list or not raw_modules or
            any(type(item) is not str or
                _MODULE_NAME_RE.fullmatch(item) is None
                for item in raw_modules) or
            len(set(raw_modules)) != len(raw_modules)):
        return None

    raw_final = receipt.get('final')
    if type(raw_final) is not list or len(raw_final) > len(raw_modules):
        return None
    final = []
    for item in raw_final:
        normalized = _normalize_final_word(item)
        if normalized is None:
            return None
        final.append(normalized)

    modules = list(raw_modules)
    finished, running = _split_finished_and_running(modules, final)

    return {
        'task_id': task_id,
        'started_at': started_at,
        'ended_at': ended_at,
        'elapsed_s': raw_elapsed,
        'elapsed_band': elapsed_band(raw_elapsed),
        'planned_count': len(modules),
        'finished': finished,
        'running_module': running,
    }


def collect_timeout_receipts(state_dir):
    """Scan ``state_dir`` read-only and return summary data for TIMEOUT receipts.

    Returns a dict with ``receipts`` (list of extracted dicts),
    ``by_running_module`` (Counter), ``by_elapsed_band`` (Counter), and
    ``unreadable_count`` (int).
    """
    root = Path(state_dir)
    receipts = []
    by_running_module = Counter()
    by_elapsed_band = Counter()
    unreadable_count = 0

    if not root.exists() or not root.is_dir():
        return {
            'receipts': receipts,
            'by_running_module': by_running_module,
            'by_elapsed_band': by_elapsed_band,
            'unreadable_count': unreadable_count,
        }

    try:
        entries = sorted(root.iterdir(), key=lambda path: path.name)
    except OSError:
        return {
            'receipts': receipts,
            'by_running_module': by_running_module,
            'by_elapsed_band': by_elapsed_band,
            'unreadable_count': 1,
        }

    for entry in entries:
        if entry.name.startswith('.') or not entry.name.endswith('.json'):
            continue
        try:
            raw = entry.read_bytes()
            record = json.loads(raw.decode('utf-8'))
        except (OSError, UnicodeDecodeError, ValueError):
            unreadable_count += 1
            continue

        if not isinstance(record, dict):
            unreadable_count += 1
            continue

        record_task_id = record.get('task_id')
        if type(record_task_id) is not str or _TASK_ID_RE.fullmatch(record_task_id) is None:
            unreadable_count += 1
            continue

        remote_receipts = record.get('remote_test_receipts')
        if remote_receipts is None:
            continue
        if not isinstance(remote_receipts, list):
            unreadable_count += 1
            continue

        record_malformed = False
        record_receipts = []
        for item in remote_receipts:
            if not isinstance(item, dict):
                record_malformed = True
                continue
            if item.get('result') != 'TIMEOUT':
                continue
            extracted = _extract_timeout_receipt(record, item)
            if extracted is None:
                record_malformed = True
                continue
            record_receipts.append(extracted)
        if record_malformed:
            unreadable_count += 1
            continue
        for extracted in record_receipts:
            receipts.append(extracted)
            by_running_module[extracted['running_module']] += 1
            by_elapsed_band[extracted['elapsed_band']] += 1

    return {
        'receipts': receipts,
        'by_running_module': by_running_module,
        'by_elapsed_band': by_elapsed_band,
        'unreadable_count': unreadable_count,
    }


def format_report(summary):
    """Format the collected TIMEOUT receipt summary as plain text."""
    receipts = summary['receipts']
    by_running_module = summary['by_running_module']
    by_elapsed_band = summary['by_elapsed_band']
    unreadable_count = summary['unreadable_count']

    lines = [
        'EC2 Timeout Report',
        f'TIMEOUT receipts: {len(receipts)}',
        f'Unreadable records: {unreadable_count}',
        '',
        'Receipts:',
    ]

    if not receipts:
        lines.append('- (none)')
    else:
        for item in receipts:
            elapsed_text = ('UNKNOWN' if item['elapsed_s'] is None
                            else str(item['elapsed_s']))
            if item['finished']:
                finished_text = ', '.join(
                    f'{module}: {word}' for module, word in item['finished']
                )
            else:
                finished_text = '(none)'
            lines.append(
                f"- task_id={item['task_id']} "
                f"started_at={item['started_at']} "
                f"ended_at={item['ended_at']} "
                f"elapsed_s={elapsed_text} "
                f"planned={item['planned_count']} "
                f"running_module={item['running_module']} "
                f"finished=[{finished_text}]"
            )

    lines.extend(['', 'Totals by running module:'])
    if not by_running_module:
        lines.append('- (none)')
    else:
        for module, count in sorted(by_running_module.items(),
                                    key=lambda pair: (-pair[1], pair[0])):
            lines.append(f'- {module}: {count}')

    lines.extend(['', 'Totals by elapsed-time band:'])
    band_order = [label for label, _, _ in ELAPSED_BANDS] + ['unknown']
    printed_band = False
    for label in band_order:
        count = by_elapsed_band.get(label, 0)
        if count:
            lines.append(f'- {label}: {count}')
            printed_band = True
    if not printed_band:
        lines.append('- (none)')

    return '\n'.join(lines) + '\n'


def parse_args(argv=None):
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        description='Read-only report of EC2 TIMEOUT remote test receipts.'
    )
    parser.add_argument(
        '--state-dir',
        default=None,
        help='Path to the llmtool tasks state directory (defaults to ~/.local/state/llmtool/tasks).',
    )
    return parser.parse_args(argv)


def main(argv=None):
    """Entry point for CLI execution."""
    args = parse_args(argv)
    state_dir = (Path(args.state_dir) if args.state_dir is not None
                 else default_state_dir())
    summary = collect_timeout_receipts(state_dir)
    sys.stdout.write(format_report(summary))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
