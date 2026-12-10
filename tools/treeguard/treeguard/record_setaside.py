"""Pure decision rule for setting aside a retired TreeGuard worktree record.

TreeGuard keeps one record for each worktree forever and re-reads every
record whenever it creates a new worktree.  A record of a worktree that no
longer exists may be *set aside* so that the registry no longer reads it.
This module decides, from four plain facts about one record, whether the
record may be set aside.  It is the sole decision rule; the registry wiring
is a later change and nothing here knows about the registry.

The four plain facts (each exactly one key in the record):

    state             how the registry currently marks the record.  The
                      registry writes a record's state as one of the stable
                      words ``CREATING``, ``ACTIVE``, ``RETIRING`` and
                      ``RETIRED`` -- that is, ``STATE_CREATING``,
                      ``STATE_ACTIVE``, ``STATE_RETIRING`` and
                      ``STATE_RETIRED`` -- and only in the retired state
                      (``STATE_RETIRED``) may a record be set aside.
    git_lists_worktree  ``True`` only if Git still lists a worktree at the
                      record's path
    path_exists       ``True`` only if anything still exists at that path
    has_lease         ``True`` only if anyone holds a lease on the record

A record may be set aside if and only if all four hold at once:

    state == STATE_RETIRED
    git_lists_worktree is False
    path_exists is False
    has_lease is False

The state is compared by value, not by identity: records are stored as
JSON and read back, so a state read from storage is a plain string that is
never the very same object as this module's constant.  Each of the three
remaining facts must be the literal value ``False``.

The answer is a verdict, not a bare yes or no.  ``can_set_aside`` returns
a ``SetAsideVerdict``: ``allowed`` says whether the record may be set
aside, and ``reasons`` carries every reason that holds the record, as the
stable words from ``HOLD_REASONS`` -- one reason per fact that fails, in
the order of ``FACT_KEYS``, plus ``record_malformed`` when the record
itself is not a usable shape.  A verdict that allows the record carries no
reasons.  No verdict ever carries the record's path or any other
caller-supplied value: the reasons are always this module's own stable
words.

Strictness: ``record`` must be a ``dict`` with exactly these four keys,
and every value must be exactly the expected value.  A missing fact, a
fact whose key is unknown, or a fact whose value is not the exact expected
type and value (including any other truthy or falsy value, such as
``None``, ``0`` or a truthy string) means the record may not be set
aside.

This module is pure: it performs no file, process, network or Git access,
reads no environment, and imports nothing.
"""

# The states the registry writes, as stable words.  The registry records a
# worktree record in exactly one of these states and in no other.
STATE_CREATING = "CREATING"
STATE_ACTIVE = "ACTIVE"
STATE_RETIRING = "RETIRING"
STATE_RETIRED = "RETIRED"

# The only keys a record may hold.  Any other key is an unknown fact.
FACT_KEYS = ("state", "git_lists_worktree", "path_exists", "has_lease")

# A set-aside candidate: retired, gone from Git's worktree listing, gone
# from disk, and unleased.  The state must equal ``STATE_RETIRED`` by
# value; the three facts must be the literal value ``False``.
_SET_ASIDE_FACTS = {
    "state": STATE_RETIRED,
    "git_lists_worktree": False,
    "path_exists": False,
    "has_lease": False,
}

# Stable reason words.  A refusing verdict carries one reason per fact that
# fails, in ``FACT_KEYS`` order, plus ``record_malformed`` when the record
# is not a usable shape.  The words are fixed by this module: they name the
# fact that holds the record, never echo a fact's value, and never contain
# the record's path.
REASON_RECORD_MALFORMED = "record_malformed"
REASON_STATE_NOT_RETIRED = "state_not_retired"
REASON_GIT_STILL_LISTS_WORKTREE = "git_still_lists_worktree"
REASON_PATH_STILL_EXISTS = "path_still_exists"
REASON_LEASE_HELD = "lease_held"

HOLD_REASONS = (
    REASON_RECORD_MALFORMED,
    REASON_STATE_NOT_RETIRED,
    REASON_GIT_STILL_LISTS_WORKTREE,
    REASON_PATH_STILL_EXISTS,
    REASON_LEASE_HELD,
)


class SetAsideVerdict(object):
    """The answer to "may this record be set aside?".

    ``allowed`` is ``True`` only when every one of the four facts holds at
    once.  ``reasons`` is a tuple of the stable words from
    ``HOLD_REASONS`` carrying every reason that holds the record back: one
    reason per fact that fails, in the order of ``FACT_KEYS``, plus
    ``record_malformed`` first when the record is not a dict holding
    exactly the four known facts.  An allowed verdict carries an empty
    tuple.  The verdict never carries the record's path or any other
    caller-supplied value.
    """

    def __init__(self, allowed, reasons):
        self.allowed = allowed
        self.reasons = tuple(reasons)

    def __repr__(self):
        return "SetAsideVerdict(allowed=%r, reasons=%r)" % (
            self.allowed,
            self.reasons,
        )

    def __eq__(self, other):
        if not isinstance(other, SetAsideVerdict):
            return NotImplemented
        return (self.allowed, self.reasons) == (other.allowed, other.reasons)

    def __ne__(self, other):
        result = self.__eq__(other)
        if result is NotImplemented:
            return result
        return not result


def _fact_reason(key):
    """Return the stable reason word for a failing fact other than the state.

    The word names the fact that holds the record back, whatever the
    offending value is; the value itself is never echoed.
    """
    if key == "git_lists_worktree":
        return REASON_GIT_STILL_LISTS_WORKTREE
    if key == "path_exists":
        return REASON_PATH_STILL_EXISTS
    if key == "has_lease":
        return REASON_LEASE_HELD
    return REASON_STATE_NOT_RETIRED


def _fact_holds(key, value):
    """Whether ``value`` is exactly the expected value for ``key``.

    The state holds when it is a string equal to the registry's retired
    word, compared by value: a state read back from stored JSON is a plain
    string, never the very same object as ``STATE_RETIRED``.  Each of the
    three remaining facts holds only when it is the literal ``False``.
    """
    if key == "state":
        return isinstance(value, str) and value == STATE_RETIRED
    return value is False


def can_set_aside(record):
    """Return a :class:`SetAsideVerdict` for one record.

    ``record`` must be a plain ``dict`` holding exactly the four documented
    facts.  The record may be set aside only when the state equals the
    registry's retired word (``STATE_RETIRED``, compared by value, since a
    state read back from stored JSON is a plain string) and all three
    remaining facts are exactly ``False`` (Git no longer lists a worktree
    at the path, nothing exists at the path, and no lease is held).  The
    verdict's ``reasons`` carry every reason that holds the record, as the
    stable words from :data:`HOLD_REASONS`.  A missing fact, an unknown
    key, or any other value means the record may not be set aside, so the
    verdict refuses for anything this function cannot fully verify,
    including a ``record`` that is not a dict.  No part of the verdict
    ever contains the record's path.
    """
    if not isinstance(record, dict):
        return SetAsideVerdict(False, (REASON_RECORD_MALFORMED,))
    if set(record) != set(_SET_ASIDE_FACTS):
        return SetAsideVerdict(False, (REASON_RECORD_MALFORMED,))
    reasons = []
    for key in FACT_KEYS:
        if _fact_holds(key, record[key]):
            continue
        if key == "state":
            reasons.append(REASON_STATE_NOT_RETIRED)
        else:
            reasons.append(_fact_reason(key))
    if reasons:
        return SetAsideVerdict(False, tuple(reasons))
    return SetAsideVerdict(True, ())
