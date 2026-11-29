"""Refuse an origin whose fetch or push URLs are not all allowed.

Both URL lists are the values reported by ``git remote get-url --all
origin`` and ``git remote get-url --push --all origin``. Every input is
passed as an argument: this module runs no Git and reads no filesystem or
network. The exact membership test matches ``verify_repository`` in
``trust.py``: no normalisation, URL parsing or case folding.
"""

from __future__ import annotations

from llmtool.trust import TrustError

_REFUSAL_CODE = "TRUST_REPOSITORY_INVALID"


def _strings(value):
    """Return ``value`` as a tuple of exact strings, or None if malformed."""
    if type(value) not in (list, tuple):
        return None
    if any(type(item) is not str for item in value):
        return None
    return tuple(value)


def verify_origin_urls(fetch_urls, push_urls, allowed_origins):
    """Refuse unless every fetch and push URL is exactly allowed.

    Raises ``TrustError`` with code ``TRUST_REPOSITORY_INVALID`` for an
    empty fetch list, a non-string entry, a non-list input or any URL that
    is not in ``allowed_origins``. An empty push list is refused too: git
    documents ``get-url --push`` as querying push URLs and documents no
    fallback where an empty result means the fetch URLs.

    Returns ``True`` when every supplied URL is allowed.
    """
    fetch = _strings(fetch_urls)
    push = _strings(push_urls)
    allowed = _strings(allowed_origins)
    if fetch is None or push is None or allowed is None:
        raise TrustError(_REFUSAL_CODE)
    if not fetch or not push:
        raise TrustError(_REFUSAL_CODE)
    for url in fetch + push:
        if url not in allowed:
            raise TrustError(_REFUSAL_CODE)
    return True
