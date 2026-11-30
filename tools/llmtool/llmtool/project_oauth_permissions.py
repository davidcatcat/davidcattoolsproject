"""Pure classic OAuth scope classification for the A13.1 GitHub design.

Classifies the raw ``X-OAuth-Scopes`` response header value of one
account (AI or Owner) against a deny list supplied by the caller: a
denied scope refuses ``AI_PERMISSION_EXCESSIVE`` for the AI role and
``OWNER_PERMISSION_EXCESSIVE`` for the Owner role. The header value and
the deny list are passed in as arguments: this module makes no network,
git, gh or filesystem calls and reads no state from the environment,
and it defines no deny list of its own.

The scope parsing and the deny-list intersection reuse
:mod:`llmtool.github_oauth_scopes`, and the role and result constants
reuse :mod:`llmtool.project_github_permissions`; nothing is copied.
``OWNER_PERMISSION_EXCESSIVE`` is the one result constant that the
permissions module does not define (its classifier has no excessive
refusal for the Owner role), so this module defines it.

Fails closed: a header that cannot be parsed, a role outside the two
known roles, or a deny list that is not an iterable of hashable strings
yields ``GITHUB_PERMISSIONS_UNVERIFIABLE`` and never passes; a deny list
the reused intersection cannot turn into a set is refused the same way
rather than allowed through. A refusal is a fixed code and never
carries the offending header value or scope name. Tracking #2793.
"""

from llmtool.github_oauth_scopes import (
    GitHubOAuthScopesError,
    denied_scopes,
    parse_oauth_scopes,
)
from llmtool.project_github_permissions import (
    AI_PERMISSION_EXCESSIVE,
    AI_ROLE,
    GITHUB_PERMISSIONS_UNVERIFIABLE,
    OWNER_ROLE,
    PASS,
)

__all__ = (
    "OWNER_PERMISSION_EXCESSIVE",
    "classify_oauth_scopes",
)

OWNER_PERMISSION_EXCESSIVE = "OWNER_PERMISSION_EXCESSIVE"


def _materialize_deny_list(deny_list):
    """Return the caller's ``deny_list`` as a list of strings, or ``None``.

    The deny list must be an iterable of hashable scope-name strings.
    A raw string (or bytes) is a programming error and is refused, as
    is any non-iterable, any iterable holding a non-string entry, and
    any entry that cannot be hashed (for example a ``str`` subclass
    with ``__hash__`` set to ``None``), because the reused
    :func:`denied_scopes` builds a set from the entries. A one-shot
    iterable such as a generator is consumed exactly once; the returned
    list is what :func:`denied_scopes` sees, so a later scope name can
    never see an empty deny list.
    """
    if isinstance(deny_list, (str, bytes, bytearray)):
        return None
    try:
        iterator = iter(deny_list)
    except TypeError:
        return None
    materialized = []
    for name in iterator:
        if not isinstance(name, str):
            return None
        try:
            hash(name)
        except TypeError:
            return None
        materialized.append(name)
    return materialized


def classify_oauth_scopes(raw_scopes, role, deny_list):
    """Classify a raw ``X-OAuth-Scopes`` value for ``role``.

    ``raw_scopes`` is the raw header value, ``role`` is
    :data:`AI_ROLE` or :data:`OWNER_ROLE`, and ``deny_list`` is the
    caller's iterable of scope names that the role must not hold; this
    module defines no deny list of its own.

    Returns :data:`PASS` when no parsed scope is on the deny list;
    returns :data:`AI_PERMISSION_EXCESSIVE` for the AI role or
    :data:`OWNER_PERMISSION_EXCESSIVE` for the Owner role when a parsed
    scope is on the deny list. Fails closed: a header that cannot be
    parsed, a role outside the two known roles, a deny list that is not
    an iterable of hashable strings, or a deny list the reused
    intersection cannot turn into a set, all return
    :data:`GITHUB_PERMISSIONS_UNVERIFIABLE` and never ``PASS``. Every
    refusal is a fixed code; the offending header value or scope name
    is never included in the result.
    """
    if role not in (AI_ROLE, OWNER_ROLE):
        return GITHUB_PERMISSIONS_UNVERIFIABLE
    try:
        scopes = parse_oauth_scopes(raw_scopes)
    except GitHubOAuthScopesError:
        return GITHUB_PERMISSIONS_UNVERIFIABLE
    materialized = _materialize_deny_list(deny_list)
    if materialized is None:
        return GITHUB_PERMISSIONS_UNVERIFIABLE
    try:
        denied = denied_scopes(scopes, materialized)
    except TypeError:
        # A deny-list entry that survived the hashability check still
        # failed to hash when the reused intersection built its set;
        # refuse it fail-closed instead of letting the error propagate
        # or the check slip through as PASS.
        return GITHUB_PERMISSIONS_UNVERIFIABLE
    if denied:
        if role == AI_ROLE:
            return AI_PERMISSION_EXCESSIVE
        return OWNER_PERMISSION_EXCESSIVE
    return PASS
