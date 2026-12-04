#!/usr/bin/env python3
"""Check guidance and rule-file consistency.

- CLAUDE.md acknowledges hard values in AGENTS.md (hash-pinned), or imports
  AGENTS.md with an "@AGENTS.md" line (#1502 E6).
- Every tools/llmtool/*.json rule file matches a strict schema (#1502 WP-G).
- Normative docs name only models whose family is configured in
  developer-routes.json for a route or a review/debug role (#1502 WP-E,
  WP-G); docs/history and docs/reports are exempt. Since #2302 a doc or the
  configuration may name any model of a configured family, so switching to
  another model of the same family needs no rule-file change.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any


REPO = Path(__file__).resolve().parents[3]
CONFIG_PATH = Path("tools/llmtool/guidance-drift.json")
URL = re.compile(r"https://[^\s`<>\[\]{}]+", re.IGNORECASE)
INLINE_CODE = re.compile(r"`([^`\n]+)`")
MODEL_NAME = re.compile(
    r"(?<![\w./-])(?:(?:anthropic|openrouter|opencode|openai|google|deepinfra|together)/)?"
    r"(?:gpt-?\d+(?:\.\d+)*(?:-[\w.]*\w)?|"
    r"claude-(?:opus|sonnet|haiku)-[\w.-]*\w|"
    r"(?:deepseek|gemini|grok|llama|mistral|qwen\d*|kimi)-[\w.-]*\w|"
    r"o\d+-[\w.-]*\w|glm-\d+(?:-[\w.-]*\w)?|minimax-m\d+(?:-[\w.-]*\w)?)"
    r"(?![\w-]|\.\w|/)(?<!\.md)(?<!\.py)(?<!\.json)(?<!\.yml)(?<!\.yaml)(?<!\.txt)(?<!\.sh)(?<!\.toml)",
    re.IGNORECASE,
)
CHECK_NAME = re.compile(r"^check\s+\([^)]+\)$")
# #1502 E6: a line that is exactly "@AGENTS.md" is a Claude Code import.
CLAUDE_IMPORTS_AGENTS = re.compile(r"^@AGENTS\.md[ \t]*$", re.MULTILINE)
DISPATCH_VALUES = {"PAUSED", "OWNER_ASSIGNMENT_ONLY", "ALLOWED"}
RULE_DIR = Path("tools/llmtool")
ROUTES_PATH = RULE_DIR / "developer-routes.json"
MAX_RULE_BYTES = 262144
SHA256 = r"[0-9a-f]{64}"
# Normative documents for the model-name rule (#1502 WP-G). docs/history and
# docs/reports are archival and are never checked.
NORMATIVE_DOC_GLOBS = ("AGENTS.md", "CLAUDE.md", ".claude/skills/**/*.md", "docs/**/*.md", "tools/llmtool/*.md")
NON_NORMATIVE_DOC_PREFIXES = ("docs/history/", "docs/reports/")


# --- strict JSON schema for tools/llmtool/*.json rule files (#1502 WP-G) ---


class Str:
    def __init__(self, pattern: str | None = None, *, one_line: bool = True):
        self.pattern = re.compile(pattern) if pattern else None
        self.one_line = one_line

    def errors(self, value: Any, where: str) -> list[str]:
        if type(value) is not str or not value:
            return [f"{where} must be a non-empty string"]
        if self.one_line and ("\n" in value or "\r" in value):
            return [f"{where} must be one line"]
        if self.pattern is not None and not self.pattern.fullmatch(value):
            return [f"{where} has an invalid format"]
        return []


class Int:
    def __init__(self, minimum: int = 0, maximum: int | None = None):
        self.minimum = minimum
        self.maximum = maximum

    def errors(self, value: Any, where: str) -> list[str]:
        if type(value) is not int or value < self.minimum:
            if self.maximum is None:
                return [f"{where} must be an integer >= {self.minimum}"]
            return [f"{where} must be an integer >= {self.minimum} and <= {self.maximum}"]
        if self.maximum is not None and value > self.maximum:
            return [f"{where} must be an integer >= {self.minimum} and <= {self.maximum}"]
        return []


class Const:
    def __init__(self, value: Any):
        self.value = value

    def errors(self, value: Any, where: str) -> list[str]:
        if type(value) is not type(self.value) or value != self.value:
            return [f"{where} must be {json.dumps(self.value)}"]
        return []


class OneOf:
    """An exact, case-sensitive string from a fixed set."""

    def __init__(self, *values: str):
        self.values = values

    def errors(self, value: Any, where: str) -> list[str]:
        if type(value) is not str or value not in self.values:
            return [f"{where} must be one of {', '.join(self.values)}"]
        return []


class ListOf:
    def __init__(self, item: Any, *, min_items: int = 0, unique: bool = True):
        self.item = item
        self.min_items = min_items
        self.unique = unique

    def errors(self, value: Any, where: str) -> list[str]:
        if type(value) is not list:
            return [f"{where} must be a list"]
        if len(value) < self.min_items:
            return [f"{where} needs at least {self.min_items} item(s)"]
        errors = [error for index, item in enumerate(value) for error in self.item.errors(item, f"{where}[{index}]")]
        if not errors and self.unique and len({json.dumps(item, sort_keys=True) for item in value}) != len(value):
            errors.append(f"{where} has duplicate items")
        return errors


class MapOf:
    def __init__(self, value: Any, key_pattern: str = r"[a-z0-9][a-z0-9_-]*", *, min_items: int = 0):
        self.value = value
        self.key_pattern = re.compile(key_pattern)
        self.min_items = min_items

    def errors(self, value: Any, where: str) -> list[str]:
        if type(value) is not dict:
            return [f"{where} must be an object"]
        if len(value) < self.min_items:
            return [f"{where} needs at least {self.min_items} key(s)"]
        errors: list[str] = []
        for key in value:
            if not self.key_pattern.fullmatch(key):
                errors.append(f"{where} has an invalid key {json.dumps(key)}")
                continue
            errors.extend(self.value.errors(value[key], f"{where}.{key}"))
        return errors


class Obj:
    def __init__(self, required: dict[str, Any], optional: dict[str, Any] | None = None):
        self.required = required
        self.optional = optional or {}

    def errors(self, value: Any, where: str) -> list[str]:
        if type(value) is not dict:
            return [f"{where} must be an object"]
        errors = [f"{where} has unknown key {json.dumps(key)}"
                  for key in sorted(set(value) - set(self.required) - set(self.optional))]
        errors.extend(f"{where} is missing key {json.dumps(key)}" for key in sorted(set(self.required) - set(value)))
        for key, schema in {**self.required, **self.optional}.items():
            if key in value:
                errors.extend(schema.errors(value[key], f"{where}.{key}"))
        return errors


class NonEmpty:
    """An Obj that must have at least one key (#1019)."""

    def __init__(self, inner: Obj):
        self.inner = inner

    def errors(self, value: Any, where: str) -> list[str]:
        errors = self.inner.errors(value, where)
        if type(value) is dict and not value:
            errors.append(f"{where} needs at least 1 key(s)")
        return errors


class TimeoutPair:
    """An Obj whose default_timeout must not exceed its max_timeout (#1815)."""

    def __init__(self, inner: Obj):
        self.inner = inner

    def errors(self, value: Any, where: str) -> list[str]:
        errors = self.inner.errors(value, where)
        if type(value) is dict:
            default, maximum = value.get("default_timeout"), value.get("max_timeout")
            if type(default) is int and type(maximum) is int and default > maximum:
                errors.append(f"{where}.default_timeout must be <= max_timeout")
        return errors


# Same value as llmtool.developer_routes.HARD_TIMEOUT_CAP_SECONDS (#1815);
# tests/test_developer_route_timeout.py keeps the two in step. This script and
# its own test do not import the llmtool package. #2281 (Owner 2026-11-19):
# every AI run may run up to 5 hours.
ROUTE_TIMEOUT_CAP_SECONDS = 18000
# The EC2 remote test timeout is not an AI run and keeps its 3600 s ceiling;
# same value as the loader check in llmtool.developer_routes.
REMOTE_TEST_TIMEOUT_CAP_SECONDS = 3600
# #2281 (Owner 2026-11-21): 5 MiB is the hard ceiling for every route-level
# byte bound; same value as llmtool.developer_routes.base.HARD_MAX_BYTE_BOUND.
ROUTE_MAX_BYTE_BOUND = 5 * 1024 * 1024
REPO_PATH = r"(?!/)(?!.*\\)(?!(?:.*/)?\.\.(?:/|$))[^\s]+"
ROUTE_PROFILE = Obj(
    {"adapter": Str(), "model": Str()},
    {
        "auth_env": Str(r"[A-Z][A-Z0-9_]*"),
        "context_cap_tokens": Int(1),
        "max_output_tokens": Int(1),
        # #1817: per model call timeout handed to the gateway profile; when
        # absent the gateway applies its own default. gw-agent sets it to its
        # route default_timeout so one call is bounded only by the Task.
        "timeout_seconds": Int(1, ROUTE_TIMEOUT_CAP_SECONDS),
        "allowed_data_classes": ListOf(Str(r"[a-z_]+"), min_items=1),
        "data_class_map": MapOf(Str(r"[a-z_]+"), r"[A-Z][A-Z_]*"),
    },
)


class NeedsModel:
    """An Obj that must name a model by default_model or allowed_models (#2302)."""

    def __init__(self, inner: Obj):
        self.inner = inner

    def errors(self, value: Any, where: str) -> list[str]:
        errors = self.inner.errors(value, where)
        if type(value) is dict and "default_model" not in value and "allowed_models" not in value:
            errors.append(f"{where} needs default_model or allowed_models")
        return errors


DEVELOPER_ROUTE = TimeoutPair(Obj(
    {
        "default_model": Str(),
        "default_effort": Str(r"[a-z]+"),
        "default_timeout": Int(1, ROUTE_TIMEOUT_CAP_SECONDS),
        "max_timeout": Int(1, ROUTE_TIMEOUT_CAP_SECONDS),
    },
    {
        # #2302: optional and deprecated; the route model is not limited to
        # one listed entry. When present it must still be a non-empty list.
        "allowed_models": ListOf(Str(), min_items=1),
        "executable": Str(r"[A-Za-z0-9._-]+"),
        "package_path": Str(),
        "denied_dirs": ListOf(Str(r"[A-Za-z0-9._-]+")),
        "state_dirs": MapOf(Str()),
        "profile_name": Str(r"[a-z0-9][a-z0-9_-]*"),
        "profile": ROUTE_PROFILE,
        "authorization_ref": Str(r"https://\S+"),
        "allowed_data_classes": ListOf(Str(r"[a-z_]+"), min_items=1),
        # #1815, #2281: same bounds as developer_routes.base max_diff_bytes_ok.
        "max_diff_bytes": Int(1024, ROUTE_MAX_BYTE_BOUND),
        # #2281: same rule as developer_routes.base max_prompt_bytes_ok (1..5 MiB).
        "max_prompt_bytes": Int(1, ROUTE_MAX_BYTE_BOUND),
        "max_source_file_bytes": Int(1, ROUTE_MAX_BYTE_BOUND),
        "max_source_total_bytes": Int(1, ROUTE_MAX_BYTE_BOUND),
        # #2281 L9, #2281 limit unblock: gw-agent per-Task budgets object.
        # max_wall_seconds is 10800 s, no shorter than route default_timeout (10800 s)
        # and bounded by max_timeout (18000 s). Basis: the route default timeout and
        # the two recorded 600 s stops on #2302.
        "budgets": Obj(
            {
                "max_turns": Int(1, 1000),
                "max_wall_seconds": Int(1, 86400),
                "max_tool_result_bytes": Int(256, 1048576),
                "max_sent_bytes": Int(1024, 512 * 1024 * 1024),
            },
            {
                "max_input_tokens": Int(1, 50_000_000),
                "max_input_tokens_multiplier": Int(1),
                "max_output_tokens": Int(1, 5_000_000),
                "max_output_tokens_multiplier": Int(1),
            },
        ),
    },
))
# Review/AI Debug role model registry (#1502 WP-E). The route loader checks
# the exact role names; this schema checks shape only. #2302: a role names
# its model by default_model, by the deprecated allowed_models list, or both.
ROLE_MODELS = NeedsModel(Obj(
    {},
    {
        "default_model": Str(),
        "allowed_models": ListOf(Str(), min_items=1),
        "timeout": Int(1, ROUTE_TIMEOUT_CAP_SECONDS),
    },
))
WORKER_DISPATCH_ENTRY = Obj(
    {
        "dispatch": OneOf(*sorted(DISPATCH_VALUES)),
        "decided_by": Str(),
        "decided_at": Str(r"\d{4}-\d{2}-\d{2}"),
        "reason": Str(),
        "evidence": Str(r"https://\S+"),
    },
    {
        "owner_assignments": ListOf(Obj({
            "task_id": Str(r"[0-9a-f]{32}"),
            "owner_assignment_ref": Str(r"https://\S+"),
        })),
    },
)
EXECUTION_HOST = Obj(
    {
        "id": Str(r"[a-z0-9][a-z0-9-]*"),
        "kind": Str(r"[a-z0-9][a-z0-9-]*"),
        "os": Str(),
        "reported_memory_gib": Int(1),
        "capabilities": ListOf(Str(r"[a-z0-9][a-z0-9-]*")),
        "reference": Str(REPO_PATH),
    },
    {"arch": Str(r"[A-Za-z0-9_]+"), "reported_vcpu": Int(1)},
)
RULE_SCHEMAS: dict[str, Any] = {
    "guidance-drift.json": Obj({
        "schema_version": Const(1),
        "hashes": Obj({"AGENTS.md": Str(SHA256), "CLAUDE.md": Str(SHA256)}),
        "codex_only": ListOf(Obj({"value": Str(), "reason": Str()})),
    }),
    "workflow-grants.json": Obj({
        "schema_version": Const(1),
        # #2281 W0: exact workflow files only, keyed by Issue and mode.
        "grants": ListOf(Obj({
            "issue": Int(1),
            "owner_record_url": Str(r"https://[A-Za-z0-9.-]+/\S+"),
            "mode": OneOf("read", "write"),
            "paths": ListOf(
                Str(r"\.github/workflows/\w[\w.-]*\.(?:yml|yaml)"),
                min_items=1),
        })),
    }),
    "sensitive-paths.json": Obj({
        "schema_version": Const(1),
        "exact": ListOf(Str(REPO_PATH), min_items=1),
        "prefixes": ListOf(Str(REPO_PATH + r"(?<=/)")),
        "globs": ListOf(Str(REPO_PATH)),
    }),
    "developer-routes.json": Obj(
        {"schema_version": Const(1), "routes": MapOf(DEVELOPER_ROUTE, min_items=1)},
        {
            "roles": MapOf(ROLE_MODELS, min_items=1),
            "remote_test_timeout": Int(1, REMOTE_TEST_TIMEOUT_CAP_SECONDS),
        },
    ),
    "policy.json": Obj({
        "schema_version": Const(1),
        "repair_max": Int(0),
        "parent_debug_max": Int(0),
        "group_debug_max": Int(0),
        "child_max": Int(0),
        "replan_max": Int(0),
        "test_fail_max": Int(0),
        "review_fail_max": Int(0),
        "waiting_notify_after_hours": Int(1),
    }, {
        "timeout_continuation_max": Int(0, 3),
        # #2281 L0b: same rule as repair_policy's optional positive keys
        # (>= 1, no upper bound); limit table rows 2, 9, 10, 12, 13, 14, 15,
        # 16, 17, 18, 19 and 20, plus the #2537 turn cap. Every key that
        # repair_policy.py accepts must appear here.
        "spec_preflight_large_file_lines": Int(1),
        "merge_train_members_max": Int(1),
        "merge_train_files_per_pr_max": Int(1),
        "revert_scope_prs_max": Int(1),
        "d6_writer_lease_hours": Int(1),
        "review_packet_limit_bytes": Int(1),
        "review_source_limit_bytes": Int(1),
        "claude_review_envelope_limit_bytes": Int(1),
        "start_failures_max": Int(1),
        "start_retries_max": Int(1),
        "committed_result_carries_max": Int(1),
        "developer_assignment_wait_seconds": Int(1),
        "developer_assignment_expiry_seconds": Int(1),
        "ai_debug_excerpt_max_chars": Int(1),
        "gw_agent_max_turns": Int(1),
        "local_test_timeout_seconds": Int(1),
        # #2281 rows 9, 19 and 20: remote test timeouts, reviewer/CI excerpt
        # bounds and the EC2 busy window; the same optional positive-integer
        # rule as the keys above.
        "remote_test_module_timeout_seconds": Int(1),
        "remote_test_total_timeout_seconds": Int(1),
        "reviewer_excerpt_max_chars": Int(1),
        "ci_excerpt_max_lines": Int(1),
        "monitor_ec2_busy_window_seconds": Int(1),
        # #2622 (Owner decision relayed in the issue): consecutive route
        # failures after which a Developer route pauses; same optional
        # positive-integer rule as the keys above.
        "route_failure_pause_after": Int(1),
        # #3280: the skipped-Mac labeller wait; the same optional
        # positive-integer rule as repair_policy's OPTIONAL_WAIT_POLICY_KEYS.
        "mac_ci_label_no_run_wait_seconds": Int(1),
        # #3364 goal 3: the optional disk used-percent above which cleanup is
        # due; the same optional positive-integer rule as repair_policy's
        # OPTIONAL_DISK_POLICY_KEYS.
        "disk_cleanup_used_percent": Int(1),
        # #289: optional formal Reviewer preference order; each entry is one
        # known Reviewer key, with no repeats and at least one entry.
        "formal_reviewer_order": ListOf(
            OneOf("claude-reviewer", "codex-reviewer", "agy-reviewer"), min_items=1),
        # #1019: optional Developer route to formal Reviewer map. Same rule as
        # repair_policy.py: known routes and Reviewer keys only, at least one
        # entry, and no same-family pair for the claude and codex routes.
        "formal_reviewer_by_author_route": NonEmpty(Obj({}, {
            "claude": OneOf("codex-reviewer"),
            "codex": OneOf("claude-reviewer", "agy-reviewer"),
            **{route: OneOf("claude-reviewer", "codex-reviewer", "agy-reviewer")
               for route in ("agy", "opencode", "company-gw", "gw-agent")},
        })),
    }),
    "worker-dispatch.json": Obj({
        "schema_version": Const(1),
        "workers": MapOf(WORKER_DISPATCH_ENTRY, min_items=1),
    }),
    "execution-resources.json": Obj({
        "schema_version": Const(1),
        "purpose": Str(),
        "as_of": Str(r"\d{4}-\d{2}-\d{2}"),
        "hosts": ListOf(EXECUTION_HOST),
        "live_online_state": Const("UNKNOWN"),
        "live_busy_state": Const("UNKNOWN"),
        "remote_development_authority": Const("NOT_GRANTED"),
    }),
}


def _clean_url(value: str) -> str:
    while True:
        cleaned = value.rstrip(".,;:!?*_\"'”’")
        if cleaned.endswith(")") and cleaned.count(")") > cleaned.count("("):
            cleaned = cleaned[:-1]
        if cleaned == value:
            break
        value = cleaned
    return value


def _hard_values(source: str) -> set[str]:
    values = {_clean_url(match) for match in URL.findall(source)}
    inline_values = set(INLINE_CODE.findall(source))
    values.update(value for value in DISPATCH_VALUES if re.search(rf"\b{value}\b", source))
    values.update(match.group(0) for match in MODEL_NAME.finditer(source))
    values.update(value for value in inline_values if CHECK_NAME.fullmatch(value))
    return values


def _comparison_value(value: str) -> str:
    """Normalize URL scheme and authority case for cross-file comparisons."""
    return re.sub(
        r"^(https?)://([^/?#]+)",
        lambda match: f"{match.group(1).lower()}://{match.group(2).lower()}",
        value,
        flags=re.IGNORECASE,
    )


def _finding(path: str, kind: str, value: str) -> str:
    return f"{path}: {kind} {value}"


def _load_config(path: Path) -> tuple[dict[str, Any] | None, list[str]]:
    label = CONFIG_PATH.as_posix()
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, [_finding(label, "CONFIG_MISSING", "file not found")]
    except (OSError, UnicodeError) as exc:
        return None, [_finding(label, "CONFIG_INVALID", type(exc).__name__)]

    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    try:
        config = json.loads(raw, object_pairs_hook=unique_object)
    except (json.JSONDecodeError, UnicodeError, ValueError, RecursionError) as exc:
        return None, [_finding(label, "CONFIG_INVALID", type(exc).__name__)]
    if not isinstance(config, dict):
        return None, [_finding(label, "CONFIG_INVALID", "top-level value must be an object")]
    if set(config) != {"schema_version", "hashes", "codex_only"}:
        return None, [_finding(label, "CONFIG_INVALID", "unknown or missing top-level keys")]
    if type(config.get("schema_version")) is not int or config["schema_version"] != 1:
        return None, [_finding(label, "CONFIG_SCHEMA", str(config.get("schema_version")))]

    hashes = config.get("hashes")
    if not isinstance(hashes, dict) or set(hashes) != {"AGENTS.md", "CLAUDE.md"}:
        return None, [_finding(label, "CONFIG_INVALID", "hashes must name AGENTS.md and CLAUDE.md")]
    if any(not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value) for value in hashes.values()):
        return None, [_finding(label, "CONFIG_INVALID", "hash values must be lowercase SHA-256 digests")]

    exceptions = config.get("codex_only")
    if not isinstance(exceptions, list):
        return None, [_finding(label, "CONFIG_INVALID", "codex_only must be a list")]
    seen: set[str] = set()
    for entry in exceptions:
        if (
            not isinstance(entry, dict)
            or set(entry) != {"value", "reason"}
            or not isinstance(entry["value"], str)
            or not entry["value"]
            or "\n" in entry["value"]
            or "\r" in entry["value"]
            or not isinstance(entry["reason"], str)
            or not entry["reason"].strip()
            or "\n" in entry["reason"]
            or entry["value"] in seen
            or "\r" in entry["reason"]
        ):
            return None, [_finding(label, "CONFIG_INVALID", "codex_only entries need unique values and one-line reasons")]
        seen.add(entry["value"])
    return config, []


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(_name: str) -> Any:
    raise ValueError("non-finite JSON number")


def _read_rule_json(path: Path) -> tuple[Any, str | None]:
    """Return (value, None) or (None, reason) for one rule file."""
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_RULE_BYTES + 1)
        if len(raw) > MAX_RULE_BYTES:
            return None, "file too large"
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs, parse_constant=_reject_constant), None
    except (OSError, UnicodeError, ValueError, RecursionError) as exc:
        return None, type(exc).__name__


def check_rule_files(root: Path) -> list[str]:
    """Validate every tools/llmtool/*.json rule file against its strict schema."""
    findings: list[str] = []
    rule_dir = root / RULE_DIR
    paths = sorted(rule_dir.glob("*.json")) if rule_dir.is_dir() else []
    for path in paths:
        if path.name.startswith("."):
            continue  # Local, untracked state such as D6 bootstrap reports; not a rule file.
        label = (RULE_DIR / path.name).as_posix()
        schema = RULE_SCHEMAS.get(path.name)
        if schema is None:
            findings.append(_finding(label, "RULE_SCHEMA_MISSING", "no strict schema registered"))
            continue
        value, error = _read_rule_json(path)
        if error is not None:
            findings.append(_finding(label, "RULE_INVALID", error))
            continue
        findings.extend(_finding(label, "RULE_SCHEMA", error) for error in schema.errors(value, "$"))
    return findings


def _model_family(name: str) -> str | None:
    """Return the family of a model-shaped name, or None (#2302).

    The family is the leading word of the bare model name after any provider
    prefix; gpt and o-series names are one family, "openai". Names that are
    not model-shaped (such as the gw-agent profile name) have no family.
    """
    if not MODEL_NAME.fullmatch(name):
        return None
    bare = name.lower().rsplit("/", 1)[-1]
    family = re.match(r"[a-z]+", bare)
    if family is None:
        return None
    return "openai" if family.group(0) in {"gpt", "o"} else family.group(0)


def _configured_families(root: Path) -> tuple[set[str] | None, list[str]]:
    """Model families named by any route or role in developer-routes.json."""
    label = ROUTES_PATH.as_posix()
    value, error = _read_rule_json(root / ROUTES_PATH)
    if error is None and RULE_SCHEMAS["developer-routes.json"].errors(value, "$"):
        error = "schema invalid"
    if error is not None:
        return None, [_finding(label, "MODEL_ALLOWLIST_UNAVAILABLE", error)]
    models: list[str] = []
    for entry in [*value["routes"].values(), *value.get("roles", {}).values()]:
        if "default_model" in entry:
            models.append(entry["default_model"])
        models.extend(entry.get("allowed_models", []))
    return {family for family in map(_model_family, models) if family is not None}, []


def _normative_docs(root: Path) -> list[tuple[str, Path]]:
    docs: dict[str, Path] = {}
    for pattern in NORMATIVE_DOC_GLOBS:
        for path in root.glob(pattern):
            label = path.relative_to(root).as_posix()
            if path.is_file() and not label.startswith(NON_NORMATIVE_DOC_PREFIXES):
                docs[label] = path
    return sorted(docs.items())


def check_model_names(root: Path) -> list[str]:
    """Normative docs may name a model only if its family is configured in
    developer-routes.json for a route or a review/debug role.

    #2302: any model of a configured family passes, whether or not it is the
    route default or an allowed_models entry, so a same-family model switch
    needs no rule-file change. A model of an unconfigured family still fails.
    Only model-shaped names are scanned; dispatch states, counts and worker
    IDs such as claude-reviewer or gw-agent are not model names.
    """
    families, findings = _configured_families(root)
    if families is None:
        return findings
    for label, path in _normative_docs(root):
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            findings.append(_finding(label, "FILE_INVALID", type(exc).__name__))
            continue
        names = {match.group(0) for match in MODEL_NAME.finditer(text)}
        findings.extend(
            _finding(label, "MODEL_NOT_ALLOWED", name)
            for name in sorted(names)
            if _model_family(name) not in families
        )
    return findings


def check(repo: str | Path = REPO) -> list[str]:
    """Return one file/kind/value finding per guidance drift problem."""
    root = Path(repo)
    config, findings = _load_config(root / CONFIG_PATH)
    if config is None:
        return findings
    findings.extend(check_rule_files(root))
    findings.extend(check_model_names(root))

    sources: dict[str, str] = {}
    for name in ("AGENTS.md", "CLAUDE.md"):
        path = root / name
        try:
            content = path.read_bytes()
            sources[name] = content.decode("utf-8")
        except FileNotFoundError:
            findings.append(_finding(name, "FILE_MISSING", "file not found"))
            continue
        except (OSError, UnicodeError) as exc:
            findings.append(_finding(name, "FILE_INVALID", type(exc).__name__))
            continue
        digest = hashlib.sha256(content).hexdigest()
        if digest != config["hashes"][name]:
            findings.append(_finding(name, "HASH_STALE", digest))

    if "AGENTS.md" not in sources or "CLAUDE.md" not in sources:
        return list(dict.fromkeys(findings))

    hard_values = _hard_values(sources["AGENTS.md"])
    codex_only = {entry["value"] for entry in config["codex_only"]}
    normalized_hard_values = {_comparison_value(value) for value in hard_values}
    exceptions = {_comparison_value(value) for value in codex_only}
    for value in sorted(codex_only):
        if _comparison_value(value) in normalized_hard_values:
            continue
        findings.append(_finding("tools/llmtool/guidance-drift.json", "STALE_EXCEPTION", value))
    if CLAUDE_IMPORTS_AGENTS.search(sources["CLAUDE.md"]):
        # #1502 E6: CLAUDE.md imports AGENTS.md, so Claude reads every AGENTS.md
        # hard value through the import; only the hash pin and model rules apply.
        return list(dict.fromkeys(findings))
    claude_values = {_comparison_value(value) for value in _hard_values(sources["CLAUDE.md"])}
    for value in sorted(hard_values):
        if _comparison_value(value) in claude_values or _comparison_value(value) in exceptions:
            continue
        findings.append(_finding("AGENTS.md", "MISSING_IN_CLAUDE", value))
    return list(dict.fromkeys(findings))


def main() -> int:
    findings = check()
    for finding in findings:
        print(finding)
    return int(bool(findings))


if __name__ == "__main__":
    raise SystemExit(main())
