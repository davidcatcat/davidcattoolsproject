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
``{"1": 2}``; a ``str`` subclass differs from a ``str``).  Exact
``None``, ``bool``, ``int``, ``float``, ``str``, ``bytes``, ``bytearray``,
``list``, ``tuple``, ``dict``, ``set`` and ``frozenset`` values are encoded
by content (containers recursively; a container that contains itself is
encoded as a back-reference), so equal facts give equal digests.  Any other
object -- including a subclass of a built-in type -- is *opaque*: it is
encoded only by an identity serial that this module assigns the first time
it sees that object, never from its text form and without calling any of
its methods.  The module keeps a reference to every opaque object it has
serialised, so the serial of one object is never handed to another object
in the same process; two distinct opaque objects therefore never collide,
even when their text forms are the same, while the same object always
gives the same digest.  Nesting deeper than ``MAX_ENCODING_DEPTH`` is
encoded as opaque in the same way.  Opaque values only ever appear in
refused facts.

Purity
------
The module is pure: it runs no processes, reads no files, touches no
environment, and depends only on the Python standard library.  It imports
no other TreeGuard module.  Its only state is the in-memory opaque-object
serial registry described above.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import threading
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


#: Container nesting deeper than this is encoded as opaque (by identity).
MAX_ENCODING_DEPTH = 64

_FACT_NAME_SET = frozenset(FACT_NAMES)

# Opaque-object serial registry: id(object) -> (object, serial).  The
# object itself is kept so that its id can never be reused by another
# object in this process, so one serial always means one object.
_OPAQUE_LOCK = threading.Lock()
_OPAQUE_REGISTRY = {}
_OPAQUE_SERIALS = itertools.count(1)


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


def _opaque_serial(value):
    """Identity serial of an opaque object (no method of it is called)."""
    with _OPAQUE_LOCK:
        entry = _OPAQUE_REGISTRY.get(id(value))
        if entry is not None and entry[0] is value:
            return entry[1]
        serial = next(_OPAQUE_SERIALS)
        _OPAQUE_REGISTRY[id(value)] = (value, serial)
        return serial


def _dump(obj):
    """Compact ASCII JSON of an encoding built by :func:`_encode`."""
    return json.dumps(obj, separators=(',', ':'), ensure_ascii=True,
                      sort_keys=True)


def _encode(value, ancestors, depth):
    """Type-tagged encoding of one key or value (see module "Digest").

    Only exact built-in types are looked into; everything else is opaque
    and is encoded by its identity serial without calling any of its
    methods.  ``ancestors`` maps the id of each container on the current
    path to its depth, so a self-containing container ends in a
    back-reference instead of recursing forever.
    """
    kind = type(value)
    if value is None:
        return ['none']
    if kind is bool:
        return ['bool', 'true' if value is True else 'false']
    if kind is int:
        return ['int', hex(value)]
    if kind is float:
        return ['float', float.hex(value)]
    if kind is str:
        return ['str', value]
    if kind is bytes:
        return ['bytes', bytes.hex(value)]
    if kind is bytearray:
        return ['bytearray', bytearray.hex(value)]
    if (kind is list or kind is tuple or kind is dict or kind is set
            or kind is frozenset):
        marker = id(value)
        if marker in ancestors:
            return ['cycle', depth - ancestors[marker]]
        if depth >= MAX_ENCODING_DEPTH:
            return ['opaque', _opaque_serial(value)]
        ancestors[marker] = depth
        try:
            if kind is list:
                return ['list', [_encode(item, ancestors, depth + 1)
                                 for item in value]]
            if kind is tuple:
                return ['tuple', [_encode(item, ancestors, depth + 1)
                                  for item in value]]
            if kind is dict:
                pairs = [[_encode(k, ancestors, depth + 1),
                          _encode(v, ancestors, depth + 1)]
                         for k, v in dict.items(value)]
                pairs.sort(key=_dump)
                return ['dict', pairs]
            members = [_encode(item, ancestors, depth + 1)
                       for item in value]
            members.sort(key=_dump)
            return ['set' if kind is set else 'frozenset', members]
        finally:
            del ancestors[marker]
    return ['opaque', _opaque_serial(value)]


def canonical_facts(facts):
    """Canonical encoding of the facts mapping (compact ASCII JSON).

    Every key and every value of the mapping is encoded by
    :func:`_encode` (type-tagged; opaque objects by identity serial, see
    the module "Digest" section); every known fact name that is absent
    is encoded as a ``missing`` record, a tag no value encoding uses.
    Records are sorted by their encoding, so the result is identical for
    equal facts regardless of mapping order and different whenever any
    fact (presence, key, type or value) differs.
    """
    if type(facts) is not dict:
        facts = dict(facts)
    records = []
    present = set()
    for key, value in dict.items(facts):
        if type(key) is str:
            present.add(key)
        records.append([_encode(key, {}, 0), _encode(value, {}, 0)])
    for name in FACT_NAMES:
        if name not in present:
            records.append([['str', name], ['missing']])
    records.sort(key=_dump)
    return _dump({'schema': 'treeguard-retire-plan/2', 'facts': records})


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
