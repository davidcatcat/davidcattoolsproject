"""Plain-English remediation lines for launcher refusal codes.

The doctor and the setup guide need one actionable line per refusal. For
every code in the npm launcher's refusal table the line is exactly the
line the launcher prints, so what the user sees and the remediation
agreement never drift. The Python launcher adds one more code
(LLMTOOL_PYTHON_DEPENDENCY_MISSING) with its own line. Each line is
under 120 characters and names no path, no found version and no
environment value. Any other code, and any non-string input, is refused
with a fixed code. The mapping is pure: it reads no file, environment
or network state.
"""

# Fixed refusal code for input the mapping does not cover.
UNKNOWN_CODE = 'LLMTOOL_REMEDIATION_UNKNOWN_CODE'

# The full, fixed mapping. The four launcher codes carry exactly the
# lines of the npm launcher's refusal table (tools/llmtool/npm/bin/
# llmtool.js); tests keep the two in lockstep.
_LINES = {
    'LLMTOOL_PYTHON_INVALID': (
        'Set LLMTOOL_PYTHON to the absolute path of Python 3.9 or newer, '
        'or unset it.'
    ),
    'LLMTOOL_PYTHON_NOT_FOUND': 'Install Python 3.9 or newer.',
    'LLMTOOL_CORE_MISSING': 'Reinstall the llmtool package.',
    'LLMTOOL_LAUNCH_FAILED': 'The llmtool core could not be started.',
    'LLMTOOL_PYTHON_DEPENDENCY_MISSING': (
        'A bundled dependency could not be loaded; reinstall llmtool.'
    ),
}


def remediation_line(code):
    """Return the remediation line for ``code``.

    ``code`` is a launcher refusal code. Each known code maps to one
    plain-English line; for the codes the npm launcher prints it is
    exactly the launcher's line. Any other string and any non-string
    input refuse with the fixed code ``UNKNOWN_CODE``. No I/O is
    performed and no environment value is consulted, so the result is a
    pure function of the input.
    """
    if not isinstance(code, str):
        return UNKNOWN_CODE
    return _LINES.get(code, UNKNOWN_CODE)
