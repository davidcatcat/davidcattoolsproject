"""Map a named write action to its O5 consent operation.

Before an external write, llmtool must know which O5 consent operation it
needs. :func:`classify_write_action` maps a named write action to the
operation class understood by the external write authorization module:

* ``git_push`` maps to ``branch_push``;
* ``pr_create``, ``pr_edit`` and ``pr_comment`` map to ``pull_request_write``;
* ``issue_create``, ``issue_edit`` and ``issue_comment`` map to ``issue_write``;
* ``pr_merge`` maps to ``merge``.

Every operation returned is a member of
:data:`llmtool.external_write_authorization.ALLOWED_OPERATIONS`, imported
from that module and never copied. Any other action name -- including
read-only actions such as ``fetch``, ``view`` or ``list`` -- and any
non-string input refuses with the fixed code
:data:`REFUSE_UNKNOWN_ACTION`, which shows no value from the input, so a
read is never treated as a write needing consent.

The function is pure: it performs no I/O, no file, environment or network
access, and its result is one of the operation classes above or the fixed
refusal code.
"""

from .external_write_authorization import ALLOWED_OPERATIONS

#: Fixed refusal code: the input is not one of the named write actions.
#: The code is the same for every refusal and shows no value from the
#: input, so a read is never treated as a write needing consent.
REFUSE_UNKNOWN_ACTION = 'refuse_unknown_action'

#: The named write actions and the operation class each needs. Every
#: mapped operation is checked against ALLOWED_OPERATIONS at import time.
_WRITE_ACTIONS = {
    'git_push': 'branch_push',
    'pr_create': 'pull_request_write',
    'pr_edit': 'pull_request_write',
    'pr_comment': 'pull_request_write',
    'issue_create': 'issue_write',
    'issue_edit': 'issue_write',
    'issue_comment': 'issue_write',
    'pr_merge': 'merge',
}


def _mapping_is_well_formed(mapping):
    """True when every mapped operation is an allowed operation class."""
    return (all(isinstance(action, str) for action in mapping)
            and all(operation in ALLOWED_OPERATIONS
                    for operation in mapping.values()))


if not _mapping_is_well_formed(_WRITE_ACTIONS):
    raise RuntimeError('write action mapping is malformed')


def classify_write_action(action):
    """Return the O5 consent operation class for one named write action.

    ``action`` is the named write action about to be performed. When it is
    one of the named write actions, the operation class it maps to is
    returned; every such operation is a member of
    :data:`llmtool.external_write_authorization.ALLOWED_OPERATIONS`.

    Any other action name -- including read-only actions such as
    ``fetch``, ``view`` or ``list`` -- and any non-string input refuses
    with the fixed code :data:`REFUSE_UNKNOWN_ACTION`. The refusal shows
    no value from the input, so a read is never treated as a write
    needing consent. The function performs no I/O.
    """
    if not isinstance(action, str):
        return REFUSE_UNKNOWN_ACTION
    operation = _WRITE_ACTIONS.get(action)
    if operation is None:
        return REFUSE_UNKNOWN_ACTION
    return operation


__all__ = (
    'REFUSE_UNKNOWN_ACTION',
    'classify_write_action',
)
