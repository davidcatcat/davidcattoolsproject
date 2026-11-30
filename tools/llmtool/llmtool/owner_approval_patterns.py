"""Owner-approval comment URL patterns for one selected project (#2793).

Pure and fail closed: no file, Git, gh or network access. The patterns are
built as ``_retain_release_re`` in ``scripts/d6_worktree_lifecycle.py`` builds
its pattern, following section 3 of the A13.1 worktree environment design. An
unconfigured or malformed value is refused with ``TRUST_SCHEMA_INVALID``, and a
refusal never carries the offending value.
"""

import re
from typing import NamedTuple, Pattern


_REFUSAL_CODE = "TRUST_SCHEMA_INVALID"
# One owner and one repository name; "." and ".." are refused separately.
_SLUG_RE = re.compile(r"[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+")
# The same bounds the lifecycle trust loader puts on retain_release_issues.
_MAX_ISSUES = 8
_MAX_ISSUE_NUMBER = 10 ** 9


class OwnerApprovalPatternError(Exception):
    """Stable, sanitized refusal; carries only the refusal code."""

    def __init__(self):
        super().__init__(_REFUSAL_CODE)
        self.code = _REFUSAL_CODE


class OwnerApprovalPatterns(NamedTuple):
    """Compiled approval URL patterns; callers must use ``fullmatch``."""

    retain_release: Pattern[str]
    discard: Pattern[str]


def _valid_slug(slug):
    return (type(slug) is str and _SLUG_RE.fullmatch(slug) is not None and
            slug.split("/", 1)[1] not in (".", ".."))


def _valid_issues(issues):
    return (type(issues) in (list, tuple) and
            1 <= len(issues) <= _MAX_ISSUES and
            all(type(item) is int and 1 <= item <= _MAX_ISSUE_NUMBER
                for item in issues) and
            len(issues) == len(set(issues)))


def build_owner_approval_patterns(slug, retain_release_issues):
    """Return the retain-release and discard patterns for the selected project.

    ``retain_release`` accepts a comment URL on one of the configured Issues of
    ``slug``; ``discard`` accepts a comment URL on any Issue of ``slug``. Both
    values must be configured, otherwise neither pattern is returned.
    """
    if not _valid_slug(slug) or not _valid_issues(retain_release_issues):
        raise OwnerApprovalPatternError()
    prefix = r"https://github\.com/" + re.escape(slug) + r"/issues/"
    suffix = r"#issuecomment-[0-9]+\Z"
    issues = "(?:" + "|".join(str(issue) for issue in retain_release_issues) + ")"
    return OwnerApprovalPatterns(
        retain_release=re.compile(prefix + issues + suffix),
        discard=re.compile(prefix + r"[0-9]+" + suffix),
    )
