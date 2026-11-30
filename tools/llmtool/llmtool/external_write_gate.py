"""Gate one external write on user consent before execution.

Before llmtool performs an external write, :func:`gate_external_write`
classifies the named action with
:func:`llmtool.write_operation_class.classify_write_action` and checks the
supplied user consent record with
:func:`llmtool.external_write_authorization.check_external_write`.

The function is pure: it performs no I/O, no file, environment or network
access, and its result codes are fixed strings that embed no input values.
Read-only or unknown actions refuse with
:data:`llmtool.write_operation_class.REFUSE_UNKNOWN_ACTION` and are never
treated as needing consent. A missing consent record (``None``) refuses with
:data:`REFUSE_CONSENT_MISSING` and is never treated as allowed.
"""

from .external_write_authorization import check_external_write
from .write_operation_class import REFUSE_UNKNOWN_ACTION, classify_write_action

#: Fixed refusal code when no user consent record is supplied.
REFUSE_CONSENT_MISSING = 'refuse_consent_missing'


def gate_external_write(action, project_key, current_trust_sha256, record):
    """Return the fixed gate result code for one external write.

    ``action`` is the named action to perform, ``project_key`` is the target
    project key, ``current_trust_sha256`` is the current 64-char lowercase hex
    trust digest, and ``record`` is the user consent record or ``None``.

    Returns :data:`REFUSE_UNKNOWN_ACTION` if ``action`` is not a known write
    action (including read-only actions), :data:`REFUSE_CONSENT_MISSING` if
    ``record`` is ``None``, or otherwise the result of
    :func:`check_external_write` unchanged.
    """
    operation = classify_write_action(action)
    if operation == REFUSE_UNKNOWN_ACTION:
        return REFUSE_UNKNOWN_ACTION
    if record is None:
        return REFUSE_CONSENT_MISSING
    return check_external_write(
        record, project_key, current_trust_sha256, operation
    )


__all__ = (
    'REFUSE_CONSENT_MISSING',
    'gate_external_write',
)
