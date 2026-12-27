"""R7 - Rebind decision for TreeGuard (issue #2787, pure slice).

After a reboot the block device of a worktree may change its device value.
An audited rebind may update the *physical* identity of the worktree record
only when every *other* identity fact (the R3 - Verify facts from issue
#2787) still matches the recorded identity.  This module delivers only the
pure decision for one worktree; writing the record back is a later slice.

``decide_rebind(recorded, observed, moved=False)`` takes two identity mappings:

* ``recorded`` -- the identity as recorded before the reboot;
* ``observed`` -- the identity as observed after the reboot.

Each identity is a mapping with the keys (``REBIND_FACTS``):
``real_path``, ``device``, ``inode``, ``owner_uid``, ``mode``, ``branch``
and ``HEAD``.

The result (``RebindDecision``) carries:

* ``allowed`` -- whether a rebind is allowed;
* ``reasons`` -- the refusal reasons: stable upper-case strings defined
  here, in the fixed documented order (``REBIND_REASON_ORDER``);
  empty when allowed;
* ``new_identity`` -- the new physical identity, present only when
  allowed (a copy of the observed identity);
* ``audit`` -- the audit entry naming the old and new device value,
  present only when allowed.

Decision rules
--------------
* Allowed only when the ``device`` value differs and every other identity
  fact is equal.  Each differing other fact produces its own reason and
  all applicable reasons are returned together, never only the first.
* With ``moved=True`` (the files were copied to another computer, so every
  directory got a new inode) the ``inode`` value may differ too.  Nothing
  else is relaxed: the device must still differ, so a directory swapped on
  the same disk stays a refusal.
* An equal device value is not a rebind: the result is refused with its
  own reason (``REBIND_DEVICE_UNCHANGED``) and no new identity is
  returned.
* A missing fact, or a fact of the wrong type, on either side is a
  refusal with its own reason, never a pass.  A malformed fact never
  hides the reasons of the other facts: a mismatch (or an unchanged
  device) between two well-formed facts is still reported, and the result
  stays a refusal, while another fact is missing or wrongly typed.
* Non-mapping arguments are refused (``RECORDED_NOT_MAPPING`` /
  ``OBSERVED_NOT_MAPPING``); no per-fact reason is collectable for them.
  Any ``collections.abc.Mapping`` is accepted, not only ``dict``.

Documented reason order (``REBIND_REASON_ORDER``)
-------------------------------------------------
0. non-mapping arguments: ``RECORDED_NOT_MAPPING``,
   ``OBSERVED_NOT_MAPPING``;
1. per-fact reasons, in ``REBIND_FACTS`` order:
   ``REBIND_REAL_PATH_MISMATCH``, ``REBIND_DEVICE_UNCHANGED``,
   ``REBIND_INODE_MISMATCH``, ``REBIND_OWNER_UID_MISMATCH``,
   ``REBIND_MODE_MISMATCH``, ``REBIND_BRANCH_MISMATCH``,
   ``REBIND_HEAD_MISMATCH``;
2. missing recorded facts: ``REBIND_RECORDED_MISSING_<FACT>``;
3. wrong-type recorded facts: ``REBIND_RECORDED_WRONG_TYPE_<FACT>``;
4. missing observed facts: ``REBIND_OBSERVED_MISSING_<FACT>``;
5. wrong-type observed facts: ``REBIND_OBSERVED_WRONG_TYPE_<FACT>``;
where ``<FACT>`` is upper-cased in ``REBIND_FACTS`` order.

Expected fact types: ``str`` for ``real_path``, ``branch`` and ``HEAD``;
``int`` (``bool`` does not count) for ``device``, ``inode``, ``owner_uid``
and ``mode``.

This function runs no Git or other processes, reads no files and uses no
environment; it depends only on the Python standard library and on no
other TreeGuard module.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

#: The R3 identity facts in their fixed documented order.
REBIND_FACTS = ('real_path', 'device', 'inode', 'owner_uid', 'mode',
                'branch', 'HEAD')

#: Expected type of each R3 identity fact.  ``bool`` is deliberately not
#: an acceptable ``int``.
REBIND_FACT_TYPES = {
    'real_path': str,
    'device': int,
    'inode': int,
    'owner_uid': int,
    'mode': int,
    'branch': str,
    'HEAD': str,
}

#: Fixed documented order of every refusal reason defined by this module.
REBIND_REASON_ORDER = (
    'RECORDED_NOT_MAPPING',
    'OBSERVED_NOT_MAPPING',
    'REBIND_REAL_PATH_MISMATCH',
    'REBIND_DEVICE_UNCHANGED',
    'REBIND_INODE_MISMATCH',
    'REBIND_OWNER_UID_MISMATCH',
    'REBIND_MODE_MISMATCH',
    'REBIND_BRANCH_MISMATCH',
    'REBIND_HEAD_MISMATCH',
    'REBIND_RECORDED_MISSING_REAL_PATH',
    'REBIND_RECORDED_MISSING_DEVICE',
    'REBIND_RECORDED_MISSING_INODE',
    'REBIND_RECORDED_MISSING_OWNER_UID',
    'REBIND_RECORDED_MISSING_MODE',
    'REBIND_RECORDED_MISSING_BRANCH',
    'REBIND_RECORDED_MISSING_HEAD',
    'REBIND_RECORDED_WRONG_TYPE_REAL_PATH',
    'REBIND_RECORDED_WRONG_TYPE_DEVICE',
    'REBIND_RECORDED_WRONG_TYPE_INODE',
    'REBIND_RECORDED_WRONG_TYPE_OWNER_UID',
    'REBIND_RECORDED_WRONG_TYPE_MODE',
    'REBIND_RECORDED_WRONG_TYPE_BRANCH',
    'REBIND_RECORDED_WRONG_TYPE_HEAD',
    'REBIND_OBSERVED_MISSING_REAL_PATH',
    'REBIND_OBSERVED_MISSING_DEVICE',
    'REBIND_OBSERVED_MISSING_INODE',
    'REBIND_OBSERVED_MISSING_OWNER_UID',
    'REBIND_OBSERVED_MISSING_MODE',
    'REBIND_OBSERVED_MISSING_BRANCH',
    'REBIND_OBSERVED_MISSING_HEAD',
    'REBIND_OBSERVED_WRONG_TYPE_REAL_PATH',
    'REBIND_OBSERVED_WRONG_TYPE_DEVICE',
    'REBIND_OBSERVED_WRONG_TYPE_INODE',
    'REBIND_OBSERVED_WRONG_TYPE_OWNER_UID',
    'REBIND_OBSERVED_WRONG_TYPE_MODE',
    'REBIND_OBSERVED_WRONG_TYPE_BRANCH',
    'REBIND_OBSERVED_WRONG_TYPE_HEAD',
)


@dataclass(frozen=True)
class RebindDecision:
    """Pure rebind decision for one worktree (see the module docstring)."""

    allowed: bool
    reasons: Tuple[str, ...]
    new_identity: Optional[Dict[str, Any]]
    audit: Optional[Dict[str, Any]]


def _fact_ok(value: Any, expected: type) -> bool:
    if isinstance(value, bool) and expected is int:
        return False
    return isinstance(value, expected)


def decide_rebind(recorded: Any, observed: Any,
                  moved: bool = False) -> RebindDecision:
    """Decide, purely, whether a worktree may be rebound after a reboot.

    See the module docstring for the argument shapes and the decision
    rules.  Returns a :class:`RebindDecision`; never raises for valid
    call shapes and never has side effects.

    Every applicable refusal reason is returned together, always in the
    documented ``REBIND_REASON_ORDER``: mismatch reasons first (facts in
    ``REBIND_FACTS`` order, ``REBIND_DEVICE_UNCHANGED`` at the device
    position), then the missing recorded facts, the wrong-type recorded
    facts, the missing observed facts and the wrong-type observed facts
    (each in ``REBIND_FACTS`` order).  A malformed fact never hides the
    reasons of other facts, and the decision remains a refusal while
    any reason is present.  For non-mapping arguments only the mapping
    reasons are collectable.
    """
    recorded_map = isinstance(recorded, Mapping)
    observed_map = isinstance(observed, Mapping)
    reasons = []
    if not recorded_map:
        reasons.append('RECORDED_NOT_MAPPING')
    if not observed_map:
        reasons.append('OBSERVED_NOT_MAPPING')
    if reasons:
        # The facts of a non-mapping argument cannot be enumerated.
        return RebindDecision(False, tuple(reasons), None, None)

    # Mismatch reasons (documented positions 2-8), facts in
    # REBIND_FACTS order: they apply to every fact that is present and
    # well typed on both sides, even when another fact is malformed.
    for fact in REBIND_FACTS:
        if not _fact_ok(recorded.get(fact), REBIND_FACT_TYPES[fact]) or \
                not _fact_ok(observed.get(fact), REBIND_FACT_TYPES[fact]):
            continue
        if fact == 'device':
            if recorded[fact] == observed[fact]:
                reasons.append('REBIND_DEVICE_UNCHANGED')
        elif fact == 'inode' and moved is True:
            continue
        elif recorded[fact] != observed[fact]:
            reasons.append('REBIND_' + fact.upper() + '_MISMATCH')

    # Malformed-fact reasons (documented positions 9-36) in the
    # documented group order, each group in REBIND_FACTS order.
    for fact in REBIND_FACTS:
        if fact not in recorded:
            reasons.append('REBIND_RECORDED_MISSING_' + fact.upper())
    for fact in REBIND_FACTS:
        if fact in recorded and \
                not _fact_ok(recorded[fact], REBIND_FACT_TYPES[fact]):
            reasons.append('REBIND_RECORDED_WRONG_TYPE_' + fact.upper())
    for fact in REBIND_FACTS:
        if fact not in observed:
            reasons.append('REBIND_OBSERVED_MISSING_' + fact.upper())
    for fact in REBIND_FACTS:
        if fact in observed and \
                not _fact_ok(observed[fact], REBIND_FACT_TYPES[fact]):
            reasons.append('REBIND_OBSERVED_WRONG_TYPE_' + fact.upper())
    if reasons:
        # A malformed or mismatched fact is a refusal, never a pass.
        return RebindDecision(False, tuple(reasons), None, None)

    new_identity = {fact: observed[fact] for fact in REBIND_FACTS}
    audit = {
        'action': 'rebind',
        'old_device': recorded['device'],
        'new_device': observed['device'],
    }
    if moved is True:
        audit.update(old_inode=recorded['inode'], new_inode=observed['inode'])
    return RebindDecision(True, (), new_identity, audit)


__all__ = [
    'REBIND_FACTS',
    'REBIND_FACT_TYPES',
    'REBIND_REASON_ORDER',
    'RebindDecision',
    'decide_rebind',
]
