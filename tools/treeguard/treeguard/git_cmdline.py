"""Git command line builder for TreeGuard (issue #2787 G1 / E3).

TreeGuard runs Git with no shell, in the controlled environment of
``treeguard.git_env`` (issue #2787 G1), through the fixed Git
executable named in issue #2787 E3 (``/usr/bin/git``), and passes the
three per-call config options of issue #2787 G1 to every call, in the
order the issue gives them:

    -c core.hooksPath=/dev/null
    -c core.fsmonitor=false
    -c submodule.recurse=false

``git_cmdline()`` takes the arguments of one call (the subcommand
first, then its arguments, as a list or tuple of strings) and returns
the pair ``(command_line, environment)`` where ``command_line`` is a
tuple holding the fixed Git path, then the three per-call config
options, then the given arguments unchanged and in order, and
``environment`` is the dict from ``git_env.git_env()``.

Any invalid input returns ``None`` instead: input that is not a list
or tuple, an empty sequence, an element that is not a string, an
element containing a NUL character, or a first element that starts with
a dash.  The function never raises and performs no process, file,
network or environment access; the only TreeGuard module it imports is
``git_env``.
"""

from . import git_env

# The fixed Git executable named in issue #2787 E3.
_GIT_PATH = "/usr/bin/git"

# The three per-call config options of issue #2787 G1, in the order
# the issue gives them.
_PER_CALL_CONFIG = (
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "submodule.recurse=false",
)


def git_cmdline(args):
    """Return the ``(command_line, environment)`` pair for one Git call.

    ``args`` must be a non-empty list or tuple of strings: the first
    element is the subcommand and must not start with a dash, and no
    element may contain a NUL character.  Returns ``None`` for input
    that is not a list or tuple, an empty sequence, an element that is
    not a string, an element containing a NUL character, or a first
    element that starts with a dash.  The function never raises and
    performs no process, file, network or environment access.
    """
    try:
        if not isinstance(args, (list, tuple)):
            return None
        if not args:
            return None
        for arg in args:
            if not isinstance(arg, str) or "\x00" in arg:
                return None
        if args[0].startswith("-"):
            return None
        return (_GIT_PATH, *_PER_CALL_CONFIG, *args), git_env.git_env()
    except Exception:
        return None
