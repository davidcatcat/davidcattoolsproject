"""Suggest a repository slug from a GitHub origin URL (issue 2793).

The setup wizard can offer a slug guess to the user. This module only
computes that guess: ``slug_from_origin`` is a pure function with no I/O
and it registers nothing, so no caller needs to be updated to use it.

An accepted origin is exactly one of two forms, with nothing else in the
string:

- ``git@github.com:`` followed by the slug, followed by ``.git``
- ``https://github.com/`` followed by the slug, followed by ``.git``

The slug is ``owner/name`` and is validated by the same rule trust.py
uses for a repository slug: owner is 1 to 39 characters that start with
a letter or digit and may then contain letters, digits and hyphen, and
name is 1 to 100 characters of letters, digits, dot, underscore and
hyphen, never a single or double dot. For an accepted origin, rebuilding
the same form from the returned slug gives back exactly the input.

Every other origin is refused by raising ``OriginSlugError`` carrying the
fixed code ``OriginSlugError.CODE``. The code is constant: it never
contains or echoes the input, and no failure path reads or reports part
of the origin.
"""

from .trust import _SLUG as _TRUST_SLUG


class OriginSlugError(ValueError):
    """Fixed rejection for an origin this module will not suggest a slug for.

    The exception carries only the constant ``CODE``; the origin itself is
    never stored, formatted or displayed.
    """

    CODE = 'ORIGIN_SLUG_REJECTED'

    def __init__(self):
        super().__init__(self.CODE)


_PREFIXES = ('git@github.com:', 'https://github.com/')
_DOT_NAMES = ('.', '..')


def slug_from_origin(origin):
    """Return the ``owner/name`` slug of a GitHub origin URL.

    Accepts exactly ``git@github.com:{owner}/{name}.git`` and
    ``https://github.com/{owner}/{name}.git`` whose ``owner/name`` the
    trust.py repository slug rule accepts. Returns the slug string.
    Raises ``OriginSlugError`` with its fixed ``CODE`` for anything
    else, including non-string input; the code never shows the input.
    Pure function: no I/O.
    """
    if isinstance(origin, str):
        for prefix in _PREFIXES:
            if origin.startswith(prefix) and origin.endswith('.git'):
                slug = origin[len(prefix):-len('.git')]
                if (_TRUST_SLUG.fullmatch(slug) is not None and
                        slug.split('/', 1)[1] not in _DOT_NAMES):
                    return slug
    raise OriginSlugError()
