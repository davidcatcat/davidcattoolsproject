"""Read-only report of EC2 TIMEOUT remote test receipts in the llmtool state dir."""

import argparse
from collections import Counter
import json
import math
from pathlib import Path
import sys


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


def _running_module(modules, final):
    """Return the first planned module with no final result, or UNKNOWN."""
    if len(final) < len(modules):
        return modules[len(final)]
    return 'UNKNOWN'


def _extract_timeout_receipt(record, receipt, fallback_task_id):
    """Extract only safe, structured fields from a TIMEOUT receipt."""
    task_id = receipt.get('task_id')
    if not isinstance(task_id, str) or not task_id:
        record_task_id = record.get('task_id')
        task_id = (record_task_id
                   if isinstance(record_task_id, str) and record_task_id
                   else fallback_task_id)

    started_at = receipt.get('started_at')
    if not isinstance(started_at, str) or not started_at:
        started_at = 'UNKNOWN'

    ended_at = receipt.get('ended_at')
    if not isinstance(ended_at, str) or not ended_at:
        ended_at = 'UNKNOWN'

    raw_elapsed = receipt.get('elapsed_s')
    if (isinstance(raw_elapsed, bool) or
            not isinstance(raw_elapsed, (int, float)) or
            not math.isfinite(raw_elapsed) or raw_elapsed < 0):
        elapsed_s = None
    else:
        elapsed_s = raw_elapsed

    raw_modules = receipt.get('modules')
    modules = (list(raw_modules)
               if isinstance(raw_modules, list) and
               all(isinstance(item, str) for item in raw_modules)
               else [])

    raw_final = receipt.get('final')
    final = (list(raw_final)
             if isinstance(raw_final, list) and
             all(isinstance(item, str) for item in raw_final)
             else [])

    finished = list(zip(modules, final))
    running = _running_module(modules, final)

    return {
        'task_id': task_id,
        'started_at': started_at,
        'ended_at': ended_at,
        'elapsed_s': elapsed_s,
        'elapsed_band': elapsed_band(elapsed_s),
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

        remote_receipts = record.get('remote_test_receipts')
        if remote_receipts is None:
            continue
        if not isinstance(remote_receipts, list):
            unreadable_count += 1
            continue

        record_malformed = False
        for item in remote_receipts:
            if not isinstance(item, dict):
                record_malformed = True
                continue
            if item.get('result') != 'TIMEOUT':
                continue
            extracted = _extract_timeout_receipt(record, item, entry.stem)
            receipts.append(extracted)
            by_running_module[extracted['running_module']] += 1
            by_elapsed_band[extracted['elapsed_band']] += 1
        if record_malformed:
            unreadable_count += 1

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
