"""Compare an installed artifact's recorded identity with observed values.

Pure: no filesystem, environment, network or Git access. A refusal is a fixed
code and never repeats the package name, version or integrity value.
"""

ARTIFACT_IDENTITY_MATCH = 'ARTIFACT_IDENTITY_MATCH'
ARTIFACT_RECORD_MISSING = 'ARTIFACT_RECORD_MISSING'
ARTIFACT_RECORD_UNREADABLE = 'ARTIFACT_RECORD_UNREADABLE'
ARTIFACT_IDENTITY_MISMATCH = 'ARTIFACT_IDENTITY_MISMATCH'

_FIELDS = ('name', 'version', 'integrity')


def _readable(value):
    """Return True only for an exact mapping of the three non-empty text fields."""
    return (type(value) is dict and set(value) == set(_FIELDS) and
            all(type(value[field]) is str and value[field] for field in _FIELDS))


def check_artifact_identity(record, observed):
    """Return a fixed result code for a recorded identity and observed readings.

    ``record`` is the installed-artifact record with ``name``, ``version`` and
    ``integrity``. ``observed`` is a mapping of the same three fields read from
    the running installation. A missing or malformed record refuses before any
    comparison; otherwise an unreadable or different observed value is a
    mismatch. Refusals never include either input's values.
    """
    if record is None:
        return ARTIFACT_RECORD_MISSING
    if not _readable(record):
        return ARTIFACT_RECORD_UNREADABLE
    if not _readable(observed):
        return ARTIFACT_IDENTITY_MISMATCH
    if all(observed[field] == record[field] for field in _FIELDS):
        return ARTIFACT_IDENTITY_MATCH
    return ARTIFACT_IDENTITY_MISMATCH
