"""Per-scan reuse of complete pinned test module search results.

During one PM-needed scan, a full (root, base, head, test profile) key can be
asked for more than once; within that scan the answer cannot differ because
both revisions are full commit IDs.  This module keeps only complete answers
and drops them when the scan ends (normally or by an error).  Outside a scan
extent, every caller searches directly.
"""

import contextlib
import contextvars

_ACTIVE_SCAN = contextvars.ContextVar('pinned_scan_once_active', default=None)


@contextlib.contextmanager
def scan():
    """Mark the extent of one scan; nothing kept survives its exit."""
    if _ACTIVE_SCAN.get() is not None:
        yield
        return
    token = _ACTIVE_SCAN.set({})
    try:
        yield
    finally:
        _ACTIVE_SCAN.reset(token)


def pinned_modules(root, base, head, profile, search):
    """Return ``search()``, reusing a complete answer within an active scan.

    Only a ``(modules, None)`` pair where ``modules is not None`` is kept for
    the active scan under ``(root, base, head, profile)``.  An incomplete or
    unknown answer is never kept, and nothing is kept outside ``scan()``.
    """
    cache = _ACTIVE_SCAN.get()
    if cache is None:
        return search()
    key = (root, base, head, profile)
    try:
        cached = cache.get(key)
    except TypeError:
        return search()
    if cached is not None:
        return cached
    result = search()
    if (isinstance(result, tuple) and len(result) == 2 and
            result[0] is not None and result[1] is None):
        stored = (tuple(result[0]), None)
        cache[key] = stored
        return stored
    return result
