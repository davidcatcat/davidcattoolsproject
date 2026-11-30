"""Automated check execution mode parsing and fail-closed evidence check.

Issue #2793 (A13): each automated check must explicitly name exactly one
execution mode (``local``, ``github``, or ``remote``).  Runner kinds from
``llmtool.test_profile`` (``unittest``, ``script``) are not execution modes.
A mode is never inferred, and a mode that cannot produce valid evidence fails
the check rather than skipping or falling back.

This is a pure module: it performs no file, Git, ``gh``, or network access.
"""

__all__ = [
    'EXECUTION_MODES',
    'EXECUTION_MODE_EVIDENCE_UNAVAILABLE',
    'EXECUTION_MODE_INVALID',
    'EXECUTION_MODE_MISSING',
    'EXECUTION_MODE_MULTIPLE',
    'ExecutionModeError',
    'parse_execution_mode',
    'require_evidence_for_mode',
]

EXECUTION_MODES = ('local', 'github', 'remote')

EXECUTION_MODE_MISSING = 'EXECUTION_MODE_MISSING'
EXECUTION_MODE_MULTIPLE = 'EXECUTION_MODE_MULTIPLE'
EXECUTION_MODE_INVALID = 'EXECUTION_MODE_INVALID'
EXECUTION_MODE_EVIDENCE_UNAVAILABLE = 'EXECUTION_MODE_EVIDENCE_UNAVAILABLE'

_REFUSAL_CODES = frozenset((
    EXECUTION_MODE_MISSING,
    EXECUTION_MODE_MULTIPLE,
    EXECUTION_MODE_INVALID,
    EXECUTION_MODE_EVIDENCE_UNAVAILABLE,
))

_MULTI_SEPARATORS = (',', '|', '/', '+')


class ExecutionModeError(ValueError):
    """Refusal raised when an execution mode is invalid or cannot produce evidence.

    Carries a fixed upper-case refusal code and never includes any offending
    caller value in the exception message or attributes.
    """

    def __init__(self, code):
        if type(code) is not str or code not in _REFUSAL_CODES:
            code = EXECUTION_MODE_INVALID
        self.code = code
        super().__init__(code)


def _has_multiple_tokens(value):
    if any(sep in value for sep in _MULTI_SEPARATORS):
        return True
    return len(value.split()) > 1


def parse_execution_mode(mode):
    """Parse and validate the execution mode of one automated check.

    Returns the exact mode string (``'local'``, ``'github'``, or ``'remote'``).
    Refuses missing, unknown, wrong-case, multiple, or inferred modes, as well
    as ``TestProfile`` runner kinds (``'unittest'``, ``'script'``), by raising
    :class:`ExecutionModeError` with a fixed upper-case refusal code.
    """
    if mode is None:
        raise ExecutionModeError(EXECUTION_MODE_MISSING)

    if isinstance(mode, (list, tuple, set, frozenset)):
        if not mode:
            raise ExecutionModeError(EXECUTION_MODE_MISSING)
        if len(mode) > 1:
            raise ExecutionModeError(EXECUTION_MODE_MULTIPLE)
        raise ExecutionModeError(EXECUTION_MODE_INVALID)

    # Exact str type check prevents str subclasses or objects with permissive
    # __eq__ from matching EXECUTION_MODES.
    if type(mode) is not str:
        raise ExecutionModeError(EXECUTION_MODE_INVALID)

    if not mode or mode.isspace():
        raise ExecutionModeError(EXECUTION_MODE_MISSING)

    if mode in EXECUTION_MODES:
        return mode

    if _has_multiple_tokens(mode):
        raise ExecutionModeError(EXECUTION_MODE_MULTIPLE)

    raise ExecutionModeError(EXECUTION_MODE_INVALID)


def require_evidence_for_mode(mode, can_produce_evidence):
    """Validate an execution mode and require that it can produce evidence.

    Returns the validated mode string only when ``mode`` is valid and
    ``can_produce_evidence`` is strictly ``True``.  When the mode cannot
    produce evidence, raises :class:`ExecutionModeError` with
    ``EXECUTION_MODE_EVIDENCE_UNAVAILABLE`` rather than skipping or falling
    back to another mode.
    """
    validated = parse_execution_mode(mode)
    if can_produce_evidence is not True:
        raise ExecutionModeError(EXECUTION_MODE_EVIDENCE_UNAVAILABLE)
    return validated
