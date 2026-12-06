"""R7 - Rebind decision for TreeGuard (issue #2787, pure slice).

After a reboot the block device of a worktree may change its device value.
An audited rebind may update the *physical* identity of the worktree record
only when every *other* identity fact (the R3 - Verify facts from issue
#2787) still matches the recorded identity.  This module delivers only the
pure decision for one worktree; writing the record back is a later slice.

``decide_rebind(recorded, observed)`` takes two identity mappings:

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
* An equal device value is not a rebind: the result is refused with its
  own reason (``REBIND_DEVICE_UNCHANGED``) and no new identity is
  returned.
* A missing fact, or a fact of the wrong type, on either side is a
  refusal with its own reason, never a pass.
* Non-mapping arguments are refused (``RECORDED_NOT_MAPPING`` /
  ``OBSERVED_NOT_MAPPING``).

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


def decide_rebind(recorded: Any, observed: Any) -> RebindDecision:
    """Decide, purely, whether a worktree may be rebound after a reboot.

    See the module docstring for the argument shapes and the decision
    rules.  Returns a :class:`RebindDecision`; never raises for valid
    call shapes and never has side effects.
    """
    reasons = []
    if not isinstance(recorded, dict):
        reasons.append('RECORDED_NOT_MAPPING')
    if not isinstance(observed, dict):
        reasons.append('OBSERVED_NOT_MAPPING')
    if not reasons:
        for fact in REBIND_FACTS:
            expected = REBIND_FACT_TYPES[fact]
            key = fact.upper()
            if fact not in recorded:
                reasons.append('REBIND_RECORDED_MISSING_' + key)
            elif not _fact_ok(recorded[fact], expected):
                reasons.append('REBIND_RECORDED_WRONG_TYPE_' + key)
            if fact not in observed:
                reasons.append('REBIND_OBSERVED_MISSING_' + key)
            elif not _fact_ok(observed[fact], expected):
                reasons.append('REBIND_OBSERVED_WRONG_TYPE_' + key)
    if reasons:
        # A missing or wrong-type fact is a refusal, never a pass: the
        # comparison below never runs in this case.
        return RebindDecision(False, tuple(reasons), None, None)

    # Only well-formed identities reach this point.
    reasons = []
    if recorded['device'] == observed['device']:
        # An equal device value is not a rebind.
        reasons.append('REBIND_DEVICE_UNCHANGED')
    for fact in REBIND_FACTS:
        if fact == 'device':
            continue
        if recorded[fact] != observed[fact]:
            reasons.append('REBIND_' + fact.upper() + '_MISMATCH')
    if reasons:
        return RebindDecision(False, tuple(reasons), None, None)

    new_identity = {fact: observed[fact] for fact in REBIND_FACTS}
    audit = {
        'action': 'rebind',
        'old_device': recorded['device'],
        'new_device': observed['device'],
    }
    return RebindDecision(True, (), new_identity, audit)


__all__ = [
    'REBIND_FACTS',
    'REBIND_FACT_TYPES',
    'REBIND_REASON_ORDER',
    'RebindDecision',
    'decide_rebind',
]
