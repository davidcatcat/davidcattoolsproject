"""Read-only planner for per-user llmtool configuration.

Builds a deterministic, fail-closed plan for exactly two files inside the
resolved per-user configuration directory:

1. ``worker-dispatch.json`` (all-paused policy when absent; kept unchanged
   when already present);
2. ``developer-routes.json`` (created when absent, or merged preserving any
   existing keys not overridden by the input config).

Nothing is written, no lock is taken, no subprocess is started and no network
is used.  Existing files are read through ``project_files_read._read_path`` so
links, wrong permissions, worktree ancestors and concurrent changes fail closed
with the existing ``TRUST_*`` refusal codes.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from . import developer_routes
from . import policy_template
from . import project_files_read
from . import trust
from . import worker_dispatch
from .developer_routes.base import RouteError, ROUTE_LIMIT_KEYS
from .errors import LLMToolError
from .trust import TrustError
from .user_config_paths import (
    CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE,
    XDG_CONFIG_HOME_ENV,
    UserConfigDirError,
    user_config_dir,
)

PLAN_COMMAND = "user-config-plan"
PLAN_FORMAT_VERSION = 1

WORKER_POLICY_FILENAME = "worker-dispatch.json"
DEVELOPER_ROUTES_FILENAME = "developer-routes.json"

STATUS_CREATE = "create"
STATUS_UNCHANGED = "unchanged"
STATUS_UPDATE = "update"

PLAN_CONFIG_INVALID = "PLAN_CONFIG_INVALID"
WORKER_POLICY_INVALID = "WORKER_POLICY_INVALID"
WORKER_REPOSITORY_CONFIG_INVALID = "WORKER_REPOSITORY_CONFIG_INVALID"
ROUTE_CONFIG_INVALID = "ROUTE_CONFIG_INVALID"


@dataclass(frozen=True)
class _InputKeySpec:
    """Declaration of one accepted input key and its expected JSON type."""

    required: bool
    types: tuple[type, ...]
    children: dict[str, _InputKeySpec] | None = None
    element_types: tuple[type, ...] | None = None
    allow_extra_keys: bool = False


_ROUTE_LIMIT_SPECS = {
    key: _InputKeySpec(required=False, types=(int,))
    for key in sorted(ROUTE_LIMIT_KEYS)
}

_STATE_DIRS_SPEC = _InputKeySpec(
    required=True,
    types=(dict,),
    children={
        "policy": _InputKeySpec(required=True, types=(str,)),
    },
)

_ROLE_ENTRY_SPEC = _InputKeySpec(
    required=True,
    types=(dict,),
    children={
        "default_model": _InputKeySpec(required=False, types=(str,)),
        "allowed_models": _InputKeySpec(
            required=False, types=(list,), element_types=(str,)
        ),
        "timeout": _InputKeySpec(required=False, types=(int,)),
    },
)

_CLI_ROUTE_BASE_SPECS = {
    "executable": _InputKeySpec(required=True, types=(str,)),
    "default_model": _InputKeySpec(required=True, types=(str,)),
    "default_effort": _InputKeySpec(required=True, types=(str,)),
    "allowed_models": _InputKeySpec(
        required=False, types=(list,), element_types=(str,)
    ),
    **_ROUTE_LIMIT_SPECS,
}

_INPUT_SCHEMA = {
    "repository": _InputKeySpec(
        required=True,
        types=(dict,),
        children={
            "slug": _InputKeySpec(required=True, types=(str,)),
            "dispatch_issue": _InputKeySpec(required=True, types=(int,)),
            "dispatch_evidence_pr": _InputKeySpec(required=True, types=(int,)),
        },
    ),
    "evidence_ref": _InputKeySpec(required=True, types=(str,)),
    "decided_at": _InputKeySpec(required=False, types=(str,)),
    "developer_routes": _InputKeySpec(
        required=True,
        types=(dict,),
        children={
            "schema_version": _InputKeySpec(required=True, types=(int,)),
            "remote_test_timeout": _InputKeySpec(required=False, types=(int,)),
            "routes": _InputKeySpec(
                required=True,
                types=(dict,),
                children={
                    "agy": _InputKeySpec(
                        required=True,
                        types=(dict,),
                        children={
                            **_CLI_ROUTE_BASE_SPECS,
                            "denied_dirs": _InputKeySpec(
                                required=True, types=(list,), element_types=(str,)
                            ),
                            "state_dirs": _STATE_DIRS_SPEC,
                        },
                    ),
                    "claude": _InputKeySpec(
                        required=False,
                        types=(dict,),
                        children={
                            **_CLI_ROUTE_BASE_SPECS,
                            "denied_dirs": _InputKeySpec(
                                required=True, types=(list,), element_types=(str,)
                            ),
                            "state_dirs": _STATE_DIRS_SPEC,
                        },
                    ),
                    "gw-agent": _InputKeySpec(
                        required=False,
                        types=(dict,),
                        children={
                            "package_path": _InputKeySpec(required=True, types=(str,)),
                            "default_model": _InputKeySpec(required=True, types=(str,)),
                            "allowed_models": _InputKeySpec(
                                required=True, types=(list,), element_types=(str,)
                            ),
                            "default_effort": _InputKeySpec(
                                required=True, types=(str,)
                            ),
                            "profile_name": _InputKeySpec(required=True, types=(str,)),
                            "profile": _InputKeySpec(
                                required=True,
                                types=(dict,),
                                allow_extra_keys=True,
                                children={
                                    "auth_env": _InputKeySpec(
                                        required=True, types=(str, type(None))
                                    ),
                                    "model": _InputKeySpec(required=True, types=(str,)),
                                    "context_cap_tokens": _InputKeySpec(
                                        required=False, types=(int,)
                                    ),
                                    "max_output_tokens": _InputKeySpec(
                                        required=False, types=(int,)
                                    ),
                                },
                            ),
                            "authorization_ref": _InputKeySpec(
                                required=True, types=(str,)
                            ),
                            "allowed_data_classes": _InputKeySpec(
                                required=True, types=(list,), element_types=(str,)
                            ),
                            "budgets": _InputKeySpec(
                                required=True,
                                types=(dict,),
                                children={
                                    "max_turns": _InputKeySpec(
                                        required=True, types=(int,)
                                    ),
                                    "max_wall_seconds": _InputKeySpec(
                                        required=True, types=(int,)
                                    ),
                                    "max_tool_result_bytes": _InputKeySpec(
                                        required=True, types=(int,)
                                    ),
                                    "max_sent_bytes": _InputKeySpec(
                                        required=True, types=(int,)
                                    ),
                                    "max_input_tokens": _InputKeySpec(
                                        required=False, types=(int,)
                                    ),
                                    "max_output_tokens": _InputKeySpec(
                                        required=False, types=(int,)
                                    ),
                                    "max_input_tokens_multiplier": _InputKeySpec(
                                        required=False, types=(int,)
                                    ),
                                    "max_output_tokens_multiplier": _InputKeySpec(
                                        required=False, types=(int,)
                                    ),
                                },
                            ),
                            **_ROUTE_LIMIT_SPECS,
                        },
                    ),
                    "opencode": _InputKeySpec(
                        required=False,
                        types=(dict,),
                        children=dict(_CLI_ROUTE_BASE_SPECS),
                    ),
                },
            ),
            "roles": _InputKeySpec(
                required=False,
                types=(dict,),
                children={
                    role: _ROLE_ENTRY_SPEC
                    for role in sorted(developer_routes.REGISTRY_ROLES)
                },
            ),
        },
    ),
}

_REQUIRED_INPUT_FIELDS = frozenset(
    key for key, spec in _INPUT_SCHEMA.items() if spec.required
)
_OPTIONAL_INPUT_FIELDS = frozenset(
    key for key, spec in _INPUT_SCHEMA.items() if not spec.required
)
_INPUT_FIELDS = frozenset(_INPUT_SCHEMA)

_SAFE_FIELD_PATH_RE = re.compile(r"[A-Za-z0-9_-]{1,64}(?:\.[A-Za-z0-9_-]{1,64})*")
_GW_PROFILE_PREFIX = "routes.gw-agent.profile."
_KNOWN_GW_PROFILE_KEYS = frozenset({
    "auth_env",
    "model",
    "context_cap_tokens",
    "max_output_tokens",
})


class UserConfigPlanError(LLMToolError):
    """Sanitized plan refusal carrying a fixed ``code``."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class PlannedFile:
    """Planned state and digests for one per-user configuration file."""

    name: str
    status: str
    kept: bool
    changed_fields: tuple[str, ...]
    current_bytes: bytes | None
    planned_bytes: bytes
    current_sha256: str | None
    planned_sha256: str


@dataclass(frozen=True)
class UserConfigPlan:
    """Read-only plan for per-user configuration, its digest and rendered text."""

    command: str
    plan_format_version: int
    config_dir: str
    config_dir_env: str
    files: tuple[PlannedFile, ...]
    plan_digest: str
    text: str


def _config_invalid():
    return UserConfigPlanError(PLAN_CONFIG_INVALID)


def _read_config_bytes(path):
    """Return input config bytes, refusing anything but a plain own file."""
    try:
        path = os.fspath(path)
    except (TypeError, ValueError):
        raise _config_invalid() from None
    if type(path) is not str or not path or "\x00" in path:
        raise _config_invalid()
    flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) |
             getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0))
    try:
        fd = os.open(path, flags)
    except (OSError, ValueError):
        raise _config_invalid() from None
    try:
        before = os.fstat(fd)
        if (not stat.S_ISREG(before.st_mode) or before.st_uid != os.geteuid() or
                stat.S_IMODE(before.st_mode) & 0o022 or
                not 1 <= before.st_size <= trust.MAX_TRUST_BYTES):
            raise _config_invalid()
        raw = os.read(fd, trust.MAX_TRUST_BYTES + 1)
        after = os.fstat(fd)
        path_info = os.stat(path, follow_symlinks=False)
    except OSError:
        raise _config_invalid() from None
    finally:
        os.close(fd)
    identity = lambda info: (info.st_dev, info.st_ino, info.st_uid,
                             info.st_mode, info.st_nlink, info.st_size,
                             info.st_mtime_ns, info.st_ctime_ns)
    if (len(raw) != before.st_size or identity(before) != identity(after) or
            identity(before) != identity(path_info)):
        raise _config_invalid()
    return raw


def _parse_strict_json(raw, error_code):
    """Decode strict UTF-8 and strict JSON (no BOM, duplicates or NaN)."""
    if raw.startswith(b"\xef\xbb\xbf"):
        raise UserConfigPlanError(error_code)
    try:
        text = raw.decode("utf-8")
        trust._check_json_nesting(text)
        return json.loads(text, object_pairs_hook=trust._pairs,
                          parse_constant=trust._constant)
    except Exception:
        raise UserConfigPlanError(error_code) from None


def _validate_repository_config(repository):
    if (type(repository) is not dict or
            set(repository) != {"slug", "dispatch_issue", "dispatch_evidence_pr"}):
        raise _config_invalid()
    slug = repository["slug"]
    dispatch_issue = repository["dispatch_issue"]
    evidence_pr = repository["dispatch_evidence_pr"]
    if (type(slug) is not str or not slug or
            type(dispatch_issue) is not int or dispatch_issue < 1 or
            type(evidence_pr) is not int or evidence_pr < 1):
        raise _config_invalid()


def _validate_input_dict(value, schema, *, allow_extra_keys=False):
    """Validate ``value`` against the single ``_INPUT_SCHEMA`` declaration."""
    if type(value) is not dict:
        raise _config_invalid()
    if not allow_extra_keys and not set(value) <= set(schema):
        raise _config_invalid()
    for key, spec in schema.items():
        if key not in value:
            if spec.required:
                raise _config_invalid()
            continue
        child = value[key]
        if type(child) not in spec.types:
            raise _config_invalid()
        if type(child) is dict and spec.children is not None:
            _validate_input_dict(
                child, spec.children, allow_extra_keys=spec.allow_extra_keys
            )
        elif type(child) is list and spec.element_types is not None:
            if any(type(item) not in spec.element_types for item in child):
                raise _config_invalid()


def _parse_input_config(raw):
    """Parse and validate the entire input config at the public entry."""
    if type(raw) is not bytes or not 1 <= len(raw) <= trust.MAX_TRUST_BYTES:
        raise _config_invalid()
    value = _parse_strict_json(raw, PLAN_CONFIG_INVALID)
    _validate_input_dict(value, _INPUT_SCHEMA)

    repository = value["repository"]
    _validate_repository_config(repository)
    try:
        _owner_ref, policy_evidence_ref = (
            worker_dispatch._build_reference_patterns(repository))
    except Exception:
        raise _config_invalid() from None

    evidence_ref = value["evidence_ref"]
    if (type(evidence_ref) is not str or
            policy_evidence_ref.fullmatch(evidence_ref) is None):
        raise _config_invalid()

    if "decided_at" in value:
        decided_at = value["decided_at"]
        if type(decided_at) is not str:
            raise _config_invalid()
        try:
            if date.fromisoformat(decided_at).isoformat() != decided_at:
                raise _config_invalid()
        except Exception:
            raise _config_invalid() from None

    try:
        _validate_route_config(value["developer_routes"])
    except Exception:
        raise _config_invalid() from None
    return value


def _serialize_json(document):
    return (json.dumps(document, indent=2, sort_keys=True, ensure_ascii=True) +
            "\n").encode("utf-8")


def _validate_route_config(value):
    """Validate a developer-routes document using developer_routes rules."""
    if (type(value) is not dict or
            set(value) - {"roles", "remote_test_timeout"} !=
            {"schema_version", "routes"} or
            type(value.get("schema_version")) is not int or
            value["schema_version"] != 1 or
            type(value.get("routes")) is not dict):
        raise RouteError(ROUTE_CONFIG_INVALID)
    if "remote_test_timeout" in value:
        if (type(value["remote_test_timeout"]) is not int or
                not developer_routes._timeout_value_ok(
                    value["remote_test_timeout"],
                    developer_routes._REMOTE_TEST_TIMEOUT_CAP_SECONDS)):
            raise RouteError(ROUTE_CONFIG_INVALID)
    routes = value["routes"]
    if ("agy" not in routes or
            set(routes) - {"agy", "claude", "gw-agent", "opencode"} or
            any(type(routes[name]) is not dict for name in routes)):
        raise RouteError(ROUTE_CONFIG_INVALID)
    for item in routes.values():
        if ("default_timeout" in item and
                type(item["default_timeout"]) is not int):
            raise RouteError(ROUTE_CONFIG_INVALID)
        if "max_timeout" in item and type(item["max_timeout"]) is not int:
            raise RouteError(ROUTE_CONFIG_INVALID)
    if not all(developer_routes._route_timeouts_ok(item)
               for item in routes.values()):
        raise RouteError(ROUTE_CONFIG_INVALID)
    checks = (
        ("max_diff_bytes", developer_routes.max_diff_bytes_ok),
        ("max_task_paths", developer_routes.max_task_paths_ok),
        ("max_prompt_bytes", developer_routes.max_prompt_bytes_ok),
        ("max_source_file_bytes", developer_routes.max_source_file_bytes_ok),
        ("max_source_total_bytes", developer_routes.max_source_total_bytes_ok),
    )
    for key, validator in checks:
        if not all(type(item[key]) is int and validator(item[key])
                   for item in routes.values() if key in item):
            raise RouteError(ROUTE_CONFIG_INVALID)

    agy = routes["agy"]
    expected_agy = {"executable", "default_model", "default_effort",
                    "denied_dirs", "state_dirs"}
    if (set(agy) - ROUTE_LIMIT_KEYS - {"allowed_models"} != expected_agy or
            type(agy["executable"]) is not str or
            agy["executable"] != "agy" or
            not developer_routes._agy_model_ok(agy["default_model"]) or
            type(agy["default_effort"]) is not str or
            agy["default_effort"] not in ("minimal", "low", "medium", "high") or
            type(agy["denied_dirs"]) is not list or
            agy["denied_dirs"] != [".gemini"] or
            type(agy["state_dirs"]) is not dict or
            agy["state_dirs"] != {"policy": "private-temp-only"} or
            not developer_routes._optional_listed_models_ok(
                agy, developer_routes._agy_model_ok)):
        raise RouteError(ROUTE_CONFIG_INVALID)

    if "claude" in routes:
        claude = routes["claude"]
        expected_claude = {"executable", "default_model", "default_effort",
                           "denied_dirs", "state_dirs"}
        if (set(claude) - ROUTE_LIMIT_KEYS - {"allowed_models"} !=
                expected_claude or
                type(claude.get("executable")) is not str or
                claude.get("executable") != "claude" or
                not developer_routes._developer_model_ok(
                    claude.get("default_model")) or
                type(claude.get("default_effort")) is not str or
                claude.get("default_effort") not in
                ("low", "medium", "high", "xhigh", "max") or
                type(claude.get("denied_dirs")) is not list or
                claude["denied_dirs"] != [".claude"] or
                type(claude.get("state_dirs")) is not dict or
                claude.get("state_dirs") != {"policy": "private-temp-only"} or
                not developer_routes._optional_listed_models_ok(
                    claude, developer_routes._developer_model_ok)):
            raise RouteError(ROUTE_CONFIG_INVALID)

    if "gw-agent" in routes:
        gw = routes["gw-agent"]
        expected_gw = {"package_path", "default_model", "allowed_models",
                       "default_effort", "profile_name", "profile",
                       "authorization_ref", "allowed_data_classes", "budgets"}
        if (set(gw) - ROUTE_LIMIT_KEYS != expected_gw or
                type(gw.get("package_path")) is not str or
                not (gw["package_path"].startswith("/") or
                     gw["package_path"].startswith("~/")) or
                not developer_routes._generic_model_ok(
                    gw.get("default_model")) or
                type(gw.get("default_effort")) is not str or
                gw.get("default_effort") not in
                ("minimal", "low", "medium", "high") or
                type(gw.get("profile_name")) is not str or
                not gw["profile_name"] or
                type(gw.get("profile")) is not dict or
                "auth_env" not in gw["profile"] or
                gw["profile"].get("auth_env") not in
                (None, "GW_AGENT_API_KEY") or
                type(gw["profile"].get("model")) is not str or
                gw["profile"].get("model") != gw["default_model"] or
                type(gw.get("allowed_data_classes")) is not list or
                not gw["allowed_data_classes"] or
                any(type(item) is not str or not item
                    for item in gw["allowed_data_classes"]) or
                len(set(gw["allowed_data_classes"])) !=
                len(gw["allowed_data_classes"]) or
                type(gw.get("authorization_ref")) is not str or
                not gw["authorization_ref"].strip() or
                not developer_routes._allowed_models_ok(
                    gw.get("allowed_models"), gw["default_model"],
                    developer_routes._generic_model_ok) or
                type(gw.get("budgets")) is not dict or
                any(type(val) is not int for val in gw["budgets"].values()) or
                not developer_routes._gw_agent_budgets_ok(
                    gw.get("budgets"), gw.get("profile")) or
                gw["profile"].get("model") not in gw["allowed_models"]):
            raise RouteError(ROUTE_CONFIG_INVALID)

    if "opencode" in routes:
        opencode = routes["opencode"]
        if (set(opencode) - ROUTE_LIMIT_KEYS - {"allowed_models"} !=
                {"executable", "default_model", "default_effort"} or
                type(opencode.get("executable")) is not str or
                opencode.get("executable") != "opencode" or
                not developer_routes._opencode_model_ok(
                    opencode.get("default_model")) or
                type(opencode.get("default_effort")) is not str or
                opencode.get("default_effort") not in
                ("low", "medium", "high") or
                not developer_routes._optional_listed_models_ok(
                    opencode, developer_routes._opencode_model_ok)):
            raise RouteError(ROUTE_CONFIG_INVALID)

    if "roles" in value:
        developer_routes._role_models(value["roles"])


def _merge_route_dicts(existing, override):
    """Merge ``override`` into ``existing``, preserving untouched keys."""
    merged = dict(existing)
    for key, value in override.items():
        if (key != "budgets" and
                type(value) is dict and
                type(merged.get(key)) is dict):
            merged[key] = _merge_route_dicts(merged[key], value)
        else:
            merged[key] = value
    return merged


def _json_values_equal(left, right):
    """Compare two JSON-decoded values, distinguishing bool from int/float."""
    if type(left) is not type(right):
        return False
    if type(left) is dict:
        if len(left) != len(right) or set(left) != set(right):
            return False
        return all(_json_values_equal(left[k], right[k]) for k in left)
    if type(left) is list:
        if len(left) != len(right):
            return False
        return all(_json_values_equal(a, b) for a, b in zip(left, right))
    return left == right


def _diff_fields(before, after, prefix=""):
    """Return sorted dotted field paths that differ between two dicts."""
    changed = []
    keys = sorted(set(before) | set(after))
    for key in keys:
        path = f"{prefix}.{key}" if prefix else key
        if key not in before or key not in after:
            changed.append(path)
        elif type(before[key]) is dict and type(after[key]) is dict:
            changed.extend(_diff_fields(before[key], after[key], path))
        elif not _json_values_equal(before[key], after[key]):
            changed.append(path)
    return tuple(changed)


def _read_existing_file(config_dir, filename):
    """Read an existing per-user config file safely, or return None if absent."""
    target = Path(config_dir) / filename
    raw = project_files_read._read_path(target, private_tail=1)
    if raw is None:
        return None
    project_files_read._decode_strict(raw)
    return raw


def _plan_worker_policy(config_dir, input_config):
    repository = input_config["repository"]
    evidence_ref = input_config["evidence_ref"]
    decided_at = input_config.get("decided_at", policy_template._DECIDED_AT)
    try:
        patterns = worker_dispatch._build_reference_patterns(repository)
        template_doc = policy_template.build_all_paused_policy(
            repository, evidence_ref, decided_at=decided_at)
    except Exception:
        raise _config_invalid() from None

    template_bytes = _serialize_json(template_doc)
    try:
        worker_dispatch._parse_policy(template_bytes, patterns)
    except Exception:
        raise _config_invalid() from None

    current_bytes = _read_existing_file(config_dir, WORKER_POLICY_FILENAME)
    if current_bytes is None:
        return PlannedFile(
            name=WORKER_POLICY_FILENAME,
            status=STATUS_CREATE,
            kept=False,
            changed_fields=(),
            current_bytes=None,
            planned_bytes=template_bytes,
            current_sha256=None,
            planned_sha256=hashlib.sha256(template_bytes).hexdigest(),
        )

    # Validate the existing policy file as well (fail closed on malformed).
    try:
        worker_dispatch._parse_policy(current_bytes, patterns)
    except (ValueError, UnicodeError, TypeError, RecursionError):
        raise UserConfigPlanError(WORKER_POLICY_INVALID) from None

    digest = hashlib.sha256(current_bytes).hexdigest()
    return PlannedFile(
        name=WORKER_POLICY_FILENAME,
        status=STATUS_UNCHANGED,
        kept=True,
        changed_fields=(),
        current_bytes=current_bytes,
        planned_bytes=current_bytes,
        current_sha256=digest,
        planned_sha256=digest,
    )


def _plan_developer_routes(config_dir, input_config):
    override = input_config["developer_routes"]
    current_bytes = _read_existing_file(config_dir, DEVELOPER_ROUTES_FILENAME)
    if current_bytes is None:
        _validate_route_config(override)
        planned_bytes = _serialize_json(override)
        return PlannedFile(
            name=DEVELOPER_ROUTES_FILENAME,
            status=STATUS_CREATE,
            kept=False,
            changed_fields=(),
            current_bytes=None,
            planned_bytes=planned_bytes,
            current_sha256=None,
            planned_sha256=hashlib.sha256(planned_bytes).hexdigest(),
        )

    try:
        current_doc = _parse_strict_json(current_bytes, ROUTE_CONFIG_INVALID)
    except UserConfigPlanError:
        raise RouteError(ROUTE_CONFIG_INVALID) from None
    _validate_route_config(current_doc)

    planned_doc = _merge_route_dicts(current_doc, override)
    _validate_route_config(planned_doc)
    changed_fields = _diff_fields(current_doc, planned_doc)
    current_sha256 = hashlib.sha256(current_bytes).hexdigest()
    if not changed_fields:
        return PlannedFile(
            name=DEVELOPER_ROUTES_FILENAME,
            status=STATUS_UNCHANGED,
            kept=True,
            changed_fields=(),
            current_bytes=current_bytes,
            planned_bytes=current_bytes,
            current_sha256=current_sha256,
            planned_sha256=current_sha256,
        )

    planned_bytes = _serialize_json(planned_doc)
    return PlannedFile(
        name=DEVELOPER_ROUTES_FILENAME,
        status=STATUS_UPDATE,
        kept=False,
        changed_fields=changed_fields,
        current_bytes=current_bytes,
        planned_bytes=planned_bytes,
        current_sha256=current_sha256,
        planned_sha256=hashlib.sha256(planned_bytes).hexdigest(),
    )


def _digest(config_raw, config_dir, files):
    payload = {
        "command": PLAN_COMMAND,
        "plan_format_version": PLAN_FORMAT_VERSION,
        "input_config_sha256": hashlib.sha256(config_raw).hexdigest(),
        "config_dir_identity": hashlib.sha256(
            config_dir.encode("utf-8")).hexdigest(),
        "files": [
            {
                "name": item.name,
                "current_sha256": item.current_sha256,
                "planned_sha256": item.planned_sha256,
            }
            for item in files
        ],
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=True,
                         separators=(",", ":")).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


def _format_changed_field(field):
    """Return a safe single-line representation of a changed field path."""
    if field.startswith(_GW_PROFILE_PREFIX):
        key = field[len(_GW_PROFILE_PREFIX):]
        if key in _KNOWN_GW_PROFILE_KEYS:
            return field
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]
        return f"{_GW_PROFILE_PREFIX}<redacted:{digest}>"
    if _SAFE_FIELD_PATH_RE.fullmatch(field):
        return field
    digest = hashlib.sha256(field.encode("utf-8")).hexdigest()[:12]
    return f"<redacted:{digest}>"


def _render_file_line(item):
    if item.status == STATUS_CREATE:
        return f"{item.name}: absent (will be created)"
    if item.status == STATUS_UNCHANGED:
        if item.kept:
            return f"{item.name}: present (kept, unchanged)"
        return f"{item.name}: present (unchanged)"
    fields = ",".join(_format_changed_field(field) for field in item.changed_fields)
    return f"{item.name}: present (will be updated) changed_fields={fields}"


def _render(config_dir_env, files, digest):
    lines = [
        f"{PLAN_COMMAND} v{PLAN_FORMAT_VERSION}",
        f"config_dir_env={config_dir_env}",
        *(_render_file_line(item) for item in files),
        f"plan_digest={digest}",
    ]
    return "\n".join(lines)


_PASSTHROUGH_ERRORS = (
    UserConfigPlanError,
    UserConfigDirError,
    RouteError,
    TrustError,
)

_ALLOWED_REFUSAL_CODES = (
    (UserConfigPlanError, frozenset({
        PLAN_CONFIG_INVALID,
        WORKER_POLICY_INVALID,
        WORKER_REPOSITORY_CONFIG_INVALID,
        ROUTE_CONFIG_INVALID,
        CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE,
    })),
    (UserConfigDirError, frozenset({
        CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE,
    })),
    (RouteError, frozenset({
        ROUTE_CONFIG_INVALID,
    })),
    (TrustError, frozenset({
        "TRUST_HOME_INVALID",
        "TRUST_UNSUPPORTED_PLATFORM",
        "TRUST_ANCESTOR_INVALID",
        "TRUST_DIRECTORY_NOT_PRIVATE",
        "TRUST_INSIDE_WORKTREE",
        "TRUST_FILE_NOT_PRIVATE",
        "TRUST_TOO_LARGE",
        "TRUST_CHANGED_DURING_READ",
        "TRUST_MALFORMED",
    })),
)


def _is_allowed_refusal(exc):
    code = getattr(exc, "code", None)
    if type(code) is not str:
        return False
    return any(
        isinstance(exc, exc_type) and code in allowed_codes
        for exc_type, allowed_codes in _ALLOWED_REFUSAL_CODES
    )


def build_user_config_plan(config_path, *, env=None, home=None):
    """Build a read-only plan for the per-user worker and route config files.

    ``config_path`` is an explicit JSON config file specifying ``repository``,
    ``evidence_ref``, optional ``decided_at`` and ``developer_routes``.
    ``env`` and ``home`` resolve the per-user configuration directory via
    ``user_config_paths.user_config_dir``.  Nothing is written.
    """
    try:
        resolved_env = os.environ if env is None else env
        resolved_home = (resolved_env.get("HOME") or os.path.expanduser("~")
                         if home is None else home)
        resolved_home = project_files_read._home_text(resolved_home)
        config_dir_env = (XDG_CONFIG_HOME_ENV
                          if XDG_CONFIG_HOME_ENV in resolved_env else "HOME")
        config_dir = user_config_dir(resolved_env, resolved_home)
        if (type(config_dir) is not str or not os.path.isabs(config_dir) or
                "\x00" in config_dir):
            raise UserConfigPlanError(CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE)

        config_raw = _read_config_bytes(config_path)
        input_config = _parse_input_config(config_raw)

        policy_plan = _plan_worker_policy(config_dir, input_config)
        routes_plan = _plan_developer_routes(config_dir, input_config)
        files = (policy_plan, routes_plan)

        digest = _digest(config_raw, config_dir, files)
        return UserConfigPlan(
            command=PLAN_COMMAND,
            plan_format_version=PLAN_FORMAT_VERSION,
            config_dir=config_dir,
            config_dir_env=config_dir_env,
            files=files,
            plan_digest=digest,
            text=_render(config_dir_env, files, digest),
        )
    except _PASSTHROUGH_ERRORS as exc:
        try:
            allowed = _is_allowed_refusal(exc)
        except Exception:
            allowed = False
        if allowed:
            raise
        raise _config_invalid() from None
    except Exception:
        raise _config_invalid() from None


__all__ = [
    "DEVELOPER_ROUTES_FILENAME",
    "PLAN_COMMAND",
    "PLAN_CONFIG_INVALID",
    "PLAN_FORMAT_VERSION",
    "PlannedFile",
    "ROUTE_CONFIG_INVALID",
    "STATUS_CREATE",
    "STATUS_UNCHANGED",
    "STATUS_UPDATE",
    "UserConfigPlan",
    "UserConfigPlanError",
    "WORKER_POLICY_FILENAME",
    "WORKER_POLICY_INVALID",
    "WORKER_REPOSITORY_CONFIG_INVALID",
    "build_user_config_plan",
]
