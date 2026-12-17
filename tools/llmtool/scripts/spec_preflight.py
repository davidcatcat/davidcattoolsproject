#!/usr/bin/env python3
"""Screen a PM dispatch spec shaped as request, summary, goal, acceptance, optional route and risk.

#3330 new-task CLI action rule: when the goal or an acceptance item uses a
fixed phrase for adding a new task sub-command or CLI action (such as "new
task sub-command", "new task CLI action", or "add a new task command") and the
spec does not list tools/llmtool/llmtool/cli.py in its write paths, preflight
fails with the single label new_task_cli_action_write_missing. The rule is
deterministic text matching on the spec's goal and acceptance fields only; it
never reads repository code to decide.

#3404 publish-time value rule: when the goal or an acceptance item asks the
Developer to compute, update, refresh, or write the guidance-drift.json hash or
any hash or digest (including sha256) of AGENTS.md or CLAUDE.md, preflight fails
with the single label publish_time_value_requested. The rule is deterministic
text matching on the spec's goal and acceptance fields only; limits text and
write paths are not scanned, and it never reads repository code to decide.
"""

from __future__ import annotations

import ast
import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any


LLMTOOL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LLMTOOL_ROOT))

from llmtool import test_layout  # noqa: E402
from llmtool.errors import LLMToolError  # noqa: E402
from llmtool.repair_policy import load_policy  # noqa: E402
from llmtool.task_submission_cli import (  # noqa: E402
    REQUEST_LIMIT,
    RESPONSE_LIMIT,
    _read_pm_record_input,
    _screen_text,
    _strict_json_object,
)

# #2006: task repair adds one bounded item and record-pm allows 16, so keep one free.
REPAIR_ROOM_MAX_ACCEPTANCE = 15

# #1502 WP-G subtraction (c6957703194): a spec must not carry the answer text, so
# any spec with an 'edits' field is refused, whatever its value.
EDITS_FORBIDDEN_CODE = "EDITS_FORBIDDEN"
EDITS_FORBIDDEN_MESSAGE = (
    "spec field 'edits' is not allowed (#1502 WP-G): a spec must not carry the answer text"
)


def has_edits_field(spec: dict[str, Any]) -> bool:
    """True when the spec carries an 'edits' key, even if its value is null or empty."""
    return "edits" in spec


def check_ascii(spec: dict[str, Any]) -> list[str]:
    """#2099: gw-agent copies non-ASCII text unreliably; fixed labels of fields that have any."""
    if spec.get("provider") != "gw-agent":
        return []
    fields = [("goal", spec.get("goal"))]
    fields += [(f"acceptance[{i}]", item) for i, item in enumerate(spec.get("acceptance") or [])]
    return [f"{label}_non_ascii" for label, value in fields
            if isinstance(value, str) and not value.isascii()]


_OPEN, _CLOSE = "([{", ")]}"
_JSON_STRING = re.compile(r'"(?:[^"\\]|\\.)*"')


def _ends_inside_open_bracket(line: str) -> bool:
    """True when a line leaves a bracket open; strings and # comments after a space are skipped."""
    depth, quote, escaped, prev = 0, None, False, " "
    for char in line:
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
        elif char in "'\"":
            quote = char
        elif char == "#" and prev.isspace():
            break
        elif char in _OPEN:
            depth += 1
        elif char in _CLOSE:
            depth = max(depth - 1, 0)
        prev = char
    return depth > 0


def _quoted_lines(text: str) -> list[str]:
    """Lines of each JSON string literal in text; specs quote file lines this way."""
    lines: list[str] = []
    for match in _JSON_STRING.finditer(text):
        try:
            value = json.loads(match.group(0))
        except ValueError:
            continue
        lines.extend(value.split("\n"))
    return lines


def check_open_bracket_ends(spec: dict[str, Any]) -> list[str]:
    """#2124: gw-agent closes a bracket that a spec line leaves open; fixed labels only.

    It checks each JSON string literal in acceptance items, quoted old and new
    lines alike. It works line by line, so a line inside a triple-quoted string
    can be refused; that fails closed. Unquoted acceptance prose is not checked.
    """
    if spec.get("provider") != "gw-agent":
        return []
    fields = [(f"acceptance[{i}]", item) for i, item in enumerate(spec.get("acceptance") or [])]
    texts = [(label, _quoted_lines(item)) for label, item in fields if isinstance(item, str)]
    found = [label for label, lines in texts if any(map(_ends_inside_open_bracket, lines))]
    return [label + "_open_bracket_line_end" for label in found]


def check(spec: dict[str, Any]) -> list[str]:
    """Return fixed failure labels; never include untrusted field values."""
    failures: list[str] = []
    # #2281 limit row 8: goal and acceptance items have no own byte cap; the
    # response bound holds, and the record-pm check below screens the whole response.
    for label, value, limit in (
        ("request", spec["request"], REQUEST_LIMIT),
        ("summary", spec["summary"], 2048),
        ("goal", spec["goal"], RESPONSE_LIMIT),
    ):
        try:
            _screen_text(value, limit)
        except LLMToolError:
            failures.append(label)

    acceptance = spec["acceptance"]
    if not 1 <= len(acceptance) <= 16:
        failures.append("acceptance_count")
    for index, item in enumerate(acceptance):
        try:
            _screen_text(item, RESPONSE_LIMIT)
        except LLMToolError:
            failures.append(f"acceptance[{index}]")

    if failures:
        return failures

    response = json.dumps({
        "schema_version": 1,
        "summary": spec["summary"],
        "developer_assignment": {
            "route": spec.get("route", "codex"),
            "risk": spec.get("risk", "LOW"),
            "goal": spec["goal"],
            "acceptance": acceptance,
        },
    })
    envelope = json.dumps({"request": spec["request"], "response": response})
    try:
        _read_pm_record_input(io.BytesIO(envelope.encode("utf-8")))
    except LLMToolError:
        failures.append("response")
    failures.extend(check_new_task_cli_action(spec))
    failures.extend(check_publish_time_value_requested(spec))
    return failures


# #1570: a home LLM that must find an anchor in a long file reads it in large
# chunks and can exhaust its context (Task 1e61753d), so a gw-agent spec that
# writes a long file is refused. The 'edits' line hints are gone with #1502 WP-G.
DEFAULT_LARGE_FILE_LINES = 2000
# #2281 limit table row 2: the threshold is configurable. It comes from the
# trusted checkout's policy.json through the same loader as every other limit.
# An absent key keeps the #1570 default; an invalid policy is refused instead of
# falling back silently.
LARGE_FILE_LINES_KEY = "spec_preflight_large_file_lines"


def large_file_lines() -> int:
    """The gw-agent large-file line threshold from the trusted policy.json."""
    return load_policy().get(LARGE_FILE_LINES_KEY, DEFAULT_LARGE_FILE_LINES)


# WP-120L (#120): the home LLM ladder runs from T1 to T7 (T7: #289 comment c7675500905).
LADDER_MAX_TIER = 7


def _row_tier(value, route):
    """Return the int tier of a ladder row for this route, or None."""
    if route is None:
        return value if type(value) is int else None
    prefix = route + '-'
    if isinstance(value, str) and value.startswith(prefix) and value[len(prefix):].isdigit():
        return int(value[len(prefix):])
    return None


def ladder_tier(entries, max_tier=LADDER_MAX_TIER, route=None):
    """Return (tier, streak, stable) from home LLM ladder log entries, oldest first.

    Only entries whose int tier equals the current tier count. Three first-try
    SOLVED in a row promote one tier, never above max_tier; two failures at a
    tier drop one tier, never below 1. stable is True when the tier is max_tier
    and its streak is at least 3. route None counts int tiers; a route such as
    'gw-agent' counts only rows whose tier is '<route>-N'.
    """
    tier, streak, failures = 1, 0, 0
    # Count only the newest real row per task; CORRECTION and note rows are annotations.
    kept = [e for e in entries if isinstance(e, dict) and not str(e.get("kind", "")).startswith(("CORRECTION", "note"))]
    last = {e.get("task"): i for i, e in enumerate(kept) if e.get("task")}
    entries = [e for i, e in enumerate(kept) if not e.get("task") or last[e.get("task")] == i]
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        row_tier = _row_tier(entry.get("tier"), route)
        if row_tier is None or row_tier != tier:
            continue
        outcome = str(entry.get("outcome", ""))
        if outcome.startswith("UNAVAILABLE"):
            # A VPN or provider outage neither counts nor breaks a streak.
            continue
        if outcome.startswith("SOLVED") and entry.get("attempts") == 1:
            streak += 1
            if streak >= 3 and tier < max_tier:
                tier, streak, failures = tier + 1, 0, 0
        elif outcome.startswith("FAILED"):
            streak, failures = 0, failures + 1
            if failures >= 2 and tier > 1:
                tier, streak, failures = tier - 1, 0, 0
        else:
            streak = 0
    return tier, streak, tier == max_tier and streak >= 3


# limits per tier as (files written, context bytes, gw-agent turns)
LADDER_SIZES = {1: (1, 1536, 6), 2: (1, 3072, 10), 3: (2, 6144, 12), 4: (3, 10240, 16),
                5: (4, 16384, 16), 6: (5, 24576, 16), 7: (6, 32768, 24)}

REPO_PATH_PATTERN = re.compile(
    r"(?<![a-zA-Z0-9_./-])"
    r"((?:tools|scripts|docs|\.claude)/[a-zA-Z0-9_/-]+(?:\.[a-zA-Z0-9_/-]+)*\.(?:py|md|json))"
    r"(?![a-zA-Z0-9_/-]|\.[a-zA-Z0-9])"
)


def _norm_path(path: Any) -> str:
    if not isinstance(path, str):
        return ""
    return path.replace("\\", "/").removeprefix("./")


# #3330: the one write path a new task CLI action or sub-command needs.
CLI_WRITE_PATH = "tools/llmtool/llmtool/cli.py"
NEW_TASK_CLI_ACTION_LABEL = "new_task_cli_action_write_missing"

_TASK_CLI_NOUN = r"(?:sub[\s-]?command|command|action|verb)"
_NEW_TASK_CLI_ACTION = re.compile(
    r"(?:"
    r"\bnew\s+task\s+(?:cli\s+)?" + _TASK_CLI_NOUN + r"\b"
    r"|"
    r"\b(?:add|adds|adding|introduce|introduces|introducing|create|creates|creating"
    r"|implement|implements|implementing)\s+"
    r"(?:(?:a|an|the)\s+)?new\s+task\s+(?:cli\s+)?" + _TASK_CLI_NOUN + r"\b"
    r")",
    re.IGNORECASE,
)


def check_new_task_cli_action(spec: dict[str, Any]) -> list[str]:
    """#3330: a new task CLI action needs cli.py in write.

    The fixed label is returned when the goal or an acceptance item matches the
    text patterns for a new task sub-command or CLI action and the write paths
    do not include tools/llmtool/llmtool/cli.py. Only the spec text is read.
    """
    writes = _spec_paths(spec, "write", "write_paths")
    if any(isinstance(w, str) and _norm_path(w) == CLI_WRITE_PATH for w in writes):
        return []
    fields = [spec.get("goal")]
    fields.extend(spec.get("acceptance") or [])
    if any(isinstance(value, str) and _NEW_TASK_CLI_ACTION.search(value) for value in fields):
        return [NEW_TASK_CLI_ACTION_LABEL]
    return []


# #3404: guidance-drift.json hashes are refreshed at publish by task_advance.
PUBLISH_TIME_VALUE_REQUESTED_LABEL = "publish_time_value_requested"

_PUBLISH_VALUE_VERB = (
    r"(?:compute|computes|computing|update|updates|updating"
    r"|refresh|refreshes|refreshing|write|writes|writing)"
)
_GUIDANCE_HASH_TARGET = r"(?:guidance-drift\.json|AGENTS\.md|CLAUDE\.md)"
_HASH_VALUE_NOUN = r"(?:hash(?:es)?|digest(?:s)?|sha[-_]?256)"
_CLAUSE_GAP = r"(?:(?!\.\s).){0,80}?"

_PUBLISH_TIME_VALUE_PATTERN = re.compile(
    r"\b" + _PUBLISH_VALUE_VERB + r"\b" + _CLAUSE_GAP + r"(?:"
    r"\b" + _GUIDANCE_HASH_TARGET + r"\b" + _CLAUSE_GAP + r"\b" + _HASH_VALUE_NOUN + r"\b"
    r"|"
    r"\b" + _HASH_VALUE_NOUN + r"\b" + _CLAUSE_GAP + r"\b" + _GUIDANCE_HASH_TARGET + r"\b"
    r")",
    re.IGNORECASE | re.DOTALL,
)


def check_publish_time_value_requested(spec: dict[str, Any]) -> list[str]:
    """#3404: refuse specs asking the Developer for publish-time guidance hashes.

    Only the goal and acceptance fields are scanned; limits text and write
    paths are ignored, and no repository code is read.
    """
    fields = [spec.get("goal")]
    fields.extend(spec.get("acceptance") or [])
    if any(
        isinstance(value, str) and _PUBLISH_TIME_VALUE_PATTERN.search(value)
        for value in fields
    ):
        return [PUBLISH_TIME_VALUE_REQUESTED_LABEL]
    return []


_LLMTOOL_PKG_PREFIX = "tools/llmtool/llmtool/"


def _resolve_llmtool_module_candidates(parts: list[str]) -> str | None:
    if not parts or any(p in ("", ".", "..") for p in parts):
        return None
    candidate = Path("tools/llmtool", *parts).with_suffix(".py").as_posix()
    if candidate.startswith(_LLMTOOL_PKG_PREFIX):
        return candidate
    return None


def _collect_llmtool_imports(source: str, file_rel: str) -> set[str]:
    """Return candidate tools/llmtool/llmtool/<name>.py paths directly imported by source."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set()

    candidates: set[str] = set()
    file_dir = Path(file_rel).parent

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "llmtool" or alias.name.startswith("llmtool."):
                    cand = _resolve_llmtool_module_candidates(alias.name.split("."))
                    if cand is not None:
                        candidates.add(cand)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                if node.module is None:
                    continue
                if node.module != "llmtool" and not node.module.startswith("llmtool."):
                    continue
                mod_parts = node.module.split(".")
                cand = _resolve_llmtool_module_candidates(mod_parts)
                if cand is not None:
                    candidates.add(cand)
                for alias in node.names:
                    if alias.name == "*":
                        continue
                    sub_cand = _resolve_llmtool_module_candidates(
                        mod_parts + alias.name.split(".")
                    )
                    if sub_cand is not None:
                        candidates.add(sub_cand)
            else:
                up = node.level - 1
                if up > len(file_dir.parts):
                    continue
                base_dir = file_dir if up == 0 else file_dir.parents[up - 1]
                mod_parts = node.module.split(".") if node.module else []
                if mod_parts and all(p not in ("", ".", "..") for p in mod_parts):
                    rel_path = base_dir.joinpath(*mod_parts).with_suffix(".py").as_posix()
                    if rel_path.startswith(_LLMTOOL_PKG_PREFIX):
                        candidates.add(rel_path)
                for alias in node.names:
                    if alias.name == "*":
                        continue
                    alias_parts = alias.name.split(".")
                    if any(p in ("", ".", "..") for p in alias_parts):
                        continue
                    rel_path = (
                        base_dir.joinpath(*mod_parts, *alias_parts)
                        .with_suffix(".py")
                        .as_posix()
                    )
                    if rel_path.startswith(_LLMTOOL_PKG_PREFIX):
                        candidates.add(rel_path)
    return candidates


def _check_read_import_closure(
    writes: list[Any], reads: list[Any], repo_dir: Path
) -> list[str]:
    """Check that direct in-package llmtool imports of existing .py write files are in read."""
    read_set = {_norm_path(r) for r in reads if isinstance(r, str)}
    missing: set[str] = set()
    try:
        repo_resolved = repo_dir.resolve()
    except OSError:
        return []

    for raw_write in writes:
        if not isinstance(raw_write, str):
            continue
        norm = _norm_path(raw_write)
        if not norm.endswith(".py") or not _is_safe_rel_path(norm):
            continue
        target = repo_dir / norm
        try:
            target.resolve().relative_to(repo_resolved)
        except (OSError, ValueError):
            continue
        if not target.is_file():
            continue
        try:
            source = target.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        for candidate in _collect_llmtool_imports(source, norm):
            if candidate not in read_set and (repo_dir / candidate).is_file():
                missing.add(candidate)

    return [f"read_import_closure_missing:{path}" for path in sorted(missing)]


def _test_folders() -> tuple[tuple[str, ...], tuple[str, ...]]:
    layout = test_layout.default_layout()
    unit_dirs = tuple(f"{folder}/" for folder in layout.unittest_dirs)
    unit_set = set(layout.unittest_dirs)
    script_dirs = tuple(
        f"{folder}/" for folder in layout.search_dirs
        if folder not in unit_set
    )
    return unit_dirs, script_dirs


def check_read_scope(
    spec: dict[str, Any],
    repo: str | Path,
    *,
    advice_items: list[dict[str, Any]] | None = None,
) -> list[str]:
    """Check read scope covers acceptance paths and tests when --repo is given."""
    repo_dir = Path(repo)
    raw_writes = spec.get("write")
    if not isinstance(raw_writes, list):
        raw_writes = spec.get("write_paths")
    writes = raw_writes if isinstance(raw_writes, list) else []

    raw_reads = spec.get("read")
    if not isinstance(raw_reads, list):
        raw_reads = spec.get("read_paths")
    reads = raw_reads if isinstance(raw_reads, list) else []

    acceptance = spec.get("acceptance") if isinstance(spec.get("acceptance"), list) else []

    failures: list[str] = []

    unit_dirs, script_dirs = _test_folders()
    code_writes = [
        _norm_path(w) for w in writes
        if isinstance(w, str)
        and _norm_path(w).endswith(".py")
        and (_norm_path(w).startswith("tools/") or _norm_path(w).startswith("scripts/"))
        and not any(_norm_path(w).startswith(test_dir) for test_dir in unit_dirs)
    ]
    if code_writes:
        test_dirs = list(unit_dirs)
        for script_dir in script_dirs:
            # #2206 follow-up: monitor code in scripts/ keeps its tests in scripts/test_*.py;
            # accept those only when every code write is under scripts/.
            if all(w.startswith(script_dir) for w in code_writes):
                test_dirs.append(script_dir)
        has_test_module = any(
            isinstance(r, str)
            and _norm_path(r).startswith(test_dir + "test_")
            and _norm_path(r).endswith(".py")
            and "/" not in _norm_path(r)[len(test_dir + "test_"):]
            and (repo_dir / _norm_path(r)).is_file()
            for r in reads
            for test_dir in test_dirs
        )
        if not has_test_module:
            failures.append("read_no_test_module")

    read_write_set = {
        _norm_path(p) for p in reads if isinstance(p, str)
    } | {
        _norm_path(p) for p in writes if isinstance(p, str)
    }
    missing_acceptance_path = False
    for item in acceptance:
        if not isinstance(item, str):
            continue
        for path in REPO_PATH_PATTERN.findall(item):
            if _norm_path(path) not in read_write_set:
                missing_acceptance_path = True
                break
        if missing_acceptance_path:
            break
    if missing_acceptance_path:
        failures.append("acceptance_path_not_in_read")

    write_set = {_norm_path(p) for p in writes if isinstance(p, str)}
    missing_read_path = any(
        isinstance(r, str)
        and _norm_path(r) not in write_set
        and not (repo_dir / _norm_path(r)).exists()
        for r in reads
    )
    if missing_read_path:
        failures.append("read_path_missing")

    failures.extend(_check_read_import_closure(writes, reads, repo_dir))

    resolved_advice = (
        _scope_advice_items(spec, repo_dir) if advice_items is None else advice_items
    )
    for path in _blocking_companion_read_paths(spec, resolved_advice):
        failures.append(f"companion_read_missing:{path}")

    return failures


# #2005: the ladder sizes a new file as T4 (.claude/skills/company-llm-delegation/SKILL.md).
NEW_FILE_MIN_TIER = 4

PACKET_EVIDENCE_KEYS = (
    "context_file",
    "context_files",
    "packet_file",
    "packet_files",
    "initial_packet",
    "packet",
    "repair_evidence",
    "repair_evidence_file",
    "repair_evidence_files",
    "evidence_file",
    "evidence_files",
    "evidence",
    "findings_file",
    "repair_findings",
    "review_findings",
    "diff_file",
)


def _spec_paths(spec: dict[str, Any], primary: str, fallback: str) -> list[Any]:
    raw = spec.get(primary)
    if not isinstance(raw, list):
        raw = spec.get(fallback)
    return raw if isinstance(raw, list) else []


def _is_safe_rel_path(norm: str) -> bool:
    if not norm or norm.startswith("/"):
        return False
    parts = Path(norm).parts
    return not any(part in ("", ".", "..") for part in parts)


def _git_verify_base(repo_dir: Path, base: str) -> bool:
    if not base or base.startswith("-"):
        return False
    result = subprocess.run(
        ["git", "-C", str(repo_dir), "rev-parse", "--verify", "--quiet", f"{base}^{{tree}}"],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode == 0


def _git_blob_sizes(repo_dir: Path, base: str, paths: list[str]) -> dict[str, int] | None:
    if not paths:
        return {}
    payload = "".join(f"{base}:{path}\n" for path in paths)
    result = subprocess.run(
        ["git", "-C", str(repo_dir), "cat-file", "--batch-check"],
        input=payload,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return None
    lines = result.stdout.splitlines()
    if len(lines) != len(paths):
        return None
    sizes: dict[str, int] = {}
    for path, line in zip(paths, lines):
        parts = line.rsplit(" ", 2)
        if len(parts) == 3 and parts[1] == "blob" and parts[2].isdigit():
            sizes[path] = int(parts[2])
        elif line.endswith(" missing"):
            sizes[path] = -2
        else:
            sizes[path] = -1
    return sizes


def _measure_read_bytes(
    spec: dict[str, Any], repo_dir: Path, base: str | None
) -> tuple[int, str | None]:
    for key in ("read", "read_paths"):
        raw = spec.get(key)
        if raw is not None and not isinstance(raw, list):
            return 0, "read_path_unmeasurable"
    reads = _spec_paths(spec, "read", "read_paths")
    unique_reads: list[str] = []
    seen: set[str] = set()
    for raw in reads:
        if not isinstance(raw, str):
            return 0, "read_path_unmeasurable"
        norm = _norm_path(raw)
        if not _is_safe_rel_path(norm):
            return 0, "read_path_unmeasurable"
        norm = Path(norm).as_posix()
        if norm not in seen:
            seen.add(norm)
            unique_reads.append(norm)

    if not unique_reads:
        return 0, None

    write_set: set[str] = set()
    for raw in _spec_paths(spec, "write", "write_paths"):
        if isinstance(raw, str):
            norm = _norm_path(raw)
            if _is_safe_rel_path(norm):
                write_set.add(Path(norm).as_posix())

    if base is not None:
        sizes = _git_blob_sizes(repo_dir, base, unique_reads)
        if sizes is None:
            return 0, "read_path_unmeasurable"
        total = 0
        for norm in unique_reads:
            size = sizes.get(norm, -1)
            if size == -2 and norm in write_set:
                continue
            if size < 0:
                return 0, "read_path_unmeasurable"
            total += size
        return total, None

    total = 0
    try:
        repo_resolved = repo_dir.resolve()
    except OSError:
        return 0, "read_path_unmeasurable"
    for norm in unique_reads:
        target = repo_dir / norm
        try:
            target.resolve().relative_to(repo_resolved)
        except (OSError, ValueError):
            return 0, "read_path_unmeasurable"
        if not target.is_file():
            if norm in write_set and not target.exists() and not target.is_symlink():
                continue
            return 0, "read_path_unmeasurable"
        try:
            total += target.stat().st_size
        except OSError:
            return 0, "read_path_unmeasurable"
    return total, None


def _measure_file_part(value: Any, repo_dir: Path) -> tuple[int, str | None]:
    if value is None:
        return 0, None
    if isinstance(value, str):
        if not value or not value.strip():
            return 0, "packet_file_unmeasurable"
        if os.path.isabs(value):
            try:
                if os.path.isfile(value):
                    return os.path.getsize(value), None
            except OSError:
                return 0, "packet_file_unmeasurable"
            return 0, "packet_file_unmeasurable"
        norm = _norm_path(value)
        if not _is_safe_rel_path(norm):
            return 0, "packet_file_unmeasurable"
        candidate = repo_dir / norm
        try:
            repo_resolved = repo_dir.resolve()
            candidate.resolve().relative_to(repo_resolved)
            if candidate.is_file():
                return candidate.stat().st_size, None
        except (OSError, ValueError):
            return 0, "packet_file_unmeasurable"
        return 0, "packet_file_unmeasurable"
    if isinstance(value, list):
        total = 0
        for item in value:
            if item is None:
                return 0, "packet_file_unmeasurable"
            size, err = _measure_file_part(item, repo_dir)
            if err is not None:
                return 0, err
            total += size
        return total, None
    return 0, "packet_file_unmeasurable"


def _measure_part(value: Any, repo_dir: Path) -> int:
    if value is None:
        return 0
    if isinstance(value, str):
        if not value:
            return 0
        if os.path.isabs(value):
            try:
                if os.path.isfile(value):
                    return os.path.getsize(value)
            except OSError:
                return len(value.encode("utf-8"))
            return len(value.encode("utf-8"))
        candidate = repo_dir / value
        try:
            if candidate.is_file():
                return candidate.stat().st_size
        except OSError:
            return len(value.encode("utf-8"))
        return len(value.encode("utf-8"))
    if isinstance(value, list):
        return sum(_measure_part(item, repo_dir) for item in value)
    if isinstance(value, dict):
        return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))
    return 0


def _measure_packet_parts(spec: dict[str, Any], repo_dir: Path) -> tuple[int, str | None]:
    total = 0
    for key in PACKET_EVIDENCE_KEYS:
        if key in spec:
            if key.endswith(("_file", "_files")):
                size, err = _measure_file_part(spec[key], repo_dir)
                if err is not None:
                    return 0, err
                total += size
            else:
                total += _measure_part(spec[key], repo_dir)
    return total, None


def _has_new_write_file(writes: list[Any], repo: Path, base: str | None) -> bool:
    str_writes = [_norm_path(w) for w in writes if isinstance(w, str)]
    if not str_writes:
        return False
    if base is not None:
        if not _git_verify_base(repo, base):
            return True
        safe_writes = [Path(w).as_posix() for w in str_writes if _is_safe_rel_path(w)]
        sizes = _git_blob_sizes(repo, base, safe_writes)
        if sizes is None:
            return True
        return any(
            not _is_safe_rel_path(w) or sizes.get(Path(w).as_posix(), -1) < 0
            for w in str_writes
        )
    return any(not (repo / w).is_file() for w in str_writes)


def _match_tier(spec, context_bytes=0, repo=None) -> int | None:
    agent = spec.get("provider") == "gw-agent"
    if agent:
        writes = _spec_paths(spec, "write", "write_paths")
        reads = _spec_paths(spec, "read", "read_paths")
    else:
        raw_writes = spec.get("write")
        writes = raw_writes if isinstance(raw_writes, list) else []
        raw_reads = spec.get("read")
        reads = raw_reads if isinstance(raw_reads, list) else []
    turns = len(reads) + 2 * len(writes) + 1
    tier = None
    for candidate in sorted(LADDER_SIZES):
        files, limit_bytes, turn_limit = LADDER_SIZES[candidate]
        if len(writes) <= files and context_bytes <= limit_bytes and (not agent or turns <= turn_limit):
            tier = candidate
            break
    if tier is None:
        return None
    base = None
    if agent:
        raw_base = spec.get("base")
        base = raw_base.strip() if isinstance(raw_base, str) and raw_base.strip() else None
    if repo is not None and _has_new_write_file(writes, Path(repo), base):
        tier = max(tier, NEW_FILE_MIN_TIER)
    return min(tier, LADDER_MAX_TIER)


def spec_tier(spec, context_bytes=0, repo=None):
    """Return the smallest ladder tier whose limits fit the spec: write count,
    context bytes, and (for gw-agent specs) turn count; LADDER_MAX_TIER if none fits.
    If repo is given and any write path does not exist under repo (or spec base),
    return at least NEW_FILE_MIN_TIER."""
    matched = _match_tier(spec, context_bytes=context_bytes, repo=repo)
    return LADDER_MAX_TIER if matched is None else matched


def _scope_advice_items(spec: dict[str, Any], repo_dir: Path) -> list[dict[str, Any]]:
    """#3349/#3548: delegate-time scope advice items for a spec; any error gives []."""
    try:
        from llmtool import read_scope_advice

        writes = _spec_paths(spec, "write", "write_paths")
        reads = _spec_paths(spec, "read", "read_paths")
        provider = spec.get("provider")
        return read_scope_advice.spec_advice_items(
            root=repo_dir,
            read_paths=[_norm_path(p) for p in reads if isinstance(p, str)],
            write_paths=[_norm_path(p) for p in writes if isinstance(p, str)],
            texts=[spec.get("goal"), spec.get("acceptance")],
            provider=provider if isinstance(provider, str) else None,
        )
    except Exception:
        return []


def _blocking_companion_read_paths(
    spec: dict[str, Any], items: list[dict[str, Any]]
) -> list[str]:
    """#3548: missing companion read paths from the same rule task delegate uses."""
    try:
        from llmtool import read_scope_advice

        writes = _spec_paths(spec, "write", "write_paths")
        reads = _spec_paths(spec, "read", "read_paths")
        return read_scope_advice.blocking_companion_read_paths(
            items,
            read_paths=[_norm_path(p) for p in reads if isinstance(p, str)],
            write_paths=[_norm_path(p) for p in writes if isinstance(p, str)],
        )
    except Exception:
        return []


def scope_advice_lines(
    spec: dict[str, Any],
    repo_dir: Path,
    *,
    items: list[dict[str, Any]] | None = None,
) -> list[str]:
    """#3349: the delegate-time scope advice for a spec, as advisory lines.

    The lines carry only fixed kinds, repository paths and fixed notes. Any
    error gives no lines, so the advice never changes a preflight result.
    """
    try:
        resolved_items = _scope_advice_items(spec, repo_dir) if items is None else items
        lines = []
        for value in resolved_items:
            line = "SPEC_PREFLIGHT_ADVICE:" + str(value["kind"])
            if value.get("path"):
                line += " " + str(value["path"])
            if value.get("note"):
                line += ": " + str(value["note"])
            lines.append(line)
        return lines
    except Exception:
        return []


def print_scope_advice(
    spec: dict[str, Any],
    repo_dir: Path,
    *,
    items: list[dict[str, Any]] | None = None,
) -> None:
    """Print the advisory lines on stderr; stdout and the exit status stay as they were."""
    for line in scope_advice_lines(spec, repo_dir, items=items):
        print(line, file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    ladder_log: str | None = None
    repo_dir: Path = Path.cwd()
    repo_given = False
    spec_path: str | None = None

    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--ladder":
            if i + 1 >= len(args):
                print("SPEC_PREFLIGHT_INVALID")
                return 2
            ladder_log = args[i + 1]
            i += 2
        elif arg == "--repo":
            if i + 1 >= len(args):
                print("SPEC_PREFLIGHT_INVALID")
                return 2
            repo_dir = Path(args[i + 1])
            repo_given = True
            i += 2
        elif arg.startswith("-"):
            print("SPEC_PREFLIGHT_INVALID")
            return 2
        else:
            if spec_path is not None:
                print("SPEC_PREFLIGHT_INVALID")
                return 2
            spec_path = arg
            i += 1

    if spec_path is None:
        print("SPEC_PREFLIGHT_INVALID")
        return 2

    try:
        spec = _strict_json_object(Path(spec_path).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError, TypeError, RecursionError):
        print("SPEC_PREFLIGHT_INVALID")
        return 2

    if (not all(isinstance(spec.get(key), str) for key in ("request", "summary", "goal"))
            or not isinstance(spec.get("acceptance"), list)
            or not all(isinstance(item, str) for item in spec["acceptance"])):
        print("SPEC_PREFLIGHT_INVALID")
        return 2

    if has_edits_field(spec):
        print(f"SPEC_PREFLIGHT_INVALID:{EDITS_FORBIDDEN_CODE}")
        print(EDITS_FORBIDDEN_MESSAGE, file=sys.stderr)
        return 2

    failures = check(spec) + check_ascii(spec) + check_open_bracket_ends(spec)
    if failures:
        print("SPEC_PREFLIGHT_FAIL:" + ",".join(failures))
        return 1

    if len(spec["acceptance"]) > REPAIR_ROOM_MAX_ACCEPTANCE:
        print("SPEC_PREFLIGHT_WARN:ACCEPTANCE_NO_REPAIR_ROOM", file=sys.stderr)

    # #2281 limit row 2: an unreadable or invalid policy refuses fail closed;
    # there is no silent fallback to the default threshold.
    try:
        large_file_limit = large_file_lines()
    except LLMToolError:
        print("SPEC_PREFLIGHT_INVALID")
        return 2

    if spec.get("provider") == "gw-agent":
        for path in spec.get("write") or []:
            target = repo_dir / path if isinstance(path, str) else None
            if (target is not None and target.is_file() and
                    target.read_bytes().count(b"\n") >= large_file_limit):
                print("SPEC_PREFLIGHT_INVALID:EDIT_LINE_HINT_MISSING:-1")
                return 2

    if repo_given:
        advice_items = _scope_advice_items(spec, repo_dir)
        print_scope_advice(spec, repo_dir, items=advice_items)
        scope_failures = check_read_scope(spec, repo=repo_dir, advice_items=advice_items)
        if scope_failures:
            print("SPEC_PREFLIGHT_FAIL:" + ",".join(scope_failures))
            return 1

    is_gw_agent = spec.get("provider") == "gw-agent"
    required: int | None = None
    if is_gw_agent:
        if not repo_given or not repo_dir.is_dir():
            print("SPEC_PREFLIGHT_FAIL:trusted_root_missing")
            return 1

        base: str | None = None
        if "base" in spec and spec["base"] is not None:
            if not isinstance(spec["base"], str) or not spec["base"].strip():
                print("SPEC_PREFLIGHT_FAIL:invalid_base")
                return 1
            base = spec["base"].strip()
            if not _git_verify_base(repo_dir, base):
                print("SPEC_PREFLIGHT_FAIL:invalid_base")
                return 1

        read_bytes, read_error = _measure_read_bytes(spec, repo_dir, base)
        if read_error is not None:
            print(f"SPEC_PREFLIGHT_FAIL:{read_error}")
            return 1

        packet_bytes, packet_error = _measure_packet_parts(spec, repo_dir)
        if packet_error is not None:
            print(f"SPEC_PREFLIGHT_FAIL:{packet_error}")
            return 1

        context_bytes = read_bytes + packet_bytes
        required = _match_tier(spec, context_bytes, repo=repo_dir)
        if required is None and ladder_log is None:
            print(f"SPEC_LADDER_TIER_EXCEEDED:required=beyond_t7,max={LADDER_MAX_TIER}")
            return 2

    if ladder_log is None:
        print("SPEC_PREFLIGHT_OK")
        return 0

    # Ladder mode, only reached after check(spec) passed.
    try:
        log_text = Path(ladder_log).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        print("SPEC_PREFLIGHT_INVALID")
        return 2

    entries: list[dict[str, Any]] = []
    for line in log_text.splitlines():
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            entries.append(value)

    route = "gw-agent" if is_gw_agent else None
    current = ladder_tier(entries, route=route)[0]
    if not is_gw_agent:
        context_bytes = 0
        context_file = spec.get("context_file")
        if isinstance(context_file, str) and context_file:
            cf_path = Path(context_file)
            try:
                if cf_path.is_file():
                    context_bytes = cf_path.stat().st_size
            except OSError:
                context_bytes = 0
        required = spec_tier(spec, context_bytes, repo=repo_dir if repo_given else None)
        if required > current:
            print(f"SPEC_LADDER_TIER_EXCEEDED:required={required},current={current}")
            return 2
        print(f"SPEC_PREFLIGHT_OK:tier={required},current={current}")
        return 0

    if required is None:
        print(f"SPEC_LADDER_TIER_EXCEEDED:required=beyond_t7,max={LADDER_MAX_TIER},current={current}")
        return 2
    if required > current:
        print(f"SPEC_LADDER_TIER_EXCEEDED:required={required},current={current}")
        return 2
    print(f"SPEC_PREFLIGHT_OK:tier={required},current={current}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
