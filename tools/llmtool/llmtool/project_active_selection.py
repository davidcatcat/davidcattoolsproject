"""Resolve an explicit process selection against the owner's registry."""

from dataclasses import dataclass
from typing import Optional

from . import project_files_read, trust
from .project_key import ProjectKeyError, check_key
from .project_selection import check_project_selection
from .project_trust_schema import validate_project_trust
from .task_project_creation_binding import build_task_project_creation_binding


@dataclass(frozen=True)
class ProjectTrustConfig(trust.TrustConfig):
    project_id: str
    checks: tuple
    # Both None for a project that declared neither; the schema refuses one
    # without the other.
    data_class: Optional[str]
    allowed_providers: Optional[tuple]
    # Files and folders whose change needs a security review; empty when the
    # settings do not have the field.
    security_files: tuple = ()


def load_selected(key, home, uid):
    try:
        check_key(key)
        registry = project_files_read.read_registry(home)
        projects = registry.document["projects"] if registry else {}
        digests = {name: entry["trust_sha256"] for name, entry in projects.items()}
        if key not in digests:
            check_project_selection(key, digests, b"", None)
        source = project_files_read.read_project_trust(home, key)
    except ProjectKeyError as exc:
        raise trust.TrustError(exc.code) from None
    if source is None:
        raise trust.TrustError("TRUST_MISSING")
    # Reject stale bytes before interpreting their contents.
    if source.sha256 != digests[key]:
        check_project_selection(key, digests, source.raw, None)
    value = trust._parse_document(source.raw)
    project_id = value.get("project_id") if type(value) is dict else None
    check_project_selection(key, digests, source.raw, project_id)
    validate_project_trust(value, uid=uid, home=home)
    if not trust._origins_consistent(value):
        raise trust.TrustError("TRUST_SCHEMA_INVALID")
    binding = build_task_project_creation_binding(key, digests, source.raw, value)
    return ProjectTrustConfig(
        value["schema_version"], value["canonical_root"], value["workspace_root"],
        value["tasks_root"], trust._readonly(value["repository"]),
        trust._readonly(value["ci_trust"]), trust._readonly(value["tools"]),
        binding.trust_sha256, binding.trust_binding_sha256, binding.project_id,
        trust._readonly(value["checks"]),
        data_class=value.get("data_class"),
        allowed_providers=trust._readonly(value.get("allowed_providers")),
        security_files=trust._readonly(value.get("security_files", [])))
