"""Repository role permission classifier for the A13.1 GitHub design.

Classifies the ``permissions`` mapping of a GitHub repository metadata
response for a single account (AI or Owner).  The mapping is passed in as
an argument: this module makes no network, git or filesystem calls and
reads no state from the environment.

Out of scope: OAuth scopes, branch protection, rulesets and fine-grained
tokens.  Tracking #2793.
"""

__all__ = (
    "AI_ROLE",
    "OWNER_ROLE",
    "PASS",
    "AI_PERMISSION_MISSING",
    "AI_PERMISSION_EXCESSIVE",
    "OWNER_PERMISSION_MISSING",
    "GITHUB_PERMISSIONS_UNVERIFIABLE",
    "classify_repository_permissions",
)

AI_ROLE = "ai"
OWNER_ROLE = "owner"

PASS = "pass"
AI_PERMISSION_MISSING = "AI_PERMISSION_MISSING"
AI_PERMISSION_EXCESSIVE = "AI_PERMISSION_EXCESSIVE"
OWNER_PERMISSION_MISSING = "OWNER_PERMISSION_MISSING"
GITHUB_PERMISSIONS_UNVERIFIABLE = "GITHUB_PERMISSIONS_UNVERIFIABLE"


def _unclassifiable_flags(mapping, flags):
    """Return ``True`` when any required flag is missing or not boolean."""
    for flag in flags:
        if flag not in mapping:
            return True
        if not isinstance(mapping[flag], bool):
            return True
    return False


def classify_repository_permissions(permissions, role):
    """Classify a repository ``permissions`` mapping for ``role``.

    ``permissions`` is the mapping from a repository metadata response,
    already fetched by the caller.  ``role`` is :data:`AI_ROLE` or
    :data:`OWNER_ROLE`.

    Returns :data:`PASS` or exactly one fixed refusal code:

    * AI passes only when ``pull`` and ``push`` are true and ``admin`` is
      false; ``push`` false gives ``AI_PERMISSION_MISSING`` and ``admin``
      true gives ``AI_PERMISSION_EXCESSIVE`` (an ``admin`` of true is
      reported before a missing ``pull`` or ``push``).
    * Owner passes only when ``admin`` and ``push`` are true; otherwise
      ``OWNER_PERMISSION_MISSING``.
    * The classifier fails closed: a missing mapping, a missing flag or a
      non-boolean flag gives ``GITHUB_PERMISSIONS_UNVERIFIABLE`` and never
      passes.
    """
    if role not in (AI_ROLE, OWNER_ROLE):
        return GITHUB_PERMISSIONS_UNVERIFIABLE
    if not isinstance(permissions, dict):
        return GITHUB_PERMISSIONS_UNVERIFIABLE

    if role == AI_ROLE:
        if _unclassifiable_flags(permissions, ("pull", "push", "admin")):
            return GITHUB_PERMISSIONS_UNVERIFIABLE
        if permissions["admin"]:
            return AI_PERMISSION_EXCESSIVE
        if not permissions["push"] or not permissions["pull"]:
            return AI_PERMISSION_MISSING
        return PASS
    if _unclassifiable_flags(permissions, ("admin", "push")):
        return GITHUB_PERMISSIONS_UNVERIFIABLE
    if not permissions["admin"] or not permissions["push"]:
        return OWNER_PERMISSION_MISSING
    return PASS
