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

Any extra *string* keys in the facts mapping are ignored by the refusal
evaluation but are included in the canonical encoding, so they change the
digest.  A facts key that is not a plain string is a refusal of its own
(``FACT_KEY_NOT_A_STRING``, below); it is included in the canonical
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

Purity
------
The module is pure: it runs no processes, reads no files, touches no
environment, and depends only on the Python standard library.  It imports
no other TreeGuard module.
"""

from __future__ import annotations

import collections
import hashlib
import json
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


def _holder_result_wrong_type(value):
    """True when ``process_holder_result`` is neither the ``UNKNOWN``
    sentinel nor a list of holder strings (wrong type)."""
    if isinstance(value, str):
        return value != UNKNOWN
    return not (isinstance(value, list)
                and all(isinstance(item, str) for item in value))


def _encode_value(value):
    """JSON encoding of one fact value; falls back to repr for odd types."""
    try:
        return json.dumps(value, sort_keys=True, default=repr)
    except (TypeError, ValueError):
        return repr(value)


def canonical_facts(facts):
    """Canonical encoding of the facts mapping (JSON, sorted by name).

    Every key of the mapping is encoded with its key type, a
    representation of the key (string keys as JSON, all other keys under
    a distinct ``<non-str-key: ...>`` marker, so two distinct keys can
    never encode alike), the Python type name of the value and the JSON
    encoding of the value; every known fact name that is absent is
    encoded as a "missing" record.  Records are sorted by name and the
    payload is serialized with sorted keys, so the encoding is identical
    for equal facts regardless of mapping order and different whenever
    any fact (presence, key, type or value) differs.
    """
    records = []
    for key in facts:
        value = facts[key]
        if isinstance(key, str):
            # JSON of a string always starts with a quote, so a string
            # key can never encode alike with a non-string key (whose
            # marker never starts with a quote).
            key_encoding = json.dumps(key, sort_keys=True)
            key_type = 'str'
        else:
            key_encoding = '<non-str-key:' + repr(key) + '>'
            key_type = type(key).__name__
        records.append({
            'name': key_encoding,
            'key_type': key_type,
            'type': type(value).__name__,
            'value': _encode_value(value),
        })
    for name in FACT_NAMES:
        if name not in facts:
            records.append({'name': name, 'type': 'missing', 'value': None})
    records.sort(key=lambda record: record['name'])
    payload = {'schema': 'treeguard-retire-plan/1', 'facts': records}
    return json.dumps(payload, sort_keys=True, separators=(',', ':'))


def evaluate_retire_plan(facts):
    """Evaluate the R6 "Retire" plan step for one worktree.

    ``facts`` must be any :class:`collections.abc.Mapping` (a plain
    ``dict`` or, for example, a ``collections.UserDict``) with the keys
    documented at module level; it is read into a plain ``dict`` up front.
    No I/O of any kind happens here; the result carries every refusal
    reason that applies, in the fixed documented order, plus the plan
    digest.
    """
    if not isinstance(facts, collections.abc.Mapping):
        raise TypeError('facts must be a mapping of the gathered facts')
    facts = dict(facts)
    reasons = []

    missing = [name for name in FACT_NAMES if name not in facts]
    reasons.extend('FACT_MISSING_' + name.upper() for name in missing)

    typed = [name for name in FACT_NAMES if name not in missing]
    for name in typed:
        value = facts[name]
        if name == 'process_holder_result':
            ok = not _holder_result_wrong_type(value)
        elif name == 'lease_state':
            ok = isinstance(value, str) and value in LEASE_STATES
        else:
            ok = isinstance(value, bool)
        if not ok:
            reasons.append('FACT_WRONG_TYPE_' + name.upper())

    # Value-based reasons are judged per fact only when that fact is
    # present and of the right type; a fact-level refusal never suppresses
    # a value-based refusal of any other fact.
    non_string_keys = [key for key in facts
                       if key not in FACT_NAMES
                       and not isinstance(key, str)]
    if non_string_keys:
        reasons.append('FACT_KEY_NOT_A_STRING')

    value_reasons = []
    if ('identity_match' not in missing
            and isinstance(facts.get('identity_match'), bool)
            and not facts['identity_match']):
        value_reasons.append('IDENTITY_MISMATCH')
    if ('head_matches_record' not in missing
            and isinstance(facts.get('head_matches_record'), bool)
            and not facts['head_matches_record']):
        value_reasons.append('HEAD_MISMATCH')
    if ('lease_state' not in missing
            and facts.get('lease_state') in LEASE_STATES
            and 'lease_holder_is_self' not in missing
            and isinstance(facts.get('lease_holder_is_self'), bool)):
        if facts['lease_state'] == 'held' and not facts['lease_holder_is_self']:
            value_reasons.append('LEASE_CONFLICT')
    if ('worktree_clean' not in missing
            and isinstance(facts.get('worktree_clean'), bool)
            and not facts['worktree_clean']):
        value_reasons.append('DIRTY_WORKTREE')
    if ('commits_published' not in missing
            and isinstance(facts.get('commits_published'), bool)
            and 'commits_integrated' not in missing
            and isinstance(facts.get('commits_integrated'), bool)):
        if not (facts['commits_published'] or facts['commits_integrated']):
            value_reasons.append('COMMITS_NOT_PUBLISHED')
    if ('process_holder_result' not in missing
            and not _holder_result_wrong_type(facts['process_holder_result'])):
        holder_result = facts['process_holder_result']
        if holder_result == UNKNOWN:
            value_reasons.append('PROCESS_HOLDERS_UNKNOWN')
        elif len(holder_result) > 0:
            value_reasons.append('PROCESS_HOLDERS_PRESENT')

    reasons.extend(value_reasons)

    digest = hashlib.sha256(
        canonical_facts(facts).encode('utf-8')).hexdigest()
    return RetirePlanResult(refusal_reasons=list(reasons), digest=digest)
