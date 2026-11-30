"""Pure review origin checks; no file, Git, gh or network access.

The caller supplies the observed origin URLs and the selected project's
allowed origins. Each check reuses ``origin_url_check.verify_origin_urls``
and only translates its ``TRUST_REPOSITORY_INVALID`` refusal into the
review-specific code. The offending value is never included in a refusal.
"""

from __future__ import annotations

from .errors import LLMToolError
from .origin_url_check import verify_origin_urls
from .trust import TrustError

_REPOSITORY_REFUSAL = "REVIEW_REPOSITORY_INVALID"
_REGISTRATION_REFUSAL = "REVIEW_REGISTRATION_INVALID"


def reject(code):
    """Raise a sanitized refusal that never includes caller-supplied values."""
    raise LLMToolError(code)


def _verify(fetch_urls, push_urls, allowed_origins, refusal):
    try:
        return verify_origin_urls(fetch_urls, push_urls, allowed_origins)
    except TrustError:
        reject(refusal)


def verify_review_repository_origin(fetch_urls, push_urls, allowed_origins):
    """Refuse a review worktree origin outside the project's allowed origins.

    ``fetch_urls`` and ``push_urls`` are the exact URL lists reported for the
    worktree origin, and ``allowed_origins`` is the selected project's exact
    allowed set. Raises ``REVIEW_REPOSITORY_INVALID`` for any malformed input
    or any URL outside ``allowed_origins``. Returns ``True`` when every URL is
    allowed. The check performs no I/O and never includes a URL in a refusal.
    """
    return _verify(fetch_urls, push_urls, allowed_origins, _REPOSITORY_REFUSAL)


def verify_registered_agent_origin(origin, allowed_origins):
    """Refuse a registered agent origin outside the project's allowed origins.

    ``origin`` is the single configured agent origin and ``allowed_origins`` is
    the selected project's exact allowed set. Raises
    ``REVIEW_REGISTRATION_INVALID`` for a malformed input or an origin outside
    ``allowed_origins``. Returns ``True`` when the origin is allowed. The check
    performs no I/O and never includes the origin in a refusal.
    """
    return _verify((origin,), (origin,), allowed_origins, _REGISTRATION_REFUSAL)
