"""Python version support label for the launcher.

The launcher accepts Python 3.9 or newer with no upper bound, and the doctor
reports which versions CI tests. This module classifies one version into one
fixed support label. The function is pure: the caller supplies the major and
minor version numbers, and the module performs no I/O and probes no
interpreter.
"""

# The exact Python versions CI runs, written as one constant.
TESTED_VERSIONS = frozenset(((3, 9), (3, 13), (3, 14)))


def python_support_label(major, minor):
    """Return one fixed support label for a Python version.

    ``major`` and ``minor`` are the two version integers supplied by the
    caller. ``TOO_OLD`` when ``major`` is not 3 or ``minor`` is below 9;
    ``TESTED`` for exactly the versions in ``TESTED_VERSIONS``;
    ``UNTESTED_ALLOWED`` for any other 3.x with x at least 9. Non-integer,
    boolean or negative input refuses with the fixed code
    ``INVALID_INPUT``, which never shows the input value.
    """
    if (not isinstance(major, int) or not isinstance(minor, int)
            or isinstance(major, bool) or isinstance(minor, bool)
            or major < 0 or minor < 0):
        return 'INVALID_INPUT'
    if major != 3 or minor < 9:
        return 'TOO_OLD'
    if (major, minor) in TESTED_VERSIONS:
        return 'TESTED'
    return 'UNTESTED_ALLOWED'
