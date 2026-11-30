"""Suggest a repository slug from a GitHub origin URL (issue 2793).

The setup wizard can offer a slug guess to the user. This module only
computes that guess: ``slug_from_origin`` is a pure function with no I/O
and it registers nothing, so no caller needs to be updated to use it.

An accepted origin is exactly one of two forms, with nothing else in the
string:

- ``git@github.com:`` followed by the slug, followed by ``.git``
- ``https://github.com/`` followed by the slug, followed by ``.git``

The slug is ``owner/name`` where owner is 1 to 39 characters of letters,
digits and hyphen, and name is 1 to 100 characters of letters, digits,
dot, underscore and hyphen, never a single or double dot. For an accepted
origin, rebuilding the same form from the returned slug gives back
exactly the input.

Every other origin is refused by raising ``OriginSlugError`` carrying the
fixed code ``OriginSlugError.CODE``. The code is constant: it never
contains or echoes the input, and no failure path reads or reports part
of the origin.
"""

import re


class OriginSlugError(ValueError):
    """Fixed rejection for an origin this module will not suggest a slug for.

    The exception carries only the constant ``CODE``; the origin itself is
    never stored, formatted or displayed.
    """

    CODE = 'ORIGIN_SLUG_REJECTED'

    def __init__(self):
        super().__init__(self.CODE)


# Owner: 1 to 39 letters, digits, hyphen, then exactly one slash. Name:
# 1 to 100 letters, digits, dot, underscore, hyphen. The match is
# anchored at both ends, so extra path parts, a query string or any
# trailing content fails it, and the owner/name groups fix the slug
# exactly.
_SLUG_RE = re.compile(
    r'(?P<owner>[A-Za-z0-9-]{1,39})/'
    r'(?P<name>[A-Za-z0-9._-]{1,100})\.git')
_PREFIXES = ('git@github.com:', 'https://github.com/')
_DOT_NAMES = ('.', '..')


def slug_from_origin(origin):
    """Return the ``owner/name`` slug of a GitHub origin URL.

    Accepts exactly ``git@github.com:{owner}/{name}.git`` and
    ``https://github.com/{owner}/{name}.git`` with ``owner`` and
    ``name`` within the documented limits. Returns the slug string.
    Raises ``OriginSlugError`` with its fixed ``CODE`` for anything
    else, including non-string input; the code never shows the input.
    Pure function: no I/O.
    """
    if isinstance(origin, str):
        for prefix in _PREFIXES:
            if origin.startswith(prefix):
                match = _SLUG_RE.fullmatch(origin[len(prefix):])
                if match is not None and match.group('name') not in _DOT_NAMES:
                    return match.group('owner') + '/' + match.group('name')
    raise OriginSlugError()
