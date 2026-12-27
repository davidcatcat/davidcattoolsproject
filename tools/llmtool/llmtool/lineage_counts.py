"""#1502 WP-D L1: chain-wide repair counts across Task continuations.

A Task may continue one earlier Task through its write-once 'continues' field,
set only by `task record-pm --continues TASK`. The chain of a Task is the Task,
its predecessor, that Task's predecessor and so on: at most MAX_CHAIN Tasks.
Review repairs, failed review HEADs and test failures are summed over the
chain, so a continuation never resets a limit.

Fail closed (spec section 7): an unreadable or malformed predecessor, a cycle,
a fork (one Task continued by two records; with successors counted, anywhere
in the chain) or a chain over MAX_CHAIN makes every count
repair_policy.UNKNOWN, which the policy treats as the limit. A count is never
0 by doubt.

Atomicity (phase 2): record-pm runs check_continues and the create under one
store-wide continues lock, so a predecessor gets at most one successor. A
review repair reads the chain counts and writes its claim under the chain lock
of the chain's oldest Task (chain_key), so two repairs in one chain cannot
both spend the last repair. A lock that cannot be taken refuses; nothing is
checked or written without it.

Chain views (phase 2 R2; pure, no store writes, no callers yet): store_records
reads one bounded store snapshot; chain_in finds a Task's chain and key in it;
d6_task_ids and delegate_chain gather the chains of a delegated Task and its
D6 Tasks for the chain-wide Developer repair cap; recorded_result_heads and
check_continuation_link refuse CONTINUATION_LINK_REQUIRED when a base SHA is a
result head of a Task outside the chain; acquire_chain_locks takes several
chain locks in sorted order. Doubt returns None or refuses.
"""

import contextlib
import re
import threading
import time

from .errors import LLMToolError
from .repair_policy import UNKNOWN

MAX_CHAIN = 16
MAX_DELEGATE_MEMBERS = 2 * MAX_CHAIN
STORE_SCAN_MAX = 20000
_HEX32 = re.compile(r'[0-9a-f]{32}')
_HEX40 = re.compile(r'[0-9a-f]{40}')
_EC2_SUFFIX = '-ec2'   # review_repair.EC2_FAMILY_SUFFIX


def _hex32(value):
    return type(value) is str and _HEX32.fullmatch(value) is not None


def _hex40(value):
    return type(value) is str and _HEX40.fullmatch(value) is not None


def _refuse(code, successor=None, *, detail=None, holder=None, held_seconds=None,
            part=None, parts=None):
    error = LLMToolError(code if detail is None else f'{code} {detail}')
    error.continues_code = code
    if successor is not None:
        error.continues_successor = successor
    if holder is not None:
        error.continues_holder = holder
    if held_seconds is not None:
        error.continues_held_seconds = held_seconds
    if part is not None:
        # #3353 timing: the holder's part in progress and finished parts' seconds.
        error.continues_part = part
        error.continues_parts = parts
    raise error from None


# #2188 section 6: fields that a successor left by a delegate refused before its
# first write still has empty. 'claims' covers both claim lists and the check
# repair of a project's Task (#5112).
_EMPTY_SUCCESSOR_FIELDS = ('developer', 'completion', 'lineage',
                           'review_repair_claims', 'review_dispatch_claim',
                           'project_check_repair')


def _empty_successor(record, task_id):
    """task_id when record is an empty successor, else None (fail closed).

    Empty: a 32-hex task_id equal to the scanned ID, and no developer,
    completion, claims or lineage (each absent, None or an empty list). Such a
    Task counts nothing; the PM re-delegates it instead of forking the chain.
    """
    if not _hex32(task_id) or record.get('task_id') != task_id:
        return None
    for field in _EMPTY_SUCCESSOR_FIELDS:
        value = record.get(field)
        if value is not None and not (type(value) is list and not value):
            return None
    return task_id


def chain_records(store, task):
    """[task, predecessor, ...] in chain order, or None when any link is in doubt."""
    if type(task) is not dict:
        return None
    # The Task's own ID is not checked here: a Task without continues counts as before.
    records, seen, current = [task], {task.get('task_id')}, task
    while 'continues' in current:
        previous = current['continues']
        if (not _hex32(previous) or previous in seen or len(records) >= MAX_CHAIN or
                store is None):
            return None
        try:
            record = store.get(previous)
        except Exception:
            return None
        if type(record) is not dict or record.get('task_id') != previous:
            return None
        records.append(record)
        seen.add(previous)
        current = record
    return records


def successor_records(store, task, members):
    """The Tasks that continue task, nearest first, or None when any read is in doubt.

    members holds the IDs already in the chain (the Task and its predecessors);
    their records are not read again. Every member, the Task's predecessors
    included, must have at most one successor: each predecessor's one successor
    is the member before it, so any other record continuing a predecessor is a
    fork (review F1 v2). A fork anywhere in the chain (at a predecessor, the
    Task or a later Task), a cycle or a chain over MAX_CHAIN is in doubt, from
    whichever chain Task the walk starts.
    """
    try:
        task_ids = list(store.task_ids())
    except Exception:
        return None
    own_id = task.get('task_id')
    by_link = {}
    for other_id in task_ids:
        if other_id in members:
            continue
        try:
            other = store.get(other_id)
        except Exception:
            return None
        if type(other) is not dict:
            return None
        link = other.get('continues')
        if type(link) is str:
            if link in members and link != own_id:
                # An off-path successor of a predecessor: the chain forks.
                return None
            by_link.setdefault(link, {})[other.get('task_id')] = other
    successors, seen, current = [], set(members), task.get('task_id')
    while current in by_link:
        found = list(by_link[current].values())
        if len(found) != 1:
            return None
        record = found[0]
        if (not _hex32(record.get('task_id')) or record['task_id'] in seen or
                len(seen) + 1 > MAX_CHAIN):
            return None
        successors.append(record)
        seen.add(record['task_id'])
        current = record['task_id']
    return successors


def chain_key(store, task):
    """The oldest Task ID of task's continuation chain: the chain lock key.

    A Task without continues is its own key. A chain in doubt also gives the
    Task's own ID; its counts are then UNKNOWN, and a caller that recomputes
    the key under the lock refuses when it no longer matches.
    """
    records = chain_records(store, task)
    if not records:
        return task.get('task_id') if type(task) is dict else None
    return records[-1].get('task_id')


def _unknown():
    return {'chain': UNKNOWN, 'review_repairs': UNKNOWN, 'review_heads': UNKNOWN,
            'test_fails': UNKNOWN}


def _test_repair_exempt(store, claim):
    """Decide all exemptions from the same repair record. Doubt counts."""
    if store is None or type(claim) is not dict:
        return False
    repair_task_id = claim.get('repair_task_id')
    if type(repair_task_id) is not str or not repair_task_id:
        return False
    try:
        record = store.get(repair_task_id)
    except Exception:
        return False
    if type(record) is not dict or record.get('task_id') != repair_task_id:
        return False
    developer = record.get('developer')
    if type(developer) is not dict:
        return False
    if developer.get('state') == 'BLOCKED':
        return _test_repair_no_change(record, developer)
    if not _no_launch_evidence(record, developer):
        return False
    if (developer.get('state') == 'DEVELOPER_UNAVAILABLE' and
            developer.get('error_code') in ('REMOTE_HOST_BUSY', 'REMOTE_HOST_HELD')):
        return developer.get('error_cause') == 'REMOTE_D6_UNCHANGED'
    return _test_repair_no_work(record, developer)


def _test_repair_no_work(record, developer):
    """#4377: a route failure or abandoned dispatch with no work or result."""
    from . import worker_availability

    state = developer.get('state')
    if state in ('DEVELOPER_PENDING', 'DEVELOPER_DISPATCHING'):
        # TaskStore validates the PM's abandonment mark on read.
        mark = record.get('abandonment')
        if type(mark) is not dict or not mark or developer.get('error_code') is not None:
            return False
    elif state in ('DEVELOPER_UNAVAILABLE', 'DEVELOPER_OUTCOME_UNKNOWN'):
        if not worker_availability.route_failure(record):
            return False
    else:
        return False
    if any(developer.get(key) is not None for key in (
            'reported', 'claude_result', 'result_status', 'final_answer', 'result',
            'result_head', 'no_changes_diagnosis')):
        return False
    # Even an uncommitted result can have a null head. The shared check
    # already validated the shape of completion and evidence.
    completion = record.get('completion') or {}
    evidence = completion.get('evidence') or {}
    return (completion.get('state', 'WAITING_EXECUTOR') == 'WAITING_EXECUTOR' and
            evidence.get('result') is None and evidence.get('result_head') is None)


def _test_repair_no_change(record, developer):
    """True only when claim's stored repair Task proves a BLOCKED no-change run.

    Fails closed (returns False, so the claim still counts toward test_fails)
    whenever the store or repair Task is missing/unreadable, developer.state or
    the derived repair state is not 'BLOCKED', any diff or changed file is
    recorded, execution is missing or lacks CONFIRMED cleanup (or has a status
    other than BLOCKED, except AGY_BLOCKED on profile 'agy' which also accepts
    DONE), or any committed result head is present.
    """
    if developer.get('artifact') not in (None, ''):
        return False
    if developer.get('artifact_sha256') is not None:
        return False
    changed_files = developer.get('changed_files')
    if changed_files is not None and (type(changed_files) is not list or bool(changed_files)):
        return False
    progress = developer.get('progress')
    if progress is not None:
        if type(progress) is not dict:
            return False
        p_changed = progress.get('changed_files')
        if p_changed is not None and (type(p_changed) is not list or bool(p_changed)):
            return False
        p_head = progress.get('head_sha')
        source_sha = developer.get('source_sha')
        if p_head is not None and p_head != source_sha:
            return False
    execution = developer.get('execution')
    allowed_execution_statuses = ('BLOCKED', 'DONE') if (
        developer.get('provider_profile') == 'agy' and
        developer.get('error_code') == 'AGY_BLOCKED'
    ) else ('BLOCKED',)
    if (type(execution) is not dict or
            execution.get('status') not in allowed_execution_statuses or
            execution.get('cleanup_status') != 'CONFIRMED'):
        return False
    heads = recorded_result_heads(record)
    if heads is None or heads:
        return False
    completion = record.get('completion')
    if completion is not None:
        if type(completion) is not dict:
            return False
        evidence = completion.get('evidence')
        if evidence is not None:
            if type(evidence) is not dict:
                return False
            source_sha = evidence.get('source_sha')
            result = evidence.get('result')
            result_head = result.get('result_head') if type(result) is dict else None
            for candidate in (evidence.get('result_head'), result_head):
                if candidate is not None and candidate != source_sha:
                    return False
    from . import task_advance
    try:
        return task_advance.derive_repair_state(record) == 'BLOCKED'
    except Exception:
        return False


def _no_launch_evidence(record, developer):
    """Shared by no-free-place and no-work claims. Malformed evidence counts."""
    if developer.get('usage') is not None:
        return False
    if developer.get('execution') is not None:
        return False
    if developer.get('artifact') not in (None, ''):
        return False
    if developer.get('artifact_sha256') is not None:
        return False
    changed_files = developer.get('changed_files')
    if changed_files is not None and (type(changed_files) is not list or bool(changed_files)):
        return False
    if developer.get('progress') is not None:
        return False
    heads = recorded_result_heads(record)
    if heads is None or heads:
        return False
    completion = record.get('completion')
    if completion is not None:
        if type(completion) is not dict:
            return False
        evidence = completion.get('evidence')
        if evidence is not None:
            if type(evidence) is not dict:
                return False
            source_sha = evidence.get('source_sha')
            result = evidence.get('result')
            result_head = result.get('result_head') if type(result) is dict else None
            for candidate in (evidence.get('result_head'), result_head):
                if candidate is not None and candidate != source_sha:
                    return False
    return True


def lineage_counts(store, task, *, base_family, include_successors=False):
    """Chain-wide counts for one Task; each value is known or UNKNOWN.

    review_repairs: review repair claims. Every Task of a chain, the Task
      itself included, adds every review-family claim (family not '-ec2',
      legacy EC2 claims included), any PR.
    review_heads: {head: 'FAIL'} for those claims, one entry per HEAD.
    test_fails: EC2 and CI repair claims. Every Task of a chain, the Task
      itself included, adds every '-ec2' claim and every legacy EC2 claim, any
      PR, except claims whose stored repair Task proves a BLOCKED no-change run
      (fail closed on any doubt), or a run recorded unavailable before launch
      for want of a free place on a host with nothing changed, or a route
      failure or abandoned pending/dispatching Task with no work recorded.
    chain: the Task IDs of the chain, the Task first.

    A Task alone in its chain (no continues and, when include_successors, no
    successor) counts as before: only its claims in the stored base_family
    (review) and '<base>-ec2' plus legacy EC2 claims in base_family (tests).

    include_successors (review_repair under the chain lock, and
    task_advance._test_fail_count so both agree): every Task that
    continues this one is counted like a predecessor and listed after the
    predecessors, so a repair on an earlier Task of the chain sees the claims
    of later ones. A store scan in doubt, or a fork anywhere in the chain
    (a predecessor, the Task or a later Task continued by two records), makes
    every count UNKNOWN: an ambiguous chain is never counted from one branch.
    """
    from .review_repair import ec2_claim_kind
    if type(base_family) is not str:
        return _unknown()
    records = chain_records(store, task)
    if records is None:
        return _unknown()
    if include_successors:
        if store is None:
            return _unknown()
        later = successor_records(store, task,
                                  {record.get('task_id') for record in records})
        if later is None or len(records) + len(later) > MAX_CHAIN:
            return _unknown()
        records = records + later
    # Family-local counting only for a Task alone in its chain; in a chain every
    # Task's claims count on any PR, the Task's own included (#1502 F1).
    local = len(records) == 1
    review, tests, heads, heads_known = 0, 0, {}, True
    for record in records:
        claims = record.get('review_repair_claims', [])
        if type(claims) is not list or any(type(item) is not dict for item in claims):
            return _unknown()
        for claim in claims:
            family = claim.get('family', f"pr-{claim.get('pr')}")
            legacy = ec2_claim_kind(claim) == 'LEGACY'
            if local:
                is_review = family == base_family
                is_test = (family == base_family + _EC2_SUFFIX or
                           (family == base_family and legacy))
            elif type(family) is not str:
                return _unknown()
            else:
                is_review = not family.endswith(_EC2_SUFFIX)
                is_test = family.endswith(_EC2_SUFFIX) or legacy
            if is_review:
                review += 1
                head = claim.get('head_sha')
                if type(head) is str:
                    heads[head] = 'FAIL'
                else:
                    heads_known = False
            if is_test and not _test_repair_exempt(store, claim):
                tests += 1
    return {'chain': [record.get('task_id') for record in records],
            'review_repairs': review,
            'review_heads': heads if heads_known else UNKNOWN,
            'test_fails': tests}


def chain_review_repairs(store, task):
    """Every review repair claim of task's whole chain: a count or UNKNOWN.

    The auto review repair limit (v92 F1, CWE-841): every chain Task (the Task,
    its predecessors and its successors) adds every claim whose family is not
    '-ec2', on any PR and in any PR family, legacy EC2 claims included. A Task
    alone in its chain counts all its families too. '-ec2' claims are test
    failures, not review repairs. Any read, link or claim in doubt is UNKNOWN,
    which the caller treats as used. Run it under the chain lock.
    """
    if type(task) is not dict:
        return UNKNOWN
    records = chain_records(store, task)
    if records is None or store is None:
        return UNKNOWN
    later = successor_records(store, task, {record.get('task_id') for record in records})
    if later is None or len(records) + len(later) > MAX_CHAIN:
        return UNKNOWN
    count = 0
    for record in records + later:
        claims = record.get('review_repair_claims', [])
        if type(claims) is not list:
            return UNKNOWN
        for claim in claims:
            if type(claim) is not dict:
                return UNKNOWN
            family = claim.get('family', f"pr-{claim.get('pr')}")
            if type(family) is not str:
                return UNKNOWN
            if not family.endswith(_EC2_SUFFIX):
                count += 1
    return count


def _repair_packet_task(record):
    """(present, original Task ID) for a Task's repair_packet.

    present is True when the record carries the field. The original is None
    when the packet cannot be decoded, has the wrong shape or is not canonical:
    that Task's original work is then unknown, never guessed.
    """
    if 'repair_packet' not in record:
        return False, None
    from .start_failure import decode_repair_packet
    packet = decode_repair_packet(record.get('repair_packet'))
    if packet is None:
        return True, None
    return True, packet['task']


def debug_lineage_key(store, task):
    """Return the continuation root of the original work.

    A repair-created Task resolves through its repair_packet to the original
    Task, so it shares that Task's Debug lineage, count and lock key. The walk
    is bounded by MAX_CHAIN and never revisits a Task, so a repair of a repair
    resolves in order and a cycle gives None. A missing or unusable packet on
    a repair Task gives None, as any unresolvable Task does. A Task without a
    repair_packet keeps its existing key.
    """
    return _debug_lineage_key(store, task, frozenset(), 0)


def _debug_lineage_key(store, task, seen, steps):
    if type(task) is not dict:
        return None
    is_repair, original_id = _repair_packet_task(task)
    if is_repair:
        task_id = task.get('task_id')
        if (store is None or not _hex32(original_id) or
                type(task_id) is not str or task_id in seen or steps >= MAX_CHAIN):
            return None
        try:
            original = store.get(original_id)
        except Exception:
            return None
        if type(original) is not dict or original.get('task_id') != original_id:
            return None
        return _debug_lineage_key(store, original, seen | {task_id}, steps + 1)
    records = chain_records(store, task)
    if records is None:
        return None
    oldest = records[-1]
    line = oldest.get('lineage', {})
    if type(line) is not dict:
        return None
    if line.get('kind') in ('child', 'replan'):
        root_id = line.get('lineage_id')
        try:
            root = store.get(root_id)
        except Exception:
            return None
        if (type(root) is not dict or root.get('task_id') != root_id or
                root.get('lineage', {}).get('kind') != 'root'):
            return None
        oldest = root
    roots = chain_records(store, oldest)
    return roots[-1].get('task_id') if roots else None


def _repair_lineage_members(records, members):
    """The repair-created Task IDs that resolve into members, or None in doubt.

    A repair Task shares the Debug lineage of the Task named by its
    repair_packet. Repairs of repairs join through the same bounded walk: each
    Task is added at most once and a cycle never loops. A repair_packet that
    cannot be parsed or shaped makes the whole set unknown, because its
    lineage cannot be decided.
    """
    by_original = {}
    for task_id, record in records.items():
        if type(task_id) is not str or type(record) is not dict:
            return None
        present, original_id = _repair_packet_task(record)
        if present:
            if original_id is None:
                return None
            by_original.setdefault(original_id, []).append(task_id)
    added = set()
    frontier = set(members)
    while frontier:
        following = set()
        for original_id in frontier:
            for repair_id in by_original.get(original_id, ()):
                if repair_id not in added:
                    added.add(repair_id)
                    following.add(repair_id)
        frontier = following
    return added


def debug_lineage_members(store, task):
    """Return the original work members from a complete, unambiguous snapshot."""
    if type(task) is not dict:
        return None
    records = store_records(store)
    key = debug_lineage_key(store, task)
    if (records is None or key is None or task.get('task_id') not in records or
            any('lineage' in record and type(record['lineage']) is not dict
                for record in records.values())):
        return None
    root_chain = chain_in(records, key)
    if root_chain is None:
        return None
    members = set(root_chain[0])
    for root_id in root_chain[0]:
        line = records[root_id].get('lineage', {})
        if type(line) is not dict:
            return None
        related = {other_id for other_id, other in records.items()
                   if type(other.get('lineage')) is dict and
                   other['lineage'].get('kind') in ('child', 'replan') and
                   other['lineage'].get('lineage_id') == root_id}
        for split in line.get('splits', ()):
            if type(split) is not dict or type(split.get('children')) is not list:
                return None
            if not set(split['children']) <= related:
                return None
        for member in related:
            chain = chain_in(records, member)
            if chain is None:
                return None
            members.update(chain[0])
    repairs = _repair_lineage_members(records, members)
    if repairs is None:
        return None
    members.update(repairs)
    if task['task_id'] not in members:
        return None
    return {member: records[member] for member in sorted(members)}


def chain_debug_used(store, task, entries, is_used):
    """Count reservations and used Debugs once across the original work."""
    if type(entries) is not list:
        return UNKNOWN, UNKNOWN
    members = debug_lineage_members(store, task)
    if members is None:
        return UNKNOWN, UNKNOWN
    used = 0
    for member, record in members.items():
        items = entries if member == task['task_id'] else record.get('high_debug', [])
        if type(items) is not list:
            return UNKNOWN, UNKNOWN
        used += sum(1 for item in items if is_used(item))
    return used, used


def check_continues(store, task_id, predecessor):
    """Refuse, with a fixed code, a --continues link that breaks the chain shape.

    Refused: a malformed or unknown Task, the Task itself, a predecessor that is
    a split child or REPLAN of another lineage, a predecessor that already has a
    successor, a cycle and a chain over MAX_CHAIN Tasks. Any read doubt refuses.
    A CONTINUES_PREDECESSOR_HAS_SUCCESSOR refusal sets continues_successor to
    the successor's ID only when that successor is empty (#2188 section 6).
    #3353: under record-pm's continues lock, this names the new Task as the
    lock's holder and marks each part of the locked work as it starts (list
    the store, read the predecessor, scan for a successor, walk the chain, then
    the create that follows); the metadata is best effort and never changes a
    check, its order or what is read.
    A TaskStore reading its own files lists who continues whom from its links
    summary (TaskStore.continues_index), so the scan reads only the Tasks
    linked to the predecessor and any record the summary cannot vouch for,
    not every stored Task; each Task it reads is read through get() as before.
    """
    if _hex32(task_id):
        name_holder = getattr(store, 'set_continues_lock_holder', None)
        if callable(name_holder):
            try:
                name_holder(task_id)
            except Exception:
                pass
    if not _hex32(predecessor):
        _refuse('CONTINUES_TASK_INVALID')
    if predecessor == task_id:
        _refuse('CONTINUES_SELF')
    _mark_part(store, 'list_store')
    indexed = _indexed_store(store)
    try:
        if indexed:
            # Who continues whom comes from the store's links summary, which
            # reads only records it does not cover; the predecessor and each
            # Task linked to it are still read below as before.
            links, doubt = store.continues_index()
            listed = ((predecessor in links or predecessor in doubt) and
                      store.continues_visible(predecessor))
            task_ids = sorted(doubt | {other_id for other_id, link in links.items()
                                       if link == predecessor})
        else:
            task_ids = list(store.task_ids())
            listed = predecessor in task_ids
    except Exception:
        _refuse('CONTINUES_STORE_UNAVAILABLE')
    if not listed:
        _refuse('CONTINUES_TASK_UNKNOWN')
    _mark_part(store, 'read_predecessor')
    try:
        record = store.get(predecessor)
    except Exception:
        _refuse('CONTINUES_CHAIN_INVALID')
    if type(record) is not dict or record.get('task_id') != predecessor:
        _refuse('CONTINUES_CHAIN_INVALID')
    lineage = record.get('lineage')
    if type(lineage) is dict and lineage.get('kind') in ('child', 'replan'):
        _refuse('CONTINUES_LINEAGE_CONFLICT')
    if 'lineage' in record and type(lineage) is not dict:
        _refuse('CONTINUES_CHAIN_INVALID')
    _mark_part(store, 'scan_successors')
    for other_id in task_ids:
        if other_id == predecessor:
            continue
        if indexed:
            # Only Tasks linked to the predecessor, or in doubt, are listed
            # here; one task_ids() would not list is skipped as before.
            try:
                visible = store.continues_visible(other_id)
            except Exception:
                _refuse('CONTINUES_STORE_UNAVAILABLE')
            if not visible:
                continue
        try:
            other = store.get(other_id)
        except Exception:
            _refuse('CONTINUES_STORE_UNAVAILABLE')
        if type(other) is not dict:
            _refuse('CONTINUES_STORE_UNAVAILABLE')
        if other.get('continues') == predecessor:
            # #2188 section 6: an empty successor is named so the PM can
            # re-delegate it; any other successor is not named.
            _refuse('CONTINUES_PREDECESSOR_HAS_SUCCESSOR',
                    successor=_empty_successor(other, other_id))
        if indexed:
            # The summary named a successor its record does not bind.
            _refuse('CONTINUES_STORE_UNAVAILABLE')
    # The new Task plus the predecessor's chain: no cycle, at most MAX_CHAIN Tasks.
    _mark_part(store, 'walk_chain')
    seen, current = {task_id, predecessor}, record
    length = 2
    while 'continues' in current:
        previous = current['continues']
        if not _hex32(previous):
            _refuse('CONTINUES_CHAIN_INVALID')
        if previous in seen:
            _refuse('CONTINUES_CYCLE')
        length += 1
        if length > MAX_CHAIN:
            _refuse('CONTINUES_CHAIN_TOO_LONG')
        try:
            current = store.get(previous)
        except Exception:
            _refuse('CONTINUES_CHAIN_INVALID')
        if type(current) is not dict or current.get('task_id') != previous:
            _refuse('CONTINUES_CHAIN_INVALID')
        seen.add(previous)
    if length > MAX_CHAIN:
        _refuse('CONTINUES_CHAIN_TOO_LONG')
    # record-pm's create follows under the same lock.
    _mark_part(store, 'create')
    return None


def _mark_part(store, part):
    """#3353 timing: best effort; never changes a check or what is read."""
    mark = getattr(store, 'continues_lock_part', None)
    if callable(mark):
        try:
            mark(part)
        except Exception:
            pass


# Process-local locks stand in for the file locks only for stores that are not
# a TaskStore (in-memory test stores, which no other process can share). A
# TaskStore always takes its flock sidecar. #4116 follow-up: each local lock is a
# readers-writer lock, as the flock sidecar is: the continuation check of
# task advance holds the continues lock shared, record-pm holds it exclusive.
_LOCAL_GUARD = threading.Lock()
_LOCAL_LOCKS = {}
_LOCAL_HOLDERS = {}


class _LocalReadWrite:
    """A bounded-wait readers-writer lock for one process-local lock name."""

    def __init__(self):
        self._cond = threading.Condition(threading.Lock())
        self._readers = 0
        self._writer = False

    def acquire(self, *, shared, timeout):
        deadline = time.monotonic() + timeout
        with self._cond:
            while self._writer or (not shared and self._readers):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cond.wait(remaining)
            if shared:
                self._readers += 1
            else:
                self._writer = True
            return True

    def release(self, *, shared):
        with self._cond:
            if shared:
                self._readers -= 1
            else:
                self._writer = False
            self._cond.notify_all()


@contextlib.contextmanager
def _local_lock(name, *, holder=None, shared=False):
    from .task_store import LINEAGE_LOCK_TIMEOUT_SECONDS
    with _LOCAL_GUARD:
        lock = _LOCAL_LOCKS.setdefault(name, _LocalReadWrite())
    named = type(name) is tuple and name[0] == 'continues' and not shared
    if not lock.acquire(shared=shared, timeout=LINEAGE_LOCK_TIMEOUT_SECONDS):
        error = LLMToolError('LINEAGE_LOCK_BUSY')
        if type(name) is tuple and name[0] == 'continues':
            with _LOCAL_GUARD:
                held = _LOCAL_HOLDERS.get(name)
            held_holder, started_at = held if held is not None else ('pending', None)
            error.continues_holder = held_holder
            error.continues_held_seconds = (
                0 if started_at is None else max(0, int(time.time() - started_at)))
        raise error
    if named:
        with _LOCAL_GUARD:
            _LOCAL_HOLDERS[name] = (holder or 'pending', time.time())
    try:
        yield
    finally:
        if named:
            with _LOCAL_GUARD:
                _LOCAL_HOLDERS.pop(name, None)
        lock.release(shared=shared)


def _held_parts(error):
    """(part, {finished part: seconds}) a busy lock reported, or (None, None).

    Only known part names and seconds pass; anything else reports no parts.
    """
    from .task_store import CONTINUES_LOCK_PARTS, _continues_lock_parts
    part = getattr(error, 'continues_part', None)
    if type(part) is not str or part not in CONTINUES_LOCK_PARTS:
        return None, None
    parts = _continues_lock_parts(getattr(error, 'continues_parts', None))
    if parts is None or part in parts:
        return None, None
    return part, parts


def _continues_holder(holder):
    """Only a Task ID or the word pending is recorded; anything else is pending."""
    return holder if holder == 'pending' or _hex32(holder) else 'pending'


def _store_lock(store, kind, key=None, *, holder=None):
    from .task_store import TaskStore
    if isinstance(store, TaskStore):
        return (store.continues_lock(holder) if kind == 'continues'
                else store.chain_lock(key))
    return _local_lock((kind, key), holder=holder)


@contextlib.contextmanager
def continues_lock(store, holder=None):
    """Hold the store-wide continues lock across check_continues and the create.

    A lock that cannot be taken refuses CONTINUES_LOCK_UNAVAILABLE before any
    check or write; the lock is released on every path. The holder is the Task
    ID creating the successor, or pending when it is not known; the refusal
    reports that metadata and the held seconds, never the holder's content.
    """
    holder = _continues_holder(holder)
    stack = contextlib.ExitStack()
    try:
        stack.enter_context(_store_lock(store, 'continues', holder=holder))
    except LLMToolError as error:
        held_holder = getattr(error, 'continues_holder', 'pending')
        if held_holder != 'pending' and not _hex32(held_holder):
            held_holder = 'pending'
        held_seconds = getattr(error, 'continues_held_seconds', 0)
        if type(held_seconds) is not int or held_seconds < 0:
            held_seconds = 0
        detail = f'holder={held_holder} held_seconds={held_seconds}'
        part, parts = _held_parts(error)
        if part is not None:
            finished = ','.join(f'{name}:{seconds:.3f}' for name, seconds in parts.items())
            detail += f' part={part} parts={finished or "none"}'
        _refuse('CONTINUES_LOCK_UNAVAILABLE', detail=detail,
                holder=held_holder, held_seconds=held_seconds, part=part, parts=parts)
    except Exception:
        _refuse('CONTINUES_LOCK_UNAVAILABLE')
    with stack:
        yield


# #4116 follow-up: the continuation check of `task advance`. It reads only the
# continues link and the abandonment mark of the Task and the Tasks continuing
# it (of every stored Task for a store that is not a TaskStore), holding the
# continues lock shared: checks of any number of advances run side by side,
# and record-pm --continues, which holds the lock exclusive across its check
# and create, can record no continuation while a check reads. A continuation
# is therefore either recorded before the check took the lock (and seen by
# it) or after the check let it go (and seen by the next check).
class ContinuationCheckUnmade(LLMToolError):
    """The continuation check could not be made: the lock or a record failed."""


@contextlib.contextmanager
def continues_read_lock(store):
    """Hold the store-wide continues lock shared for one continuation check.

    A TaskStore (or a store with its own continues_read_lock) takes its shared
    flock; any other store takes the process-local readers-writer lock that
    continues_lock takes exclusive. A lock that cannot be taken in its bounded
    wait raises ContinuationCheckUnmade; the lock is released on every path.
    """
    from .task_store import TaskStore
    own = getattr(store, 'continues_read_lock', None)
    stack = contextlib.ExitStack()
    try:
        if isinstance(store, TaskStore) or callable(own):
            stack.enter_context(own())
        else:
            stack.enter_context(_local_lock(('continues', None), shared=True))
    except Exception:
        raise ContinuationCheckUnmade('CONTINUATION_CHECK_LOCK_BUSY') from None
    with stack:
        yield


@contextlib.contextmanager
def continues_summary_hold(store):
    """Try a TaskStore's shared continues lock without waiting; never refuses.

    Security review v93 F1: only a thread holding the continues lock may
    replace the links summary. The first continuation check of a real `task
    advance` holds it this way, so an unchanged store is not read in full on
    each check. A lock that is busy (record-pm is recording) or cannot be
    taken leaves the check to run as before, unlocked, and then it writes
    nothing. Any other store is left as it is. Yields True when held.
    """
    from .task_store import TaskStore
    stack = contextlib.ExitStack()
    held = False
    if (isinstance(store, TaskStore) and
            type(store).continues_read_lock is TaskStore.continues_read_lock and
            'continues_read_lock' not in vars(store)):
        try:
            stack.enter_context(store.continues_read_lock(timeout=0))
            held = True
        except Exception:
            held = False
    with stack:
        yield held


def _indexed_store(store):
    """True for a TaskStore whose records are its own files.

    Only then do the links summary and the record files describe the same
    Tasks. A store whose get or task_ids is replaced (a subclass or an
    instance attribute) keeps the full read through those methods.
    """
    from .task_store import TaskStore
    if not isinstance(store, TaskStore):
        return False
    kind = type(store)
    own = vars(store)
    return (kind.get is TaskStore.get and kind.task_ids is TaskStore.task_ids and
            kind.continues_index is TaskStore.continues_index and
            'get' not in own and 'task_ids' not in own and
            'continues_index' not in own and 'continues_tree_links' not in own)


def continuation_links(store, task_id=None):
    """{task_id: (continues or None, abandoned)} for every stored Task.

    A store with continues_links (TaskStore) reads each record's file once,
    without the full record validation, which this check does not need; any
    other store is read through store_records. Raises ContinuationCheckUnmade
    when the store cannot be listed, a record cannot be read, an ID or link is
    malformed or the store lists more than STORE_SCAN_MAX Tasks. Nothing is
    written.

    With task_id, a TaskStore reading its own files gives only task_id and
    every Task that continues it (TaskStore.continues_tree_links): the
    record reads do not grow with unrelated Tasks, and the answer of the
    continuation check is the same, since it looks only at those Tasks. Any
    doubt the full read would raise for them raises here too. The links
    summary that tree read keeps is written to the store root only when this
    thread holds the store's continues lock; otherwise nothing is written.
    """
    if store is None:
        raise ContinuationCheckUnmade('CONTINUATION_CHECK_RECORD_UNREADABLE')
    read_links = getattr(store, 'continues_links', None)
    if task_id is not None and _indexed_store(store):
        try:
            links = store.continues_tree_links(task_id)
        except Exception:
            raise ContinuationCheckUnmade(
                'CONTINUATION_CHECK_RECORD_UNREADABLE') from None
    elif callable(read_links):
        try:
            links = read_links()
        except Exception:
            raise ContinuationCheckUnmade(
                'CONTINUATION_CHECK_RECORD_UNREADABLE') from None
    else:
        records = store_records(store)
        if records is None:
            raise ContinuationCheckUnmade('CONTINUATION_CHECK_RECORD_UNREADABLE')
        links = {}
        for task_id, record in records.items():
            if record.get('task_id') != task_id:
                raise ContinuationCheckUnmade('CONTINUATION_CHECK_RECORD_UNREADABLE')
            links[task_id] = (record.get('continues'),
                              record.get('abandonment') is not None)
    if type(links) is not dict or len(links) > STORE_SCAN_MAX:
        raise ContinuationCheckUnmade('CONTINUATION_CHECK_RECORD_UNREADABLE')
    for task_id, value in links.items():
        if (type(task_id) is not str or not task_id or type(value) is not tuple or
                len(value) != 2 or type(value[1]) is not bool or
                (value[0] is not None and type(value[0]) is not str)):
            raise ContinuationCheckUnmade('CONTINUATION_CHECK_RECORD_UNREADABLE')
    return links


def acquire_chain_lock(store, key):
    """Take the exclusive chain lock keyed by the chain's oldest Task ID.

    Returns a release callable (safe to call more than once). Raises when the
    lock cannot be taken within its bounded wait; the caller refuses.
    """
    if not isinstance(key, str) or not key:
        raise LLMToolError('LINEAGE_LOCK_INVALID')
    stack = contextlib.ExitStack()
    stack.enter_context(_store_lock(store, 'chain', key))
    return stack.close


def acquire_chain_locks(store, keys):
    """Take the chain locks of keys in sorted order; return one release callable.

    Sorted, de-duplicated order means two callers with overlapping key sets
    cannot deadlock. The release is idempotent and releases in reverse order.
    On any acquire failure the locks already taken are released and the
    failure is re-raised. A non-list, an empty list, or an empty or non-str
    key raises LINEAGE_LOCK_INVALID before any lock is taken.
    """
    if (type(keys) is not list or not keys or
            any(type(key) is not str or not key for key in keys)):
        raise LLMToolError('LINEAGE_LOCK_INVALID')
    held, guard = [], threading.Lock()

    def release():
        with guard:
            taken = held[::-1]
            held.clear()
        first = None
        for undo in taken:
            try:
                undo()
            except Exception as error:   # release every lock before reporting
                if first is None:
                    first = error
        if first is not None:
            raise first

    try:
        for key in sorted(set(keys)):
            held.append(acquire_chain_lock(store, key))
    except BaseException:
        try:
            release()
        except Exception:
            pass   # the acquire failure is the error the caller sees
        raise
    return release


def store_records(store):
    """{task_id: record} for every stored Task, or None when the scan is in doubt.

    store.task_ids() is read once, then store.get() once per ID. None when the
    store is None, a read raises, a record is not a dict, an ID is not a
    non-empty str or repeats, or the store lists more than STORE_SCAN_MAX IDs.
    #3353: a TaskStore gives the same answer from one read of each record.
    """
    if store is None:
        return None
    from .task_store import scans_in_one_pass
    if scans_in_one_pass(store):
        try:
            entries = store.scan_records(limit=STORE_SCAN_MAX)
        except Exception:
            return None
        if entries is None:
            return None
        records = {}
        for task_id, record, error in entries:
            if (error is not None or type(record) is not dict or
                    type(task_id) is not str or not task_id or task_id in records):
                return None
            records[task_id] = record
        return records
    try:
        task_ids = list(store.task_ids())
    except Exception:
        return None
    if len(task_ids) > STORE_SCAN_MAX:
        return None
    records = {}
    for task_id in task_ids:
        if type(task_id) is not str or not task_id or task_id in records:
            return None
        try:
            record = store.get(task_id)
        except Exception:
            return None
        if type(record) is not dict:
            return None
        records[task_id] = record
    return records


def chain_in(records, task_id):
    """(chain_ids, key) for task_id in a store_records snapshot, or None in doubt.

    chain_ids: the Task, its predecessors nearest first, then its successors
    nearest first (lineage_counts include_successors order). key: the oldest
    Task ID, as chain_key gives. None for a missing record, a malformed or self
    link, a cycle, a chain record other than the Task whose task_id differs
    from its key, a fork anywhere (a chain Task continued by two records) or a
    chain over MAX_CHAIN Tasks.
    """
    if type(records) is not dict or type(task_id) is not str or not task_id:
        return None
    task = records.get(task_id)
    if type(task) is not dict:
        return None
    children = {}
    for other_id, other in records.items():
        if type(other) is not dict:
            return None
        link = other.get('continues')
        if type(link) is str:
            children.setdefault(link, []).append(other_id)
    chain, seen, current = [task_id], {task_id}, task
    while 'continues' in current:
        previous = current['continues']
        if not _hex32(previous) or previous in seen or len(chain) >= MAX_CHAIN:
            return None
        record = records.get(previous)
        if type(record) is not dict or record.get('task_id') != previous:
            return None
        # The member before it is its one successor; any other is a fork.
        if len(children.get(previous, ())) != 1:
            return None
        chain.append(previous)
        seen.add(previous)
        current = record
    key = chain[-1]
    current = task_id
    while current in children:
        found = children[current]
        if len(found) != 1:
            return None
        successor = found[0]
        if (not _hex32(successor) or records[successor].get('task_id') != successor or
                successor in seen or len(chain) >= MAX_CHAIN):
            return None
        chain.append(successor)
        seen.add(successor)
        current = successor
    return chain, key


def d6_task_ids(records, executor_task):
    """Sorted IDs whose completion.executor_task_id is executor_task, or None in doubt.

    None when records is not a dict, executor_task is not a non-empty str, an
    ID is not a str, a record is not a dict, or any completion is neither None
    nor a dict.
    """
    if type(records) is not dict or type(executor_task) is not str or not executor_task:
        return None
    found = []
    for task_id, record in records.items():
        if type(task_id) is not str or type(record) is not dict:
            return None
        completion = record.get('completion')
        if completion is None:
            continue
        if type(completion) is not dict:
            return None
        if completion.get('executor_task_id') == executor_task:
            found.append(task_id)
    return sorted(found)


def delegate_chain(records, seed_ids):
    """The chains of a delegated Task and its D6 Tasks, or None in doubt.

    seed_ids: the delegated Task first, then the D6 Tasks. Returns
    {'members': {id: record}, 'keys': sorted unique chain keys, 'linked':
    sorted IDs in chains longer than one Task}. Two seeds in one chain count
    it once. None when seed_ids is not a non-empty list, any seed's chain is in
    doubt, two chains share a Task, or members exceed MAX_DELEGATE_MEMBERS.
    """
    if type(records) is not dict or type(seed_ids) is not list or not seed_ids:
        return None
    chains, owner = {}, {}
    for seed in seed_ids:
        found = chain_in(records, seed)
        if found is None:
            return None
        chain_ids, key = found
        if key in chains:
            if set(chain_ids) != chains[key]:
                return None
            continue
        for member in chain_ids:
            if member in owner:
                return None   # one Task in two chains
            owner[member] = key
        chains[key] = set(chain_ids)
        if len(owner) > MAX_DELEGATE_MEMBERS:
            return None
    linked = sorted(member for ids in chains.values() if len(ids) > 1 for member in ids)
    return {'members': {member: records[member] for member in owner},
            'keys': sorted(chains), 'linked': linked}


def recorded_result_heads(record):
    """The 40-hex result heads a Task recorded, other than its source SHA.

    Reads completion.evidence.result_head and completion.evidence.result
    .result_head; a head equal to evidence.source_sha is not a result. set()
    when completion or evidence is None. None when the record, completion,
    evidence or result has a wrong type, or a head is neither None nor a str.
    """
    if type(record) is not dict:
        return None
    completion = record.get('completion')
    if completion is None:
        return set()
    if type(completion) is not dict:
        return None
    evidence = completion.get('evidence')
    if evidence is None:
        return set()
    if type(evidence) is not dict:
        return None
    result = evidence.get('result')
    if result is not None and type(result) is not dict:
        return None
    candidates = [evidence.get('result_head')]
    if result is not None:
        candidates.append(result.get('result_head'))
    source = evidence.get('source_sha')
    heads = set()
    for head in candidates:
        if head is None:
            continue
        if type(head) is not str:
            return None
        if _hex40(head) and head != source:
            heads.add(head)
    return heads


def _link_refuse(reason):
    error = LLMToolError('CONTINUATION_LINK_REQUIRED')
    error.continuation_link_reason = reason
    raise error from None


def check_continuation_link(records, member_ids, base_sha):
    """Refuse a base SHA that is the result of a Task outside the chain.

    Raises LLMToolError('CONTINUATION_LINK_REQUIRED') with
    continuation_link_reason 'RESULT_HEAD_OUTSIDE_CHAIN' when base_sha is a
    recorded result head of a Task not in member_ids, or 'SCAN_IN_DOUBT' when
    base_sha is not 40-hex, records is not a dict, member_ids is not a
    collection of IDs, or a non-member's heads are in doubt. No override.
    Returns None otherwise.
    """
    if not _hex40(base_sha) or type(records) is not dict:
        _link_refuse('SCAN_IN_DOUBT')
    if type(member_ids) not in (set, frozenset, list, tuple, dict):
        _link_refuse('SCAN_IN_DOUBT')
    try:
        members = set(member_ids)
    except TypeError:
        _link_refuse('SCAN_IN_DOUBT')
    outside = doubt = False
    for task_id, record in records.items():
        if task_id in members:
            continue
        heads = recorded_result_heads(record)
        if heads is None:
            doubt = True
        elif base_sha in heads:
            outside = True
    if outside:
        _link_refuse('RESULT_HEAD_OUTSIDE_CHAIN')
    if doubt:
        _link_refuse('SCAN_IN_DOUBT')
    return None
