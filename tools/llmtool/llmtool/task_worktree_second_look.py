"""Re-run the end-of-Task worktree cleanup on demand (#4025).

The cleanup at a Task's end runs once.  A worktree it could not remove then
(for example because a process used it) would otherwise never be looked at
again, and a later advance of the Task is refused before that cleanup.  This
module offers one command over the same cleanup: it selects Tasks that have
ended, asks ``task_end_worktrees`` for the same decisions through the same
single lifecycle removal gate, and either lists what would be removed or, only
when asked explicitly, removes it.

An earlier link of a ``continues`` line counts as ended when the last link of
that line has ended, merged or not (advisor ruling).  While that last link is
open, the cleanup keeps the worktree as unfinished with its existing reason.
A genuinely open Task is refused before any worktree is read.

Nothing here saves, removes or writes: removal is the cleanup module's
lifecycle path, and a dry run returns the cleanup's plan without calling it.
"""

from __future__ import annotations

import json
import sys

from . import task_end_worktrees


TASK_NOT_ENDED = 'TASK_NOT_ENDED'
TASK_NOT_FOUND = 'TASK_NOT_FOUND'
TASK_RECORDS_UNAVAILABLE = 'TASK_RECORDS_UNAVAILABLE'
WORKTREE_SECOND_LOOK_ARGS_INVALID = 'WORKTREE_SECOND_LOOK_ARGS_INVALID'
WORKTREE_CLEANUP_FAILED = 'WORKTREE_CLEANUP_FAILED'
# A Task whose worktree cleanup could not judge its worktrees is kept, never
# reported as an empty success.
WORKTREE_CLEANUP_UNJUDGED = 'WORKTREE_CLEANUP_UNJUDGED'


def _read_records(store):
    """(readable records, unreadable IDs) from the store, fail closed per ID."""
    records, unreadable = [], []
    for task_id in store.task_ids():
        try:
            record = store.get(task_id)
        except Exception:
            unreadable.append(task_id)
            continue
        if (type(record) is not dict or record.get('task_id') != task_id):
            unreadable.append(task_id)
            continue
        records.append(record)
    return records, unreadable


def _empty_summary(dry_run):
    summary = {'deleted': [], 'kept': [], 'naming_incomplete': False}
    if dry_run:
        summary['would_delete'] = []
    return summary


def _unjudged_summary(record, dry_run):
    """Kept entries for a Task whose cleanup could not judge its worktrees.

    The Task's worktree names come from its record, so the answer still lists
    what was kept and why instead of a successful empty result.
    """
    summary = _empty_summary(dry_run)
    try:
        naming = task_end_worktrees.worktree_names(record)
    except Exception:
        return summary
    summary['kept'] = [{'kind': entry.kind, 'name': entry.name,
                        'reason': WORKTREE_CLEANUP_UNJUDGED}
                       for entry in naming.entries]
    summary['naming_incomplete'] = bool(naming.naming_incomplete)
    return summary


def _selected(record, records):
    """True when the Task itself ended or its whole line has ended."""
    return bool(task_end_worktrees._record_ended(record) or
                task_end_worktrees.task_ended_by_line(record, records))


def _cleanup_one(record, records, store, *, dry_run, cleanup):
    """Run one Task's same end cleanup; None means it could not judge them."""
    line_ended, last_task = task_end_worktrees.line_end(record, records)
    own_ended = task_end_worktrees._record_ended(record)
    ended = bool(own_ended or line_ended)
    # A Task with an end of its own keeps its own end, so the cleanup reads its
    # own merge evidence; only a Task without one takes the later link's end.
    if own_ended or last_task == record.get('task_id'):
        last_task = None
    return cleanup(record, store, ended_task_id=last_task, ended=ended,
                   dry_run=dry_run, strict=True)


def _default_cleanup(record, store, **kwargs):
    from . import task_submission_cli
    return task_submission_cli.cleanup_task_worktrees(record, store, **kwargs)


def _print(value, stdout=None):
    rendered = json.dumps(value, ensure_ascii=True, sort_keys=True,
                          separators=(',', ':'), allow_nan=False)
    stream = sys.stdout if stdout is None else stdout
    stream.write(rendered + '\n')
    stream.flush()


def second_look(store, *, task_id=None, every_ended=False, execute=False,
                cleanup=None):
    """List, or with ``execute`` remove, one ended Task's cleanup again.

    ``task_id`` selects one Task and ``every_ended`` selects the sweep; exactly
    one is required.  An open Task selected by ID is refused with
    ``TASK_NOT_ENDED`` before any cleanup runs.  A sweep answers per Task and a
    failure of one Task never stops the others.
    """
    dry_run = execute is not True
    if (task_id is None) == (every_ended is not True):
        return {'dry_run': dry_run, 'code': WORKTREE_SECOND_LOOK_ARGS_INVALID,
                'tasks': []}
    cleanup = _default_cleanup if cleanup is None else cleanup
    try:
        records, unreadable = _read_records(store)
    except Exception:
        return {'dry_run': dry_run, 'code': TASK_RECORDS_UNAVAILABLE, 'tasks': []}
    if unreadable:
        # A Task that cannot be read could be a later link of any line: fail
        # closed rather than remove a worktree another open Task may still use.
        return {'dry_run': dry_run, 'code': TASK_RECORDS_UNAVAILABLE,
                'unreadable': list(unreadable), 'tasks': []}
    if task_id is not None:
        record = next((item for item in records
                       if item.get('task_id') == task_id), None)
        if record is None:
            return {'task_id': task_id, 'dry_run': dry_run,
                    'code': TASK_NOT_FOUND, 'tasks': []}
        if not _selected(record, records):
            return {'task_id': task_id, 'dry_run': dry_run,
                    'code': TASK_NOT_ENDED, **_empty_summary(dry_run)}
        try:
            summary = _cleanup_one(record, records, store, dry_run=dry_run,
                                   cleanup=cleanup)
        except Exception:
            return {'task_id': task_id, 'dry_run': dry_run,
                    'code': WORKTREE_CLEANUP_FAILED, **_empty_summary(dry_run)}
        if summary is None:
            summary = _unjudged_summary(record, dry_run)
        return {'task_id': task_id, 'dry_run': dry_run, **summary}
    entries, failed = [], False
    for record in records:
        if not _selected(record, records):
            continue
        entry = {'task_id': record.get('task_id')}
        try:
            summary = _cleanup_one(record, records, store, dry_run=dry_run,
                                   cleanup=cleanup)
        except Exception:
            entry['code'] = WORKTREE_CLEANUP_FAILED
            failed = True
        else:
            if summary is None:
                summary = _unjudged_summary(record, dry_run)
            entry.update(summary)
        entries.append(entry)
    result = {'all': True, 'dry_run': dry_run, 'tasks': entries}
    if failed:
        result['code'] = WORKTREE_CLEANUP_FAILED
    return result


def run(args, *, store=None, stdout=None):
    """CLI handler for ``task worktree-second-look``."""
    from .task_store import TaskStore
    store = TaskStore() if store is None else store
    result = second_look(
        store, task_id=getattr(args, 'task_id', None),
        every_ended=getattr(args, 'all', False) is True,
        execute=getattr(args, 'execute', False) is True)
    _print(result, stdout=stdout)
    failed = (result.get('code') is not None or
              any('code' in entry for entry in result.get('tasks', ())))
    return 1 if failed else 0
