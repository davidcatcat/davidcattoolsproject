"""Pure presence check for the ``X-OAuth-Scopes`` response header.

Scopes can be classified only when the response carries exactly one
``X-OAuth-Scopes`` header; for a token that sends none, the permissions
cannot be inspected, and the design refuses
``GITHUB_PERMISSIONS_UNVERIFIABLE`` and never reports PASS (GitHub target
identity design section 3, tracking #2793). This module performs that
presence check before any parsing, so a token that sends no header is
refused here rather than parsed into an empty scope set. It is a pure
function: it makes no HTTP, git, gh, or network calls and performs no
filesystem access, and a refusal never carries the offending header
value.
"""

from llmtool.github_oauth_scopes import GitHubOAuthScopesError

_HEADER_NAME = "x-oauth-scopes"


def _ascii_lower(name):
    """Return ``name`` with only the ASCII letters A-Z folded to a-z."""
    return "".join(
        chr(ord(char) + 32) if "A" <= char <= "Z" else char for char in name
    )


def extract_oauth_scopes_header(headers):
    """Return the raw value of the single ``X-OAuth-Scopes`` header.

    ``headers`` must be a sequence of (name, value) pairs, each of whose
    two elements is a string. Header names match case-insensitively
    (ASCII), as HTTP header names do. When exactly one X-OAuth-Scopes
    header is present, its raw value is returned unchanged and is not
    parsed here. A missing header, two or more such headers, a pair that
    is not two strings, or headers that are not a sequence refuse with
    the existing error type of the github_oauth_scopes module; an empty
    value is never returned in place of a missing header, and the
    refusal message never shows the offending value.
    """
    if not isinstance(headers, (list, tuple)):
        raise GitHubOAuthScopesError(GitHubOAuthScopesError.code)
    values = []
    for pair in headers:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise GitHubOAuthScopesError(GitHubOAuthScopesError.code)
        name, value = pair
        if not isinstance(name, str) or not isinstance(value, str):
            raise GitHubOAuthScopesError(GitHubOAuthScopesError.code)
        if _ascii_lower(name) == _HEADER_NAME:
            values.append(value)
    if len(values) != 1:
        raise GitHubOAuthScopesError(GitHubOAuthScopesError.code)
    return values[0]
