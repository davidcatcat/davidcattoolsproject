"""Setup-wizard input collection for wizard v2 (terminal and agent input).

The setup wizard must work for a human at a terminal and for a
non-interactive AI agent. ``collect_setup_inputs`` is the single gate that
decides what happens next. It is a pure function: no I/O, no prompt, no
environment access.

``collect_setup_inputs(field_names, provided, interactive)``

* ``field_names`` -- the required field names, as a list of strings;
* ``provided``    -- a mapping from field name to the value supplied so far;
* ``interactive`` -- True when input is a terminal.

Behaviour:

* every required field has a provided non-empty value -> complete;
* any required field is missing and input is a terminal -> the missing
  field names, in the given order, so a human can be prompted for them;
* any required field is missing and input is not a terminal -> a refusal
  carrying the fixed code ``SETUP_INPUT_REQUIRED``, listing only the
  missing field names and never a value; nothing is prompted;
* an argument has the wrong type -> a refusal carrying the fixed code
  ``SETUP_INVALID_TYPE``; the offending argument is never echoed.
"""

from collections.abc import Mapping

__all__ = (
    'CODE_SETUP_INPUT_REQUIRED',
    'CODE_SETUP_INVALID_TYPE',
    'STATUS_COMPLETE',
    'STATUS_INVALID_TYPE',
    'STATUS_MISSING',
    'STATUS_REFUSAL',
    'collect_setup_inputs',
)

# Status values in the results returned by ``collect_setup_inputs``.
STATUS_COMPLETE = 'complete'
STATUS_MISSING = 'missing'
STATUS_REFUSAL = 'refusal'
STATUS_INVALID_TYPE = 'invalid_type'

# Fixed refusal codes.
CODE_SETUP_INPUT_REQUIRED = 'SETUP_INPUT_REQUIRED'
CODE_SETUP_INVALID_TYPE = 'SETUP_INVALID_TYPE'


def _is_blank(value):
    """Return True when a provided value counts as not supplied.

    A value is not supplied when it is ``None``, a string with no
    non-whitespace characters, or an empty container such as ``[]`` or
    ``{}``. Every other value counts as provided.
    """
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ''
    try:
        return len(value) == 0
    except TypeError:
        return False


def _invalid_type(message):
    """Build an invalid-type refusal that echoes no argument at all."""
    return {'status': STATUS_INVALID_TYPE,
            'code': CODE_SETUP_INVALID_TYPE,
            'message': message}


def collect_setup_inputs(field_names, provided, interactive):
    """Validate setup input and report what is missing, with no I/O.

    See the module docstring for the full contract. Returns a dict whose
    first key is always ``status``:

    * ``{'status': 'complete', 'fields': field_names}`` when every
      required field has a provided non-empty value;
    * ``{'status': 'missing', 'missing': names}`` when a field is missing
      and input is a terminal; ``names`` holds the missing field names in
      the given order;
    * ``{'status': 'refusal', 'code': 'SETUP_INPUT_REQUIRED',
      'message': message}`` when a field is missing and input is not a
      terminal; ``message`` lists only the missing field names, in the
      given order, and never a value;
    * ``{'status': 'invalid_type', 'code': 'SETUP_INVALID_TYPE',
      'message': message}`` when an argument has the wrong type; no
      argument value is echoed.
    """
    if not isinstance(field_names, list):
        return _invalid_type('field_names must be a list of strings')
    for name in field_names:
        if not isinstance(name, str):
            return _invalid_type('every field name must be a string')
    if not isinstance(provided, Mapping):
        return _invalid_type('provided must be a mapping')
    if not isinstance(interactive, bool):
        return _invalid_type('interactive must be a bool')

    missing = [name for name in field_names if _is_blank(provided.get(name))]

    if not missing:
        return {'status': STATUS_COMPLETE, 'fields': list(field_names)}

    if interactive:
        return {'status': STATUS_MISSING, 'missing': list(missing)}

    return {'status': STATUS_REFUSAL,
            'code': CODE_SETUP_INPUT_REQUIRED,
            'message': 'setup input is required for: ' + ', '.join(missing)}
