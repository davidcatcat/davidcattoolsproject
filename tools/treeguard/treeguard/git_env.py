"""Controlled Git environment for TreeGuard (issue #2787).

TreeGuard must run Git in a controlled environment as D6 does, with
``GIT_ALLOW_PROTOCOL=file`` additionally forced (issue #2787 G1).  The D6
environment controls are listed in issue #2787 E3.

``git_env()`` returns a new ``dict`` holding exactly these six variables,
nothing else, with exactly these values:

    PATH                "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
                        (the fixed PATH, standard system directories only)
    GIT_CONFIG_NOSYSTEM "1"
    GIT_CONFIG_GLOBAL   "/dev/null"
    GIT_OPTIONAL_LOCKS  "0"
    GIT_TERMINAL_PROMPT "0"
    GIT_ALLOW_PROTOCOL  "file"

Every value is a fixed module constant: nothing is taken from the process
environment, so the result is identical no matter what Git or PATH
variables the caller's process environment happens to hold.  This module
performs no process, file or network access, never reads the process
environment, and imports nothing (in particular nothing from the other
TreeGuard modules).
"""

# Fixed PATH handed to Git: standard system directories only.
_FIXED_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


def git_env():
    """Return a new dict with exactly the six controlled Git variables.

    The dict is rebuilt on every call, so mutating one result never
    affects another call's result.
    """
    return {
        "PATH": _FIXED_PATH,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ALLOW_PROTOCOL": "file",
    }
