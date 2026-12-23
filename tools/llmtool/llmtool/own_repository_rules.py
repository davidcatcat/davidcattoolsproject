"""Resolve the rule-card repository root and main commit for Reviewer and Debug.

When no project is selected (``LLMTOOL_PROJECT`` is unset), this makes the
exact same calls as before: ``task_completion.read_authenticated_main_sha()``
and ``task_completion.ensure_main_commit(repo_root, main_sha)``.

When a project is selected, it always reads llmtool's own trust document via
:func:`llmtool.own_repository_trust.load_own_repository_trust`, verifies that
checkout with :func:`llmtool.trust.verify_repository`, reads ``main`` from
GitHub for llmtool's own repository slug, and ensures the commit is present
in llmtool's own checkout. The selected project's repository and checkout are
never consulted for rules.
"""

from __future__ import annotations

import os

from . import installed_package, skill_manifest, task_completion, trust
from .errors import LLMToolError
from .own_repository_trust import load_own_repository_trust


_PACKAGE_UNREADABLE_CODES = frozenset((
    installed_package.PACKED_FILE_CHANGED,
    installed_package.PACKED_FILE_UNREADABLE,
    installed_package.PACKED_FILE_INVALID,
))


def _read_own_main_sha(slug):
    """Return the commit of main read from GitHub for ``slug``."""
    try:
        response = task_completion._github_get('git/ref/heads/main', _slug=slug)
    except Exception:
        task_completion._stop('MAIN_REF_PIN_INVALID')
    if (type(response) is not dict or response.get('ref') != 'refs/heads/main' or
            type(response.get('object')) is not dict or
            response['object'].get('type') != 'commit' or
            type(response['object'].get('sha')) is not str or
            task_completion._HEX40.fullmatch(response['object']['sha']) is None):
        task_completion._stop('MAIN_REF_PIN_INVALID')
    return response['object']['sha']


def resolve_rules_main(repo_root):
    """Return ``(rules_root, main_sha)`` or ``(None, None)`` when unreadable."""
    if os.environ.get(trust.PROJECT_ENV) is None:
        main_sha = task_completion.read_authenticated_main_sha()
        present = task_completion.ensure_main_commit(repo_root, main_sha)
        if present is not True:
            return None, None
        return repo_root, main_sha
    own_trust = load_own_repository_trust()
    trust.verify_repository(own_trust)
    own_root = own_trust.canonical_root
    own_slug = own_trust.repository['slug']
    main_sha = _read_own_main_sha(own_slug)
    present = task_completion.ensure_main_commit(own_root, main_sha)
    if present is not True:
        return None, None
    return own_root, main_sha


def resolve_rules_source(repo_root):
    """Return ``('package', package, None)`` or ``('main', rules_root, main_sha)``.

    When no project is selected (``LLMTOOL_PROJECT`` is unset), this always
    uses the main-commit path, in both a source checkout and an installed copy.
    When a project is selected, :func:`llmtool.installed_package.installed_package`
    decides whether to read from the verified installed package or from
    llmtool's own repository checkout.
    """
    if os.environ.get(trust.PROJECT_ENV) is not None:
        package = installed_package.installed_package()
        if package is not None:
            return 'package', package, None
    rules_root, main_sha = resolve_rules_main(repo_root)
    if rules_root is None or main_sha is None:
        return None, None, None
    return 'main', rules_root, main_sha


def build_packaged_role_cards(package, kind):
    """Build role cards for ``kind`` ('review' or 'debug') from ``package``."""
    last_code = None

    def read_file(path, max_bytes):
        nonlocal last_code
        try:
            return installed_package.read_packed_file(package, path, max_bytes)
        except LLMToolError as exc:
            last_code = getattr(exc, 'completion_code', None)
            raise

    identity = {
        'name': package.name,
        'version': package.version,
        'manifest_sha256': package.manifest_digest,
    }
    try:
        return skill_manifest.build_packaged_cards(kind, kind, identity, read_file)
    except skill_manifest.SkillManifestError:
        if last_code == installed_package.PACKED_FILE_TOO_LARGE:
            raise skill_manifest.SkillManifestError(
                skill_manifest.SKILL_MANIFEST_TOO_LARGE
            ) from None
        if last_code in _PACKAGE_UNREADABLE_CODES:
            raise skill_manifest.SkillManifestError(
                skill_manifest.SKILL_MANIFEST_COMMIT_INVALID
            ) from None
        raise


__all__ = ['build_packaged_role_cards', 'resolve_rules_main', 'resolve_rules_source']
