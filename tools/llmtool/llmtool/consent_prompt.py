"""Interactive confirmation before an external-write authorization record.

The consent store accepts an external-write record only after the human
typed the exact confirmation in an interactive terminal.
:func:`prompt_external_write_consent` shows the project, its repository slug
and every requested operation in words, then accepts only
``yes <project key>``. On that answer it builds a new record with the same
fields as :data:`llmtool.external_write_authorization.REQUIRED_KEYS` and
returns it; it never saves the record. Every other answer, end of input or
an interrupt declines and returns ``None``. A non-terminal input and an
operation outside
:data:`llmtool.external_write_authorization.ALLOWED_OPERATIONS` are refused
with a fixed code before anything is prompted. Refusals never include an
input value.
"""

from importlib import import_module

# Read the operation names from the existing external-write authorization
# module without taking a direct code dependency on its decision route.
_ALLOWED_OPERATIONS = import_module(
    '.external_write_authorization', __package__).ALLOWED_OPERATIONS

REFUSE_NON_TERMINAL = 'refuse_non_terminal'
REFUSE_OPERATION_NOT_ALLOWED = 'refuse_operation_not_allowed'
REFUSE_INVALID_OPERATIONS = 'refuse_invalid_operations'
REFUSE_INVALID_REQUEST = 'refuse_invalid_request'

_INPUT_ERRORS = (EOFError, KeyboardInterrupt, OSError, RuntimeError, ValueError)


class ConsentPromptError(ValueError):
    """Sanitized consent refusal; ``code`` is the only detail."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _confirmation_text(project_key, repository_slug, operations):
    """Return the plain confirmation text naming every consent input."""
    described = ', '.join(
        operation.replace('_', ' ') for operation in operations)
    return (
        'Confirm external write for project ' + project_key
        + ' in repository ' + repository_slug + '.\n'
        + 'Operations: ' + described + '.\n'
        + 'Type exactly "yes ' + project_key + '" to confirm: '
    )


def prompt_external_write_consent(project_key, repository_slug, operations,
                                  trust_sha256, input_fn, is_terminal):
    """Prompt for external-write consent and return the record or ``None``.

    ``project_key`` and ``repository_slug`` name the project being written,
    ``operations`` is the requested operation set (each entry must be in
    :data:`llmtool.external_write_authorization.ALLOWED_OPERATIONS`),
    ``trust_sha256`` is the current trust
    digest and ``input_fn`` is the injected prompt function. ``is_terminal``
    must be true for prompting; otherwise nothing is prompted.

    Only the exact answer ``"yes " + project_key``, with no other
    characters, builds a record. The record carries exactly ``project_id``,
    ``trust_sha256``, ``operations`` and ``confirmed`` with ``confirmed``
    set to ``True``.
    The function saves nothing. Any other answer, end of input or an
    interrupt returns ``None`` and builds no record. A non-terminal input or
    an invalid operation set raises :class:`ConsentPromptError` with a fixed
    code and no input value.
    """
    if not isinstance(project_key, str) or not project_key:
        raise ConsentPromptError(REFUSE_INVALID_REQUEST)
    if not isinstance(repository_slug, str) or not repository_slug:
        raise ConsentPromptError(REFUSE_INVALID_REQUEST)
    if isinstance(operations, (str, bytes, bytearray)):
        raise ConsentPromptError(REFUSE_INVALID_OPERATIONS)
    try:
        requested = list(operations)
    except TypeError:
        raise ConsentPromptError(REFUSE_INVALID_OPERATIONS) from None
    if not requested:
        raise ConsentPromptError(REFUSE_INVALID_OPERATIONS)
    if any(not isinstance(operation, str)
           or operation not in _ALLOWED_OPERATIONS
           for operation in requested):
        raise ConsentPromptError(REFUSE_OPERATION_NOT_ALLOWED)
    if not is_terminal:
        raise ConsentPromptError(REFUSE_NON_TERMINAL)

    text = _confirmation_text(project_key, repository_slug, requested)
    try:
        answer = input_fn(text)
    except _INPUT_ERRORS:
        return None
    if not isinstance(answer, str):
        return None
    if answer != 'yes ' + project_key:
        return None
    return {
        'project_id': project_key,
        'trust_sha256': trust_sha256,
        'operations': requested,
        'confirmed': True,
    }


__all__ = (
    'REFUSE_NON_TERMINAL',
    'REFUSE_OPERATION_NOT_ALLOWED',
    'REFUSE_INVALID_OPERATIONS',
    'REFUSE_INVALID_REQUEST',
    'ConsentPromptError',
    'prompt_external_write_consent',
)
