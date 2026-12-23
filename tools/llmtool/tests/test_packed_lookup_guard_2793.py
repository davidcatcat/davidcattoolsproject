"""Guard test for __file__-based lookups that leave the llmtool package folder (#2793)."""

from __future__ import annotations

import ast
from dataclasses import dataclass
import importlib.util
from pathlib import Path
import tempfile
import unittest

TOOLS_DIR = Path(__file__).resolve().parents[1]
LLMTOOL_PKG_DIR = TOOLS_DIR / "llmtool"
BUILD_TREE_PATH = TOOLS_DIR / "npm" / "build_tree.py"

FOUND_IN_PACKAGE = "FOUND_IN_PACKAGE"
CHECKOUT_ONLY = "CHECKOUT_ONLY"

_EXCLUDED_DIR_NAMES = frozenset({
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "node_modules",
    ".git",
    ".venv",
})

# Another package repairs _record_d6_result in task_advance.py, so both the
# present checkout-only state and the repaired package-compatible state are accepted.
TOLERATED_OPEN_REPAIRS = frozenset({
    ("llmtool/task_advance.py", "_record_d6_result"),
})


@dataclass(frozen=True)
class LookupEntry:
    mark: str
    reason: str
    packed_targets: tuple[str, ...] = ()


KNOWN_PACKED_LOOKUPS: dict[tuple[str, str], LookupEntry] = {
    ("llmtool/__init__.py", "_source_version"): LookupEntry(
        mark=FOUND_IN_PACKAGE,
        reason="Reads version from pyproject.toml, which build_tree packs at python/pyproject.toml.",
        packed_targets=("python/pyproject.toml",),
    ),
    ("llmtool/authorization_workflow_grant.py", "_grant_list_path"): LookupEntry(
        mark=CHECKOUT_ONLY,
        reason="Reads workflow-grants.json from the checkout root; not packed in the npm tree.",
    ),
    ("llmtool/authorization_workflow_grant.py", "_repository_root"): LookupEntry(
        mark=CHECKOUT_ONLY,
        reason="Resolves the repository checkout root relative to the module file; not packed.",
    ),
    ("llmtool/chat_tui.py", "_source_revision"): LookupEntry(
        mark=CHECKOUT_ONLY,
        reason="Reads .git revision from the checkout ancestor directory; checkout-only.",
    ),
    ("llmtool/developer_routes/__init__.py", "_default_route_config_path"): LookupEntry(
        mark=CHECKOUT_ONLY,
        reason="Looks up developer-routes.json in the checkout; not packed by build_tree.py.",
    ),
    ("llmtool/developer_routes/gw_agent.py", "<module>"): LookupEntry(
        mark=CHECKOUT_ONLY,
        reason="GATEWAY_SOURCE_DIR points to the home LLM gateway's Python source folder in a checkout.",
    ),
    ("llmtool/doctor.py", "_check_install_mode"): LookupEntry(
        mark=CHECKOUT_ONLY,
        reason="Checks for .git in checkout ancestor directory to distinguish checkout from installed mode.",
    ),
    ("llmtool/high_debug.py", "_lifecycle_script"): LookupEntry(
        mark=FOUND_IN_PACKAGE,
        reason="Uses script_candidate_dirs to locate d6_worktree_lifecycle.py, packed under python/llmtool/scripts/.",
        packed_targets=("python/llmtool/scripts/d6_worktree_lifecycle.py",),
    ),
    ("llmtool/owner_ask_stop_hook.py", "_import_scripts"): LookupEntry(
        mark=CHECKOUT_ONLY,
        reason="Adds checkout root to sys.path to import scripts.owner_ask_audit and scripts.pm_owner_marker.",
    ),
    ("llmtool/owner_exception.py", "default_replacement_map"): LookupEntry(
        mark=CHECKOUT_ONLY,
        reason="Loads scripts/redact_known_values.py from the checkout; not packed.",
    ),
    ("llmtool/project_cli.py", "_project_worktree_script"): LookupEntry(
        mark=FOUND_IN_PACKAGE,
        reason="Uses script_candidate_dirs to locate d6_worktree_lifecycle.py, packed under python/llmtool/scripts/.",
        packed_targets=("python/llmtool/scripts/d6_worktree_lifecycle.py",),
    ),
    ("llmtool/read_scope_advice.py", "route_size_limits"): LookupEntry(
        mark=CHECKOUT_ONLY,
        reason="Reads scripts/spec_preflight.py from the checkout; not packed.",
    ),
    ("llmtool/remote_test_part5.py", "<module>"): LookupEntry(
        mark=CHECKOUT_ONLY,
        reason="_MAC_MANIFEST and _TESTS_DIR point to ci/mac-modules.txt and tests/ in checkout.",
    ),
    ("llmtool/repair_policy_limits.py", "policy_path"): LookupEntry(
        mark=FOUND_IN_PACKAGE,
        reason="Checks parent.parent / 'policy.json' and parent / 'policy.json'; build_tree packs python/policy.json.",
        packed_targets=("python/policy.json",),
    ),
    ("llmtool/review_dispatch.py", "_helper_script"): LookupEntry(
        mark=FOUND_IN_PACKAGE,
        reason="Uses script_candidate_dirs for d6_worktree_lifecycle.py and claude_bg_dispatch.py, both packed.",
        packed_targets=(
            "python/llmtool/scripts/d6_worktree_lifecycle.py",
            "python/llmtool/scripts/claude_bg_dispatch.py",
        ),
    ),
    ("llmtool/sensitive_paths.py", "_list_path"): LookupEntry(
        mark=CHECKOUT_ONLY,
        reason="Reads sensitive-paths.json from the checkout; not packed.",
    ),
    ("llmtool/task_advance.py", "_ci_path_classes"): LookupEntry(
        mark=CHECKOUT_ONLY,
        reason="Loads scripts/ci_path_classes.py from the checkout; not packed.",
    ),
    ("llmtool/task_advance.py", "_record_d6_result"): LookupEntry(
        mark=CHECKOUT_ONLY,
        reason="OPEN: uses parents[1] / 'scripts' / 'd6_worktree_lifecycle.py', which is packed and wanted in the package.",
    ),
    ("llmtool/task_end_worktrees.py", "_lifecycle_remove"): LookupEntry(
        mark=FOUND_IN_PACKAGE,
        reason="Uses script_candidate_dirs to locate d6_worktree_lifecycle.py, packed under python/llmtool/scripts/.",
        packed_targets=("python/llmtool/scripts/d6_worktree_lifecycle.py",),
    ),
    ("llmtool/worker_dispatch.py", "_checkout_policy_path"): LookupEntry(
        mark=CHECKOUT_ONLY,
        reason="Reads worker-dispatch.json from checkout only when not in an installed layout.",
    ),
    ("llmtool/worker_dispatch.py", "_policy_candidates"): LookupEntry(
        mark=CHECKOUT_ONLY,
        reason="Includes checkout worker-dispatch.json candidate alongside installed/user locations.",
    ),
    ("llmtool/worker_dispatch.py", "_policy_path"): LookupEntry(
        mark=CHECKOUT_ONLY,
        reason="Includes checkout worker-dispatch.json candidate alongside installed/user locations.",
    ),
}


def _load_build_tree():
    spec = importlib.util.spec_from_file_location("llmtool_npm_build_tree", BUILD_TREE_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load {BUILD_TREE_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _iter_packed_llmtool_modules() -> list[Path]:
    modules: list[Path] = []
    for path in sorted(LLMTOOL_PKG_DIR.rglob("*.py")):
        rel_parts = path.relative_to(LLMTOOL_PKG_DIR).parts
        if any(part in _EXCLUDED_DIR_NAMES for part in rel_parts):
            continue
        modules.append(path)
    return modules


def _call_name(func: ast.AST) -> str | None:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _is_dotdot(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value == ".."


def _int_constant(node: ast.AST) -> int | None:
    if isinstance(node, ast.Constant) and type(node.value) is int:
        return node.value
    return None


def _expr_levels(node: ast.AST, env: dict[str, int], leave_threshold: int) -> int | None:
    """Return how many parent levels above __file__ this expression reaches, or None."""
    if isinstance(node, ast.Name):
        if node.id == "__file__":
            return 0
        return env.get(node.id)
    if isinstance(node, ast.IfExp):
        left = _expr_levels(node.body, env, leave_threshold)
        right = _expr_levels(node.orelse, env, leave_threshold)
        values = [v for v in (left, right) if v is not None]
        return max(values) if values else None
    if isinstance(node, ast.Attribute):
        base = _expr_levels(node.value, env, leave_threshold)
        if base is not None and node.attr == "parent":
            return base + 1
        return None
    if isinstance(node, ast.Subscript):
        if isinstance(node.value, ast.Attribute) and node.value.attr == "parents":
            base = _expr_levels(node.value.value, env, leave_threshold)
            idx = _int_constant(node.slice)
            if base is not None and idx is not None and idx >= 0:
                return base + idx + 1
        return None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        base = _expr_levels(node.left, env, leave_threshold)
        if base is not None:
            return base + 1 if _is_dotdot(node.right) else base
        return None
    if isinstance(node, ast.Call):
        name = _call_name(node.func)
        if name in ("script_candidate_dirs", "locate_resource"):
            for arg in list(node.args) + [kw.value for kw in node.keywords]:
                if _expr_levels(arg, env, leave_threshold) is not None:
                    return leave_threshold + 1
            return None
        if name in ("Path", "PurePath", "abspath", "realpath", "fspath", "str") and node.args:
            return _expr_levels(node.args[0], env, leave_threshold)
        if name == "dirname" and node.args:
            base = _expr_levels(node.args[0], env, leave_threshold)
            return base + 1 if base is not None else None
        if name == "join" and node.args:
            base = _expr_levels(node.args[0], env, leave_threshold)
            if base is not None:
                extra = sum(1 for arg in node.args[1:] if _is_dotdot(arg))
                return base + extra
            return None
        if isinstance(node.func, ast.Attribute):
            base = _expr_levels(node.func.value, env, leave_threshold)
            if base is not None and node.func.attr in (
                "resolve",
                "expanduser",
                "absolute",
                "with_name",
                "with_suffix",
                "with_stem",
            ):
                return base
            if base is not None and node.func.attr == "joinpath":
                extra = sum(1 for arg in node.args if _is_dotdot(arg))
                return base + extra
        return None
    return None


def _assign_targets(target: ast.AST, level: int | None, env: dict[str, int]) -> None:
    if level is None:
        return
    if isinstance(target, ast.Name):
        env[target.id] = max(env.get(target.id, 0), level)
    elif isinstance(target, (ast.Tuple, ast.List)):
        for elt in target.elts:
            _assign_targets(elt, level, env)


def _iter_scope_nodes(root: ast.AST):
    """Yield AST nodes within the current function/module scope without descending into nested defs."""
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        for child in ast.iter_child_nodes(node):
            if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                stack.append(child)


def _scan_statements(
    stmts: list[ast.stmt],
    env: dict[str, int],
    leave_threshold: int,
    *,
    in_function: bool,
) -> bool:
    """Return True if any statement in this scope builds a __file__ path leaving llmtool/."""
    found = False
    for stmt in stmts:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if in_function:
                continue
            if isinstance(stmt, ast.ClassDef):
                # Class body statements execute at module import time.
                if _scan_statements(stmt.body, env, leave_threshold, in_function=False):
                    found = True
            continue
        for node in _iter_scope_nodes(stmt):
            level = _expr_levels(node, env, leave_threshold)
            if level is not None and level > leave_threshold:
                found = True
        if isinstance(stmt, ast.Assign):
            level = _expr_levels(stmt.value, env, leave_threshold)
            for target in stmt.targets:
                _assign_targets(target, level, env)
        elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
            level = _expr_levels(stmt.value, env, leave_threshold)
            _assign_targets(stmt.target, level, env)
        elif isinstance(stmt, ast.If):
            if _scan_statements(stmt.body, dict(env), leave_threshold, in_function=in_function):
                found = True
            if _scan_statements(stmt.orelse, dict(env), leave_threshold, in_function=in_function):
                found = True
        elif isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
            if _scan_statements(stmt.body, dict(env), leave_threshold, in_function=in_function):
                found = True
            if _scan_statements(stmt.orelse, dict(env), leave_threshold, in_function=in_function):
                found = True
        elif isinstance(stmt, (ast.With, ast.AsyncWith)):
            for item in stmt.items:
                if item.optional_vars is not None:
                    level = _expr_levels(item.context_expr, env, leave_threshold)
                    _assign_targets(item.optional_vars, level, env)
            if _scan_statements(stmt.body, dict(env), leave_threshold, in_function=in_function):
                found = True
        elif isinstance(stmt, ast.Try):
            for body in (stmt.body, stmt.orelse, stmt.finalbody):
                if _scan_statements(body, dict(env), leave_threshold, in_function=in_function):
                    found = True
            for handler in stmt.handlers:
                if _scan_statements(handler.body, dict(env), leave_threshold, in_function=in_function):
                    found = True
    return found


def _find_escaping_file_lookups() -> set[tuple[str, str]]:
    hits: set[tuple[str, str]] = set()
    for path in _iter_packed_llmtool_modules():
        rel_path = path.relative_to(TOOLS_DIR).as_posix()
        subdir_depth = len(Path(rel_path).parts) - 2
        leave_threshold = subdir_depth + 1
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel_path)
        if _scan_statements(tree.body, {}, leave_threshold, in_function=False):
            hits.add((rel_path, "<module>"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if _scan_statements(node.body, {}, leave_threshold, in_function=True):
                    hits.add((rel_path, node.name))
    return hits


class PackedLookupGuard2793Test(unittest.TestCase):
    def test_known_packed_lookups_are_valid(self) -> None:
        for key, entry in KNOWN_PACKED_LOOKUPS.items():
            self.assertIn(entry.mark, (FOUND_IN_PACKAGE, CHECKOUT_ONLY), msg=f"Invalid mark for {key}")
            self.assertTrue(entry.reason.strip(), msg=f"Empty reason for {key}")
            if entry.mark == FOUND_IN_PACKAGE:
                self.assertTrue(
                    entry.packed_targets,
                    msg=f"{key} marked FOUND_IN_PACKAGE must list packed_targets",
                )

    def test_all_packed_lookup_places_are_classified_and_not_stale(self) -> None:
        found = _find_escaping_file_lookups()
        known = set(KNOWN_PACKED_LOOKUPS)

        unlisted = sorted(found - known)
        if unlisted:
            formatted = ", ".join(f"{file}::{func}" for file, func in unlisted)
            self.fail(
                "Found unlisted __file__ lookup(s) leaving the llmtool package folder: "
                f"{formatted}. Either make the lookup package-safe inside llmtool/, or "
                "register each (file, function) in KNOWN_PACKED_LOOKUPS in "
                "tests/test_packed_lookup_guard_2793.py with FOUND_IN_PACKAGE or "
                "CHECKOUT_ONLY and a short true reason (no line numbers)."
            )

        stale = sorted((known - found) - TOLERATED_OPEN_REPAIRS)
        if stale:
            formatted = ", ".join(f"{file}::{func}" for file, func in stale)
            self.fail(
                "Found stale entry/entries in KNOWN_PACKED_LOOKUPS that no longer "
                f"exist: {formatted}. Remove them from KNOWN_PACKED_LOOKUPS in "
                "tests/test_packed_lookup_guard_2793.py."
            )

    def test_found_in_package_targets_exist_in_built_package(self) -> None:
        build_tree = _load_build_tree()
        with tempfile.TemporaryDirectory() as tmpdir:
            pkg_dir = Path(tmpdir) / "pkg"
            build_tree.build_tree(TOOLS_DIR, pkg_dir)
            for (rel_path, func_name), entry in KNOWN_PACKED_LOOKUPS.items():
                if entry.mark != FOUND_IN_PACKAGE:
                    continue
                for target in entry.packed_targets:
                    target_path = pkg_dir / target
                    self.assertTrue(
                        target_path.is_file(),
                        msg=(
                            f"Packed target {target!r} for {rel_path}::{func_name} "
                            "was not found in the built package."
                        ),
                    )


if __name__ == "__main__":
    unittest.main()
