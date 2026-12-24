"""End-of-Task worktree cleanup (#3364): name, decide, save, remove.

When a Task has ended (was merged, dropped or abandoned), llmtool knows how
to name the Developer, Reviewer and AI Debug worktrees stored in its record
(``task_worktree_names``) and how to decide one worktree's fate from plain
facts (``worktree_end_decision``).  This module joins the two: it names the
worktrees of an ended Task, works out for each the five facts the decision
needs, and deletes it through the existing D6 worktree lifecycle script.
Each worktree is reported as deleted, already gone, or kept with the reason.
A worktree whose registry record already says it was removed, and whose folder
is absent, is reported as already gone without reading facts or calling the
lifecycle script; a record that says removed while its folder still exists is
handled as it was before.  ``task_submission_cli.cleanup_task_worktrees`` runs
``default_environment`` and ``end_task_worktrees`` when a Task ends; the value
``end_task_worktrees`` returns is the whole contract.

The facts are worked out from the Task records, the D6 registry, Git and the
running processes.  When the ended Task was merged, its repair Tasks and the
Tasks it corrects have ended with it, even though their own records stay open.
An abandoned, dropped, stopped or finally failed Task ends none of them: an
open repair or correction still at work in the worktree keeps it.  A worktree used by a Task with a
refusal code ending in ``_SENSITIVE`` (in ``error_code`` or ``error_cause``) or
one that ended ``DEVELOPER_RESULT_PERSISTENCE_REJECTED`` is kept as evidence.
A Task record that cannot be read keeps the worktree too.

Safety rules, applied before any removal:

* only names whose registry record is a matching llmtool task worktree are
  ever sent for removal;
* a fact that cannot be worked out keeps the worktree; unknown is never a
  delete;
* a worktree still used by another unfinished Task, used by a running
  process, kept as evidence, or holding commits that exist nowhere else is
  kept; commits count as published by a squash merge only when the ended
  Task's own merge record names exactly the worktree's HEAD as the merged PR
  head (#3989), and the lifecycle script then judges that evidence itself.
  A project Task's merge record includes the entry its merge step stored in
  ``publish_operations`` (#2793), whether the step merged the pull request or
  found it already merged; llmtool's own Tasks never use that entry;
* unsaved changes, new files included, are first saved to a small private
  file and the saved file is checked.  If either step fails the worktree is
  kept.  Only after the check does the lifecycle script remove it.
"""

from __future__ import annotations

from collections.abc import Mapping
import contextvars
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

from .resource_locator import ResourceLocatorError, locate_resource, script_candidate_dirs
from .trust import PROJECT_ENV
from .task_status import derive_state
from .task_worktree_names import worktree_names
from .worktree_end_decision import FACTS, KEEP, SAVE_THEN_DELETE, decide


DELETED = 'DELETED'
KEPT = 'KEPT'
# The worktree was removed before this call: its registry record says so and
# its folder is already gone.  It counts among the deleted ones.
ALREADY_GONE = 'ALREADY_GONE'
# A dry run reports what it would remove and writes nothing.
WOULD_DELETE = 'WOULD_DELETE'

REASON_TASK_NOT_ENDED = 'TASK_NOT_ENDED'
REASON_NOT_REGISTERED = 'NOT_REGISTERED'
REASON_PROJECT_MISMATCH = 'PROJECT_MISMATCH'
REASON_FACT_UNKNOWN = 'FACT_UNKNOWN'
REASON_TASK_UNFINISHED = 'TASK_UNFINISHED'
REASON_PROCESS_IN_USE = 'PROCESS_IN_USE'
REASON_EVIDENCE = 'EVIDENCE'
REASON_UNIQUE_COMMITS = 'UNIQUE_COMMITS'
REASON_SAVE_FAILED = 'SAVE_FAILED'
REASON_SAVE_UNVERIFIED = 'SAVE_UNVERIFIED'
REASON_REMOVE_REJECTED = 'REMOVE_REJECTED'

# A Task has ended only when llmtool derives a terminal end for it.  A Task
# that is merely FAILED may still be actionable, so it is not listed here.
ENDED_STATES = frozenset(('COMPLETED', 'ABANDONED', 'DROPPED'))
# Stored links that name the Task a repair/correction Task was done for: a
# correction Task names the one before it in ``continues``, while a repair
# Task names its original Task inside the canonical ``repair_packet`` JSON.
CONTINUES_FIELD = 'continues'
REPAIR_PACKET_FIELD = 'repair_packet'
# Registry states that say the worktree was removed earlier: by a previous
# cleanup (``REMOVED``) or by reconcile/release outside this call
# (``RETIRED_EXTERNALLY``).  The state alone is not enough: a record can say
# removed while its folder still exists.
GONE_REGISTRY_STATES = frozenset(('REMOVED', 'RETIRED_EXTERNALLY'))
# A dropped, stopped or finally failed Task records the end in its lineage,
# never in derive_state.  None of them is a merge.
ENDED_LINEAGE_STATES = ('DROPPED', 'STOPPED', 'FAILED_FINAL')
# Stored refusal-code fields; a value ending in ``_SENSITIVE`` is evidence.
# ``error_cause`` is the route's fixed code behind a coarse error_code (#2532),
# so it can carry the store's refusal of a Developer result.
REFUSAL_FIELDS = ('refusal_code', 'error_code', 'error_cause',
                  'blocked_code', 'code')
SENSITIVE_SUFFIX = '_SENSITIVE'
# A Developer result the store refused to persist; the worktree is evidence.
RESULT_PERSISTENCE_REJECTED = 'DEVELOPER_RESULT_PERSISTENCE_REJECTED'
# The stored code, state or result fields that can carry that rejection.
RESULT_PERSISTENCE_FIELDS = ('error_code', 'error_cause', 'pm_error_code',
                             'refusal_code', 'blocked_code', 'code',
                             'state', 'result', 'outcome')

MAX_SAVE_BYTES = 1024 * 1024
MAX_REGISTRY_BYTES = 64 * 1024
GIT_TIMEOUT_SECONDS = 120
REGISTRY_DIR_NAME = 'llmtool-worktrees'
LIFECYCLE_SCRIPT = 'd6_worktree_lifecycle.py'
LIFECYCLE_MISSING_CODE = 'D6_LIFECYCLE_UNAVAILABLE'
SAVE_DIR_NAME = '.task-end-saves'
LSOF_CANDIDATES = ('/usr/sbin/lsof', '/usr/bin/lsof')
SHA40_RE = re.compile(r'[0-9a-f]{40}')
# The outcomes of the ``publish_operations`` entry in which the project merge
# step of ``task_advance`` stores the squash commit (#2793).
PROJECT_MERGED_OUTCOME = 'PROJECT_MERGED'
PROJECT_MERGE_FOUND_OUTCOME = 'PROJECT_MERGE_FOUND'
PROJECT_MERGE_OUTCOMES = frozenset((
    PROJECT_MERGED_OUTCOME, PROJECT_MERGE_FOUND_OUTCOME))


@dataclass(frozen=True)
class SavedWorktree:
    """The small private file that holds one worktree's unsaved changes."""

    path: str
    sha256: str
    size: int


@dataclass(frozen=True)
class SquashEvidence:
    """The merged PR head and its squash commit, from a Task's merge record."""

    pr_head: str
    squash: str


@dataclass(frozen=True)
class WorktreeOutcome:
    """Whether one named worktree was deleted, already gone, or kept, and why."""

    kind: str
    name: str
    result: str
    reason: str = None


@dataclass(frozen=True)
class EndResult:
    """The outcomes for one ended Task, and whether any name was unreadable."""

    outcomes: tuple = field(default_factory=tuple)
    naming_incomplete: bool = False

    def deleted(self):
        return tuple(item for item in self.outcomes
                     if item.result in (DELETED, ALREADY_GONE))

    def kept(self):
        return tuple(item for item in self.outcomes if item.result == KEPT)

    def would_delete(self):
        return tuple(item for item in self.outcomes
                     if item.result == WOULD_DELETE)


@dataclass
class EndEnvironment:
    """The collaborators the cleanup needs; production supplies all of them.

    ``registry_record(name)`` returns the stored llmtool worktree record, or
    None.  ``task_records()`` returns the stored Task records.
    ``facts(name, root, ended_task_id, records)`` returns the five facts or a
    value that cannot be read.  ``save_changes(name, root)`` returns a
    ``SavedWorktree`` or None.  ``verify_saved(name, saved)`` returns exactly
    True when the saved file is intact.  ``remove(names, discard)`` sends the
    names to the lifecycle script and returns a mapping name -> result.  When
    the ended Task's record proves a squash merge it is called as
    ``remove(names, discard, squash)`` with the ``SquashEvidence``. A matched
    project record also supplies the keyword argument ``project``.
    """

    registry_record: object
    task_records: object
    facts: object
    save_changes: object
    verify_saved: object
    remove: object


def _safe_name(name):
    """A stored worktree name is one path component with no whitespace."""
    return (type(name) is str and name not in ('', '.', '..') and
            '/' not in name and '\\' not in name and '\x00' not in name and
            not any(ch.isspace() for ch in name))


def _record_ended(record):
    """True when the record is a merged, dropped, stopped or abandoned Task."""
    if type(record) is not dict:
        return False
    try:
        if derive_state(record) in ENDED_STATES:
            return True
    except Exception:
        pass
    lineage = record.get('lineage')
    if type(lineage) is dict and lineage.get('state') in ENDED_LINEAGE_STATES:
        return True
    dropped_at = record.get('dropped_at')
    return type(dropped_at) is str and dropped_at != ''


def _repair_packet_task(record):
    """The original Task ID named by a repair packet, or None if unreadable."""
    if type(record) is not dict or REPAIR_PACKET_FIELD not in record:
        return None
    from .start_failure import decode_repair_packet
    try:
        packet = decode_repair_packet(record.get(REPAIR_PACKET_FIELD))
    except Exception:
        return None
    return packet.get('task') if type(packet) is dict else None


def _record_merged(record):
    """True when the record is a merged Task, not merely dropped, stopped or abandoned."""
    if type(record) is not dict:
        return False
    lineage = record.get('lineage')
    if type(lineage) is dict and lineage.get('state') in ENDED_LINEAGE_STATES:
        return False
    dropped_at = record.get('dropped_at')
    if type(dropped_at) is str and dropped_at != '':
        return False
    if 'abandonment' in record:
        return False
    try:
        return derive_state(record) == 'COMPLETED'
    except Exception:
        return False


def _ended_task_merged(ended_task_id, records):
    """True only when the ended Task's own record shows a merge."""
    if ended_task_id is None or type(records) not in (list, tuple):
        return False
    for record in records:
        if type(record) is dict and record.get('task_id') == ended_task_id:
            return _record_merged(record)
    return False


def _is_sha40(value):
    return type(value) is str and SHA40_RE.fullmatch(value) is not None


def _project_named_repositories(record):
    """The repositories a project Task's own record names, or None if unreadable.

    They are named by its publish operations and by the comment URLs of its
    review disputes. The references to an Owner assignment or a policy name
    llmtool's own repository, not the project's, so they are not read.
    """
    from .task_store import _review_dispute_ref_match
    named = {item['repository'] for item in record['publish_operations']
             if item['repository'] is not None}
    disputes = record.get('review_disputes', [])
    if type(disputes) is not list:
        return None
    for dispute in disputes:
        if type(dispute) is not dict:
            return None
        holders = [dispute]
        if 'ruling' in dispute:
            holders.append(dispute['ruling'])
        for holder in holders:
            match = (_review_dispute_ref_match(holder.get('evidence_ref'))
                     if type(holder) is dict else None)
            if match is None:
                return None
            named.add(match.group(1))
    return named


def _project_squash_commits(record, pr, pr_head):
    """The squash commits named by a project Task's own merge entries (#2793).

    The merge step of a project Task stores the squash commit GitHub answered
    as ``observed_head`` of a ``PROJECT_MERGED`` or ``PROJECT_MERGE_FOUND``
    entry of ``publish_operations``. No such entry gives an empty set. None
    means that the operations are malformed or that such an entry contradicts
    the record: another Task, PR or head, or not the one repository the record
    names.
    """
    if 'publish_operations' not in record:
        return set()
    from .task_store import REVIEW_DISPUTE_REPOSITORY, _valid_publish_operation
    operations = record['publish_operations']
    if (type(operations) is not list or
            not all(_valid_publish_operation(item) for item in operations)):
        return None
    merges = [item for item in operations
              if item['outcome'] in PROJECT_MERGE_OUTCOMES]
    if not merges:
        return set()
    for item in merges:
        repository = item['repository']
        if (item['task_id'] != record.get('task_id') or
                type(item['pr']) is not int or item['pr'] != pr or
                item['expected_head'] != pr_head or
                not _is_sha40(item['observed_head']) or
                type(repository) is not str or
                REVIEW_DISPUTE_REPOSITORY.fullmatch(repository) is None):
            return None
    named = _project_named_repositories(record)
    if named is None or len(named) != 1:
        return None
    return {item['observed_head'] for item in merges}


def _recorded_squash(ended_task_id, records):
    """The ``SquashEvidence`` in the ended Task's own merge record, or None.

    Two parts of the stored record must agree: ``merge_attempt``, where
    llmtool's own merge step names the PR and the head it merged, and the
    GITHUB merge event for that PR. For a Task that belongs to a project the
    ``PROJECT_MERGED`` or ``PROJECT_MERGE_FOUND`` entry of its merge step
    counts as the second part too (#2793); for a Task of llmtool itself it
    never does. ``github_events`` stores the PR number of
    a merge as ``issue_number`` and the squash commit as both ``source_sha``
    and ``merge_sha``; it stores no PR head. An event for another PR is not
    evidence, and neither is a merge whose PR or head differs from the Task's
    ``published_pr``. Anything absent, malformed or contradictory gives None, so the
    worktree is judged without evidence. Nothing reported by a Developer or
    found in a worktree is read.
    """
    if not _ended_task_merged(ended_task_id, records):
        return None
    record = next(item for item in records if type(item) is dict and
                  item.get('task_id') == ended_task_id)
    attempt = record.get('merge_attempt')
    if type(attempt) is not dict or attempt.get('state') != 'MERGED':
        return None
    pr = attempt.get('pr')
    pr_head = attempt.get('head_sha')
    events = record.get('completion_events')
    in_project = 'project_id' in record
    if in_project:
        from .task_store import _valid_project_binding
        if not _valid_project_binding(record):
            return None
        if events is None:
            # A project Task normally has no merge event at all.
            events = []
    if type(pr) is not int or not _is_sha40(pr_head) or type(events) is not list:
        return None
    published = record.get('published_pr')
    if published is not None and (type(published) is not dict or
                                  published.get('pr') != pr or
                                  published.get('head_sha') != pr_head):
        return None
    commits = set()
    for event in events:
        if (type(event) is not dict or event.get('source') != 'GITHUB' or
                event.get('marker_type') != 'merge' or
                event.get('marker_status') != 'MERGED' or
                event.get('issue_number') != pr):
            continue
        squash = event.get('merge_sha')
        if not _is_sha40(squash) or event.get('source_sha') != squash:
            return None
        commits.add(squash)
    if in_project:
        merged = _project_squash_commits(record, pr, pr_head)
        if merged is None:
            return None
        commits |= merged
    if len(commits) != 1:
        return None
    return SquashEvidence(pr_head, commits.pop())


def _ended_with_ids(records, ended_task_id):
    """The Task IDs that ended together with the ended Task.

    Only a merged Task carries its repair Tasks and the Tasks it corrects
    (directly or through one another) to an end. A repair Task names the Task
    it repairs in its repair packet, and a Task names the Task it corrects in
    ``continues``, so the ended Task's ``continues`` chain are the Tasks it
    corrects. An open correction *of* the ended Task is deliberately not
    added: its ``continues`` points at the ended Task, and it stays unfinished
    while it is still at work. A dropped or abandoned Task ends nothing this
    way, so an open repair or correction keeps the worktree.
    """
    if not _ended_task_merged(ended_task_id, records):
        return frozenset()
    ended = {ended_task_id}
    by_id = {}
    repairs = []
    for record in records:
        if type(record) is not dict:
            continue
        task_id = record.get('task_id')
        if type(task_id) is not str:
            continue
        by_id.setdefault(task_id, record)
        target = _repair_packet_task(record)
        if type(target) is str:
            repairs.append((task_id, target))
    changed = True
    while changed:
        changed = False
        for task_id, target in repairs:
            if target in ended and task_id not in ended:
                ended.add(task_id)
                changed = True
        for task_id in tuple(ended):
            record = by_id.get(task_id)
            if type(record) is dict:
                previous = record.get(CONTINUES_FIELD)
                if type(previous) is str and previous not in ended:
                    ended.add(previous)
                    changed = True
    return frozenset(ended)


class _RecordsIndex:
    """In-memory answers built once for one Task-records look (#4414).

    The line map and the worktree-name -> users map depend only on the
    records, so one cleanup call builds each at most once per look and reuses
    it for every name and every user.  The answers are exactly those of
    building them afresh.
    """

    _UNBUILT = object()

    def __init__(self, records):
        self.records = records
        self.size = len(records)
        self._lines = self._UNBUILT
        self._users = self._UNBUILT

    def lines(self):
        if self._lines is self._UNBUILT:
            self._lines = _build_task_lines(self.records)
        return self._lines

    def users(self):
        if self._users is self._UNBUILT:
            self._users = _build_users_map(self.records)
        return self._users


# The looks taken by the running cleanup call, by ``id`` of the records list.
# Only lists that ``end_task_worktrees`` itself took are listed, and only for
# the duration of that call.
_LOOK_INDEXES = contextvars.ContextVar('task_end_look_indexes', default=None)


def _index_for(records):
    """The index of a look taken by the running cleanup call, or None."""
    indexes = _LOOK_INDEXES.get()
    if indexes is None:
        return None
    index = indexes.get(id(records))
    if (index is None or index.records is not records or
            type(records) not in (list, tuple) or index.size != len(records)):
        return None
    return index


def _task_lines(records):
    """The Task records by ID and their continuations, or None when in doubt.

    Every record must be a distinct Task record.  A ``continues`` value points
    from the later Task to the one before it; anything malformed makes the
    whole line unknown, so no worktree is removed on a partial view.
    """
    index = _index_for(records)
    if index is not None:
        return index.lines()
    return _build_task_lines(records)


def _build_task_lines(records):
    """Build the ``_task_lines`` answer from the records."""
    if type(records) not in (list, tuple):
        return None
    by_id, successors = {}, {}
    for record in records:
        if type(record) is not dict:
            return None
        task_id = record.get('task_id')
        if type(task_id) is not str or task_id == '' or task_id in by_id:
            return None
        by_id[task_id] = record
        previous = record.get(CONTINUES_FIELD)
        if previous is None:
            continue
        if type(previous) is not str or previous == '':
            return None
        successors.setdefault(previous, []).append(task_id)
    return by_id, successors


def line_end(record, records):
    """(ended, last task ID) of the ``continues`` line through ``record``.

    A Task without a later link is the last link.  A Task that a later link
    continued counts as ended only when the last link of that line has ended,
    whether it merged or not (advisor ruling for the earlier links).  An open
    last link, a missing record, a cycle, more than one successor or anything
    malformed returns False, so the caller keeps the worktree.
    """
    lines = _task_lines(records)
    if lines is None or type(record) is not dict:
        return False, None
    by_id, successors = lines
    task_id = record.get('task_id')
    if type(task_id) is not str or task_id not in by_id:
        return False, None
    current, seen = task_id, {task_id}
    for _round in range(64):
        following = successors.get(current, ())
        if not following:
            return _record_ended(by_id[current]), current
        if len(following) != 1:
            return False, None
        current = following[0]
        if current in seen:
            return False, None
        seen.add(current)
    return False, None


def task_ended_by_line(record, records):
    """True when the Task's whole line has ended, merged or not."""
    return line_end(record, records)[0]


def _ended_with(record, ended_task_id, records):
    """True when a repair/correction Task ended with the merged ended Task."""
    if type(record) is not dict or ended_task_id is None:
        return False
    return record.get('task_id') in _ended_with_ids(records, ended_task_id)


def _build_users_map(records):
    """(worktree name -> users in record order, unreadable task IDs), or None.

    A record counts as a user of a name when its ``task_id`` is that name or
    its stored worktree names include it.  A record that is not an object
    makes every answer unreadable (None).  A record whose worktree names
    cannot be read makes the answer unreadable for every name except its own
    ``task_id``, exactly as the one-name scan in ``_users_of`` does.
    """
    if type(records) not in (list, tuple):
        return None
    by_name, unreadable = {}, []
    for record in records:
        if type(record) is not dict:
            return None
        task_id = record.get('task_id')
        keys = []
        try:
            keys.extend(worktree_names(record).names())
        except Exception:
            unreadable.append(task_id)
        if isinstance(task_id, str):
            keys.append(task_id)
        for key in dict.fromkeys(keys):
            by_name.setdefault(key, []).append(record)
    return by_name, tuple(unreadable)


def _users_of(name, records):
    """The records that name ``name`` as a worktree, or None if unreadable."""
    if type(records) not in (list, tuple):
        return None
    index = _index_for(records)
    if index is not None:
        built = index.users()
        if built is None:
            return None
        by_name, unreadable = built
        if any(task_id != name for task_id in unreadable):
            return None
        return list(by_name.get(name, ()))
    users = []
    try:
        for record in records:
            if type(record) is not dict:
                return None
            if (record.get('task_id') == name or
                    name in worktree_names(record).names()):
                users.append(record)
    except Exception:
        return None
    return users


def _all_tasks_ended(name, records, ended_task_id):
    """True when every Task that uses the worktree has ended.

    A repair Task and a Task the ended Task corrects have ended with it only
    when it was merged; an open correction of it and any open repair or
    correction of an abandoned or dropped Task do not. When no record can be
    found to use the worktree the answer is unknown (None), which keeps the
    worktree.
    """
    users = _users_of(name, records)
    if not users:
        return None
    ended_with = _ended_with_ids(records, ended_task_id)
    for record in users:
        task_id = record.get('task_id')
        line_ended, last_task = line_end(record, records)
        # A Task that a later link continued is judged only by the end of its
        # line, even when its own record merged or ended with the ended Task.
        # An earlier link whose line is still open keeps the worktree.
        if line_ended:
            continue
        # A Task that ended with the merged ended Task is ended only while it
        # is the last link of its own line; a later open link still keeps it.
        if task_id in ended_with and last_task == task_id:
            continue
        return False
    return True


def _refusal_sensitive(record):
    """True when the record carries sensitive-refusal evidence.

    A refusal code ending in ``_SENSITIVE`` is evidence, including the route's
    ``error_cause``. So is a result the store refused to persist, named by
    ``RESULT_PERSISTENCE_REJECTED``: the record need not also carry the
    refusal in ``error_cause``.
    """
    if type(record) is not dict:
        return False
    holders = [record]
    for key in ('developer', 'completion'):
        if type(record.get(key)) is dict:
            holders.append(record[key])
    developer = record.get('developer')
    if type(developer) is dict and type(developer.get('direct_result_callback')) is dict:
        holders.append(developer['direct_result_callback'])
    for holder in holders:
        for field_name in REFUSAL_FIELDS:
            value = holder.get(field_name)
            if type(value) is str and value.endswith(SENSITIVE_SUFFIX):
                return True
        if any(holder.get(field_name) == RESULT_PERSISTENCE_REJECTED
               for field_name in RESULT_PERSISTENCE_FIELDS):
            return True
    return False


def _is_evidence(records, name):
    """True when a Task that used the worktree was refused as sensitive."""
    users = _users_of(name, records)
    if users is None:
        return None
    return any(_refusal_sensitive(record) for record in users)


def _git_env():
    return {
        'PATH': '/usr/bin:/bin',
        'HOME': os.path.expanduser('~'),
        'LC_ALL': 'C',
        'GIT_CONFIG_NOSYSTEM': '1',
        'GIT_CONFIG_GLOBAL': os.devnull,
        'GIT_ATTR_NOSYSTEM': '1',
        'GIT_OPTIONAL_LOCKS': '0',
        'GIT_NO_LAZY_FETCH': '1',
        'GIT_TERMINAL_PROMPT': '0',
        'GIT_PAGER': 'cat',
        'PAGER': 'cat',
    }


def _run_git(cwd, *args, text=True):
    """Run Git read-only; None when the answer cannot be read."""
    command = ['/usr/bin/git', '--no-optional-locks', '--no-replace-objects',
               '-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=/dev/null',
               *args]
    try:
        result = subprocess.run(
            command, cwd=str(cwd), env=_git_env(), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False,
            text=text, timeout=GIT_TIMEOUT_SECONDS)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode:
        return None
    return result.stdout


def project_git_reads_safe(root):
    """Check local settings and gitlinks before status or a private diff.

    Like the lifecycle check, repeat this in the actual worktree. Creation
    cannot vouch for per-worktree config or changes made since checkout.
    _run_git disables hooks, fsmonitor, global config and lazy fetching.
    """
    keys = _run_git(root, 'config', '--name-only', '--list', '-z', text=False)
    if not keys or not keys.endswith(b'\0'):
        return False
    for key in keys[:-1].lower().split(b'\0'):
        if (not key or key.startswith((b'filter.', b'include.', b'includeif.', b'submodule.')) or
                key in (b'diff.external', b'core.alternaterefscommand', b'extensions.partialclone') or
                (key.startswith(b'diff.') and key.endswith((b'.command', b'.textconv'))) or
                (key.startswith(b'remote.') and key.endswith((b'.promisor', b'.partialclonefilter')))):
            return False
    if os.path.lexists(Path(root) / '.gitmodules'):
        return False
    staged = _run_git(root, 'ls-files', '--stage', '-z', text=False)
    return staged is not None and not any(
        item.startswith(b'160000 ') for item in staged.split(b'\0'))


def _process_uses(root):
    """True when a running process uses the worktree; None when unknown."""
    lsof = None
    for candidate in LSOF_CANDIDATES:
        try:
            info = os.lstat(candidate)
        except OSError:
            continue
        if (stat.S_ISREG(info.st_mode) and info.st_uid in (0, os.getuid()) and
                not stat.S_IMODE(info.st_mode) & (stat.S_IWGRP | stat.S_IWOTH)):
            lsof = candidate
            break
    if lsof is None:
        return None
    try:
        result = subprocess.run(
            [lsof, '-n', '-P', '-w', '-d', 'cwd', '-Fpn'],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, check=False, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode:
        return None
    cwds = []
    for line in result.stdout.decode('utf-8', 'surrogateescape').splitlines():
        if line.startswith('n'):
            cwds.append(line[1:])
    if not cwds:
        return None
    roots = {str(root), os.path.realpath(str(root))}
    return any(cwd in roots or any(cwd.startswith(item + '/') for item in roots)
               for cwd in cwds)


def _unique_commits(root):
    """True when HEAD holds commits reachable from no other ref.

    None when Git cannot answer.  HEAD's own local branch is not counted as
    "somewhere else".
    """
    branch = _run_git(root, 'branch', '--show-current')
    if branch is None:
        return None
    branch = branch.strip()
    if not branch:
        return None
    refs = _run_git(root, 'for-each-ref', '--format=%(refname)',
                    'refs/heads', 'refs/remotes')
    if refs is None:
        return None
    others = [ref for ref in refs.splitlines()
              if ref and ref != 'refs/heads/' + branch]
    if not others:
        return True
    count = _run_git(root, 'rev-list', '--count', 'HEAD', '--not', *others)
    if count is None:
        return None
    try:
        return int(count.strip()) > 0
    except ValueError:
        return None


def _has_unsaved(root):
    """True when tracked or new files differ from HEAD; None if unknown."""
    status = _run_git(root, 'status', '--porcelain=v1', '-z',
                      '--untracked-files=all')
    if status is None:
        return None
    return bool(status)


def _worktree_facts(name, root, ended_task_id, records):
    """The five decision facts for one worktree, each a bool or None.

    Commits no ref holds still exist elsewhere when the ended Task's merge
    record says exactly this HEAD was squash-merged.
    """
    unique = _unique_commits(root)
    if unique is True:
        squash = _recorded_squash(ended_task_id, records)
        if squash is not None:
            head = _run_git(root, 'rev-parse', '--verify', 'HEAD')
            if head is not None and head.strip() == squash.pr_head:
                unique = False
    return {
        'all_tasks_ended': _all_tasks_ended(name, records, ended_task_id),
        'process_in_use': _process_uses(root),
        'keep_as_evidence': _is_evidence(records, name),
        'unique_commits': unique,
        'unsaved_changes': _has_unsaved(root),
    }


def _unknown_fact_reason(fact):
    """A fact that could not be determined: FACT_UNKNOWN and its fixed name."""
    return REASON_FACT_UNKNOWN + ':' + fact


def _keep_reason(facts):
    """The reason a keep decision was taken.

    A set of facts that cannot be read at all is ``FACT_UNKNOWN``. A single
    fact that could not be determined is ``FACT_UNKNOWN`` followed by that
    fact's fixed name, so the reader can tell which one to look at again.
    """
    if not isinstance(facts, Mapping) or set(facts) != set(FACTS):
        return REASON_FACT_UNKNOWN
    for key in FACTS:
        if type(facts[key]) is not bool:
            return _unknown_fact_reason(key)
    if not facts['all_tasks_ended']:
        return REASON_TASK_UNFINISHED
    if facts['process_in_use']:
        return REASON_PROCESS_IN_USE
    if facts['keep_as_evidence']:
        return REASON_EVIDENCE
    if facts['unique_commits']:
        return REASON_UNIQUE_COMMITS
    return REASON_FACT_UNKNOWN


def _valid_registration(record, name):
    """True only for the stored record of this exact llmtool task worktree."""
    if type(record) is not dict or record.get('task_id') != name:
        return False
    if record.get('schema_version') != 1:
        return False
    root = record.get('root_realpath')
    if type(root) is not str or not os.path.isabs(root) or os.path.basename(root) != name:
        return False
    return True


def _folder_absent(root):
    """True only when nothing exists at ``root``; an unreadable path is not gone."""
    try:
        os.lstat(root)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


def _already_gone(record):
    """True when the registry says removed and its folder is already gone."""
    if type(record) is not dict or record.get('state') not in GONE_REGISTRY_STATES:
        return False
    root = record.get('root_realpath')
    return type(root) is str and _folder_absent(root)


def _removed(result, name):
    """True when the lifecycle result says this worktree was removed."""
    if type(result) is bool:
        return result
    if type(result) is str:
        return result == 'REMOVED'
    if type(result) is dict:
        return result.get('result') == 'REMOVED'
    return False


def _removal_reason(result, name):
    if type(result) is dict:
        reasons = result.get('reasons')
        if (type(reasons) is list and reasons and type(reasons[0]) is str and
                reasons[0]):
            return reasons[0]
        reason = result.get('reason')
        if type(reason) is str and reason:
            return reason
        state = result.get('result')
        if type(state) is str and state:
            return state
    if type(result) is str and result:
        return result
    return REASON_REMOVE_REJECTED


def _keep(entry, reason):
    return WorktreeOutcome(entry.kind, entry.name, KEPT, reason)


class _CleanupLooks:
    """The Task-records looks of one cleanup call (#4414, advisor ruling A1).

    ``snapshot()`` reads ``task_records`` at most once per call, at the first
    name that needs it, and every name's keep-or-delete decision is made from
    that snapshot; an unreadable snapshot stays unreadable for the whole call.
    ``fresh()`` reads it again, once per worktree about to be removed.  Each
    look gets the ended Task's own record when the store does not list it,
    and an in-memory index that the cleanup reuses for every name and user.
    """

    def __init__(self, environment, ended_task_id, ended_record, indexes):
        self._environment = environment
        self._ended_task_id = ended_task_id
        self._ended_record = ended_record
        self._indexes = indexes
        self._taken = False
        self._records = None
        self._error = None

    def snapshot(self):
        if not self._taken:
            self._taken = True
            try:
                self._records = self._look()
            except Exception as error:
                self._error = error
        if self._error is not None:
            raise self._error
        return self._records

    def fresh(self):
        return self._look()

    def _look(self):
        records = self._environment.task_records()
        ended_record = self._ended_record
        if (type(records) in (list, tuple) and type(ended_record) is dict and
                ended_record.get('task_id') == self._ended_task_id and
                not any(type(item) is dict and
                        item.get('task_id') == self._ended_task_id
                        for item in records)):
            records = list(records) + [ended_record]
        if type(records) in (list, tuple):
            # Kept for the whole call, so the id is never reused meanwhile.
            self._indexes[id(records)] = _RecordsIndex(records)
        return records


def _record_answers(name, records, ended_task_id):
    """The answers of the facts that depend on the Task records for one name."""
    return (_all_tasks_ended(name, records, ended_task_id),
            _is_evidence(records, name),
            _recorded_squash(ended_task_id, records))


def _fresh_keep_reason(name, looks, records, facts, decision, ended_task_id,
                       squash):
    """None when a fresh look gives the same delete decision, else the reason.

    The fresh look re-checks the answers that the Task records give for this
    name: whether every Task using it has ended, whether it is evidence, and
    the ended Task's squash evidence.  When they equal the snapshot's answers
    the decision stands.  Otherwise the decision is taken again with the fresh
    answers in place of the snapshot's; evidence of a squash merge that the
    fresh look no longer shows counts as unique commits.  An unreadable fresh
    look keeps the worktree with ``FACT_UNKNOWN``.
    """
    try:
        fresh = looks.fresh()
        before = _record_answers(name, records, ended_task_id)
        after = _record_answers(name, fresh, ended_task_id)
    except Exception:
        return REASON_FACT_UNKNOWN
    if after == before:
        return None
    fresh_facts = dict(facts)
    fresh_facts['all_tasks_ended'] = after[0]
    fresh_facts['keep_as_evidence'] = after[1]
    if squash is not None and after[2] != squash:
        fresh_facts['unique_commits'] = True
    if decide(fresh_facts) == decision:
        return None
    return _keep_reason(fresh_facts)


def _handle(entry, environment, ended, ended_task_id, looks, dry_run=False):
    """Decide and act on one named worktree."""
    if not ended:
        return _keep(entry, REASON_TASK_NOT_ENDED)
    try:
        registry_record = environment.registry_record(entry.name)
    except Exception:
        return _keep(entry, REASON_NOT_REGISTERED)
    if not _valid_registration(registry_record, entry.name):
        return _keep(entry, REASON_NOT_REGISTERED)
    project = registry_record.get('project_id')
    if (project != os.environ.get(PROJECT_ENV) or
            (project is not None and (type(project) is not str or not project)) or
            (project is None and registry_record.get('llmtool_environment') is not None)):
        return _keep(entry, REASON_PROJECT_MISMATCH)
    root = registry_record['root_realpath']
    if _already_gone(registry_record):
        # The folder is gone, so no fact can be read; the record already says
        # why, and there is nothing for the lifecycle script to remove.
        return WorktreeOutcome(entry.kind, entry.name, ALREADY_GONE)
    squash = None
    records = None
    try:
        records = looks.snapshot()
        facts = environment.facts(entry.name, root, ended_task_id, records)
        squash = _recorded_squash(ended_task_id, records)
    except Exception:
        facts = None
    decision = decide(facts) if facts is not None else KEEP
    if decision == KEEP:
        return _keep(entry, _keep_reason(facts))
    if dry_run:
        # The same decision, with no save and no lifecycle call.
        return WorktreeOutcome(entry.kind, entry.name, WOULD_DELETE)

    discard = decision == SAVE_THEN_DELETE
    if discard:
        try:
            saved = environment.save_changes(entry.name, root)
        except Exception:
            saved = None
        if saved is None:
            return _keep(entry, REASON_SAVE_FAILED)
        try:
            verified = environment.verify_saved(entry.name, saved)
        except Exception:
            verified = False
        if verified is not True:
            return _keep(entry, REASON_SAVE_UNVERIFIED)

    # Immediately before the removal, look at the store again: a change made
    # since the snapshot that turns the decision into a keep keeps it.
    reason = _fresh_keep_reason(entry.name, looks, records, facts, decision,
                                ended_task_id, squash)
    if reason is not None:
        return _keep(entry, reason)

    try:
        options = {} if project is None else {'project': project}
        evidence = () if squash is None else (squash,)
        results = environment.remove([entry.name], discard, *evidence, **options)
    except Exception:
        results = None
    result = results.get(entry.name) if isinstance(results, Mapping) else None
    if _removed(result, entry.name):
        return WorktreeOutcome(entry.kind, entry.name, DELETED)
    return _keep(entry, _removal_reason(result, entry.name))


def end_task_worktrees(record, environment, *, ended_task_id=None, ended=None,
                       dry_run=False):
    """Delete or keep the worktrees stored in one ended Task's record.

    ``record`` is the ended Task's stored record.  ``environment`` supplies
    the registry, Task records, fact finder, save/verify pair and lifecycle
    removal (see ``EndEnvironment``).  ``ended_task_id`` defaults to the
    record's own ``task_id``.  ``ended`` overrides the record's own end when a
    caller has established the end from the Task's line; the default is
    unchanged.  ``dry_run`` returns what would be deleted without saving or
    calling the lifecycle script.  Returns an ``EndResult`` with one outcome
    per certain worktree name, in record order.

    The Task records are read once per call, at the first name that needs
    them, plus once more for each worktree about to be removed (#4414).
    """
    naming = worktree_names(record)
    if ended_task_id is None and type(record) is dict:
        ended_task_id = record.get('task_id')
    if ended is None:
        ended = _record_ended(record)
    indexes = {}
    looks = _CleanupLooks(environment, ended_task_id, record, indexes)
    token = _LOOK_INDEXES.set(indexes)
    try:
        outcomes = tuple(_handle(entry, environment, ended, ended_task_id,
                                 looks, dry_run=dry_run)
                         for entry in naming.entries)
    finally:
        _LOOK_INDEXES.reset(token)
    return EndResult(outcomes, naming.naming_incomplete)


def _read_registry_record(path):
    """Read one owner-only registry record without following a symlink."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) |
                     getattr(os, 'O_NONBLOCK', 0))
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or
                stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1 or
                info.st_size > MAX_REGISTRY_BYTES):
            return None
        with os.fdopen(fd, 'rb') as stream:
            fd = -1
            raw = stream.read(MAX_REGISTRY_BYTES + 1)
    except OSError:
        return None
    finally:
        if fd >= 0:
            os.close(fd)
    if len(raw) > MAX_REGISTRY_BYTES:
        return None
    try:
        record = json.loads(raw.decode('utf-8'))
    except (UnicodeError, ValueError, RecursionError):
        return None
    return record if type(record) is dict else None


def _common_dir(canonical_root):
    result = _run_git(canonical_root, 'rev-parse', '--path-format=absolute',
                      '--git-common-dir')
    if result is None or not result.strip():
        raise RuntimeError('git common dir unavailable')
    return Path(result.strip())


def _read_untracked(root, relative):
    """Bounded bytes of one untracked file or link, or None if unreadable."""
    parts = relative.split('/')
    if (not relative or relative.startswith('/') or '\\' in relative or
            any(part in ('', '.', '..') for part in parts)):
        return None
    current = Path(root)
    for index, part in enumerate(parts):
        current = current / part
        try:
            info = current.lstat()
        except OSError:
            return None
        last = index == len(parts) - 1
        if stat.S_ISLNK(info.st_mode):
            if not last:
                return None
            try:
                target = os.readlink(current)
            except OSError:
                return None
            return ('-- symlink ' + target + '\n').encode('utf-8', 'surrogateescape')
        if last:
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_SAVE_BYTES:
                return None
            try:
                return current.read_bytes()
            except OSError:
                return None
        if not stat.S_ISDIR(info.st_mode):
            return None
    return None


def _save_private(name, root, tasks_root):
    """Save one worktree's unsaved changes to a small private file.

    Tracked changes and new files are included.  Returns a ``SavedWorktree``
    or None; a too large, unreadable or unsafe change is never saved.
    """
    diff = _run_git(root, 'diff', '--binary', '--no-ext-diff', 'HEAD', text=False)
    if diff is None:
        return None
    listing = _run_git(root, 'ls-files', '--others', '--exclude-standard', '-z')
    if listing is None:
        return None
    parts = [b'LLMTOOL-TASK-END-SAVE v1\n--- tracked diff ---\n', diff]
    total = sum(len(part) for part in parts)
    for relative in listing.split('\0'):
        if not relative:
            continue
        data = _read_untracked(root, relative)
        if data is None:
            return None
        header = ('\n--- file ' + relative + ' ---\n').encode(
            'utf-8', 'surrogateescape')
        total += len(header) + len(data)
        if total > MAX_SAVE_BYTES:
            return None
        parts.extend((header, data))
    payload = b''.join(parts)
    if len(payload) > MAX_SAVE_BYTES:
        return None

    directory = Path(tasks_root) / SAVE_DIR_NAME
    try:
        directory.mkdir(mode=0o700, exist_ok=True)
        info = directory.lstat()
    except OSError:
        return None
    if (not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode) or
            info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700):
        return None
    temporary = None
    try:
        fd, temporary = tempfile.mkstemp(prefix='.' + name + '.', suffix='.tmp',
                                         dir=str(directory))
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        target = directory / (name + '.patch')
        os.replace(temporary, target)
        temporary = None
        os.chmod(target, 0o600)
    except OSError:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except OSError:
                pass
        return None
    return SavedWorktree(str(target), hashlib.sha256(payload).hexdigest(),
                         len(payload))


def _verify_private(saved):
    """True only when the saved file is intact and private."""
    if type(saved) is not SavedWorktree:
        return False
    try:
        fd = os.open(saved.path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) |
                     getattr(os, 'O_NONBLOCK', 0))
    except OSError:
        return False
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or
                stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1 or
                info.st_size != saved.size or info.st_size > MAX_SAVE_BYTES):
            return False
        with os.fdopen(fd, 'rb') as stream:
            fd = -1
            raw = stream.read(MAX_SAVE_BYTES + 1)
    except OSError:
        return False
    finally:
        if fd >= 0:
            os.close(fd)
    return (len(raw) == saved.size and
            hashlib.sha256(raw).hexdigest() == saved.sha256)


def _lifecycle_results(completed, name):
    stdout = getattr(completed, 'stdout', '')
    if isinstance(stdout, bytes):
        try:
            stdout = stdout.decode('utf-8')
        except UnicodeError:
            return None
    if type(stdout) is not str:
        return None
    found = None
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except (TypeError, ValueError, RecursionError):
            continue
        if type(item) is dict and item.get('task_id') == name:
            found = item
    return found


def _lifecycle_remove(canonical_root, names, discard, squash=None, *, project=None):
    """Send names to the lifecycle script; return name -> lifecycle result."""
    try:
        script = locate_resource(
            LIFECYCLE_SCRIPT, script_candidate_dirs(Path(__file__).resolve()),
            LIFECYCLE_MISSING_CODE)
    except ResourceLocatorError:
        return {}
    results = {}
    for name in names:
        command = [sys.executable, '-B', str(script), '--repo-root',
                   str(canonical_root), '--retire-task-id', name]
        if project is not None:
            command.extend(('--project', project))
        if discard:
            command.extend(('--discard-uncommitted', name))
        if squash is not None:
            command.extend(('--squash-evidence', name + '=' + squash.pr_head +
                            ':' + squash.squash))
        command.append('--execute-approved-retire')
        try:
            completed = subprocess.run(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, check=False, text=True,
                timeout=GIT_TIMEOUT_SECONDS)
        except (OSError, subprocess.SubprocessError):
            results[name] = {'result': 'BLOCKED',
                             'reason': LIFECYCLE_MISSING_CODE}
            continue
        result = _lifecycle_results(completed, name)
        if result is None:
            result = {'result': 'BLOCKED', 'reason': 'LIFECYCLE_RESULT_UNKNOWN'}
        results[name] = result
    return results


def default_environment(canonical_root, tasks_root, *, store=None):
    """Build the production collaborators for one canonical repo and workspace."""
    from .task_store import TaskStore, scans_in_one_pass
    store = TaskStore() if store is None else store
    canonical_root = Path(canonical_root)
    tasks_root = Path(tasks_root)
    registry_dir = _common_dir(canonical_root) / REGISTRY_DIR_NAME

    def registry_record(name):
        if not _safe_name(name):
            return None
        return _read_registry_record(registry_dir / (name + '.json'))

    def task_records():
        # An unreadable Task record makes every worktree answer unknown; the
        # caller then keeps the worktree instead of deleting it on a partial
        # view. #3353: each call is still a fresh look at the store, reading
        # each record once.
        records = []
        if scans_in_one_pass(store):
            for _task_id, record, error in store.scan_records():
                if error is not None:
                    raise error
                if type(record) is not dict:
                    raise ValueError('unreadable task record')
                records.append(record)
            return records
        for task_id in store.task_ids():
            record = store.get(task_id)
            if type(record) is not dict:
                raise ValueError('unreadable task record')
            records.append(record)
        return records

    def facts(name, root, ended_task_id, records):
        if os.environ.get(PROJECT_ENV) is not None and not project_git_reads_safe(root):
            return None
        return _worktree_facts(name, root, ended_task_id, records)

    def save_changes(name, root):
        return _save_private(name, root, tasks_root)

    def verify_saved(name, saved):
        return _verify_private(saved)

    def remove(names, discard, squash=None, *, project=None):
        options = {} if project is None else {'project': project}
        return _lifecycle_remove(canonical_root, names, discard, squash, **options)

    return EndEnvironment(registry_record, task_records, facts, save_changes,
                          verify_saved, remove)
