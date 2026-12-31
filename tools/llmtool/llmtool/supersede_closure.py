"""#3364 B: end Tasks whose PR was closed without merge and whose work was replaced.

A Task of a PR that GitHub closed without a merge stays open after its work
has clearly been replaced, so it keeps a D6 and a board row alive. This module
selects such Tasks and ends each one through the existing TaskStore
abandonment writer (TaskStore.abandon) with one fixed reason. It adds no Task
state and no record field.

A Task is selected only when all of these hold:

* it belongs to the caller's PM session;
* its bound PR is CLOSED and not merged. The bound PR is the Task's own
  published PR; a repair, PSC or review Task has none, so it is the PR of the
  Task it continues (the ``continues`` link) or of the Task whose review repair
  claim names it. A branch name is never used;
* a successor PR merged (the bound PR of a Task whose lineage ``replaces``
  names this Task) or the Task's Issue is closed;
* no other Task continues it;
* its lineage is ended (CLOSED, DROPPED, STOPPED, FAILED_FINAL) or absent;
* no open Task names it in ``replaces``;
* it is not already terminal (abandoned, merged_into marker, COMPLETED);
* no merge attempt of its own is recorded.

GitHub is only read (PR state, merged state, Issue state), through a runner of
the repository's verified AI gh reader. Any read doubt skips the Task and is
counted. Nothing is ever written to GitHub, Git or a D6. A dry run (the
default) writes nothing at all.

#3589: an execute run that stops before the end records the first Task it could
not finish in an owner-private sidecar file beside the Task records. That cursor
is not Task state and no record field carries it. The next run starts at that
Task, so consecutive runs together visit every candidate Task while one run
stays inside the read cap. Each PM session keeps its own cursor file, so another
session's run never overwrites or clears it. A missing, unreadable or malformed
cursor is a fresh start.
"""

import hashlib
import json
import os
import re
import stat
import tempfile

SUPERSEDE_CLOSURE_MAX = 50
SUPERSEDE_CLOSURE_ARGS_INVALID = 'SUPERSEDE_CLOSURE_ARGS_INVALID'
SUPERSEDE_CLOSURE_READ_DOUBT = 'SUPERSEDE_CLOSURE_READ_DOUBT'
SUPERSEDE_CLOSURE_RECORD_CHANGED = 'SUPERSEDE_CLOSURE_RECORD_CHANGED'
SUPERSEDE_CLOSURE_FAILED = 'SUPERSEDE_CLOSURE_FAILED'
# The record-version refusal code of TaskStore.abandon(expected_record_sha256=...).
TASK_RECORD_CHANGED = 'TASK_RECORD_CHANGED'

MAX_GITHUB_READS = 200
# #3589: the rotating start cursor of consecutive execute runs.
PROGRESS_FILE = '.supersede-closure-progress'
_PROGRESS_SCHEMA = 1
_PROGRESS_MAX_BYTES = 4096
MAX_REPORTED_FOREIGN = 50
_MAX_CHAIN = 64
_MAX_NUMBER = 999999999
_MAX_OUTPUT = 1024 * 1024
_LINEAGE_ENDED = ('CLOSED', 'DROPPED', 'STOPPED', 'FAILED_FINAL')
_REPO = re.compile(r'[A-Za-z0-9._-]{1,100}/[A-Za-z0-9._-]{1,100}')
_OK, _SKIP, _DOUBT, _NO_PR = 'OK', 'SKIP', 'DOUBT', 'NO_PR'


def supersede_reason(pr):
    """The one fixed printable reason an ended Task records."""
    return f'supersede closure: PR #{pr} was closed without merge and its work was replaced'


class _Doubt(Exception):
    """A GitHub read that cannot be trusted; the Task is skipped."""


def _valid_number(value):
    return type(value) is int and 1 <= value <= _MAX_NUMBER


class _Reader:
    """Read-only GitHub reader: PR state and Issue state, cached, bounded."""

    def __init__(self, gh_runner, root, repo):
        self._runner, self._root, self._repo = gh_runner, root, repo
        self._cache, self._calls = {}, 0

    @property
    def exhausted(self):
        """True once this run may trust no further uncached GitHub read."""
        return self._calls >= MAX_GITHUB_READS

    def pr(self, number):
        """'OPEN', 'CLOSED_UNMERGED' or 'MERGED'; raises _Doubt otherwise."""
        return self._get('pr', number, 'number,state,mergedAt')

    def issue(self, number):
        """'OPEN' or 'CLOSED'; raises _Doubt otherwise."""
        return self._get('issue', number, 'number,state')

    def _get(self, kind, number, fields):
        key = (kind, number)
        if key not in self._cache:
            try:
                self._cache[key] = self._fetch(kind, number, fields)
            except Exception:
                self._cache[key] = None
        if self._cache[key] is None:
            raise _Doubt
        return self._cache[key]

    def _fetch(self, kind, number, fields):
        if (not _valid_number(number) or type(self._repo) is not str or
                _REPO.fullmatch(self._repo) is None or self._calls >= MAX_GITHUB_READS):
            raise _Doubt
        self._calls += 1
        result = self._runner(self._root, [kind, 'view', str(number), '--repo', self._repo,
                                           '--json', fields])
        if getattr(result, 'returncode', 1) != 0:
            raise _Doubt
        raw = getattr(result, 'stdout', None)
        if type(raw) is bytes:
            raw = raw.decode('utf-8')
        if type(raw) is not str or len(raw) > _MAX_OUTPUT:
            raise _Doubt
        value = json.loads(raw)
        if type(value) is not dict or value.get('number') != number:
            raise _Doubt
        state, merged_at = value.get('state'), value.get('mergedAt')
        if kind == 'issue':
            if state not in ('OPEN', 'CLOSED'):
                raise _Doubt
            return state
        if state == 'OPEN' and merged_at is None:
            return 'OPEN'
        if state == 'CLOSED' and merged_at is None:
            return 'CLOSED_UNMERGED'
        if state == 'MERGED' and type(merged_at) is str and merged_at:
            return 'MERGED'
        raise _Doubt


def _read(store, task_id):
    """(record, doubt): no such Task is (None, False); an unreadable one is (None, True)."""
    from .task_store import _TaskNotFound
    try:
        record = store.get(task_id)
    except _TaskNotFound:
        return None, False
    except Exception:
        return None, True
    if (type(record) is not dict or record.get('task_id') != task_id or
            type(record.get('record_sha256')) is not str):
        return None, True
    return record, False


def _terminal(record):
    """True for an abandoned Task, one with a merged_into marker, or a COMPLETED one."""
    from . import task_status
    return (record.get('abandonment') is not None or 'merged_into' in record or
            task_status.derive_state(record) in ('ABANDONED', 'COMPLETED'))


def _open(record):
    """True for a Task that is not terminal.

    The lineage state of a replacer does not matter: a Task whose lineage was
    dropped, stopped or finally failed but that is not abandoned, merged into
    another Task or completed is still an open Task, and it still replaces.
    """
    return not _terminal(record)


class _Index:
    """One read of the whole store: records and the links between Tasks."""

    def __init__(self, store):
        self.records, self.unreadable = {}, 0
        self.continued, self.replacers, self.claims = set(), {}, {}
        for task_id in store.task_ids():
            record, bad = _read(store, task_id)
            if record is None:
                self.unreadable += 1 if bad else 0
                continue
            self.records[task_id] = record
        for task_id, record in self.records.items():
            previous = record.get('continues')
            if type(previous) is str and previous != task_id:
                self.continued.add(previous)
            line = record.get('lineage')
            replaces = line.get('replaces') if type(line) is dict else None
            for target in replaces if type(replaces) is list else ():
                if type(target) is str and target != task_id:
                    self.replacers.setdefault(target, []).append(record)
            claims = record.get('review_repair_claims')
            for claim in claims if type(claims) is list else ():
                if (type(claim) is dict and type(claim.get('repair_task_id')) is str and
                        _valid_number(claim.get('pr'))):
                    self.claims.setdefault(claim['repair_task_id'], set()).add(claim['pr'])
            # #5112, #5187: the entry of a project's check repair names no PR; its work
            # is in the one the repaired Task published, before or after the repair.
            entry, published = record.get('project_check_repair'), record.get('published_pr')
            if (type(entry) is dict and type(entry.get('repair_task_id')) is str and
                    type(published) is dict and _valid_number(published.get('pr'))):
                self.claims.setdefault(entry['repair_task_id'], set()).add(published['pr'])


def _bound_pr(record, index):
    """(pr, doubt): the PR the Task is bound to, never found by branch name.

    The Task's own published PR; else, for a repair, PSC or review Task, the PR
    of the Task it continues (followed along the chain) and the PR named by a
    review repair claim for it, or published by the Task whose check repair it is
    (#5112). Two different PRs are a doubt; none is (None, False).
    """
    seen, current, found = {record['task_id']}, record, set()
    while True:
        published = current.get('published_pr')
        if published is not None:
            if type(published) is not dict or not _valid_number(published.get('pr')):
                return None, True
            found.add(published['pr'])
            break
        found.update(index.claims.get(current['task_id'], ()))
        previous = current.get('continues')
        if previous is None:
            break
        if type(previous) is not str or previous in seen or len(seen) > _MAX_CHAIN:
            return None, True
        seen.add(previous)
        current = index.records.get(previous)
        if current is None:
            return None, True
    if len(found) > 1:
        return None, True
    return (next(iter(found)) if found else None), False


def _local_check(record, index):
    """(verdict, pr) from the local store alone: _OK, _SKIP or _DOUBT. No session check."""
    if _terminal(record):
        return _SKIP, None
    line = record.get('lineage')
    if line is not None and (type(line) is not dict or line.get('state') not in _LINEAGE_ENDED):
        return (_DOUBT if type(line) is not dict else _SKIP), None
    pr, doubt = _bound_pr(record, index)
    if doubt:
        return _DOUBT, None
    if pr is None:
        return _NO_PR, None
    if index.unreadable:
        # An unreadable record may continue or replace this Task: nothing is certain.
        return _DOUBT, None
    task_id = record['task_id']
    if task_id in index.continued:
        return _SKIP, None
    if any(_open(item) for item in index.replacers.get(task_id, ())):
        return _SKIP, None
    if record.get('merge_attempt') is not None:
        return _DOUBT, None
    return _OK, pr


def _replaced(record, pr, index, reader):
    """True when the bound PR is CLOSED unmerged and the work was replaced (reads GitHub)."""
    if reader.pr(pr) != 'CLOSED_UNMERGED':
        return False
    for item in index.replacers.get(record['task_id'], ()):
        successor, doubt = _bound_pr(item, index)
        if doubt:
            raise _Doubt
        if successor is None or successor == pr:
            continue
        if reader.pr(successor) == 'MERGED':
            return True
    issue = record.get('issue')
    return _valid_number(issue) and reader.issue(issue) == 'CLOSED'


def _progress_path(store, pm_session):
    """This PM session's sidecar cursor path, or None without a root or session.

    The session ID is hashed so the file name is safe whatever the ID contains.
    One file per session keeps another session's run from clearing the cursor.
    """
    root = getattr(store, 'root', None)
    if root is None or type(pm_session) is not str:
        return None
    digest = hashlib.sha256(pm_session.encode('utf-8')).hexdigest()[:32]
    return os.path.join(str(root), f'{PROGRESS_FILE}-{digest}')


def _load_progress(store, pm_session):
    """The Task ID to start at, or None for a fresh start.

    A missing, unreadable, malformed, oversized or mismatched-session cursor is
    a fresh start. No read error escapes the command.
    """
    path = _progress_path(store, pm_session)
    if path is None:
        return None
    try:
        flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_CLOEXEC', 0)
        fd = os.open(path, flags)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > _PROGRESS_MAX_BYTES:
                return None
            raw = os.read(fd, _PROGRESS_MAX_BYTES + 1)
        finally:
            os.close(fd)
        if len(raw) > _PROGRESS_MAX_BYTES:
            return None
        value = json.loads(raw.decode('utf-8'))
        if (type(value) is not dict or
                set(value) != {'schema_version', 'pm_session_id', 'start_task_id'} or
                type(value.get('schema_version')) is not int or
                value['schema_version'] != _PROGRESS_SCHEMA or
                type(value.get('pm_session_id')) is not str or
                value['pm_session_id'] != pm_session or
                type(value.get('start_task_id')) is not str or
                re.fullmatch(r'[0-9a-f]{32}', value['start_task_id']) is None):
            return None
        return value['start_task_id']
    except Exception:
        return None


def _save_progress(store, pm_session, start_task_id):
    """Record the next start cursor, or clear it after a completed cycle.

    A write or clear failure is ignored: the command still finishes, and the
    next run simply starts from the beginning.
    """
    path = _progress_path(store, pm_session)
    if path is None:
        return
    if start_task_id is None:
        try:
            os.unlink(path)
        except OSError:
            pass
        return
    raw = json.dumps({'schema_version': _PROGRESS_SCHEMA,
                      'pm_session_id': pm_session,
                      'start_task_id': start_task_id},
                     ensure_ascii=True, separators=(',', ':')).encode('utf-8')
    temporary = None
    try:
        fd, temporary = tempfile.mkstemp(prefix=PROGRESS_FILE + '.',
                                         dir=os.path.dirname(path) or '.')
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
            temporary = None
        finally:
            if temporary is not None:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
    except Exception:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except OSError:
                pass


def _ordered_task_ids(index, start):
    """All Task IDs in visiting order, rotating to start at the cursor.

    The cursor is the first Task the previous run could not finish, so it is
    visited first; this lets consecutive runs reach every Task behind the cap.
    """
    task_ids = sorted(index.records)
    if start is None:
        return task_ids
    return [task_id for task_id in task_ids if task_id >= start] + [
        task_id for task_id in task_ids if task_id < start]


def _select(index, pm_session, reader, limit, start=None):
    """([(task_id, record, pr)], more, skipped, next_start).

    Tasks are visited in rotating ID order so consecutive runs share the read
    cap. next_start is the first candidate the cap left unread, or the first
    replacement beyond the limit; None means a completed cycle.
    """
    selected, skipped, more = [], 0, False
    next_start = None
    for task_id in _ordered_task_ids(index, start):
        record = index.records[task_id]
        if record.get('pm_session_id') != pm_session:
            continue
        verdict, pr = _local_check(record, index)
        if verdict in (_SKIP, _NO_PR):
            continue
        if verdict == _DOUBT:
            skipped += 1
            continue
        try:
            replaced = _replaced(record, pr, index, reader)
        except _Doubt:
            skipped += 1
            if next_start is None and reader.exhausted:
                next_start = task_id
            continue
        if not replaced:
            continue
        if len(selected) >= limit:
            return selected, True, skipped, next_start or task_id
        selected.append((task_id, record, pr))
    return selected, more, skipped, next_start


def _foreign(index, pm_session):
    """IDs of other sessions' open Tasks that are not excluded locally; never touched.

    This includes a Task without a bound PR and a Task whose local state is a
    doubt: both are left alone and reported, never silently omitted.
    """
    return sorted(task_id for task_id, record in index.records.items()
                  if record.get('pm_session_id') != pm_session and
                  _local_check(record, index)[0] in (_OK, _NO_PR, _DOUBT))


def _failure_code(exc):
    code = getattr(exc, 'task_store_error_code', None)
    if type(code) is str and re.fullmatch(r'[A-Z][A-Z0-9_]{0,63}', code):
        return code
    return 'UNKNOWN'


def supersede_closure(store, pm_session, *, gh_runner, root, repo,
                      limit=SUPERSEDE_CLOSURE_MAX, execute=False):
    """End the Tasks of the PM session whose closed PR was replaced (dry run by default).

    Returns {'supersede_closure', 'dry_run', 'max_tasks', 'max_reached', 'scanned',
    'visited' (Tasks selected), 'ended', 'would_end', 'unchanged', 'skipped' (read
    doubts), 'refusals' (code -> count), 'unreadable', 'foreign' (count),
    'foreign_tasks', 'tasks'}. A selected Task is ended only when its record is
    still the exact version the scan selected (TaskStore.abandon with
    expected_record_sha256), after a second local read of the store; a Task whose
    record changed is counted unchanged and as SUPERSEDE_CLOSURE_RECORD_CHANGED.
    """
    index = _Index(store)
    reader = _Reader(gh_runner, root, repo)
    start = _load_progress(store, pm_session) if execute else None
    selected, more, skipped, next_start = _select(
        index, pm_session, reader, limit, start=start)
    foreign = _foreign(index, pm_session)
    refusals = {}
    if skipped:
        refusals[SUPERSEDE_CLOSURE_READ_DOUBT] = skipped
    entries, ended, unchanged = [], 0, 0
    fresh = _Index(store) if execute and selected else None
    for task_id, record, pr in selected:
        if not execute:
            entries.append({'task_id': task_id, 'pr': pr, 'state': 'WOULD_END'})
            continue
        current = fresh.records.get(task_id)
        if (current is None or current['record_sha256'] != record['record_sha256'] or
                _local_check(current, fresh) != (_OK, pr)):
            outcome = SUPERSEDE_CLOSURE_RECORD_CHANGED
        else:
            try:
                saved = store.abandon(task_id, pm_session_id=pm_session,
                                      reason=supersede_reason(pr),
                                      expected_record_sha256=record['record_sha256'])
                outcome = None if type(saved) is dict and saved.get('abandonment') else (
                    SUPERSEDE_CLOSURE_FAILED)
            except Exception as exc:
                outcome = (SUPERSEDE_CLOSURE_RECORD_CHANGED
                           if _failure_code(exc) == TASK_RECORD_CHANGED
                           else SUPERSEDE_CLOSURE_FAILED)
        if outcome is None:
            ended += 1
            entries.append({'task_id': task_id, 'pr': pr, 'state': 'ENDED'})
            continue
        refusals[outcome] = refusals.get(outcome, 0) + 1
        if outcome == SUPERSEDE_CLOSURE_RECORD_CHANGED:
            unchanged += 1
        entries.append({'task_id': task_id, 'pr': pr, 'state': 'UNCHANGED'
                        if outcome == SUPERSEDE_CLOSURE_RECORD_CHANGED else 'FAILED'})
    if execute:
        _save_progress(store, pm_session, next_start)
    return {'supersede_closure': True, 'dry_run': not execute, 'max_tasks': limit,
            'max_reached': more, 'scanned': len(index.records), 'visited': len(selected),
            'ended': ended, 'would_end': len(selected) if not execute else 0,
            'unchanged': unchanged, 'skipped': skipped, 'refusals': refusals,
            'unreadable': index.unreadable, 'foreign': len(foreign),
            'foreign_tasks': foreign[:MAX_REPORTED_FOREIGN], 'tasks': entries}
