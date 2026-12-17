"""Tests for #3094 declared refusal code sets in registration planning."""

import ast
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import types
import unittest

from llmtool import (
    project_checks,
    project_files_read,
    project_register_plan,
    project_trust_schema,
    trust,
)
from llmtool.github_permission_summary import (
    PERMISSION_REFUSAL_CODES,
    REQUIRED_PROBES,
)
from llmtool.project_checks import PROJECT_CHECKS_REFUSAL_CODES
from llmtool.project_files_read import READER_REFUSAL_CODES
from llmtool.project_github_permissions import (
    AI_PERMISSION_EXCESSIVE,
    AI_PERMISSION_MISSING,
    OWNER_PERMISSION_MISSING,
    PASS,
)
from llmtool.project_register_plan import (
    REGISTER_PLAN_REFUSAL_CODES,
    build_register_plan,
)
from llmtool.trust import TRUST_REFUSAL_CODES, TrustError

LLMTOOL_DIR = Path(__file__).resolve().parents[1] / "llmtool"
SLUG = "example/synthetic"
ORIGIN = "https://github.com/example/synthetic.git"
REPOSITORY_ID = 4242
USER = {"login": "synthetic-user", "user_id": 7}
ALL_PASS = {name: (lambda project: PASS) for name in REQUIRED_PROBES}
REFUSAL_EXCEPTION_TYPES = {
    "TrustError",
    "RegisterPlanError",
    "ProjectKeyError",
    "ProjectRootStatError",
    "ProjectGitHubUserError",
}


def _no_legacy_file(home):
    raise TrustError("TRUST_MISSING")


def _unexpected_legacy_verify(legacy):
    raise AssertionError("no legacy file exists in this test")


def _fake_ref_format(branch, project):
    parts = branch.split("/")
    return not (
        ".." in branch or "@{" in branch or "//" in branch or
        branch.endswith((".", "/")) or
        any(part.startswith(".") or part.endswith(".lock") for part in parts)
    )


class DeclaredSetTests(unittest.TestCase):
    def test_declared_sets_are_public_frozensets_of_strings(self):
        for name, value in (
            ("TRUST_REFUSAL_CODES", TRUST_REFUSAL_CODES),
            ("READER_REFUSAL_CODES", READER_REFUSAL_CODES),
            ("PROJECT_CHECKS_REFUSAL_CODES", PROJECT_CHECKS_REFUSAL_CODES),
            ("REGISTER_PLAN_REFUSAL_CODES", REGISTER_PLAN_REFUSAL_CODES),
        ):
            self.assertIsInstance(value, frozenset, name)
            self.assertTrue(value, name)
            self.assertTrue(all(type(item) is str and item for item in value), name)

        self.assertIn("PROJECT_CHECKS_REFUSAL_CODES", project_checks.__all__)
        self.assertIn("READER_REFUSAL_CODES", project_files_read.__all__)
        self.assertIn("REGISTER_PLAN_REFUSAL_CODES", project_register_plan.__all__)
        self.assertLessEqual(TRUST_REFUSAL_CODES, REGISTER_PLAN_REFUSAL_CODES)
        self.assertLessEqual(READER_REFUSAL_CODES, REGISTER_PLAN_REFUSAL_CODES)
        self.assertLessEqual(PERMISSION_REFUSAL_CODES, REGISTER_PLAN_REFUSAL_CODES)
        self.assertLessEqual(PROJECT_CHECKS_REFUSAL_CODES, REGISTER_PLAN_REFUSAL_CODES)


class StaticRefusalCodeTests(unittest.TestCase):
    """Verify no raise or _fail in the registration modules uses an undeclared code."""

    def _resolve_code(self, node, module_ns):
        if isinstance(node, ast.Constant) and type(node.value) is str:
            return node.value
        if isinstance(node, ast.Name) and node.id in module_ns:
            value = module_ns[node.id]
            if type(value) is str:
                return value
        return None

    def _check_module(self, filename, module_ns, declared_codes, *,
                      allow_param_in=()):
        source = (LLMTOOL_DIR / filename).read_text(encoding="utf-8")
        tree = ast.parse(source, filename=filename)

        # Map function name -> parameter names so internal helper wrappers
        # (like _fail(code) and _check_directory(..., code)) are recognized.
        func_params = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef):
                func_params[node.name] = {
                    arg.arg for arg in node.args.args
                }

        def check_inside(func_node):
            params = func_params.get(func_node.name, set()) if func_node else set()
            for child in ast.walk(func_node):
                if isinstance(child, ast.Raise) and child.exc is not None:
                    exc = child.exc
                    if not isinstance(exc, ast.Call):
                        continue
                    call_name = (
                        exc.func.id if isinstance(exc.func, ast.Name) else
                        exc.func.attr if isinstance(exc.func, ast.Attribute) else
                        None
                    )
                    if call_name in ("_config_invalid", "_unverified_uniqueness"):
                        continue
                    if call_name in ("TrustError", "RegisterPlanError", "ProjectChecksError"):
                        arg = exc.args[0]
                        if (call_name == "RegisterPlanError" and
                                func_node.name == "_check_permissions" and
                                isinstance(arg, ast.Name) and
                                arg.id == "verdict"):
                            continue
                        if (call_name == "ProjectChecksError" and
                                func_node.name == "validate_project_checks" and
                                isinstance(arg, ast.Attribute) and
                                isinstance(arg.value, ast.Name) and
                                arg.value.id == "exc" and
                                arg.attr == "code"):
                            continue
                        if isinstance(arg, ast.Name) and arg.id in params and func_node.name in allow_param_in:
                            continue
                        code = self._resolve_code(arg, module_ns)
                        self.assertIsNotNone(
                            code,
                            f"{filename}:{child.lineno} unresolved code in {call_name}",
                        )
                        self.assertIn(
                            code, declared_codes,
                            f"{filename}:{child.lineno} undeclared code {code!r}",
                        )
                elif isinstance(child, ast.Call):
                    func = child.func
                    name = (
                        func.id if isinstance(func, ast.Name) else
                        func.attr if isinstance(func, ast.Attribute) else
                        None
                    )
                    if name == "_fail" and child.args:
                        arg = child.args[0]
                        if (func_node.name == "_validate_checks" and
                                isinstance(arg, ast.Attribute) and
                                isinstance(arg.value, ast.Name) and
                                arg.value.id == "error" and
                                arg.attr == "code"):
                            continue
                        if isinstance(arg, ast.Name) and arg.id in params and func_node.name in allow_param_in:
                            continue
                        code = self._resolve_code(arg, module_ns)
                        self.assertIsNotNone(
                            code,
                            f"{filename}:{child.lineno} unresolved _fail code",
                        )
                        self.assertIn(
                            code, declared_codes,
                            f"{filename}:{child.lineno} undeclared _fail code {code!r}",
                        )
                    elif name == "_check_directory" and len(child.args) >= 3:
                        arg = child.args[2]
                        code = self._resolve_code(arg, module_ns)
                        self.assertIsNotNone(
                            code,
                            f"{filename}:{child.lineno} unresolved _check_directory code",
                        )
                        self.assertIn(
                            code, declared_codes,
                            f"{filename}:{child.lineno} undeclared _check_directory code {code!r}",
                        )

        for node in tree.body:
            if isinstance(node, ast.FunctionDef):
                check_inside(node)

    def test_trust_raises_only_declared_codes(self):
        self._check_module(
            "trust.py",
            vars(trust),
            TRUST_REFUSAL_CODES,
            allow_param_in=("_fail", "_check_directory"),
        )

    def test_project_files_read_raises_only_declared_codes(self):
        self._check_module(
            "project_files_read.py",
            vars(project_files_read),
            READER_REFUSAL_CODES,
        )

    def test_project_register_plan_raises_only_declared_codes(self):
        self._check_module(
            "project_register_plan.py",
            vars(project_register_plan),
            REGISTER_PLAN_REFUSAL_CODES,
        )

    def test_project_trust_schema_raises_only_declared_codes(self):
        self._check_module(
            "project_trust_schema.py",
            vars(project_trust_schema),
            TRUST_REFUSAL_CODES | PROJECT_CHECKS_REFUSAL_CODES,
        )

    def test_project_checks_raises_only_declared_codes(self):
        self._check_module(
            "project_checks.py",
            vars(project_checks),
            PROJECT_CHECKS_REFUSAL_CODES,
        )


class RegisterPlanRefusalPathsTests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.mkdtemp(prefix="llmtool-refusal-codes-")
        self.addCleanup(shutil.rmtree, self._temp, True)
        self.home = Path(self._temp).resolve()
        self.repo = self.home / "repo"
        self.work = self.home / "work"
        self.tasks = self.work / "tasks"
        for path in (self.repo, self.repo / ".git", self.work, self.tasks,
                     self.home / "cfg"):
            path.mkdir(parents=True, exist_ok=True)
            path.chmod(0o755)
        self.config_path = self.home / "cfg" / "config.json"

    def config(self, **overrides):
        document = {
            "canonical_root": str(self.repo),
            "workspace_root": str(self.work),
            "tasks_root": str(self.tasks),
            "repository": {"slug": SLUG, "allowed_origins": [ORIGIN]},
            "target_branch": "main",
            "github_identity": dict(USER),
            "permissions": {
                "worktree_write": False,
                "branch_push": False,
                "pull_request_write": False,
                "issue_write": False,
                "merge": False,
            },
            "ci_trust": None,
            "checks": [],
            "tools": {"git": None, "gh_path": None, "lsof": None},
        }
        document.update(overrides)
        return document

    def write_config(self, document=None, path=None, raw=None):
        path = self.config_path if path is None else path
        if raw is None:
            raw = json.dumps(self.config() if document is None else document,
                             sort_keys=True).encode("utf-8")
        path.write_bytes(raw)
        path.chmod(0o600)
        return path

    def readers(self, *, fetch=None, push=None, repository_ids=None,
                user=None, top_level=None, fail_repo=False):
        root = str(self.repo)
        git_values = {
            ("rev-parse", "--show-toplevel"): (top_level or root) + "\n",
            ("rev-parse", "--path-format=absolute",
             "--git-common-dir"): root + "/.git\n",
            ("rev-parse", "--absolute-git-dir"): root + "/.git\n",
        }
        fetch_urls = [ORIGIN] if fetch is None else fetch
        push_urls = [ORIGIN] if push is None else push
        ids = {SLUG: REPOSITORY_ID} if repository_ids is None else repository_ids
        probed_user = dict(USER) if user is None else user

        def make_git_reader(project):
            return lambda *args: git_values[args]

        def make_origin_urls_reader(project):
            return lambda: (list(fetch_urls), list(push_urls))

        def make_repository_reader(project):
            def repository_reader(slug):
                if fail_repo:
                    raise RuntimeError("synthetic outage")
                return {"host": "github.com", "repository_id": ids[slug],
                        "slug": slug}
            return repository_reader

        def make_github_user_reader(project):
            return lambda: dict(probed_user)

        return types.SimpleNamespace(
            make_git_reader=make_git_reader,
            make_origin_urls_reader=make_origin_urls_reader,
            make_repository_reader=make_repository_reader,
            make_github_user_reader=make_github_user_reader,
        )

    def make_root(self):
        root = self.home / ".config" / "llmtool"
        root.mkdir(parents=True, exist_ok=True)
        root.parent.chmod(0o755)
        root.chmod(0o700)
        return root

    def write_registry(self, projects):
        document = {"schema_version": 1, "projects": projects,
                    "legacy_migration": None}
        path = self.make_root() / "registry.json"
        path.write_bytes(json.dumps(document, sort_keys=True).encode("utf-8"))
        path.chmod(0o600)

    def write_trust(self, key, document):
        projects = self.make_root() / "projects"
        projects.mkdir(exist_ok=True)
        projects.chmod(0o700)
        directory = projects / key
        directory.mkdir(exist_ok=True)
        directory.chmod(0o700)
        raw = json.dumps(document, sort_keys=True).encode("utf-8")
        path = directory / "trust.json"
        path.write_bytes(raw)
        path.chmod(0o600)
        return hashlib.sha256(raw).hexdigest()

    def register_project(self, key, repository_id, slug, base,
                         make_roots=True):
        if make_roots:
            for sub in ("canonical", "workspace", "workspace/tasks"):
                path = Path(base) / sub
                path.mkdir(parents=True, exist_ok=True)
                path.chmod(0o755)
        digest = self.write_trust(
            key,
            {
                "project_id": key,
                "repository_identity": {"host": "github.com",
                                        "repository_id": repository_id},
                "repository": {"slug": slug, "allowed_origins": []},
                "canonical_root": base + "/canonical",
                "workspace_root": base + "/workspace",
                "tasks_root": base + "/workspace/tasks",
            },
        )
        self.write_registry({key: {"trust_sha256": digest}})

    def assert_plan_refusal_in_declared_set(self, key, config_path, expected,
                                            **kwargs):
        kwargs.setdefault("readers", self.readers())
        kwargs.setdefault("load_legacy", _no_legacy_file)
        kwargs.setdefault("verify_legacy_repository", _unexpected_legacy_verify)
        kwargs.setdefault("permission_probes", ALL_PASS)
        kwargs.setdefault("check_ref_format", _fake_ref_format)
        with self.assertRaises(Exception) as caught:
            build_register_plan(
                key, str(config_path), home=str(self.home), **kwargs
            )
        exc = caught.exception
        self.assertIn(type(exc).__name__, REFUSAL_EXCEPTION_TYPES)
        self.assertEqual(exc.code, expected)
        self.assertIn(exc.code, REGISTER_PLAN_REFUSAL_CODES)

    def test_known_refusal_paths_all_use_declared_codes(self):
        # 1. Key checks.
        self.write_config()
        self.assert_plan_refusal_in_declared_set(
            None, self.config_path, "PROJECT_SELECTION_REQUIRED"
        )
        self.assert_plan_refusal_in_declared_set(
            "BadKey", self.config_path, "PROJECT_KEY_INVALID"
        )

        # 2. Config checks.
        self.assert_plan_refusal_in_declared_set(
            "demo", self.home / "cfg" / "missing.json", "PLAN_CONFIG_INVALID"
        )
        self.write_config(raw=b"{")
        self.assert_plan_refusal_in_declared_set(
            "demo", self.config_path, "PLAN_CONFIG_INVALID"
        )
        inside_repo = self.write_config(path=self.repo / "config.json")
        self.assert_plan_refusal_in_declared_set(
            "demo", inside_repo, "PLAN_CONFIG_INVALID"
        )
        inside_repo.unlink()

        # 3. Draft & schema checks.
        cfg_missing_field = self.config()
        del cfg_missing_field["target_branch"]
        self.write_config(cfg_missing_field)
        self.assert_plan_refusal_in_declared_set(
            "demo", self.config_path, "PROJECT_INPUT_REQUIRED"
        )
        self.write_config(self.config(target_branch="bad branch"))
        self.assert_plan_refusal_in_declared_set(
            "demo", self.config_path, "TRUST_SCHEMA_INVALID"
        )
        self.write_config(self.config())
        self.assert_plan_refusal_in_declared_set(
            "demo", self.config_path, "TRUST_SCHEMA_INVALID",
            check_ref_format=lambda branch, project: False,
        )
        self.write_config(self.config(
            ci_trust={"mode": "invalid", "github_actions_app_id": 15368,
                      "workflows": [], "not_run_checks": []},
        ))
        self.assert_plan_refusal_in_declared_set(
            "demo", self.config_path, "TRUST_CI_INVALID"
        )
        self.write_config(self.config(
            tools={"git": "relative/git", "gh_path": None, "lsof": None},
        ))
        self.assert_plan_refusal_in_declared_set(
            "demo", self.config_path, "TRUST_TOOL_INVALID"
        )
        outside_tasks = self.home / "outside_tasks"
        outside_tasks.mkdir()
        outside_tasks.chmod(0o755)
        self.write_config(self.config(
            tasks_root=str(outside_tasks),
        ))
        self.assert_plan_refusal_in_declared_set(
            "demo", self.config_path, "TRUST_PATHS_OVERLAP"
        )
        self.write_config(self.config(checks="not-a-list"))
        self.assert_plan_refusal_in_declared_set(
            "demo", self.config_path, "PROJECT_CHECKS_INVALID"
        )
        self.write_config(self.config(
            checks=[{"name": "", "mode": "local", "command": ["echo"]}],
        ))
        self.assert_plan_refusal_in_declared_set(
            "demo", self.config_path, "PROJECT_CHECK_NAME_MISSING"
        )
        self.write_config(self.config(
            checks=[{"name": "unit", "mode": "bogus", "command": ["echo"]}],
        ))
        self.assert_plan_refusal_in_declared_set(
            "demo", self.config_path, "EXECUTION_MODE_INVALID"
        )

        # 4. Observer / preflight / permission checks.
        self.write_config(self.config())
        self.assert_plan_refusal_in_declared_set(
            "demo", self.config_path, "PROJECT_IDENTITY_UNVERIFIED",
            readers=self.readers(fail_repo=True),
        )
        self.assert_plan_refusal_in_declared_set(
            "demo", self.config_path, "TRUST_REPOSITORY_INVALID",
            readers=self.readers(top_level="/synthetic/other"),
        )
        self.assert_plan_refusal_in_declared_set(
            "demo", self.config_path, "PROJECT_GITHUB_IDENTITY_MISMATCH",
            readers=self.readers(user={"login": "other-user", "user_id": 9}),
        )
        # With no probes the valid config plans; a probe supplied by a
        # caller is never called and changes nothing.
        calls = []

        def refusing(project):
            calls.append(1)
            return OWNER_PERMISSION_MISSING

        probes = {name: refusing for name in REQUIRED_PROBES}
        plan = build_register_plan(
            "demo", str(self.config_path), home=str(self.home),
            readers=self.readers(), load_legacy=_no_legacy_file,
            verify_legacy_repository=_unexpected_legacy_verify,
            check_ref_format=_fake_ref_format,
        )
        with_probes = build_register_plan(
            "demo", str(self.config_path), home=str(self.home),
            readers=self.readers(), load_legacy=_no_legacy_file,
            verify_legacy_repository=_unexpected_legacy_verify,
            check_ref_format=_fake_ref_format,
            permission_probes=probes,
        )
        self.assertEqual(plan.project_id, "demo")
        self.assertEqual(with_probes.plan_digest, plan.plan_digest)
        self.assertEqual(with_probes.text, plan.text)
        self.assertEqual(calls, [])

        # An invalid input still refuses with the same code as before.
        self.write_config(self.config(target_branch="bad branch"))
        self.assert_plan_refusal_in_declared_set(
            "demo", self.config_path, "TRUST_SCHEMA_INVALID"
        )

    def test_registry_and_legacy_refusal_paths_use_declared_codes(self):
        self.write_config()

        # Registry missing when projects/ has an entry.
        projects = self.make_root() / "projects"
        projects.mkdir()
        projects.chmod(0o700)
        (projects / "orphan").mkdir()
        (projects / "orphan").chmod(0o700)
        self.assert_plan_refusal_in_declared_set(
            "demo", self.config_path, "PROJECT_REGISTRY_MISSING"
        )

        # Unprivate projects directory.
        projects.chmod(0o755)
        self.assert_plan_refusal_in_declared_set(
            "demo", self.config_path, "TRUST_DIRECTORY_NOT_PRIVATE"
        )
        projects.chmod(0o700)

        # Malformed registry and invalid registry schema.
        reg_path = self.make_root() / "registry.json"
        reg_path.write_bytes(b"\xff")
        reg_path.chmod(0o600)
        self.assert_plan_refusal_in_declared_set(
            "demo", self.config_path, "TRUST_MALFORMED"
        )
        reg_path.write_bytes(b'{"schema_version":2,"projects":{},"legacy_migration":null}')
        self.assert_plan_refusal_in_declared_set(
            "demo", self.config_path, "PROJECT_REGISTRY_INVALID"
        )

        # Key collision, identity collision, and unverified uniqueness.
        other_base = str(self.home / "other")
        self.register_project("demo", 99, "example/other", other_base)
        self.assert_plan_refusal_in_declared_set(
            "demo", self.config_path, "PROJECT_KEY_COLLISION"
        )
        shutil.rmtree(projects / "demo")
        self.register_project("other", REPOSITORY_ID, "example/other", other_base)
        self.assert_plan_refusal_in_declared_set(
            "demo", self.config_path, "PROJECT_IDENTITY_COLLISION"
        )
        self.register_project("other", 99, "example/other", "/synthetic/missing",
                              make_roots=False)
        self.assert_plan_refusal_in_declared_set(
            "demo", self.config_path, "PROJECT_UNIQUENESS_UNVERIFIED"
        )

        # Legacy separation refusal.
        shutil.rmtree(self.make_root())
        legacy_base = self.home / "legacy"
        for sub in ("canonical", "workspace", "workspace/tasks"):
            path = legacy_base / sub
            path.mkdir(parents=True, exist_ok=True)
            path.chmod(0o755)
        legacy = types.SimpleNamespace(
            canonical_root=str(legacy_base / "canonical"),
            workspace_root=str(legacy_base / "workspace"),
            tasks_root=str(legacy_base / "workspace" / "tasks"),
            repository={"slug": "example/legacy", "allowed_origins": []},
            tools={"git": None, "gh_path": None, "lsof": None},
            sha256="c" * 64,
        )
        self.assert_plan_refusal_in_declared_set(
            "demo", self.config_path, "PROJECT_LEGACY_MIGRATION_REQUIRED",
            readers=self.readers(repository_ids={
                SLUG: REPOSITORY_ID, "example/legacy": REPOSITORY_ID}),
            load_legacy=lambda home: legacy,
            verify_legacy_repository=lambda cfg: True,
        )


if __name__ == "__main__":
    unittest.main()
