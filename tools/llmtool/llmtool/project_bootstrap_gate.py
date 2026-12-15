"""Fail-closed gate for ENV-2 bootstrap of registered external projects.

Design: ``docs/design/a13-1-worktree-environment-design.md`` section 2.3,
the fail-closed rule that applies until external-project bootstrap is
implemented. A refused request must not fall back to
``tools/llmtool/Makefile``, skip validation or report PASS.

The gate is a pure decision over caller-supplied inputs. It performs no file,
Git, ``gh`` or network access and does not run the legacy entry gate; the
caller passes that gate's result.

Wired (#2793): ``d6_worktree_lifecycle.py`` calls this gate when an
environment step is requested with ``--project``, so the request refuses
before any bootstrap source is read.

Not yet wired: ``d6_worktree_env.py`` does not call this module. That script
is itself a bootstrap source, verified against committed content before
bootstrap runs (design sections 2.1 and 2.3), and this module is not in the
verified source set. Wiring it in is therefore left to a separate change to
the bootstrap sources.

Still open: the legacy project identity (design section 3 and open question 1
in section 4) is not decided, so no ``ProjectContext`` can be recognised as
the legacy self-development project. The gate refuses every ``ProjectContext``
until that is decided.
"""

from __future__ import annotations

from .project_context import ProjectContext

ENV_BOOTSTRAP_EXTERNAL_UNSUPPORTED = "ENV_BOOTSTRAP_EXTERNAL_UNSUPPORTED"
D6_PROJECT_CONTEXT_INVALID = "D6_PROJECT_CONTEXT_INVALID"


class ProjectBootstrapGateError(Exception):
    """Sanitized bootstrap refusal; ``code`` is the only detail."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def project_bootstrap_allowed(
    *,
    legacy_entry: bool,
    project_context: ProjectContext | None,
) -> bool:
    """Return ``True`` when an ENV-2 bootstrap request may proceed.

    ``legacy_entry`` is ``True`` only when the request comes from the legacy
    self-development entry and ``legacy_entry_gate`` has allowed it. Any other
    value, including a truthy non-boolean, is not a legacy entry.
    ``project_context`` is the selected project, or ``None`` when no
    registered project is selected.

    Raises:
        ProjectBootstrapGateError: ``ENV_BOOTSTRAP_EXTERNAL_UNSUPPORTED`` for
            any ``ProjectContext``, with or without the legacy flag, or
            ``D6_PROJECT_CONTEXT_INVALID`` when there is neither a legacy
            entry nor a selected project, or when the selection is neither a
            ``ProjectContext`` nor ``None``.
    """
    if project_context is not None:
        if isinstance(project_context, ProjectContext):
            raise ProjectBootstrapGateError(ENV_BOOTSTRAP_EXTERNAL_UNSUPPORTED)
        raise ProjectBootstrapGateError(D6_PROJECT_CONTEXT_INVALID)
    if legacy_entry is not True:
        raise ProjectBootstrapGateError(D6_PROJECT_CONTEXT_INVALID)
    return True
