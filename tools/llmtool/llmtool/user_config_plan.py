"""Read-only plan for per-user llmtool configuration files (Issue #3094).

Builds a deterministic, fail-closed plan covering exactly:
1. ``worker-dispatch.json`` (all workers paused when absent; kept unchanged when present)
2. ``developer-routes.json`` (created when absent; merged preserving untouched keys when present)

No files are written, no locks are taken, no subprocesses are started and no
network is used.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
import copy
from dataclasses import dataclass
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlsplit

from . import developer_routes, policy_template, project_files_read, trust, worker_dispatch
from .developer_routes.base import (
    HARD_MAX_BYTE_BOUND,
    HARD_MAX_TASK_PATHS,
    HARD_TIMEOUT_CAP_SECONDS,
    MIN_MAX_DIFF_BYTES,
    ROUTE_LIMIT_KEYS,
    RouteError,
    max_diff_bytes_ok,
    max_prompt_bytes_ok,
    max_source_file_bytes_ok,
    max_source_total_bytes_ok,
    max_task_paths_ok,
    timeout_limits_ok,
)
from .developer_routes.gw_agent import _GATEWAY_DATA_CLASS, _MODEL
from .trust import TrustError
from .user_config_paths import UserConfigDirError, XDG_CONFIG_HOME_ENV, user_config_dir

COMMAND_NAME = "user-config-plan"
PLAN_FORMAT_VERSION = 1
USER_CONFIG_PLAN_INVALID = "USER_CONFIG_PLAN_INVALID"
USER_CONFIG_PLAN_ROUTES_NONCANONICAL = "USER_CONFIG_PLAN_ROUTES_NONCANONICAL"
WORKER_POLICY_INVALID = "WORKER_POLICY_INVALID"

MAX_INPUT_BYTES = 64 * 1024
MAX_INPUT_DEPTH = 16

POLICY_FILENAME = "worker-dispatch.json"
ROUTES_FILENAME = "developer-routes.json"

_SLUG_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
_INT_TYPES = (int,)


class UserConfigPlanError(TrustError):
    """Sanitized refusal raised by the per-user config plan boundary."""


@dataclass(frozen=True)
class PlannedFile:
    """Plan entry for one per-user configuration file."""

    name: str
    status: str
    current_sha256: str | None
    planned_sha256: str
    planned_bytes: bytes
    changed_fields: tuple[str, ...] = ()


@dataclass(frozen=True)
class UserConfigPlan:
    """Complete read-only plan for per-user configuration."""

    command: str
    plan_format_version: int
    config_dir_env: str
    files: tuple[PlannedFile, ...]
    plan_digest: str
    text: str


@dataclass(frozen=True)
class FieldSpec:
    """Closed schema declaration for one input field."""

    types: tuple[type, ...]
    required: bool = True
    fields: Mapping[str, FieldSpec] | None = None
    item_type: type | None = None
    validator: Callable[[Any], bool] | None = None


def _non_empty_str(value: Any) -> bool:
    return type(value) is str and bool(value.strip())


def _slug_ok(value: Any) -> bool:
    return type(value) is str and _SLUG_RE.fullmatch(value) is not None


def _positive_int(value: Any) -> bool:
    return type(value) is int and value >= 1


def _iso_date_ok(value: Any) -> bool:
    if type(value) is not str:
        return False
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _remote_test_timeout_ok(value: Any) -> bool:
    return developer_routes._timeout_value_ok(
        value, developer_routes._REMOTE_TEST_TIMEOUT_CAP_SECONDS
    )


def _role_timeout_ok(value: Any) -> bool:
    return developer_routes._timeout_value_ok(value, HARD_TIMEOUT_CAP_SECONDS)


def _route_limit_fields() -> dict[str, FieldSpec]:
    """Exact per-route limit keys from developer_routes.base.ROUTE_LIMIT_KEYS."""
    specs = {
        "default_timeout": FieldSpec(_INT_TYPES, required=False, validator=_role_timeout_ok),
        "max_timeout": FieldSpec(_INT_TYPES, required=False, validator=_role_timeout_ok),
        "max_diff_bytes": FieldSpec(_INT_TYPES, required=False, validator=max_diff_bytes_ok),
        "max_task_paths": FieldSpec(_INT_TYPES, required=False, validator=max_task_paths_ok),
        "max_prompt_bytes": FieldSpec(_INT_TYPES, required=False, validator=max_prompt_bytes_ok),
        "max_source_file_bytes": FieldSpec(
            _INT_TYPES, required=False, validator=max_source_file_bytes_ok
        ),
        "max_source_total_bytes": FieldSpec(
            _INT_TYPES, required=False, validator=max_source_total_bytes_ok
        ),
    }
    if set(specs) != set(ROUTE_LIMIT_KEYS):
        raise RuntimeError("ROUTE_LIMIT_KEYS mismatch")
    return specs


def _data_classes_list_ok(value: Any) -> bool:
    return (
        type(value) is list
        and bool(value)
        and all(type(item) is str and bool(item) for item in value)
        and len(set(value)) == len(value)
    )


def _base_url_ok(value: Any) -> bool:
    if type(value) is not str or "?" in value or "#" in value:
        return False
    parts = urlsplit(value)
    return (
        parts.scheme in ("http", "https")
        and bool(parts.hostname)
        and parts.username is None
        and parts.password is None
    )


def _gw_model_ok(value: Any) -> bool:
    return type(value) is str and _MODEL.fullmatch(value) is not None


def _gw_profile_fields() -> dict[str, FieldSpec]:
    """Exact keys read from gw-agent profile by developer_routes and gw_agent."""
    return {
        "auth_env": FieldSpec(
            (str, type(None)),
            required=True,
            validator=lambda v: v in (None, "GW_AGENT_API_KEY"),
        ),
        "adapter": FieldSpec(
            (str,), required=True, validator=lambda v: v == "openai-chat-tools"
        ),
        "base_url": FieldSpec((str,), required=True, validator=_base_url_ok),
        "context_cap_tokens": FieldSpec(
            _INT_TYPES, required=True, validator=lambda v: type(v) is int and v >= 256
        ),
        "max_output_tokens": FieldSpec(
            _INT_TYPES, required=True, validator=_positive_int
        ),
        "allowed_data_classes": FieldSpec(
            (list,), required=True, item_type=str, validator=_data_classes_list_ok
        ),
        "model": FieldSpec((str,), required=True, validator=_gw_model_ok),
        "data_class_map": FieldSpec(
            (dict,),
            required=False,
            fields={
                "SYNTHETIC": FieldSpec((str,), required=True, validator=_non_empty_str),
                "PUBLIC_REPO": FieldSpec((str,), required=True, validator=_non_empty_str),
            },
            validator=lambda v: v == _GATEWAY_DATA_CLASS,
        ),
    }


def _gw_budgets_fields() -> dict[str, FieldSpec]:
    return {
        "max_turns": FieldSpec(
            _INT_TYPES, required=True, validator=lambda v: 1 <= v <= 1000
        ),
        "max_wall_seconds": FieldSpec(
            _INT_TYPES, required=True, validator=lambda v: 1 <= v <= 86400
        ),
        "max_tool_result_bytes": FieldSpec(
            _INT_TYPES, required=True, validator=lambda v: 256 <= v <= 1048576
        ),
        "max_sent_bytes": FieldSpec(
            _INT_TYPES, required=True, validator=lambda v: 1024 <= v <= 512 * 1024 * 1024
        ),
        "max_input_tokens": FieldSpec(
            _INT_TYPES, required=False, validator=lambda v: 1 <= v <= 50_000_000
        ),
        "max_output_tokens": FieldSpec(
            _INT_TYPES, required=False, validator=lambda v: 1 <= v <= 5_000_000
        ),
        "max_input_tokens_multiplier": FieldSpec(
            _INT_TYPES, required=False, validator=_positive_int
        ),
        "max_output_tokens_multiplier": FieldSpec(
            _INT_TYPES, required=False, validator=_positive_int
        ),
    }


def _role_entry_fields(role: str) -> dict[str, FieldSpec]:
    model_ok = developer_routes._ROLE_MODEL_CHECKS[role]
    return {
        "default_model": FieldSpec((str,), required=False, validator=model_ok),
        "allowed_models": FieldSpec(
            (list,),
            required=False,
            item_type=str,
            validator=lambda v: developer_routes._listed_models_ok(v, model_ok),
        ),
        "timeout": FieldSpec(_INT_TYPES, required=False, validator=_role_timeout_ok),
    }


def _build_input_schema() -> dict[str, FieldSpec]:
    limit_fields = _route_limit_fields()
    state_dirs_fields = {
        "policy": FieldSpec(
            (str,), required=True, validator=lambda v: v == "private-temp-only"
        ),
    }
    agy_fields = {
        "executable": FieldSpec((str,), required=True, validator=lambda v: v == "agy"),
        "default_model": FieldSpec(
            (str,), required=True, validator=developer_routes._agy_model_ok
        ),
        "default_effort": FieldSpec(
            (str,),
            required=True,
            validator=lambda v: v in ("minimal", "low", "medium", "high"),
        ),
        "denied_dirs": FieldSpec(
            (list,), required=True, item_type=str, validator=lambda v: v == [".gemini"]
        ),
        "state_dirs": FieldSpec((dict,), required=True, fields=state_dirs_fields),
        "allowed_models": FieldSpec(
            (list,),
            required=False,
            item_type=str,
            validator=lambda v: developer_routes._listed_models_ok(
                v, developer_routes._agy_model_ok
            ),
        ),
        **limit_fields,
    }
    claude_fields = {
        "executable": FieldSpec((str,), required=True, validator=lambda v: v == "claude"),
        "default_model": FieldSpec(
            (str,), required=True, validator=developer_routes._developer_model_ok
        ),
        "default_effort": FieldSpec(
            (str,),
            required=True,
            validator=lambda v: v in ("low", "medium", "high", "xhigh", "max"),
        ),
        "denied_dirs": FieldSpec(
            (list,), required=True, item_type=str, validator=lambda v: v == [".claude"]
        ),
        "state_dirs": FieldSpec((dict,), required=True, fields=state_dirs_fields),
        "allowed_models": FieldSpec(
            (list,),
            required=False,
            item_type=str,
            validator=lambda v: developer_routes._listed_models_ok(
                v, developer_routes._developer_model_ok
            ),
        ),
        **limit_fields,
    }
    opencode_fields = {
        "executable": FieldSpec((str,), required=True, validator=lambda v: v == "opencode"),
        "default_model": FieldSpec(
            (str,), required=True, validator=developer_routes._opencode_model_ok
        ),
        "default_effort": FieldSpec(
            (str,),
            required=True,
            validator=lambda v: v in ("low", "medium", "high"),
        ),
        "allowed_models": FieldSpec(
            (list,),
            required=False,
            item_type=str,
            validator=lambda v: developer_routes._listed_models_ok(
                v, developer_routes._opencode_model_ok
            ),
        ),
        **limit_fields,
    }
    gw_agent_fields = {
        "package_path": FieldSpec(
            (str,),
            required=True,
            validator=lambda v: type(v) is str and (v.startswith("/") or v.startswith("~/")),
        ),
        "default_model": FieldSpec((str,), required=True, validator=_gw_model_ok),
        "allowed_models": FieldSpec(
            (list,), required=True, item_type=str, validator=lambda v: len(v) == 1
        ),
        "default_effort": FieldSpec(
            (str,),
            required=True,
            validator=lambda v: v in ("minimal", "low", "medium", "high"),
        ),
        "profile_name": FieldSpec((str,), required=True, validator=_non_empty_str),
        "profile": FieldSpec((dict,), required=True, fields=_gw_profile_fields()),
        "authorization_ref": FieldSpec((str,), required=True, validator=_non_empty_str),
        "allowed_data_classes": FieldSpec(
            (list,), required=True, item_type=str, validator=_data_classes_list_ok
        ),
        "budgets": FieldSpec((dict,), required=True, fields=_gw_budgets_fields()),
        **limit_fields,
    }
    routes_fields = {
        "agy": FieldSpec((dict,), required=True, fields=agy_fields),
        "claude": FieldSpec((dict,), required=False, fields=claude_fields),
        "gw-agent": FieldSpec((dict,), required=False, fields=gw_agent_fields),
        "opencode": FieldSpec((dict,), required=False, fields=opencode_fields),
    }
    roles_fields = {
        role: FieldSpec((dict,), required=True, fields=_role_entry_fields(role))
        for role in sorted(developer_routes.REGISTRY_ROLES)
    }
    developer_routes_fields = {
        "schema_version": FieldSpec(
            _INT_TYPES, required=True, validator=lambda v: v == 1
        ),
        "routes": FieldSpec((dict,), required=True, fields=routes_fields),
        "roles": FieldSpec((dict,), required=False, fields=roles_fields),
        "remote_test_timeout": FieldSpec(
            _INT_TYPES, required=False, validator=_remote_test_timeout_ok
        ),
    }
    repository_fields = {
        "slug": FieldSpec((str,), required=True, validator=_slug_ok),
        "dispatch_issue": FieldSpec(_INT_TYPES, required=True, validator=_positive_int),
        "dispatch_evidence_pr": FieldSpec(_INT_TYPES, required=True, validator=_positive_int),
    }
    return {
        "schema_version": FieldSpec(_INT_TYPES, required=True, validator=lambda v: v == 1),
        "repository": FieldSpec((dict,), required=True, fields=repository_fields),
        "evidence_ref": FieldSpec((str,), required=True, validator=_non_empty_str),
        "decided_at": FieldSpec((str,), required=False, validator=_iso_date_ok),
        "developer_routes": FieldSpec(
            (dict,), required=True, fields=developer_routes_fields
        ),
    }


INPUT_SCHEMA: dict[str, FieldSpec] = _build_input_schema()


def _plan_invalid() -> UserConfigPlanError:
    return UserConfigPlanError(USER_CONFIG_PLAN_INVALID)


def _check_depth(value: Any, depth: int = 0) -> None:
    if depth > MAX_INPUT_DEPTH:
        raise _plan_invalid()
    if type(value) is dict:
        for item in value.values():
            _check_depth(item, depth + 1)
    elif type(value) is list:
        for item in value:
            _check_depth(item, depth + 1)


def _validate_against_schema(value: Any, fields: Mapping[str, FieldSpec]) -> None:
    if type(value) is not dict:
        raise _plan_invalid()
    if set(value) - set(fields):
        raise _plan_invalid()
    for key, spec in fields.items():
        if key not in value:
            if spec.required:
                raise _plan_invalid()
            continue
        item = value[key]
        if type(item) is bool and bool not in spec.types:
            raise _plan_invalid()
        if type(item) not in spec.types:
            raise _plan_invalid()
        if spec.fields is not None:
            _validate_against_schema(item, spec.fields)
        if spec.item_type is not None:
            if any(type(elem) is not spec.item_type for elem in item):
                raise _plan_invalid()
        if spec.validator is not None and not spec.validator(item):
            raise _plan_invalid()


def _validate_cross_field_rules(doc: dict[str, Any]) -> None:
    repository = doc["repository"]
    evidence_ref = doc["evidence_ref"]
    try:
        _owner_ref, policy_evidence_ref = worker_dispatch._build_reference_patterns(
            repository
        )
    except Exception:
        raise _plan_invalid() from None
    if policy_evidence_ref.fullmatch(evidence_ref) is None:
        raise _plan_invalid()

    dev_routes = doc["developer_routes"]
    _validate_route_config_dict(dev_routes)


def _route_config_invalid() -> RouteError:
    return RouteError("ROUTE_CONFIG_INVALID")


def _validate_roles_mapping(
    roles: Any, *, error_factory: Callable[[], Exception]
) -> None:
    if type(roles) is not dict or set(roles) != set(developer_routes._ROLE_MODEL_CHECKS):
        raise error_factory()
    for role, model_ok in developer_routes._ROLE_MODEL_CHECKS.items():
        entry = roles[role]
        if (
            type(entry) is not dict
            or set(entry) - developer_routes._ROLE_ENTRY_KEYS
            or not ({"default_model", "allowed_models"} & set(entry))
        ):
            raise error_factory()
        if "default_model" in entry and not model_ok(entry["default_model"]):
            raise error_factory()
        if "allowed_models" in entry and not developer_routes._listed_models_ok(
            entry["allowed_models"], model_ok
        ):
            raise error_factory()
        if "timeout" in entry and not developer_routes._timeout_value_ok(
            entry["timeout"]
        ):
            raise error_factory()


def _validate_route_limits(entry: Mapping[str, Any]) -> bool:
    if not developer_routes._route_timeouts_ok(entry):
        return False
    checks = (
        ("max_diff_bytes", max_diff_bytes_ok),
        ("max_task_paths", max_task_paths_ok),
        ("max_prompt_bytes", max_prompt_bytes_ok),
        ("max_source_file_bytes", max_source_file_bytes_ok),
        ("max_source_total_bytes", max_source_total_bytes_ok),
    )
    return all(key not in entry or check(entry[key]) for key, check in checks)


def _validate_existing_routes_doc(existing: Any) -> None:
    """Validate an existing routes document against developer_routes.load_route_config rules."""
    if (
        type(existing) is not dict
        or set(existing) - {"roles", "remote_test_timeout"} != {"schema_version", "routes"}
        or type(existing.get("schema_version")) is not int
        or existing["schema_version"] != 1
        or type(existing.get("routes")) is not dict
    ):
        raise _route_config_invalid()
    if "remote_test_timeout" in existing and not _remote_test_timeout_ok(
        existing["remote_test_timeout"]
    ):
        raise _route_config_invalid()
    routes = existing["routes"]
    if "agy" not in routes or set(routes) - {"agy", "claude", "gw-agent", "opencode"}:
        raise _route_config_invalid()
    if type(routes["agy"]) is not dict:
        raise _route_config_invalid()
    for route_name in ("claude", "gw-agent", "opencode"):
        if route_name in routes and type(routes[route_name]) is not dict:
            raise _route_config_invalid()
    for route_name in ("agy", "claude", "gw-agent", "opencode"):
        if route_name in routes and not _validate_route_limits(routes[route_name]):
            raise _route_config_invalid()

    agy = routes["agy"]
    expected_agy = {"executable", "default_model", "default_effort", "denied_dirs", "state_dirs"}
    if (
        set(agy) - ROUTE_LIMIT_KEYS - {"allowed_models"} != expected_agy
        or agy["executable"] != "agy"
        or not developer_routes._agy_model_ok(agy["default_model"])
        or type(agy["default_effort"]) is not str
        or agy["default_effort"] not in ("minimal", "low", "medium", "high")
        or type(agy["denied_dirs"]) is not list
        or agy["denied_dirs"] != [".gemini"]
        or agy["state_dirs"] != {"policy": "private-temp-only"}
        or not developer_routes._optional_listed_models_ok(
            agy, developer_routes._agy_model_ok
        )
    ):
        raise _route_config_invalid()

    if "claude" in routes:
        claude = routes["claude"]
        expected_claude = {
            "executable",
            "default_model",
            "default_effort",
            "denied_dirs",
            "state_dirs",
        }
        if (
            set(claude) - ROUTE_LIMIT_KEYS - {"allowed_models"} != expected_claude
            or claude["executable"] != "claude"
            or not developer_routes._developer_model_ok(claude["default_model"])
            or type(claude["default_effort"]) is not str
            or claude["default_effort"] not in ("low", "medium", "high", "xhigh", "max")
            or type(claude["denied_dirs"]) is not list
            or claude["denied_dirs"] != [".claude"]
            or claude["state_dirs"] != {"policy": "private-temp-only"}
            or not developer_routes._optional_listed_models_ok(
                claude, developer_routes._developer_model_ok
            )
        ):
            raise _route_config_invalid()

    if "gw-agent" in routes:
        gw = routes["gw-agent"]
        expected_gw = {
            "package_path",
            "default_model",
            "allowed_models",
            "default_effort",
            "profile_name",
            "profile",
            "authorization_ref",
            "allowed_data_classes",
            "budgets",
        }
        if (
            set(gw) - ROUTE_LIMIT_KEYS != expected_gw
            or type(gw["package_path"]) is not str
            or not (
                gw["package_path"].startswith("/") or gw["package_path"].startswith("~/")
            )
            or type(gw["default_model"]) is not str
            or re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}", gw["default_model"]
            )
            is None
            or type(gw["default_effort"]) is not str
            or gw["default_effort"] not in ("minimal", "low", "medium", "high")
            or type(gw["profile_name"]) is not str
            or not gw["profile_name"]
            or type(gw["profile"]) is not dict
            or "auth_env" not in gw["profile"]
            or (
                gw["profile"].get("auth_env") is not None
                and type(gw["profile"].get("auth_env")) is not str
            )
            or gw["profile"].get("auth_env") not in (None, "GW_AGENT_API_KEY")
            or gw["profile"].get("model") != gw["default_model"]
            or type(gw["allowed_data_classes"]) is not list
            or not gw["allowed_data_classes"]
            or any(
                type(item) is not str or not item for item in gw["allowed_data_classes"]
            )
            or len(set(gw["allowed_data_classes"])) != len(gw["allowed_data_classes"])
            or type(gw["authorization_ref"]) is not str
            or not gw["authorization_ref"].strip()
            or not developer_routes._allowed_models_ok(
                gw["allowed_models"],
                gw["default_model"],
                developer_routes._generic_model_ok,
            )
            or not developer_routes._gw_agent_budgets_ok(gw["budgets"], gw["profile"])
            or gw["profile"].get("model") not in gw["allowed_models"]
        ):
            raise _route_config_invalid()

    if "opencode" in routes:
        opencode = routes["opencode"]
        if (
            set(opencode) - ROUTE_LIMIT_KEYS - {"allowed_models"}
            != {"executable", "default_model", "default_effort"}
            or opencode["executable"] != "opencode"
            or not developer_routes._opencode_model_ok(opencode["default_model"])
            or type(opencode["default_effort"]) is not str
            or opencode["default_effort"] not in ("low", "medium", "high")
            or not developer_routes._optional_listed_models_ok(
                opencode, developer_routes._opencode_model_ok
            )
        ):
            raise _route_config_invalid()

    if "roles" in existing:
        _validate_roles_mapping(existing["roles"], error_factory=_route_config_invalid)


def _validate_route_config_dict(value: dict[str, Any]) -> None:
    routes = value["routes"]
    for route_name in ("agy", "claude", "gw-agent", "opencode"):
        if route_name in routes and not developer_routes._route_timeouts_ok(
            routes[route_name]
        ):
            raise _plan_invalid()
    if "gw-agent" in routes:
        gw = routes["gw-agent"]
        profile = gw["profile"]
        if (
            profile["model"] != gw["default_model"]
            or not developer_routes._allowed_models_ok(
                gw["allowed_models"],
                gw["default_model"],
                developer_routes._generic_model_ok,
            )
            or profile["model"] not in gw["allowed_models"]
            or (
                "max_output_tokens" in profile
                and "context_cap_tokens" in profile
                and profile["max_output_tokens"] >= profile["context_cap_tokens"]
            )
            or not developer_routes._gw_agent_budgets_ok(gw["budgets"], profile)
        ):
            raise _plan_invalid()
    if "roles" in value:
        _validate_roles_mapping(value["roles"], error_factory=_plan_invalid)


def _validate_input(config_raw: Any) -> dict[str, Any]:
    """Validate raw JSON input bytes at the public entry boundary."""
    if type(config_raw) is not bytes or not 1 <= len(config_raw) <= MAX_INPUT_BYTES:
        raise _plan_invalid()
    if config_raw.startswith(b"\xef\xbb\xbf"):
        raise _plan_invalid()
    try:
        text = config_raw.decode("utf-8")
        trust._check_json_nesting(text)
        value = json.loads(
            text, object_pairs_hook=trust._pairs, parse_constant=trust._constant
        )
    except (UnicodeError, ValueError, RecursionError):
        raise _plan_invalid() from None
    _check_depth(value)
    _validate_against_schema(value, INPUT_SCHEMA)
    _validate_cross_field_rules(value)
    return value


def _resolve_config_dir(
    env: Mapping[str, str] | None, home: str | None
) -> tuple[str, str]:
    resolved_env = os.environ if env is None else env
    if not isinstance(resolved_env, Mapping):
        raise _plan_invalid()
    resolved_home = str(Path.home()) if home is None else home
    checked_home = project_files_read._home_text(resolved_home)
    config_dir = user_config_dir(resolved_env, checked_home)
    if (
        type(config_dir) is not str
        or not config_dir
        or not os.path.isabs(config_dir)
        or os.path.normpath(config_dir) != config_dir
        or "\x00" in config_dir
    ):
        raise _plan_invalid()
    env_name = (
        XDG_CONFIG_HOME_ENV
        if resolved_env.get(XDG_CONFIG_HOME_ENV) is not None
        else "HOME"
    )
    return config_dir, env_name


def _canonical_json_bytes(document: dict[str, Any]) -> bytes:
    return (json.dumps(document, sort_keys=True, indent=2) + "\n").encode("utf-8")


def _plan_policy_file(config_dir: str, validated: dict[str, Any]) -> PlannedFile:
    policy_path = Path(config_dir) / POLICY_FILENAME
    raw = project_files_read._read_path(policy_path, private_tail=1)
    repository = validated["repository"]
    patterns = worker_dispatch._build_reference_patterns(repository)
    if raw is not None:
        text = project_files_read._decode_strict(raw)
        try:
            trust._check_json_nesting(text)
            json.loads(
                text, object_pairs_hook=trust._pairs, parse_constant=trust._constant
            )
        except (ValueError, RecursionError):
            raise TrustError("TRUST_MALFORMED") from None
        try:
            worker_dispatch._parse_policy(raw, patterns)
        except ValueError:
            raise UserConfigPlanError(WORKER_POLICY_INVALID) from None
        digest = hashlib.sha256(raw).hexdigest()
        return PlannedFile(
            name=POLICY_FILENAME,
            status="present_unchanged",
            current_sha256=digest,
            planned_sha256=digest,
            planned_bytes=raw,
        )
    decided_at = validated.get("decided_at")
    if decided_at is None:
        policy_doc = policy_template.build_all_paused_policy(
            repository, validated["evidence_ref"]
        )
    else:
        policy_doc = policy_template.build_all_paused_policy(
            repository, validated["evidence_ref"], decided_at=decided_at
        )
    planned_bytes = _canonical_json_bytes(policy_doc)
    worker_dispatch._parse_policy(planned_bytes, patterns)
    return PlannedFile(
        name=POLICY_FILENAME,
        status="absent_create",
        current_sha256=None,
        planned_sha256=hashlib.sha256(planned_bytes).hexdigest(),
        planned_bytes=planned_bytes,
    )


def _merge_routes_docs(existing: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(existing)
    for key, value in incoming.items():
        if key == "routes":
            merged_routes = merged.setdefault("routes", {})
            for route_name, route_val in value.items():
                if route_name not in merged_routes or type(merged_routes[route_name]) is not dict:
                    merged_routes[route_name] = copy.deepcopy(route_val)
                else:
                    target_route = merged_routes[route_name]
                    for rk, rv in route_val.items():
                        if (
                            rk == "profile"
                            and type(rv) is dict
                            and type(target_route.get("profile")) is dict
                        ):
                            target_route["profile"].update(copy.deepcopy(rv))
                        else:
                            target_route[rk] = copy.deepcopy(rv)
        elif key == "roles":
            merged_roles = merged.setdefault("roles", {})
            for role_name, role_val in value.items():
                if role_name not in merged_roles or type(merged_roles[role_name]) is not dict:
                    merged_roles[role_name] = copy.deepcopy(role_val)
                else:
                    merged_roles[role_name].update(copy.deepcopy(role_val))
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def _changed_field_paths(
    left: dict[str, Any], right: dict[str, Any], prefix: str = ""
) -> tuple[str, ...]:
    changed: list[str] = []
    for key in sorted(set(left) | set(right)):
        path = f"{prefix}.{key}" if prefix else key
        if key not in left or key not in right:
            changed.append(path)
        elif type(left[key]) is dict and type(right[key]) is dict:
            changed.extend(_changed_field_paths(left[key], right[key], path))
        elif left[key] != right[key]:
            changed.append(path)
    return tuple(changed)


def _plan_routes_file(config_dir: str, validated: dict[str, Any]) -> PlannedFile:
    routes_path = Path(config_dir) / ROUTES_FILENAME
    raw = project_files_read._read_path(routes_path, private_tail=1)
    incoming = validated["developer_routes"]
    if raw is not None:
        text = project_files_read._decode_strict(raw)
        try:
            trust._check_json_nesting(text)
            existing = json.loads(
                text, object_pairs_hook=trust._pairs, parse_constant=trust._constant
            )
        except (ValueError, RecursionError):
            raise TrustError("TRUST_MALFORMED") from None
        _validate_existing_routes_doc(existing)
        merged = _merge_routes_docs(existing, incoming)
        _validate_route_config_dict(merged)
        current_sha = hashlib.sha256(raw).hexdigest()
        changed = _changed_field_paths(existing, merged)
        if not changed:
            return PlannedFile(
                name=ROUTES_FILENAME,
                status="present_unchanged",
                current_sha256=current_sha,
                planned_sha256=current_sha,
                planned_bytes=raw,
            )
        if raw != _canonical_json_bytes(existing):
            raise UserConfigPlanError(USER_CONFIG_PLAN_ROUTES_NONCANONICAL)
        planned_bytes = _canonical_json_bytes(merged)
        return PlannedFile(
            name=ROUTES_FILENAME,
            status="present_update",
            current_sha256=current_sha,
            planned_sha256=hashlib.sha256(planned_bytes).hexdigest(),
            planned_bytes=planned_bytes,
            changed_fields=changed,
        )
    planned_doc = copy.deepcopy(incoming)
    _validate_route_config_dict(planned_doc)
    planned_bytes = _canonical_json_bytes(planned_doc)
    return PlannedFile(
        name=ROUTES_FILENAME,
        status="absent_create",
        current_sha256=None,
        planned_sha256=hashlib.sha256(planned_bytes).hexdigest(),
        planned_bytes=planned_bytes,
    )


def _compute_digest(
    config_raw: bytes, config_dir: str, files: tuple[PlannedFile, ...]
) -> str:
    payload = {
        "command": COMMAND_NAME,
        "plan_format_version": PLAN_FORMAT_VERSION,
        "input_sha256": hashlib.sha256(config_raw).hexdigest(),
        "config_dir_sha256": hashlib.sha256(config_dir.encode("utf-8")).hexdigest(),
        "files": [
            {
                "name": item.name,
                "current_sha256": item.current_sha256,
                "planned_sha256": item.planned_sha256,
            }
            for item in sorted(files, key=lambda f: f.name)
        ],
    }
    encoded = json.dumps(
        payload, sort_keys=True, ensure_ascii=True, separators=(",", ":")
    ).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


def _render_plan(
    dir_env_name: str, files: tuple[PlannedFile, ...], digest: str
) -> str:
    lines = [
        COMMAND_NAME,
        f"config_dir_env={dir_env_name}",
    ]
    for item in sorted(files, key=lambda f: f.name):
        if item.status == "absent_create":
            lines.append(f"{item.name}: absent (will be created)")
        elif item.status == "present_unchanged":
            extra = "; kept" if item.name == POLICY_FILENAME else ""
            lines.append(f"{item.name}: present (unchanged{extra})")
        else:
            fields = ",".join(item.changed_fields)
            lines.append(f"{item.name}: present (changed fields: {fields})")
    lines.append(f"plan_digest={digest}")
    return "\n".join(lines)


def _make_plan(
    dir_env_name: str,
    files: tuple[PlannedFile, ...],
    digest: str,
    text: str,
) -> UserConfigPlan:
    return UserConfigPlan(
        command=COMMAND_NAME,
        plan_format_version=PLAN_FORMAT_VERSION,
        config_dir_env=dir_env_name,
        files=tuple(sorted(files, key=lambda f: f.name)),
        plan_digest=digest,
        text=text,
    )


def build_user_config_plan(
    config_raw: bytes, *, env: Mapping[str, str] | None = None, home: str | None = None
) -> UserConfigPlan:
    """Build a read-only plan for per-user worker-dispatch and developer-routes files."""
    try:
        validated = _validate_input(config_raw)
        config_dir, dir_env_name = _resolve_config_dir(env, home)
        policy_plan = _plan_policy_file(config_dir, validated)
        routes_plan = _plan_routes_file(config_dir, validated)
        files = (routes_plan, policy_plan)
        digest = _compute_digest(config_raw, config_dir, files)
        text = _render_plan(dir_env_name, files, digest)
        return _make_plan(dir_env_name, files, digest, text)
    except (TrustError, RouteError, UserConfigDirError):
        raise
    except Exception:
        raise UserConfigPlanError(USER_CONFIG_PLAN_INVALID) from None


__all__ = [
    "COMMAND_NAME",
    "FieldSpec",
    "INPUT_SCHEMA",
    "MAX_INPUT_BYTES",
    "MAX_INPUT_DEPTH",
    "PLAN_FORMAT_VERSION",
    "POLICY_FILENAME",
    "PlannedFile",
    "ROUTES_FILENAME",
    "USER_CONFIG_PLAN_INVALID",
    "USER_CONFIG_PLAN_ROUTES_NONCANONICAL",
    "UserConfigPlan",
    "UserConfigPlanError",
    "WORKER_POLICY_INVALID",
    "build_user_config_plan",
]
