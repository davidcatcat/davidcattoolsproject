"""Parse the output of ``git config --list -z`` (issue #2787 G1).

Issue #2787 G1 refuses a repository, before ``git worktree add`` or
any checkout, when it has a partial-clone or promisor configuration,
any ``filter.*`` driver or ``filter=`` attributes.  The repository
support check (``repo_support``) consumes the repository
configuration as a list of ``(key, value)`` string pairs; this module
produces that list from the raw text Git prints for
``git config --list -z``.

Input text (plain data)::

    The ``str`` holding what Git printed: one entry per NUL
    character (``'\\0'``), the last entry terminated by a NUL.  Each
    entry is the configuration key, then a newline and the value; an
    entry is the key alone when Git prints no value.  A value may
    itself contain newlines.

Result of ``parse_config_list(text)``: a list of two-tuples
``(key, value)`` -- one per entry, in input order, both parts
strings; a key with no value gives the empty string.  Empty text
gives an empty list.

``None`` is returned -- and never an exception raised -- when the
input is not a ``str``, when an entry has an empty key, or when the
last entry is not terminated by a NUL character.

This module is pure: it performs no Git, process, file, network or
environment access, never raises, and imports nothing from the
other TreeGuard modules.
"""

__all__ = ['parse_config_list']

_NUL = '\0'
_NEWLINE = '\n'


def parse_config_list(text):
    """Parse ``git config --list -z`` text into ``(key, value)`` pairs.

    Returns the list of ``(key, value)`` string pairs, one per entry,
    in input order; a key with no value gives the empty string; empty
    text gives an empty list.  Returns ``None`` -- and never raises --
    when ``text`` is not a ``str``, when an entry has an empty key,
    or when the last entry is not terminated by a NUL character.
    """
    try:
        if not isinstance(text, str):
            return None
        if text == '':
            return []
        if not text.endswith(_NUL):
            return None
        pairs = []
        for entry in text.split(_NUL)[:-1]:
            newline = entry.find(_NEWLINE)
            if newline < 0:
                key, value = entry, ''
            else:
                key, value = entry[:newline], entry[newline + 1:]
            if key == '':
                return None
            pairs.append((key, value))
        return pairs
    except Exception:
        return None
