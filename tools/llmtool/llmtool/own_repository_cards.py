"""Resolve llmtool's own repository root and main commit for Developer cards.

When no project is selected (``LLMTOOL_PROJECT`` is unset), every function
delegates to the exact same calls as before without reading trust.json.

When a project is selected, it reads llmtool's own trust document via
:func:`llmtool.own_repository_trust.load_own_repository_trust`, verifies that
checkout with :func:`llmtool.trust.verify_repository`, and reads ``main`` from
GitHub for llmtool's own repository slug through
:func:`llmtool.own_repository_rules._read_own_main_sha`. The selected project's
repository and checkout are never consulted for Developer cards or receipts.
"""

from __future__ import annotations

import os

from . import own_repository_rules, task_completion, trust
from .own_repository_trust import load_own_repository_trust


def _verified_own_trust():
    own_trust = load_own_repository_trust()
    trust.verify_repository(own_trust)
    return own_trust


def resolve_card_root(repo_root):
    """Return the checkout root from which Developer cards must be read."""
    if os.environ.get(trust.PROJECT_ENV) is None:
        return repo_root
    return _verified_own_trust().canonical_root


def read_card_main_sha():
    """Return the authenticated commit of llmtool's own main branch."""
    if os.environ.get(trust.PROJECT_ENV) is None:
        return task_completion.read_authenticated_main_sha()
    own_trust = _verified_own_trust()
    return own_repository_rules._read_own_main_sha(own_trust.repository['slug'])


__all__ = ['read_card_main_sha', 'resolve_card_root']
