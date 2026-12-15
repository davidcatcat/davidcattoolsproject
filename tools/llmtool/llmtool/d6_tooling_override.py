"""Fail-closed gate for task-approved tooling overrides and script sources.

Design: ``docs/design/a13-1-worktree-environment-design.md`` section 2.1,
the proposed restriction on ``_approved_task_source`` and
``env2_approved_tooling_sha`` in ``_bootstrap`` and
``_run_approved_lifecycle``.

The gate is a pure decision over caller-supplied inputs. It performs no file,
Git, ``gh`` or network access.

Partly wired (#2793): ``d6_worktree_lifecycle.py`` calls this gate when the
approved lifecycle is requested with ``--project``, so a project worktree
never runs a script from the task object store. ``_bootstrap`` and
``_run_approved_lifecycle`` themselves do not call it.

Still open: the legacy project identity (design section 3 and open question 1
in section 4) is not decided, so no ``ProjectContext`` is ever treated as the
legacy self-development project.
"""

from __future__ import annotations

from .project_context import ProjectContext

ENV_BOOTSTRAP_SOURCE_UNTRUSTED = "ENV_BOOTSTRAP_SOURCE_UNTRUSTED"
D6_PROJECT_CONTEXT_INVALID = "D6_PROJECT_CONTEXT_INVALID"


class D6ToolingOverrideError(Exception):
    """Sanitized tooling-override refusal; ``code`` is the only detail."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def d6_tooling_override_allowed(
    *,
    legacy_entry: bool,
    project_context: ProjectContext | None,
    approved_tooling_override: bool,
    task_object_store_script: bool,
) -> bool:
    """Return ``True`` when the tooling override and script source are allowed.

    ``legacy_entry`` is ``True`` only for the legacy self-development entry.
    Any other value, including a truthy non-boolean, is not a legacy entry.
    ``project_context`` is the selected project, or ``None`` when no
    registered project is selected.
    ``approved_tooling_override`` indicates whether an approved task tooling
    override (such as ``env2_approved_tooling_sha``) is set.
    ``task_object_store_script`` indicates whether a lifecycle or environment
    script would be taken from the task Git object store rather than the
    verified llmtool tooling trust domain.

    Raises:
        D6ToolingOverrideError: ``D6_PROJECT_CONTEXT_INVALID`` when neither a
            legacy entry nor a selected project is given, or when the
            selection is neither a ``ProjectContext`` nor ``None``;
            ``ENV_BOOTSTRAP_SOURCE_UNTRUSTED`` when a ``ProjectContext`` is
            selected and either an override is set, a script would come from
            the task object store, or either flag is not a boolean ``False``
            (or on the legacy entry when either flag is not a boolean).
    """
    if project_context is not None:
        if not isinstance(project_context, ProjectContext):
            raise D6ToolingOverrideError(D6_PROJECT_CONTEXT_INVALID)
        if approved_tooling_override is not False or task_object_store_script is not False:
            raise D6ToolingOverrideError(ENV_BOOTSTRAP_SOURCE_UNTRUSTED)
        return True
    if legacy_entry is not True:
        raise D6ToolingOverrideError(D6_PROJECT_CONTEXT_INVALID)
    if type(approved_tooling_override) is not bool or type(task_object_store_script) is not bool:
        raise D6ToolingOverrideError(ENV_BOOTSTRAP_SOURCE_UNTRUSTED)
    return True
