"""Fail-closed lookup of a project target branch SHA from remote head text.

The caller runs ``git ls-remote --heads`` (or an equivalent probe) and passes
the raw text in. This module only parses that text: it performs no file, Git,
``gh`` or network access, mutates no caller state, and never falls back to
``main``.

Design: ``docs/design/a13-1-github-target-identity-design.md`` section 1
item 3.
"""

from .project_github_identity import _valid_target_branch, _INVALID_REF_CHARS

PROJECT_TARGET_BRANCH_INVALID = "PROJECT_TARGET_BRANCH_INVALID"

_OPERATION_CODES = {
    "publish": "PUBLISH_TARGET_BRANCH_UNAVAILABLE",
    "train": "TRAIN_TARGET_BRANCH_UNAVAILABLE",
}
_REF_PREFIX = "refs/heads/"
_SHA_CHARS = frozenset("0123456789abcdef")
_SHA_LENGTH = 40


class ProjectTargetBranchRemoteError(Exception):
    """The configured target branch has no single usable remote head."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _valid_sha(value):
    return (len(value) == _SHA_LENGTH
            and all(character in _SHA_CHARS for character in value))


def _valid_head_ref(ref):
    """Validate a complete ``refs/heads/`` value under Git full-ref rules.

    Unlike ``_valid_target_branch``, this validates remote ref syntax rather
    than configured-target policy, so a component may begin with a dash and a
    bare ``@`` suffix is allowed.
    """
    if not isinstance(ref, str) or not ref.startswith(_REF_PREFIX):
        return False
    name = ref[len(_REF_PREFIX):]
    if not name or name.endswith("/") or name.endswith(".") or "//" in ref:
        return False
    if ".." in name or "@{" in name:
        return False
    for character in name:
        if character in _INVALID_REF_CHARS:
            return False
        if (character.isspace() or ord(character) < 0x20
                or ord(character) == 0x7F):
            return False
    for component in name.split("/"):
        if (not component or component.startswith(".")
                or component.endswith(".lock")):
            return False
    return True


def resolve_target_branch_sha(target_branch, listing, operation):
    """Return the one 40-hex SHA for ``target_branch`` or refuse.

    ``operation`` is ``"publish"`` or ``"train"`` and selects the refusal
    code. An absent target ref, a duplicate ref, a malformed line or a
    SHA that is not 40 lowercase hex all refuse with that operation code. An
    unknown operation or an invalid branch name refuses with
    ``PROJECT_TARGET_BRANCH_INVALID``. Only an exact ``refs/heads/`` match
    counts, so a prefix or suffix branch never matches and ``main`` is never
    assumed.
    """
    if not isinstance(operation, str) or operation not in _OPERATION_CODES:
        raise ProjectTargetBranchRemoteError(PROJECT_TARGET_BRANCH_INVALID)
    if not _valid_target_branch(target_branch):
        raise ProjectTargetBranchRemoteError(PROJECT_TARGET_BRANCH_INVALID)
    unavailable = _OPERATION_CODES[operation]
    if not isinstance(listing, str):
        raise ProjectTargetBranchRemoteError(unavailable)

    expected_ref = _REF_PREFIX + target_branch
    seen_refs = set()
    matched_sha = None
    if listing.endswith("\n"):
        listing = listing[:-1]
    for line in listing.split("\n"):
        fields = line.split("\t")
        if len(fields) != 2:
            raise ProjectTargetBranchRemoteError(unavailable)
        sha, ref = fields
        if not _valid_sha(sha):
            raise ProjectTargetBranchRemoteError(unavailable)
        if not ref.startswith(_REF_PREFIX):
            raise ProjectTargetBranchRemoteError(unavailable)
        if any(character.isspace() or ord(character) < 0x20
               or ord(character) == 0x7F for character in ref):
            raise ProjectTargetBranchRemoteError(unavailable)
        if not _valid_head_ref(ref):
            raise ProjectTargetBranchRemoteError(unavailable)
        if ref in seen_refs:
            raise ProjectTargetBranchRemoteError(unavailable)
        seen_refs.add(ref)
        if ref == expected_ref:
            matched_sha = sha
    if matched_sha is None:
        raise ProjectTargetBranchRemoteError(unavailable)
    return matched_sha
