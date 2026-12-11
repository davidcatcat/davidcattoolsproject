"""#4026: the PM command that ends dead Developer-run Tasks as a group.

``task dead-run-closure`` names the Tasks of one PM session that
``dead_run_closure`` reports safe to end. Without ``--execute`` it only prints
that report, including the count of left-out Tasks by reason, and writes
nothing. With ``--execute`` it ends each named Task through the same
abandonment and worktree handling as ``task abandon``, one Task at a time. A
Task that changed after it was named, or that fails to end, is reported with
its code and never stops the others; the command then exits 1.
"""

import io
import json
import re
from types import SimpleNamespace

from .errors import LLMToolError
from . import active_pm_inbox
from . import dead_run_closure
from . import task_submission_cli
from .task_store import TaskStore

COMMAND = 'dead-run-closure'
ABANDON_REASON = ('task dead-run-closure: Developer run ended without a '
                  'stored result')
_FALLBACK_CODE = 'DEAD_RUN_CLOSURE_WRITE_FAILED'


def add_dead_run_closure_parser(subparsers):
    """Register the PM command as one task action."""
    parser = subparsers.add_parser(
        COMMAND,
        help=('Report the Tasks whose Developer run ended without a stored '
              'result, or end them as a group with --execute'))
    parser.add_argument('--pm-session', required=True,
                        help='native PM session UUID (or stored pm- session ID)')
    parser.add_argument('--execute', '--end', dest='execute', action='store_true',
                        default=False,
                        help=('end the named Tasks; without it nothing is written'))
    return parser


def _read_records(store):
    """(every record by ID, unreadable Task IDs).

    Every record is passed to the classifier so a Task of another session that
    continues, repairs or replaces a candidate still protects it. The report
    then keeps only the given session's candidates.
    """
    records, unreadable = {}, []
    for task_id in store.task_ids():
        try:
            record = store.get(task_id)
        except Exception:
            unreadable.append(task_id)
            continue
        if type(record) is dict:
            records[task_id] = record
    return records, unreadable


def _session_report(report, records, pm_session, unreadable):
    """Keep the given session's left-out Tasks; add unreadable ones as DOUBT."""
    session_ids = {task_id for task_id, record in records.items()
                   if record.get('pm_session_id') == pm_session}
    left_out = [dict(item) for item in report['left_out']
                if item['task_id'] is None or item['task_id'] in session_ids]
    left_out.extend({'task_id': task_id, 'reason': dead_run_closure.DOUBT}
                    for task_id in unreadable)
    left_out.sort(key=lambda item: (item['task_id'] is None,
                                    item['task_id'] or '', item['reason']))
    report = dict(report)
    report['left_out'] = left_out
    report['doubt'] = sum(1 for item in left_out
                          if item['reason'] == dead_run_closure.DOUBT)
    report['scanned'] = len(session_ids) + len(unreadable)
    return report


def _left_out_by_reason(report):
    counts = {}
    for item in report['left_out']:
        reason = item['reason']
        counts[reason] = counts.get(reason, 0) + 1
    return counts


def _report(report, pm_session, execute):
    """The printed result; the dry-run keys stay the same in both modes."""
    counts = _left_out_by_reason(report)
    result = {
        'command': COMMAND,
        'pm_session_id': pm_session,
        'execute': execute,
        'safe_to_end': list(report['safe_to_end']),
        'end': list(report['end']),
        'would_end': list(report['safe_to_end']),
        'would_end_count': len(report['safe_to_end']),
        'none_to_end': not report['safe_to_end'],
        'left_out': list(report['left_out']),
        'left_out_count': len(report['left_out']),
        'left_out_by_reason': counts,
        'left_out_counts': dict(counts),
        'doubt': report['doubt'],
        'scanned': report['scanned'],
    }
    if execute:
        result.update(ended=[], ended_count=0, changed=[], failed=[],
                      not_all_ended=False)
    return result


def _error_code(exc):
    for name in ('task_store_error_code', 'completion_code', 'code'):
        code = getattr(exc, name, None)
        if type(code) is str and re.fullmatch(r'[A-Z0-9_]{1,64}', code):
            return code
    return _FALLBACK_CODE


class _ExpectedStore:
    """Forward the single-abandon path with this Task's named record digest."""

    def __init__(self, store, expected_record_sha256):
        self._store = store
        self._expected_record_sha256 = expected_record_sha256

    def __getattr__(self, name):
        return getattr(self._store, name)

    def abandon(self, task_id, *, pm_session_id, reason):
        return self._store.abandon(
            task_id, pm_session_id=pm_session_id, reason=reason,
            expected_record_sha256=self._expected_record_sha256)


def _abandon_one(store, task_id, record, pm_session):
    """End one named Task exactly as ``task abandon`` does, worktrees included."""
    output = io.StringIO()
    args = SimpleNamespace(task_id=task_id, pm_session=pm_session,
                           reason=ABANDON_REASON)
    task_submission_cli.run_task_abandon(
        args, store=_ExpectedStore(store, record.get('record_sha256')),
        stdout=output)
    return json.loads(output.getvalue())


def run_task_dead_run_closure(args, *, store=None, stdout=None):
    """Report, or with --execute end, the dead-run Tasks of one PM session."""
    store = TaskStore() if store is None else store
    pm_session = active_pm_inbox.pm_session_key(args.pm_session)
    execute = getattr(args, 'execute', False) is True
    records, unreadable = _read_records(store)
    report = dead_run_closure.dead_run_closure(
        list(records.values()), pm_session)
    report = _session_report(report, records, pm_session, unreadable)
    result = _report(report, pm_session, execute)
    if execute:
        for task_id in report['safe_to_end']:
            try:
                ended = _abandon_one(store, task_id, records[task_id],
                                     pm_session)
            except LLMToolError as exc:
                code = _error_code(exc)
                if code == 'TASK_RECORD_CHANGED':
                    result['changed'].append({'task_id': task_id, 'code': code})
                else:
                    result['failed'].append({'task_id': task_id, 'code': code})
                continue
            except Exception:
                result['failed'].append({'task_id': task_id,
                                         'code': _FALLBACK_CODE})
                continue
            result['ended'].append(ended)
        result['ended_count'] = len(result['ended'])
        result['not_all_ended'] = bool(result['changed'] or result['failed'])
    task_submission_cli._print(result, stdout=stdout)
    if execute and result['not_all_ended']:
        return 1
    return 0


# Short aliases for callers that name the command after its module.
run_dead_run_closure = run_task_dead_run_closure
add_parser = add_dead_run_closure_parser
