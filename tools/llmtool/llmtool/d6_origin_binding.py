"""Pure D6 worktree origin binding check with site-specific refusal codes.

A D6 caller supplies the fetch and push URLs reported by Git, the selected
project context, and the calling site. The URLs are checked by
:func:`llmtool.origin_url_check.verify_origin_urls` against the selected
project's ``allowed_origins``. A refusal carries the design note's code for
that site: ``D6_SOURCE_BINDING_MISMATCH`` for registered-worktree validation
and ``D6_ORIGIN_INVALID`` for lifecycle mutations. An unknown site or a
missing project selection is refused before any URL is checked.

This module runs no Git and reads no filesystem or network. See
``docs/design/a13-1-worktree-environment-design.md`` sections 2.2 and 3.
"""

from __future__ import annotations

from llmtool.origin_url_check import verify_origin_urls
from llmtool.project_context import ProjectContext
from llmtool.trust import TrustError

D6_SOURCE_BINDING_MISMATCH = "D6_SOURCE_BINDING_MISMATCH"
D6_ORIGIN_INVALID = "D6_ORIGIN_INVALID"
D6_ORIGIN_BINDING_INVALID = "D6_ORIGIN_BINDING_INVALID"

REGISTERED_WORKTREE_SITE = "registered_worktree"
CREATE_SITE = "create"
REBIND_SITE = "rebind"
RETIRE_SITE = "retire"
RELEASE_SITE = "release"

_SITE_CODES = {
    REGISTERED_WORKTREE_SITE: D6_SOURCE_BINDING_MISMATCH,
    CREATE_SITE: D6_ORIGIN_INVALID,
    REBIND_SITE: D6_ORIGIN_INVALID,
    RETIRE_SITE: D6_ORIGIN_INVALID,
    RELEASE_SITE: D6_ORIGIN_INVALID,
}


class D6OriginBindingError(ValueError):
    """Sanitized D6 origin refusal; ``code`` is the only detail."""

    def __init__(self, code=D6_ORIGIN_BINDING_INVALID):
        self.code = code
        super().__init__(code)


def verify_origin_binding(site, project, fetch_urls, push_urls):
    """Refuse unless the selected project allows every origin URL.

    ``site`` names the caller, so the refusal code is chosen by the calling
    site. ``project`` must be a validated selected
    :class:`~llmtool.project_context.ProjectContext`. ``fetch_urls`` and
    ``push_urls`` are the caller-supplied values reported by
    ``git remote get-url --all origin`` and
    ``git remote get-url --push --all origin``.

    Raises :class:`D6OriginBindingError` with ``D6_ORIGIN_BINDING_INVALID``
    for an unknown site or a missing project selection. Raises it with the
    site's design code when the origin check refuses a URL, including
    malformed URL lists. Returns ``True`` when every URL is allowed.
    """
    code = _SITE_CODES.get(site) if type(site) is str else None
    if code is None or not isinstance(project, ProjectContext):
        raise D6OriginBindingError()
    try:
        return verify_origin_urls(fetch_urls, push_urls, project.allowed_origins)
    except TrustError:
        raise D6OriginBindingError(code) from None


__all__ = [
    "CREATE_SITE",
    "D6_ORIGIN_BINDING_INVALID",
    "D6_ORIGIN_INVALID",
    "D6_SOURCE_BINDING_MISMATCH",
    "D6OriginBindingError",
    "REGISTERED_WORKTREE_SITE",
    "REBIND_SITE",
    "RELEASE_SITE",
    "RETIRE_SITE",
    "verify_origin_binding",
]
