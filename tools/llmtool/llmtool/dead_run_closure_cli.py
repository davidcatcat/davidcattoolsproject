"""#4026: the PM command that ends dead Developer-run Tasks as a group.

``task dead-run-closure`` names the Tasks of one PM session that
``dead_run_closure`` reports safe to end. Without ``--execute`` it only prints
that report, including the count of left-out Tasks by reason, and writes
nothing. With ``--execute`` it ends each named Task through the same
abandonment and worktree handling as ``task abandon``, one Task at a time. A
Task that changed after it was named, or that fails to end, is reported with
its code and never stops the others; the command then exits 1.

For another PM session that is shown gone, a Task named by the caller whose run
has an unknown outcome can be ended too: this module then reads whether the
Task's worktree is recorded as removed and is absent, and ``dead_run_closure``
decides with that fact, the run's place and its age.
"""

import io
import json
import os
from pathlib import Path
import re
from types import SimpleNamespace

from .errors import LLMToolError
from . import active_pm_inbox
from . import dead_run_closure
from . import idle_route_reminder
from . import pm_caller, pm_session_liveness
from . import task_end_worktrees
from . import task_submission_cli
from .task_store import TaskStore

COMMAND = 'dead-run-closure'
SESSION_NOT_GONE = 'DEAD_RUN_CLOSURE_SESSION_NOT_GONE'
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
                        help='target session UUID or stored pm- ID. Foreign sessions '
                             'refuse with ' + SESSION_NOT_GONE + ' unless shown gone')
    parser.add_argument('--caller-pm-session', help='caller session (defaults to runtime)')
    parser.add_argument('--execute', '--end', dest='execute', action='store_true',
                        default=False,
                        help='end only explicitly listed Tasks (requires --task or --tasks)')
    parser.add_argument('--task', '--task-id', '--task-ids', dest='task_ids',
                        action='append', default=None, metavar='TASK_ID',
                        help=('end only these Task IDs (repeatable); the others '
                              'are reported with their reason and not ended'))
    parser.add_argument('--tasks', dest='tasks', nargs='+', default=None,
                        metavar='TASK_ID',
                        help='end only these Task IDs')
    parser.add_argument('--only', dest='only', nargs='+', default=None,
                        metavar='TASK_ID',
                        help='end only these Task IDs')
    return parser


def _requested_tasks(args):
    """The Task IDs the caller named, or None when no list was given."""
    named = []
    given = False
    for name in ('task_ids', 'tasks', 'task', 'task_id', 'only',
                 'requested', 'requested_tasks'):
        value = getattr(args, name, None)
        if value is None:
            continue
        given = True
        if type(value) is str:
            named.append(value)
        elif isinstance(value, (list, tuple, set, frozenset)):
            named.extend(item for item in value if type(item) is str)
    if not given:
        return None
    unique = []
    for task_id in named:
        if task_id not in unique:
            unique.append(task_id)
    # An empty default list means no selection, not "select nothing".
    return unique or None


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


def _worktree_removed(record):
    """True when the lifecycle record of every Developer worktree the Task names
    says removed and its folder is absent; any doubt is False."""
    try:
        developer = record['developer']
        holders = (record.get('completion'), developer,
                   developer.get('direct_result_callback'))
        names = [holder['executor_task_id'] for holder in holders
                 if holder is not None and 'executor_task_id' in holder]
        common_dir = task_submission_cli._task_worktree_evidence(record)['common_dir']
        if (not names or not os.path.isabs(common_dir) or
                os.path.basename(common_dir) != '.git'):
            return False
        for name in names:
            if not task_end_worktrees._safe_name(name):
                return False
            stored = task_end_worktrees._read_registry_record(
                Path(common_dir) / task_end_worktrees.REGISTRY_DIR_NAME / (name + '.json'))
            if (not task_end_worktrees._valid_registration(stored, name) or
                    stored.get('project_id') != record.get('project_id') or
                    not task_end_worktrees._already_gone(stored)):
                return False
        return True
    except Exception:
        return False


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


def _report(report, pm_session, execute, requested=None, decision_left_out=None):
    """The printed result; the dry-run keys stay the same in both modes."""
    counts = _left_out_by_reason(report)
    safe_to_end = list(report['safe_to_end'])
    if requested is None:
        selected = list(safe_to_end)
        named_left_out = []
    else:
        wanted = set(requested)
        selected = [task_id for task_id in safe_to_end if task_id in wanted]
        selected_set = set(selected)
        reasons = {}
        for item in list(decision_left_out or ()) + list(report['left_out']):
            task_id = item['task_id']
            if task_id is not None:
                reasons.setdefault(task_id, item['reason'])
        named_left_out = [
            {'task_id': task_id,
             'reason': reasons.get(task_id, dead_run_closure.DOUBT)}
            for task_id in requested if task_id not in selected_set]
    result = {
        'command': COMMAND,
        'pm_session_id': pm_session,
        'execute': execute,
        'safe_to_end': safe_to_end,
        'selected': list(selected),
        'end': list(selected),
        'would_end': list(selected),
        'would_end_count': len(selected),
        'none_to_end': not selected,
        'requested': list(requested) if requested is not None else [],
        'named_left_out': named_left_out,
        'requested_left_out': list(named_left_out),
        'skipped': list(named_left_out),
        'not_ended': list(named_left_out),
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
    try:
        caller = pm_caller.resolve_caller_session(getattr(args, 'caller_pm_session', None))
        refusal = pm_caller.fence_refusal_code(caller)
    except pm_caller.PMCallerRefused as exc:
        refusal = exc.code
    if refusal:
        task_submission_cli._print({'code': refusal}, stdout=stdout)
        return 1
    records, unreadable = _read_records(store)
    requested = _requested_tasks(args)
    removed_worktrees = frozenset()
    if caller != pm_session:
        targets = [record for record in records.values()
                   if record.get('pm_session_id') == pm_session]
        if not pm_session_liveness.session_shown_gone(pm_session, targets):
            task_submission_cli._print({'code': SESSION_NOT_GONE}, stdout=stdout)
            return 1
        removed_worktrees = frozenset(
            task_id for task_id in requested or ()
            if task_id in records and _worktree_removed(records[task_id]))
    if execute and not requested:
        task_submission_cli._print({'code': 'DEAD_RUN_CLOSURE_TASKS_REQUIRED'}, stdout=stdout)
        return 1
    decision = dead_run_closure.dead_run_closure(
        list(records.values()), pm_session,
        removed_worktrees=removed_worktrees, now=idle_route_reminder._now())
    report = _session_report(decision, records, pm_session, unreadable)
    result = _report(report, pm_session, execute, requested,
                     decision_left_out=decision['left_out'])
    if execute:
        for task_id in result['end']:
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
