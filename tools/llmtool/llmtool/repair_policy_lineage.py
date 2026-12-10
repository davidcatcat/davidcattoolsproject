"""Lineage and admission decisions split out of repair_policy (#2793).

Holds the old repair_policy section from ``KINDS`` and ``review_fail_count``
through ``waiting_notice_due``: review FAIL counting, repair/Debug admission,
split and REPLAN admission, terminal outcomes and the waiting notice. It reads
the schema constants and helpers, including ``UNKNOWN`` and ``_refuse``, through
the ``repair_policy`` module object at call time, and the review outcome words
through ``review_classify``.
"""

import sys

from . import review_classify

_m = sys.modules[__package__ + '.repair_policy']

KINDS = ('root', 'child', 'replan')
# Where a Task goes when its review route is used up (spec section 3-2).
_ESCALATION = {'root': 'SPLIT', 'child': 'PM_DECIDE', 'replan': 'FAILED_FINAL'}
_FAIL_OUTCOMES = ('PASS', 'FAIL', 'FAIL_NO_BLOCKING')


def _used(value, limit):
    """A known count as is; UNKNOWN or anything malformed counts as the limit."""
    return value if type(value) is int and value >= 0 else limit


def review_fail_count(source):
    """Count valid review FAILs, at most one per reviewed HEAD (spec section 3-3).

    #2680: two inputs are accepted and every claim kind, version and word is
    decided by ``review_classify``. A ``heads`` map (the derived map its callers
    build) gives one outcome word per HEAD and is read through
    ``review_classify.classify_fail_count_outcome``. A non-empty sequence of
    review claim items is read through ``review_classify.classify_item_kind``,
    ``classify_item_version`` and ``classify_stored_verdict``. The reader reads
    no claim purpose, kind, version or verdict word itself and compares no word
    itself. An item ``review_classify`` answers unknown for is skipped by itself:
    it does not change the result built from other recognised items, and it does
    not stop a recognised claim on the same HEAD from being counted. When there
    is no recognised item the count is UNKNOWN; an empty heads map counts 0.
    """
    if isinstance(source, dict):
        return _fail_count_from_heads(source)
    if isinstance(source, (list, tuple)) and source:
        return _fail_count_from_claims(source)
    return _m.UNKNOWN


def _fail_count_from_heads(heads):
    """Count the recognised FAIL outcomes; skip an unknown outcome on its own."""
    outcomes = []
    for head, outcome in heads.items():
        if type(head) is not str:
            return _m.UNKNOWN
        category = review_classify.classify_fail_count_outcome(outcome)
        if category != review_classify.UNKNOWN:
            outcomes.append(category)
    if outcomes:
        return sum(category == review_classify.WORD_FAIL for category in outcomes)
    return _m.UNKNOWN if heads else 0


def _fail_count_from_claims(claims):
    """Count recognised FAIL claims, once per HEAD, from a claim sequence."""
    heads = {}
    for claim in claims:
        if review_classify.classify_item_kind(claim) == review_classify.UNKNOWN:
            continue
        if review_classify.classify_item_version(claim) == review_classify.UNKNOWN:
            continue
        category = review_classify.classify_stored_verdict(claim)
        if category == review_classify.UNKNOWN:
            continue
        head = claim.get('head_sha')
        if type(head) is not str:
            return _m.UNKNOWN
        heads[head] = heads.get(head, False) or category == review_classify.WORD_FAIL
    if not heads:
        return _m.UNKNOWN
    return sum(heads.values())


REVIEW_REPAIRS_WITHOUT_DEBUG = 3


def review_action(*, kind, fail_count, debug_status=None, group_debug_used=0,
                  repair_count=None, policy):
    """Select the action after a formal review FAIL."""
    if kind not in _m.KINDS:
        _m._refuse('LINEAGE_KIND_INVALID')
    escalate = _m._ESCALATION[kind]
    fails = _m._used(fail_count, policy['review_fail_max'])
    if fails < 1:
        _m._refuse('REVIEW_FAIL_COUNT_INVALID')
    if fails >= policy['review_fail_max']:
        return escalate
    done = fails - 1 if repair_count is None else _m._used(repair_count, policy['repair_max'])
    if done < _m.REVIEW_REPAIRS_WITHOUT_DEBUG or debug_status == 'RCA_CONFIRMED':
        return 'REPAIR'
    if _m.admit_debug(kind=kind, group_debug_used=group_debug_used, policy=policy) is not None:
        return escalate
    return 'DEBUG'


def admit_repair(*, repair_count, rca_confirmed, policy):
    """Admit an effective review repair within the cap and RCA threshold."""
    done = _m._used(repair_count, policy['repair_max'])
    if done >= policy['repair_max']:
        return 'REPAIR_LIMIT_REACHED'
    if done >= _m.REVIEW_REPAIRS_WITHOUT_DEBUG and rca_confirmed is not True:
        return 'REPAIR_DEBUG_REQUIRED'
    return None


def admit_debug(*, kind, parent_debug_used=0, group_debug_used=0, policy):
    """Apply one shared Debug budget to the entire original work."""
    if kind not in _m.KINDS:
        _m._refuse('LINEAGE_KIND_INVALID')
    limit = min(policy['parent_debug_max'], policy['group_debug_max'])
    used = max(_m._used(parent_debug_used, limit), _m._used(group_debug_used, limit))
    if used < limit:
        return None
    return 'DEBUG_GROUP_USED' if kind == 'child' else 'DEBUG_PARENT_USED'


def test_failure_action(*, test_fail_count, policy):
    """After an EC2, Linux CI or Mac CI failure caused by the code: REPAIR or STOPPED."""
    done = _m._used(test_fail_count, policy['test_fail_max'])
    return 'REPAIR' if done < policy['test_fail_max'] else 'STOPPED'


TERMINAL_STATES = ('CLOSED', 'DROPPED', 'STOPPED', 'FAILED_FINAL')
# D4: every Task that does not end in success notifies the Owner; CLOSED does not.
OWNER_NOTICE_STATES = ('DROPPED', 'STOPPED', 'FAILED_FINAL')
WAITING_REASONS = ('AUTH', 'QUOTA', 'ROUTE_UNAVAILABLE', 'NO_REVIEWER', 'DISPUTE', 'ENV')


def admit_split(*, kind, child_count, new_children, policy):
    """None admits a SPLIT of new_children child Tasks; only a ROOT splits."""
    if kind != 'root':
        return 'SPLIT_NOT_ROOT'
    if type(new_children) is not int or new_children < 1:
        return 'SPLIT_CHILDREN_INVALID'
    if _m._used(child_count, policy['child_max']) + new_children > policy['child_max']:
        return 'SPLIT_CHILD_LIMIT'
    return None


def admit_replan(*, kind, replan_used, replaces, policy):
    """None admits the lineage's one REPLAN, chosen at PM_DECIDE of a child Task."""
    if kind != 'child':
        return 'REPLAN_NOT_CHILD'
    if (type(replaces) is not list or not replaces or len(set(replaces)) != len(replaces) or
            any(type(item) is not str or not item for item in replaces)):
        return 'REPLAN_REPLACES_INVALID'
    if _m._used(replan_used, policy['replan_max']) >= policy['replan_max']:
        return 'REPLAN_USED'
    return None


def admit_drop(*, reason):
    """None admits a DROP; a DROP must record why the original function is not affected."""
    if type(reason) is not str or not reason.strip() or len(reason) > 500:
        return 'DROP_REASON_REQUIRED'
    return None


def owner_notice(state):
    """True when a Task in this end state notifies the Owner (D4)."""
    return state in _m.OWNER_NOTICE_STATES


def root_outcome(tasks):
    """OPEN, CLOSED or FAILED for a split ROOT from its child and REPLAN Tasks.

    #3898: a child whose work a CLOSED Task took over is ended whatever state
    it was left in, so a superseded child still recorded OPEN does not keep the
    whole split OPEN after the newer child has closed.
    """
    if type(tasks) is not list or not tasks or any(type(task) is not dict for task in tasks):
        return 'OPEN'
    covered = set()
    for task in tasks:
        if task.get('state') == 'CLOSED':
            covered.update(task.get('replaces') or ())
    for task in tasks:
        if task.get('state') in _m.TERMINAL_STATES:
            continue
        if task.get('id') in covered:
            continue
        return 'OPEN'
    for task in tasks:
        if task.get('state') == 'CLOSED':
            continue
        if task.get('id') in covered:
            continue
        return 'FAILED'
    return 'CLOSED'


def waiting_notice_due(*, reason, waiting_since, now, policy):
    """E5: AUTH notifies at once; any other WAITING after waiting_notify_after_hours."""
    from datetime import datetime, timedelta
    if reason == 'AUTH' or reason not in _m.WAITING_REASONS:
        return True
    try:
        since = datetime.strptime(waiting_since, '%Y-%m-%dT%H:%M:%SZ')
        current = datetime.strptime(now, '%Y-%m-%dT%H:%M:%SZ')
    except (TypeError, ValueError):
        return True
    return current - since >= timedelta(hours=policy['waiting_notify_after_hours'])
