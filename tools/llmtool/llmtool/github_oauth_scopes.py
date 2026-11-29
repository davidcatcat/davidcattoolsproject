"""Pure parsing of the classic OAuth ``X-OAuth-Scopes`` response header.

The module offers two pure operations: :func:`parse_oauth_scopes` parses a
raw header value into the set of scope names, and :func:`denied_scopes`
returns the names of a parsed set that are on a deny list passed in by the
caller. The value and the deny list are passed in as arguments: this module
makes no HTTP, git, gh, or network calls and performs no filesystem access,
and it defines no deny list of its own. Fine-grained tokens and account
policy are out of scope (tracking #2793).
"""


class GitHubOAuthScopesError(Exception):
    """A raw X-OAuth-Scopes value cannot be verified."""

    code = "GITHUB_PERMISSIONS_UNVERIFIABLE"


def _is_control_character(char):
    """Return True for a C0, DEL, or C1 control character."""
    code_point = ord(char)
    return code_point < 0x20 or code_point == 0x7F or 0x80 <= code_point <= 0x9F


def _is_invalid_scope_name(name):
    """Return True when a trimmed name holds whitespace or a control character."""
    for char in name:
        if char.isspace() or _is_control_character(char):
            return True
    return False


def parse_oauth_scopes(raw_value):
    """Return the set of scope names held by the raw X-OAuth-Scopes value.

    Names are separated by commas with optional spaces; only space
    characters (U+0020) around the commas are removed, an empty value
    means no scopes, and duplicates collapse into one. A value that is not
    a string, or a scope name that is empty after trimming or that contains
    whitespace or control characters, refuses
    GITHUB_PERMISSIONS_UNVERIFIABLE and never returns a partial result.
    """
    if not isinstance(raw_value, str):
        raise GitHubOAuthScopesError(GitHubOAuthScopesError.code)
    if raw_value == "":
        return set()
    scopes = set()
    for raw_name in raw_value.split(","):
        name = raw_name.strip(" ")
        if name == "" or _is_invalid_scope_name(name):
            raise GitHubOAuthScopesError(GitHubOAuthScopesError.code)
        scopes.add(name)
    return scopes


def denied_scopes(scopes, deny_list):
    """Return the names in the parsed ``scopes`` set that are on ``deny_list``.

    The deny list is always supplied by the caller; this module defines no
    deny list of its own. It is materialised once, so a one-shot iterable
    such as a generator is consumed exactly once and a later scope name can
    never see an empty deny list.
    """
    denied = set(deny_list)
    return {name for name in scopes if name in denied}
