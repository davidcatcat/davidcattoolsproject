"""Check the human authorization record before an external write.

A caller that is about to write to an external service for a project calls
:func:`check_external_write` with the project's authorization record, the
project key, the current trust digest (the 64 lowercase hex characters of
the trust material's SHA-256) and the operation class it is about to
perform. The function is pure: it performs no I/O, no file, environment or
network access, and its result codes are fixed strings. Refusals never
embed any value from the inputs.

A well-formed record carries exactly the keys ``project_id`` (string),
``trust_sha256`` (64 lowercase hex characters), ``operations`` (a
non-empty list drawn from :data:`ALLOWED_OPERATIONS`) and ``confirmed``
(boolean, exactly ``True``).
"""

ALLOWED_OPERATIONS = frozenset(
    ('branch_push', 'pull_request_write', 'issue_write', 'merge'))

REQUIRED_KEYS = ('project_id', 'trust_sha256', 'operations', 'confirmed')

RESULT_ALLOWED = 'allowed'
REFUSE_MALFORMED_RECORD = 'refuse_malformed_record'
REFUSE_TRUST_MISMATCH = 'refuse_trust_mismatch'
REFUSE_PROJECT_MISMATCH = 'refuse_project_mismatch'
REFUSE_OPERATION_NOT_LISTED = 'refuse_operation_not_listed'

_RESULT_CODES = (
    RESULT_ALLOWED,
    REFUSE_MALFORMED_RECORD,
    REFUSE_TRUST_MISMATCH,
    REFUSE_PROJECT_MISMATCH,
    REFUSE_OPERATION_NOT_LISTED,
)


_HEX = frozenset('0123456789abcdef')


def _is_trust_digest(value):
    """True when ``value`` is 64 lowercase hex characters, nothing else."""
    return (isinstance(value, str) and len(value) == 64
            and all(character in _HEX for character in value))


def _is_well_formed(record):
    """True when ``record`` is exactly a confirmed authorization record."""
    if not isinstance(record, dict):
        return False
    if set(record) != set(REQUIRED_KEYS):
        return False
    if record['confirmed'] is not True:
        return False
    if not isinstance(record['project_id'], str):
        return False
    if not _is_trust_digest(record['trust_sha256']):
        return False
    operations = record['operations']
    if not isinstance(operations, list) or not operations:
        return False
    return all(isinstance(operation, str)
               and operation in ALLOWED_OPERATIONS
               for operation in operations)


def check_external_write(record, project_key, current_trust_sha256,
                          operation_class):
    """Return the fixed result code for one external write.

    ``record`` is the stored authorization record for ``project_key``,
    ``current_trust_sha256`` is the current trust digest and
    ``operation_class`` is one of :data:`ALLOWED_OPERATIONS`.

    ``RESULT_ALLOWED`` is returned only for a well-formed confirmed record
    of the same project whose digest equals the current one and that lists
    the operation. Refusals, in priority order:

    * ``REFUSE_MALFORMED_RECORD``: the record is not a well-formed
      confirmed record;
    * ``REFUSE_TRUST_MISMATCH``: the record's digest differs from the
      current one, so the authorization lapsed;
    * ``REFUSE_PROJECT_MISMATCH``: the record is for another project;
    * ``REFUSE_OPERATION_NOT_LISTED``: the operation class is not in the
      record's operations list.
    """
    if not _is_well_formed(record):
        return REFUSE_MALFORMED_RECORD
    if record['trust_sha256'] != current_trust_sha256:
        return REFUSE_TRUST_MISMATCH
    if (not isinstance(project_key, str)
            or record['project_id'] != project_key):
        return REFUSE_PROJECT_MISMATCH
    if (not isinstance(operation_class, str)
            or operation_class not in record['operations']):
        return REFUSE_OPERATION_NOT_LISTED
    return RESULT_ALLOWED


__all__ = (
    'ALLOWED_OPERATIONS',
    'REQUIRED_KEYS',
    'RESULT_ALLOWED',
    'REFUSE_MALFORMED_RECORD',
    'REFUSE_TRUST_MISMATCH',
    'REFUSE_PROJECT_MISMATCH',
    'REFUSE_OPERATION_NOT_LISTED',
    'check_external_write',
)
