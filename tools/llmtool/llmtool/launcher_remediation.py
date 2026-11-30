"""Plain-English remediation lines for launcher refusal codes.

The doctor and the setup guide need one actionable line per refusal. The
mapping is a fixed table of four codes; each line is under 120 characters
and names no path, no found version and no environment value. Any other
code, and any non-string input, is refused with a fixed code. The mapping
is pure: it reads no file, environment or network state.
"""

# Fixed refusal code for input the mapping does not cover.
UNKNOWN_CODE = 'LLMTOOL_REMEDIATION_UNKNOWN_CODE'

# The full, fixed mapping.
_LINES = {
    'LLMTOOL_PYTHON_INVALID': (
        'LLMTOOL_PYTHON is not an absolute path to a usable Python 3.9 or '
        'newer; fix it or unset it.'
    ),
    'LLMTOOL_PYTHON_NOT_FOUND': (
        'Install Python 3.9 or newer and make python3 available on PATH.'
    ),
    'LLMTOOL_CORE_MISSING': (
        'The installed llmtool package is incomplete; reinstall llmtool.'
    ),
    'LLMTOOL_PYTHON_DEPENDENCY_MISSING': (
        'A bundled dependency could not be loaded; reinstall llmtool.'
    ),
}


def remediation_line(code):
    """Return the remediation line for ``code``.

    ``code`` is a launcher refusal code. Each of the four known codes maps
    to one plain-English line. Any other string and any non-string input
    refuse with the fixed code ``UNKNOWN_CODE``. No I/O is performed and no
    environment value is consulted, so the result is a pure function of the
    input.
    """
    if not isinstance(code, str):
        return UNKNOWN_CODE
    return _LINES.get(code, UNKNOWN_CODE)
