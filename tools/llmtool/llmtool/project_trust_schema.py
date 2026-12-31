"""Strict shape validator for project-scoped trust objects (A13.1 section 4.2).

Validates an already-parsed project trust mapping without performing file I/O
for loading, git ref-format subprocess checks, live GitHub identity checks,
digest/registry binding, or policy evaluation.
"""

from __future__ import annotations

import os
import pwd
import re
import sys

from llmtool import trust
from llmtool.project_checks import ProjectChecksError, validate_project_checks

_TOP_LEVEL_KEYS = frozenset({
    "schema_version",
    "project_id",
    "repository_identity",
    "root_identity",
    "canonical_root",
    "workspace_root",
    "tasks_root",
    "repository",
    "target_branch",
    "github_identity",
    "permissions",
    "ci_trust",
    "checks",
    "tools",
})
_DECLARED_KEYS = _TOP_LEVEL_KEYS | {"data_class", "allowed_providers"}
# Optional with or without the declaration above: the files and folders of the
# project whose change needs a security review.
SECURITY_FILES = "security_files"
_DATA_CLASSES = frozenset({"PUBLIC", "INTERNAL", "RESTRICTED", "LOCAL_ONLY"})
# Project code routes named by worker_dispatch.worker_key_for, excluding
# the retired direct gateway route. Reviewer identities are not provider names.
PROJECT_PROVIDERS = frozenset({"claude", "codex", "opencode", "agy", "gw-agent"})
_REPOSITORY_IDENTITY_KEYS = frozenset({"host", "repository_id"})
_ROOT_IDENTITY_KEYS = frozenset({"canonical_root", "git_dir"})
_DEVICE_INODE_KEYS = frozenset({"device", "inode"})
_REPOSITORY_BASE_KEYS = frozenset({"slug", "allowed_origins"})
_REPOSITORY_WITH_REFS_KEYS = frozenset({"slug", "allowed_origins", "approval_refs"})
_GITHUB_IDENTITY_KEYS = frozenset({"login", "user_id"})
_PERMISSION_KEYS = frozenset({
    "worktree_write",
    "branch_push",
    "pull_request_write",
    "issue_write",
    "merge",
})

_TARGET_BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}\Z")
_GITHUB_LOGIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}\Z")

_PLACEHOLDER_APPROVAL_REFS = {
    "reviewer_host_policy_issue": 1,
    "worker_dispatch_issue": 1,
    "worker_dispatch_evidence_pr": 1,
    "retain_release_issues": [1],
}
_PLACEHOLDER_CI_TRUST = {
    "mode": "github-hosted",
    "github_actions_app_id": 15368,
    "workflows": [
        {
            "path": ".github/workflows/placeholder.yml",
            "name": "Placeholder",
            "runner_names": None,
            "runner_labels": ["ubuntu-latest"],
            "code_check": "code",
            "docs_check": "docs",
        }
    ],
    "not_run_checks": [],
}


def _refused(field):
    """Fixed refusal reason that names only a field, never its value."""
    return "the value of field " + field + " was refused"


def _schema_invalid(reason):
    error = trust.TrustError("TRUST_SCHEMA_INVALID")
    error.reason = reason
    raise error


def _exact(obj, keys, reason):
    try:
        trust._exact(obj, keys)
    except trust.TrustError as error:
        if getattr(error, "code", None) == "TRUST_SCHEMA_INVALID":
            error.reason = reason
        raise


def _require_int(value, *, minimum, field):
    if type(value) is not int or value < minimum:
        _schema_invalid(_refused(field))


def _validate_project_id(project_id):
    # project_id is syntax-checked only for type and length here; the strict
    # project key rule (section 2.1) arrives separately.
    if type(project_id) is not str or not 1 <= len(project_id) <= 64:
        _schema_invalid(_refused("project_id"))


def _validate_repository_identity(repo_identity):
    _exact(repo_identity, _REPOSITORY_IDENTITY_KEYS,
           _refused("repository_identity"))
    if type(repo_identity["host"]) is not str or repo_identity["host"] != "github.com":
        _schema_invalid(_refused("repository_identity"))
    _require_int(repo_identity["repository_id"], minimum=1,
                 field="repository_identity")


def _validate_root_identity(root_identity):
    _exact(root_identity, _ROOT_IDENTITY_KEYS, _refused("root_identity"))
    for key in ("canonical_root", "git_dir"):
        entry = root_identity[key]
        _exact(entry, _DEVICE_INODE_KEYS, _refused("root_identity"))
        _require_int(entry["device"], minimum=0, field="root_identity")
        _require_int(entry["inode"], minimum=0, field="root_identity")


def _validate_github_identity(github_identity):
    _exact(github_identity, _GITHUB_IDENTITY_KEYS, _refused("github_identity"))
    login = github_identity["login"]
    if type(login) is not str or _GITHUB_LOGIN.fullmatch(login) is None:
        _schema_invalid(_refused("github_identity"))
    _require_int(github_identity["user_id"], minimum=1,
                 field="github_identity")


def _validate_permissions(permissions):
    _exact(permissions, _PERMISSION_KEYS, _refused("permissions"))
    for key in _PERMISSION_KEYS:
        if type(permissions[key]) is not bool:
            _schema_invalid(_refused("permissions"))


def _validate_declaration(value):
    data_class = value["data_class"]
    providers = value["allowed_providers"]
    if type(data_class) is not str or data_class not in _DATA_CLASSES:
        _schema_invalid(_refused("data_class"))
    if type(providers) is not list or not providers:
        _schema_invalid(_refused("allowed_providers"))
    seen = set()
    for provider in providers:
        if type(provider) is not str or provider not in PROJECT_PROVIDERS or provider in seen:
            _schema_invalid(_refused("allowed_providers"))
        seen.add(provider)


def _validate_security_files(entries):
    """Refuse anything but a list of paths inside the project, each named once.

    A folder ends with one slash. A path with an empty or ``.`` part is refused
    too: GitHub never reports such a path, so the entry would protect nothing.
    """
    if type(entries) is not list:
        _schema_invalid(_refused(SECURITY_FILES))
    seen = set()
    for entry in entries:
        if type(entry) is not str or "\\" in entry or entry in seen:
            _schema_invalid(_refused(SECURITY_FILES))
        # An empty text and a path from the root leave an empty part here.
        if any(part in ("", ".", "..")
               for part in entry.removesuffix("/").split("/")):
            _schema_invalid(_refused(SECURITY_FILES))
        seen.add(entry)


def validate_optional_fields(value):
    """Check the key set of a settings mapping and its optional fields."""
    keys = _DECLARED_KEYS if "data_class" in value else _TOP_LEVEL_KEYS
    if SECURITY_FILES in value:
        keys = keys | {SECURITY_FILES}
    _exact(value, keys, "the fields of the project settings were refused")
    if "data_class" in value:
        _validate_declaration(value)
    if SECURITY_FILES in value:
        _validate_security_files(value[SECURITY_FILES])


def _project_ci_trust_for_legacy(ci_trust):
    """Return a ci_trust view that llmtool's own both-kinds rule accepts.

    A project needs at least one check name across its workflows, while the
    rule for llmtool's own settings requires both a code and a docs name. When
    a project names only one kind, fill the missing kind in this temporary view
    only; the caller's document and every value it stores stay as written.
    A workflow path a project repeats is given a fresh valid path in this view
    only, while the first entry keeps its text so its form is still judged.
    """
    if ci_trust is None:
        return _PLACEHOLDER_CI_TRUST
    if type(ci_trust) is not dict:
        return ci_trust
    workflows = ci_trust.get("workflows")
    if type(workflows) is not list or not workflows:
        return ci_trust
    workflow_keys = {
        "path", "name", "runner_names", "runner_labels", "code_check", "docs_check",
    }
    names = set()
    has_code = has_docs = False
    for workflow in workflows:
        if type(workflow) is not dict or set(workflow) != workflow_keys:
            return ci_trust
        for field in ("code_check", "docs_check"):
            check = workflow[field]
            if check is None:
                continue
            if type(check) is not str:
                return ci_trust
            names.add(check)
            if field == "code_check":
                has_code = True
            else:
                has_docs = True
    if not has_code and not has_docs:
        return ci_trust

    used_paths = {
        workflow["path"] for workflow in workflows
        if type(workflow["path"]) is str
    }
    seen_paths = set()
    filler_path = ".github/workflows/llmtool-legacy-workflow.yml"
    missing_field = None
    if not (has_code and has_docs):
        missing_field = "docs_check" if has_code else "code_check"
    filler = "llmtool-legacy-check"
    while filler in names:
        filler += "-x"
    filled_workflows = []
    filled = False
    for workflow in workflows:
        path = workflow["path"]
        changed = False
        if type(path) is str:
            if path in seen_paths:
                while filler_path in used_paths:
                    filler_path = filler_path[:-4] + "-x.yml"
                path = filler_path
                used_paths.add(path)
                changed = True
            else:
                seen_paths.add(path)
        if changed:
            workflow = {**workflow, "path": path}
        if (missing_field is not None and not filled
                and workflow[missing_field] is None):
            workflow = {**workflow, missing_field: filler}
            filled = True
        filled_workflows.append(workflow)
    return {**ci_trust, "workflows": filled_workflows}


def _build_legacy_view(value):
    repository = value["repository"]
    if type(repository) is not dict or set(repository) not in (
        _REPOSITORY_BASE_KEYS,
        _REPOSITORY_WITH_REFS_KEYS,
    ):
        _schema_invalid(_refused("repository"))
    if "approval_refs" in repository:
        repo_for_legacy = repository
    else:
        repo_for_legacy = {**repository, "approval_refs": _PLACEHOLDER_APPROVAL_REFS}

    ci_trust = value["ci_trust"]
    ci_for_legacy = _project_ci_trust_for_legacy(ci_trust)

    return {
        "schema_version": 1,
        "canonical_root": value["canonical_root"],
        "workspace_root": value["workspace_root"],
        "tasks_root": value["tasks_root"],
        "repository": repo_for_legacy,
        "ci_trust": ci_for_legacy,
        "tools": value["tools"],
    }


def _validate_checks(checks, ci_trust):
    # The list validator owns the fixed refusal codes; surface the same code
    # as a TrustError so every project trust refusal has one exception type.
    try:
        validate_project_checks(checks, ci_trust)
    except ProjectChecksError as error:
        if error.code == "TRUST_SCHEMA_INVALID":
            _schema_invalid(_refused("checks"))
        trust._fail(error.code)


def _resolve_uid_and_home(uid, home):
    if os.name != "posix" or sys.platform.startswith("win"):
        trust._fail("TRUST_UNSUPPORTED_PLATFORM")
    if uid is None:
        if not hasattr(os, "geteuid"):
            trust._fail("TRUST_UNSUPPORTED_PLATFORM")
        uid = os.geteuid()
    if home is None:
        try:
            home = pwd.getpwuid(uid).pw_dir
        except (KeyError, OSError):
            trust._fail("TRUST_HOME_INVALID")
    if not trust._absolute_normalized(home) or os.path.realpath(home) != home:
        trust._fail("TRUST_HOME_INVALID")
    return uid, home


def validate_project_trust(value, *, uid=None, home=None):
    """Validate in place without adding defaults to undeclared records."""
    if type(value) is not dict:
        _schema_invalid("the fields of the project settings were refused")
    validate_optional_fields(value)
    if type(value["schema_version"]) is not int or value["schema_version"] != 1:
        trust._fail("TRUST_SCHEMA_VERSION_UNSUPPORTED")

    _validate_project_id(value["project_id"])
    _validate_repository_identity(value["repository_identity"])
    _validate_root_identity(value["root_identity"])

    target_branch = value["target_branch"]
    if type(target_branch) is not str or _TARGET_BRANCH.fullmatch(target_branch) is None:
        _schema_invalid(_refused("target_branch"))

    _validate_github_identity(value["github_identity"])
    _validate_permissions(value["permissions"])

    legacy_view = _build_legacy_view(value)
    try:
        trust._validate_schema(legacy_view)
    except trust.TrustError as error:
        if getattr(error, "code", None) == "TRUST_SCHEMA_INVALID":
            error.reason = (
                "the value of one of the fields canonical_root, "
                "workspace_root, tasks_root, repository, ci_trust or tools "
                "was refused")
        raise
    _validate_checks(value["checks"], value["ci_trust"])

    resolved_uid, resolved_home = _resolve_uid_and_home(uid, home)
    trust._validate_roots(legacy_view, resolved_uid, resolved_home)
    trust._validate_tools(value["tools"], resolved_uid)
