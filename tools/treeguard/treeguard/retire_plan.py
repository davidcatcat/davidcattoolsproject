"""Pure evaluator for the TreeGuard R6 "Retire" plan step (issue #2787).

``evaluate_retire_plan`` takes a mapping of already-gathered facts about one
worktree and returns a :class:`RetirePlanResult` carrying:

* ``refusal_reasons`` -- the refusal reasons that apply, as the stable
  upper-case strings defined in this module, in the fixed documented order
  below.  The list is empty when retirement may proceed, and every reason
  that applies is returned together -- never only the first.
* ``digest`` -- the plan digest: the hexadecimal SHA-256 of a canonical
  encoding of the facts.  It is equal for equal facts regardless of mapping
  order and different when any fact differs.

Facts
-----
The facts mapping may carry exactly these keys (all required; a missing
fact is a refusal of its own, and a fact of the wrong type is a refusal of
its own -- neither is a pass):

* ``identity_match`` (bool)
* ``head_matches_record`` (bool)
* ``lease_state`` (str): ``"none"`` or ``"held"``
* ``lease_holder_is_self`` (bool): whether the lease holder is ruled out as
  another process
* ``worktree_clean`` (bool)
* ``commits_published`` (bool)
* ``commits_integrated`` (bool)
* ``process_holder_result`` (str or list of str): ``"unknown"`` when the
  holder check could not be established, otherwise the list of the process
  holders found (empty list when none)

Types are checked by *exact* built-in type (``type(value) is bool`` and so
on), never by ``isinstance`` and never by comparing the value: a subclass
of ``str`` or ``list`` and any other object is a wrong-typed fact.  A
wrong-typed value is refused, and its digest is computed, without calling
any method of that value (no ``__eq__``, ``__hash__``, ``__repr__``,
``__str__``, ``__bool__``, ``__len__``, ``__iter__`` or attribute lookup).

Any extra *string* keys in the facts mapping are ignored by the refusal
evaluation but are included in the canonical encoding, so they change the
digest.  A facts key that is not a plain (exact) string is a refusal of its
own (``FACT_KEY_NOT_A_STRING``, below); it is included in the canonical
encoding as well, so it changes the digest too.

Refusal reasons
---------------
Missing facts first, in the fact order above:

* ``FACT_MISSING_<FACT_NAME>`` -- one per missing fact, where
  ``<FACT_NAME>`` is the upper-case fact name

Wrong-type facts next, in the fact order above:

* ``FACT_WRONG_TYPE_<FACT_NAME>`` -- one per fact with the wrong type,
  where ``<FACT_NAME>`` is the upper-case fact name

Non-string facts keys then:

* ``FACT_KEY_NOT_A_STRING`` -- the facts mapping carries at least one key
  that is not a plain string (reported once, even for several such keys)

Value-based reasons then, in this fixed documented order:

* ``IDENTITY_MISMATCH`` -- identity_match is false
* ``HEAD_MISMATCH`` -- head_matches_record is false
* ``LEASE_CONFLICT`` -- lease held by another holder, or ownership not
  ruled out (lease_state is ``"held"`` and lease_holder_is_self is false)
* ``DIRTY_WORKTREE`` -- worktree_clean is false
* ``COMMITS_NOT_PUBLISHED`` -- neither commits_published nor
  commits_integrated is true
* ``PROCESS_HOLDERS_PRESENT`` -- process_holder_result lists holders
* ``PROCESS_HOLDERS_UNKNOWN`` -- process_holder_result is ``"unknown"``

Value-based reasons are judged per fact: a reason is added only for a
fact that is present and of the right type, so a missing- or wrong-type
refusal of one fact never hides the value-based refusal of another fact
(a wrong value is never a pass, and the wrong-type reason stands in
place of any value-based reason that value could have produced).

Digest
------
Every key and value is encoded by its exact type with a type tag, so two
values of different types never encode alike (``1``, ``1.0``, ``True``,
``"1"``, ``[1]`` and ``(1,)`` all differ; ``{1: 2}`` differs from
``{"1": 2}``; a ``str`` subclass differs from a ``str``).

*Content-encoded values.*  Exact ``None``, ``bool``, ``int``, ``str``,
``bytes``, ``bytearray``, non-NaN ``float`` (by ``float.hex``, so ``0.0``
and ``-0.0`` differ), ``list``, ``tuple``, ``dict``, ``set`` and
``frozenset`` values are encoded by content.  Each node is hashed with a
length-prefixed tag (a Merkle-style tree of SHA-256 node digests); dict
pairs and set members are sorted by their node digests, so equal values
give equal encodings regardless of order.  A container that contains
itself is encoded as a back-reference to its ancestor by distance.  The
walk is iterative, so nesting depth is unbounded and never falls back to
identity; a cycle-free shared subtree is encoded once per evaluation.

*Opaque values.*  Any other object -- including a subclass of a built-in
type -- and every NaN float is *opaque*.  Its methods are never called and
its text form is never used; it is encoded only by a serial that this
module assigns the first time it sees that live object.  Serials come from
a counter that is never reset, so one serial is never handed to two
objects in the same process.  Equality of opaque values is therefore
identity, matching Python's own mapping equality for NaN (one NaN object
is equal to itself as a dict value, two NaN objects are not): the same live
object always gives the same digest, and two distinct objects never give
the same digest -- even when their text forms are the same and even when
the second one reuses the memory address of a released first one.
Opaque values only ever appear in refused facts.  Opaque serials are
unique within one process; they are not meant to be compared across
processes.

*Bounded state.*  The serial registry keeps no opaque object alive for
the evaluator's sake.  An object that supports weak references is held
only weakly.  Any other opaque object is held strongly, and its entry is
released at the start of the next encoding once the registry holds the
only reference to it (CPython reference counts; ``sys.getrefcount``
calls no method of the object).  The registry therefore holds at most the
opaque objects that are still referenced elsewhere plus those released
since the previous encoding.  One residual case is documented rather than
hidden: an opaque object that cannot be weakly referenced *and* refers back
to itself through a reference cycle is never seen as released, because the
cycle keeps its reference count above the registry's own.

Purity
------
The module is pure: it runs no processes, reads no files, touches no
environment, and depends only on the Python standard library.  It imports
no other TreeGuard module.  Its only state is the bounded in-memory
opaque-object serial registry described above.
"""

from __future__ import annotations

import hashlib
import itertools
import sys
import threading
import weakref
from collections import abc as collections_abc
from dataclasses import dataclass

#: Fact names in the fixed documented order.
FACT_NAMES = (
    'identity_match',
    'head_matches_record',
    'lease_state',
    'lease_holder_is_self',
    'worktree_clean',
    'commits_published',
    'commits_integrated',
    'process_holder_result',
)

#: Refusal reasons for missing facts, one per fact, in the fact order above.
#: Each reason is fully upper-case (the fact name is upper-cased).
MISSING_FACT_REASONS = tuple(
    'FACT_MISSING_' + name.upper() for name in FACT_NAMES)

#: Refusal reasons for wrong-type facts, one per fact, in the fact order
#: above.  Each reason is fully upper-case (the fact name is upper-cased).
WRONG_TYPE_REASONS = tuple(
    'FACT_WRONG_TYPE_' + name.upper() for name in FACT_NAMES)

#: Stable upper-case value-based refusal reasons (fixed documented order).
VALUE_REASONS = (
    'IDENTITY_MISMATCH',
    'HEAD_MISMATCH',
    'LEASE_CONFLICT',
    'DIRTY_WORKTREE',
    'COMMITS_NOT_PUBLISHED',
    'PROCESS_HOLDERS_PRESENT',
    'PROCESS_HOLDERS_UNKNOWN',
)

#: Refusal reason for a facts key that is not a plain string.  It is
#: reported once per evaluation, even for several non-string keys.
NON_STRING_KEY_REASONS = ('FACT_KEY_NOT_A_STRING',)

#: All refusal reasons in the fixed documented order.
ALL_REASONS = (MISSING_FACT_REASONS + WRONG_TYPE_REASONS
               + NON_STRING_KEY_REASONS + VALUE_REASONS)

#: The only accepted values of the ``lease_state`` fact.
LEASE_STATES = ('none', 'held')

#: The only accepted sentinel for an undeterminable process-holder result.
UNKNOWN = 'unknown'


@dataclass(frozen=True)
class RetirePlanResult:
    """Outcome of :func:`evaluate_retire_plan` (immutable)."""

    refusal_reasons: list
    digest: str

    @property
    def may_proceed(self):
        """True when no refusal reason applies."""
        return not self.refusal_reasons


#: Version tag of the canonical encoding (changes invalidate old digests).
CANONICAL_SCHEMA = 'treeguard-retire-plan/3'

_FACT_NAME_SET = frozenset(FACT_NAMES)

# Opaque-object serial registry: id(object) -> (is_weak, holder, serial).
# ``holder`` is a weak reference to the object when the object supports
# one, otherwise the object itself.  An entry is reused only when its
# holder still yields the very same object, and serials are never reused,
# so one serial always means one object.  Released entries are dropped by _release_opaque_entries().  An
# RLock is used because releasing memory can run finalizers that evaluate
# again on the same thread.
_OPAQUE_LOCK = threading.RLock()
_OPAQUE_ENTRIES = {}
_OPAQUE_SERIALS = itertools.count(1)


def _held_refcount(entry):
    """Reference count of a strongly held registry object.

    The same code measures the calibration probe below, so the count of an
    object referenced only by its registry entry equals the probe's.
    """
    return sys.getrefcount(entry[1])


# Count reported for an object whose only reference is its registry entry.
_SOLE_HOLDER_REFCOUNT = _held_refcount((False, object(), 0))

# Back-reference marker for a subtree that refers to no outer ancestor.
_NO_BACKREF = sys.maxsize


def _well_typed(name, value):
    """True when ``value`` has the exact type (and, for the two word-valued
    facts, an accepted word) required for fact ``name``.

    Only ``type(value) is ...`` identity checks are made before a
    comparison, so no method of a wrong-typed value is ever called.
    """
    kind = type(value)
    if name == 'process_holder_result':
        if kind is str:
            return value == UNKNOWN
        if kind is list:
            return all(type(item) is str for item in value)
        return False
    if name == 'lease_state':
        return kind is str and value in LEASE_STATES
    return kind is bool


def _release_opaque_entries():
    """Drop registry entries whose opaque object is no longer referenced
    anywhere else (see module "Digest", *Bounded state*).

    No method of any registered object is called: a weak entry is checked
    by calling its weak reference, a strong entry by its reference count.
    """
    with _OPAQUE_LOCK:
        for marker, entry in list(_OPAQUE_ENTRIES.items()):
            if entry[0]:
                released = entry[1]() is None
            else:
                released = _held_refcount(entry) <= _SOLE_HOLDER_REFCOUNT
            if released and _OPAQUE_ENTRIES.get(marker) is entry:
                del _OPAQUE_ENTRIES[marker]


def _opaque_serial(value):
    """Identity serial of a live opaque object (no method of it is called).

    The same live object always gets the same serial; a new object -- even
    one at the address of a released object -- always gets a new serial.
    """
    marker = id(value)
    with _OPAQUE_LOCK:
        entry = _OPAQUE_ENTRIES.get(marker)
        if entry is not None:
            if entry[0]:
                if entry[1]() is value:
                    return entry[2]
            elif entry[1] is value:
                return entry[2]
        serial = next(_OPAQUE_SERIALS)
        try:
            entry = (True, weakref.ref(value), serial)
        except TypeError:
            entry = (False, value, serial)
        _OPAQUE_ENTRIES[marker] = entry
        return serial


def _node(tag, payload):
    """SHA-256 node digest of a tag and a length-prefixed payload."""
    return hashlib.sha256(
        tag + b':' + b'%d' % len(payload) + b':' + payload).digest()


_MISSING_NODE = _node(b'missing', b'')


def _leaf_node(value, kind):
    """Node digest of a content-encoded scalar, or None for anything else
    (containers, opaque objects and NaN floats).  Only exact built-in
    types reach a method call here."""
    if value is None:
        return _node(b'none', b'')
    if kind is bool:
        return _node(b'bool', b'1' if value is True else b'0')
    if kind is int:
        return _node(b'int', hex(value).encode('ascii'))
    if kind is float:
        if value != value:
            return None
        return _node(b'float', float.hex(value).encode('ascii'))
    if kind is str:
        return _node(b'str', str.encode(value, 'utf-8', 'surrogatepass'))
    if kind is bytes:
        return _node(b'bytes', value)
    if kind is bytearray:
        return _node(b'bytearray', bytes(value))
    return None


def _container_tag(kind):
    """Tag of an exact built-in container type, or None (``is`` checks
    only, so no method of the type or its metaclass is called)."""
    if kind is list:
        return b'list'
    if kind is tuple:
        return b'tuple'
    if kind is dict:
        return b'dict'
    if kind is set:
        return b'set'
    if kind is frozenset:
        return b'frozenset'
    return None


class _Frame:
    """One container on the iterative walk's stack."""

    __slots__ = ('marker', 'tag', 'depth', 'items', 'index', 'nodes', 'low')

    def __init__(self, marker, tag, depth, items):
        self.marker = marker
        self.tag = tag
        self.depth = depth
        self.items = items
        self.index = 0
        self.nodes = []
        self.low = _NO_BACKREF


def _children(value, tag):
    """Children of an exact built-in container, in walk order (a dict
    yields key, value, key, value ...).  Only built-in iteration is used;
    no method of any child is called."""
    if tag == b'dict':
        items = []
        for key, item in dict.items(value):
            items.append(key)
            items.append(item)
        return items
    return list(value)


def _finish(frame):
    """Node digest of a container whose children are all encoded."""
    nodes = frame.nodes
    if frame.tag == b'dict':
        parts = sorted(nodes[i] + nodes[i + 1]
                       for i in range(0, len(nodes), 2))
    elif frame.tag == b'set' or frame.tag == b'frozenset':
        parts = sorted(nodes)
    else:
        parts = nodes
    return _node(frame.tag, b''.join(parts))


def _visit(value, depth, memo, path, stack):
    """Encode ``value`` at ``depth``: return ``(node, low)`` for a value
    finished at once, or push a frame and return None for a container."""
    kind = type(value)
    leaf = _leaf_node(value, kind)
    if leaf is not None:
        return leaf, _NO_BACKREF
    tag = _container_tag(kind)
    if tag is None:
        return _node(b'opaque', b'%d' % _opaque_serial(value)), _NO_BACKREF
    marker = id(value)
    ancestor = path.get(marker)
    if ancestor is not None:
        return _node(b'cycle', b'%d' % (depth - ancestor)), ancestor
    cached = memo.get(marker)
    if cached is not None:
        return cached, _NO_BACKREF
    path[marker] = depth
    stack.append(_Frame(marker, tag, depth, _children(value, tag)))
    return None


def _encode_node(root, memo):
    """Node digest of one key or value (see module "Digest").

    The walk is iterative, so any nesting depth is encoded by content.
    ``path`` maps the id of each container on the current path to its
    depth, so a self-containing container ends in a back-reference.
    ``low`` is the shallowest ancestor depth a subtree refers back to; a
    subtree that refers to nothing above itself encodes the same anywhere,
    so it is kept in ``memo`` and shared subtrees are encoded once.
    """
    path = {}
    stack = []
    result = _visit(root, 0, memo, path, stack)
    while stack:
        frame = stack[-1]
        if result is not None:
            frame.nodes.append(result[0])
            if result[1] < frame.low:
                frame.low = result[1]
            result = None
        if frame.index < len(frame.items):
            item = frame.items[frame.index]
            frame.index += 1
            result = _visit(item, frame.depth + 1, memo, path, stack)
            continue
        stack.pop()
        del path[frame.marker]
        node = _finish(frame)
        if frame.low >= frame.depth:
            memo[frame.marker] = node
            result = (node, _NO_BACKREF)
        else:
            result = (node, frame.low)
    return result[0]


def canonical_facts(facts):
    """Canonical encoding of the facts mapping (an ASCII string).

    Every key and every value of the mapping is encoded as a SHA-256 node
    digest (type-tagged; opaque objects by identity serial, see the module
    "Digest" section); every known fact name that is absent is encoded
    with a ``missing`` node, a tag no value encoding uses.  Each record is
    the key node followed by the value node; records are sorted, so the
    result is identical for equal facts regardless of mapping order and
    different whenever any fact (presence, key, type or value) differs.
    The result is the schema tag followed by one hexadecimal record per
    line.
    """
    if type(facts) is not dict:
        facts = dict(facts)
    _release_opaque_entries()
    memo = {}
    records = []
    present = set()
    for key, value in dict.items(facts):
        if type(key) is str:
            present.add(key)
        records.append(_encode_node(key, memo) + _encode_node(value, memo))
    for name in FACT_NAMES:
        if name not in present:
            records.append(_encode_node(name, memo) + _MISSING_NODE)
    records.sort()
    return '\n'.join([CANONICAL_SCHEMA] + [record.hex()
                                           for record in records])


def evaluate_retire_plan(facts):
    """Evaluate the R6 "Retire" plan step for one worktree.

    ``facts`` must be any :class:`collections.abc.Mapping` (a plain
    ``dict`` or, for example, a ``collections.UserDict``) with the keys
    documented at module level; it is read into a plain ``dict`` up front.
    No I/O of any kind happens here; the result carries every refusal
    reason that applies, in the fixed documented order, plus the plan
    digest.
    """
    if not isinstance(facts, collections_abc.Mapping):
        raise TypeError('facts must be a mapping of the gathered facts')
    facts = dict(facts)
    reasons = []

    # Split keys by exact type only: no method of any value is called.
    present = {}
    non_string_key = False
    for key, value in dict.items(facts):
        if type(key) is not str:
            non_string_key = True
        elif key in _FACT_NAME_SET:
            present[key] = value

    missing = [name for name in FACT_NAMES if name not in present]
    reasons.extend('FACT_MISSING_' + name.upper() for name in missing)

    well = {}
    for name in FACT_NAMES:
        if name not in present:
            continue
        if _well_typed(name, present[name]):
            well[name] = present[name]
        else:
            reasons.append('FACT_WRONG_TYPE_' + name.upper())

    if non_string_key:
        reasons.append('FACT_KEY_NOT_A_STRING')

    # Value-based reasons are judged per fact only when that fact is
    # present and of the right type (it is then in ``well``); a fact-level
    # refusal never suppresses a value-based refusal of any other fact.
    # Booleans in ``well`` are exact bools, so ``is False`` is exact.
    if well.get('identity_match', True) is False:
        reasons.append('IDENTITY_MISMATCH')
    if well.get('head_matches_record', True) is False:
        reasons.append('HEAD_MISMATCH')
    if ('lease_state' in well and 'lease_holder_is_self' in well
            and well['lease_state'] == 'held'
            and well['lease_holder_is_self'] is False):
        reasons.append('LEASE_CONFLICT')
    if well.get('worktree_clean', True) is False:
        reasons.append('DIRTY_WORKTREE')
    if (well.get('commits_published', True) is False
            and well.get('commits_integrated', True) is False):
        reasons.append('COMMITS_NOT_PUBLISHED')
    if 'process_holder_result' in well:
        holder_result = well['process_holder_result']
        if type(holder_result) is str:
            reasons.append('PROCESS_HOLDERS_UNKNOWN')
        elif len(holder_result) > 0:
            reasons.append('PROCESS_HOLDERS_PRESENT')

    digest = hashlib.sha256(
        canonical_facts(facts).encode('utf-8')).hexdigest()
    return RetirePlanResult(refusal_reasons=list(reasons), digest=digest)
