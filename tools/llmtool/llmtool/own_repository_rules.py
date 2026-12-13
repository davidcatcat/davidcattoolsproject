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

from . import task_completion, trust
from .own_repository_trust import load_own_repository_trust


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


__all__ = ['resolve_rules_main']
