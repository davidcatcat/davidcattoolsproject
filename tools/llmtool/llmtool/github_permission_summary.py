"""Join GitHub permission probe results into one fail-closed verdict.

The A13.1 design fail-closed rule (section 3) requires that pull request,
issue, checks and Actions permissions, the Owner effective merge permission
on the target branch, branch-protection bypass authority, and absence of
cross-repository write access are inspectable.  This module joins the
results of those probes: it makes no file, git, gh or network calls and
reads no state from the environment.

Tracking #2793.
"""

from collections.abc import Mapping

from .project_github_permissions import (
    AI_PERMISSION_EXCESSIVE,
    AI_PERMISSION_MISSING,
    GITHUB_PERMISSIONS_UNVERIFIABLE,
    OWNER_PERMISSION_MISSING,
    PASS,
)

__all__ = (
    "PROBE_PULL_REQUESTS",
    "PROBE_ISSUES",
    "PROBE_CHECKS",
    "PROBE_ACTIONS",
    "PROBE_OWNER_MERGE",
    "PROBE_BYPASS_AUTHORITY",
    "PROBE_CROSS_REPO_WRITE_ABSENCE",
    "REQUIRED_PROBES",
    "PERMISSION_REFUSAL_CODES",
    "summarize_github_permissions",
)

PROBE_PULL_REQUESTS = "pull_requests"
PROBE_ISSUES = "issues"
PROBE_CHECKS = "checks"
PROBE_ACTIONS = "actions"
PROBE_OWNER_MERGE = "owner_merge_permission"
PROBE_BYPASS_AUTHORITY = "branch_protection_bypass"
PROBE_CROSS_REPO_WRITE_ABSENCE = "cross_repository_write_absence"

# Fixed inspection order, also the order in which the first failing probe
# is reported.
REQUIRED_PROBES = (
    PROBE_PULL_REQUESTS,
    PROBE_ISSUES,
    PROBE_CHECKS,
    PROBE_ACTIONS,
    PROBE_OWNER_MERGE,
    PROBE_BYPASS_AUTHORITY,
    PROBE_CROSS_REPO_WRITE_ABSENCE,
)

# The existing refusal codes a probe may report, re-used from
# ``project_github_permissions`` rather than copied.
PERMISSION_REFUSAL_CODES = frozenset(
    (
        AI_PERMISSION_MISSING,
        AI_PERMISSION_EXCESSIVE,
        OWNER_PERMISSION_MISSING,
        GITHUB_PERMISSIONS_UNVERIFIABLE,
    )
)


def summarize_github_permissions(results):
    """Return one verdict for the required permission probes.

    ``results`` is a mapping from probe name to probe result.  A probe name
    is one of the ``PROBE_*`` constants; a probe result is :data:`PASS` or
    one of :data:`PERMISSION_REFUSAL_CODES`, all re-used from
    :mod:`llmtool.project_github_permissions`.

    Returns :data:`PASS` only when every name in :data:`REQUIRED_PROBES` is
    present exactly once with the value :data:`PASS`.

    Returns :data:`GITHUB_PERMISSIONS_UNVERIFIABLE` when ``results`` is not
    a mapping, when a required probe is missing, when an extra probe name
    is present, when a probe name is not the exact :class:`str` constant,
    when reading a probe fails, or when a result is ``None`` or not one of
    the accepted values.  A non-string name that spoofs a required name
    through ``__hash__`` or ``__eq__`` is refused before any name
    comparison.

    Otherwise returns the result of the first failing probe, inspected in
    the fixed order of :data:`REQUIRED_PROBES`: pull requests, issues,
    checks, Actions, Owner merge permission, branch-protection bypass
    authority, then cross-repository write absence.

    A refusal never includes the offending value.

    Each required probe is read exactly once.  Validation and the verdict
    are selected from those captured values, so a mapping that changes
    between reads cannot validate one value and return another.
    """
    if not isinstance(results, Mapping):
        return GITHUB_PERMISSIONS_UNVERIFIABLE

    try:
        result_names = list(results.keys())
    except Exception:
        return GITHUB_PERMISSIONS_UNVERIFIABLE

    # Require exact built-in ``str`` names before any comparison: a
    # non-string key could spoof a required name through ``__hash__`` and
    # ``__eq__`` while the real name is absent.
    if any(type(name) is not str for name in result_names):
        return GITHUB_PERMISSIONS_UNVERIFIABLE
    if len(result_names) != len(REQUIRED_PROBES):
        return GITHUB_PERMISSIONS_UNVERIFIABLE
    if set(result_names) != set(REQUIRED_PROBES):
        return GITHUB_PERMISSIONS_UNVERIFIABLE

    accepted_values = PERMISSION_REFUSAL_CODES | {PASS}
    captured = []
    for probe in REQUIRED_PROBES:
        try:
            captured.append(results[probe])
        except Exception:
            return GITHUB_PERMISSIONS_UNVERIFIABLE

    for value in captured:
        # Require an exact built-in ``str`` and a known code before any
        # equality check: a subclass or other object overriding ``__eq__``
        # (or ``__hash__``) must not be able to compare equal to
        # :data:`PASS`.
        if type(value) is not str or value not in accepted_values:
            return GITHUB_PERMISSIONS_UNVERIFIABLE

    for value in captured:
        if value != PASS:
            return value
    return PASS
