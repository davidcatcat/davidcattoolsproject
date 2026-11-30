"""Caller deny list validation for the A13.1 project OAuth design.

Before OAuth permissions are evaluated, the deny list supplied by the
caller must be an iterable of strings; :func:`validate_caller_deny_list`
checks exactly that contract and nothing else.  Role mapping and header
parsing are out of scope (later children of tracking #2793).

The deny list is passed in as an argument: this module makes no HTTP, git,
gh, or network calls and performs no filesystem access.  The function is
pure and is not yet wired into any caller.
"""

__all__ = (
    "GITHUB_PERMISSIONS_UNVERIFIABLE",
    "ProjectOAuthPermissionsError",
    "validate_caller_deny_list",
)

GITHUB_PERMISSIONS_UNVERIFIABLE = "GITHUB_PERMISSIONS_UNVERIFIABLE"


class ProjectOAuthPermissionsError(Exception):
    """The caller-supplied deny list cannot be verified."""

    code = GITHUB_PERMISSIONS_UNVERIFIABLE


def validate_caller_deny_list(deny_list):
    """Validate the caller-supplied ``deny_list`` before evaluation.

    The deny list must be an iterable of strings whose entries are
    hashable, so that it can be materialised into a set for scope
    comparison.  The iterable is consumed exactly once, so a one-shot
    iterable such as a generator is checked in full.

    Anything else refuses: a deny list that is not an iterable (a plain
    string, whose characters would each be read as a scope name, is
    refused as well), an entry that is not a string, an entry that is
    not hashable, or an iterable that raises TypeError while being
    consumed raises :class:`ProjectOAuthPermissionsError` carrying the
    refusal code GITHUB_PERMISSIONS_UNVERIFIABLE.  The refusal message
    is a fixed string and never contains the offending value.

    A deny list that satisfies the contract is returned unchanged.
    """
    if isinstance(deny_list, str) or not hasattr(deny_list, "__iter__"):
        raise ProjectOAuthPermissionsError(ProjectOAuthPermissionsError.code)
    try:
        for entry in deny_list:
            if not isinstance(entry, str):
                raise ProjectOAuthPermissionsError(
                    ProjectOAuthPermissionsError.code
                )
            try:
                hash(entry)
            except TypeError:
                raise ProjectOAuthPermissionsError(
                    ProjectOAuthPermissionsError.code
                ) from None
    except TypeError:
        # A broken iterator is not a valid iterable of strings either,
        # and its internal error message must not leak into the refusal.
        raise ProjectOAuthPermissionsError(
            ProjectOAuthPermissionsError.code
        ) from None
    return deny_list
