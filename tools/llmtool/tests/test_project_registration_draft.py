"""Tests for the pure project registration draft builder."""

import ast
from collections.abc import Mapping
import copy
from pathlib import Path
# Imported here so that patching them below triggers no import under the patches.
import socket  # noqa: F401
import subprocess  # noqa: F401
import traceback
from types import MappingProxyType
import unittest
from unittest import mock

from llmtool import project_registration_draft
from llmtool.project_registration_draft import build_registration_draft
from llmtool.trust import TrustError

_INPUT_NAMES = (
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
    "tools",
)

_MARKER = "synthetic-marker-value"


class _UncopyableValue:
    def __deepcopy__(self, memo):
        raise ValueError(_MARKER)


def _synthetic_inputs():
    return {
        "project_id": "example-project",
        "repository_identity": {"host": "github.com", "repository_id": 1001},
        "root_identity": {
            "canonical_root": {"device": 1, "inode": 10},
            "git_dir": {"device": 1, "inode": 11},
        },
        "canonical_root": "/synthetic/canonical",
        "workspace_root": "/synthetic/workspace",
        "tasks_root": "/synthetic/workspace/tasks",
        "repository": {
            "slug": "example/project",
            "allowed_origins": ["https://github.com/example/project.git"],
            "approval_refs": {
                "reviewer_host_policy_issue": 120,
                "worker_dispatch_issue": 289,
                "worker_dispatch_evidence_pr": 283,
                "retain_release_issues": [289, 352],
            },
        },
        "target_branch": "main",
        "github_identity": {"login": "example-user", "user_id": 2002},
        "permissions": {
            "worktree_write": False,
            "branch_push": False,
            "pull_request_write": False,
            "issue_write": False,
            "merge": False,
        },
        "ci_trust": {
            "mode": "github-hosted",
            "github_actions_app_id": 15368,
            "workflows": [
                {
                    "path": ".github/workflows/code.yml",
                    "name": "Code CI",
                    "runner_names": None,
                    "runner_labels": ["ubuntu-latest"],
                    "code_check": "check (code)",
                    "docs_check": None,
                },
            ],
            "not_run_checks": [],
        },
        "tools": {"git": None, "gh_path": None, "lsof": None},
    }


def _tuple_and_proxy_form(value):
    if isinstance(value, dict):
        return MappingProxyType(
            {key: _tuple_and_proxy_form(item) for key, item in value.items()}
        )
    if isinstance(value, list):
        return tuple(_tuple_and_proxy_form(item) for item in value)
    return value


def _hooked_values(calls):
    """Return synthetic values whose methods record that they were run."""

    class SelfCopying:
        def __copy__(self):
            calls.append("copy")
            return self

        def __deepcopy__(self, memo):
            calls.append("deepcopy")
            return self

        def __reduce_ex__(self, protocol):
            calls.append("reduce")
            return super().__reduce_ex__(protocol)

    class HookedMapping(Mapping):
        def __getitem__(self, key):
            calls.append("getitem")
            raise KeyError(key)

        def __iter__(self):
            calls.append("iter")
            return iter(())

        def __len__(self):
            calls.append("len")
            return 0

        def items(self):
            calls.append("items")
            return {}.items()

    class HookedDict(dict):
        def items(self):
            calls.append("items")
            return super().items()

    class HookedList(list):
        def __iter__(self):
            calls.append("iter")
            return super().__iter__()

    class HookedTuple(tuple):
        def __iter__(self):
            calls.append("iter")
            return super().__iter__()

    class HookedSet(set):
        def __iter__(self):
            calls.append("iter")
            return super().__iter__()

    class HookedString(str):
        def __deepcopy__(self, memo):
            calls.append("deepcopy")
            return self

    class HookedKey:
        def __hash__(self):
            calls.append("hash")
            return 1

        def __eq__(self, other):
            calls.append("eq")
            return self is other

    class ClaimedClass:
        @property
        def __class__(self):
            calls.append("class")
            return dict

    class HookedMeta(type):
        def __eq__(cls, other):
            calls.append("type-eq")
            return True

        def __hash__(cls):
            calls.append("type-hash")
            return 1

    class HookedType(metaclass=HookedMeta):
        pass

    return {
        "self-copying": SelfCopying(),
        "mapping": HookedMapping(),
        "view-of-mapping": MappingProxyType(HookedMapping()),
        "view-of-dict-subclass": MappingProxyType(HookedDict(key=1)),
        "dict-subclass": HookedDict(key=1),
        "list-subclass": HookedList([1]),
        "tuple-subclass": HookedTuple((1,)),
        "set-subclass": HookedSet([1]),
        "string-subclass": HookedString("synthetic"),
        "dict-key": {HookedKey(): 1},
        "view-of-dict-key": MappingProxyType({HookedKey(): 1}),
        "set-item": {HookedKey()},
        "claimed-class": ClaimedClass(),
        "metaclass": HookedType(),
    }


class ProjectRegistrationDraftTest(unittest.TestCase):
    def _assert_refused(self, inputs, code):
        with self.assertRaises(TrustError) as caught:
            build_registration_draft(**inputs)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(caught.exception.args, (code,))
        self.assertEqual(str(caught.exception), code)
        return caught.exception

    def test_builds_document_from_explicit_inputs_only(self):
        draft = build_registration_draft(**_synthetic_inputs())
        expected = {"schema_version": 1, **_synthetic_inputs()}
        self.assertEqual(draft, expected)
        self.assertEqual(set(draft), {"schema_version", *_INPUT_NAMES})

    def test_each_omitted_input_is_refused(self):
        for name in _INPUT_NAMES:
            with self.subTest(omitted=name):
                inputs = _synthetic_inputs()
                del inputs[name]
                self._assert_refused(inputs, "PROJECT_INPUT_REQUIRED")

    def test_no_inputs_is_refused(self):
        self._assert_refused({}, "PROJECT_INPUT_REQUIRED")

    def test_each_none_input_except_ci_trust_is_refused(self):
        for name in _INPUT_NAMES:
            if name == "ci_trust":
                continue
            with self.subTest(none=name):
                inputs = _synthetic_inputs()
                inputs[name] = None
                self._assert_refused(inputs, "PROJECT_INPUT_REQUIRED")

    def test_explicit_null_ci_trust_is_kept(self):
        inputs = _synthetic_inputs()
        inputs["ci_trust"] = None
        draft = build_registration_draft(**inputs)
        self.assertIn("ci_trust", draft)
        self.assertIsNone(draft["ci_trust"])

    def test_positional_inputs_are_not_accepted(self):
        with self.assertRaises(TypeError):
            build_registration_draft("example-project")

    def test_absent_nested_values_are_not_filled_in(self):
        inputs = _synthetic_inputs()
        del inputs["repository"]["approval_refs"]
        del inputs["permissions"]["merge"]
        inputs["tools"] = {}
        draft = build_registration_draft(**inputs)
        self.assertNotIn("approval_refs", draft["repository"])
        self.assertNotIn("merge", draft["permissions"])
        self.assertEqual(draft["tools"], {})

    def test_present_values_are_assembled_without_validation(self):
        for value in (False, 0, "", [], {}, "Not A Valid Key"):
            for name in _INPUT_NAMES:
                with self.subTest(name=name, value=value):
                    inputs = _synthetic_inputs()
                    inputs[name] = value
                    draft = build_registration_draft(**inputs)
                    self.assertIs(type(draft[name]), type(value))
                    self.assertEqual(draft[name], value)

    def test_tuples_and_read_only_mappings_become_lists_and_dicts(self):
        inputs = {
            name: _tuple_and_proxy_form(value)
            for name, value in _synthetic_inputs().items()
        }
        draft = build_registration_draft(**inputs)

        def assert_plain(value):
            self.assertNotIsInstance(value, (tuple, MappingProxyType))
            if type(value) is dict:
                for item in value.values():
                    assert_plain(item)
            elif type(value) is list:
                for item in value:
                    assert_plain(item)

        assert_plain(draft)
        self.assertIs(type(draft["repository"]), dict)
        self.assertIs(type(draft["repository"]["allowed_origins"]), list)
        self.assertIs(type(draft["ci_trust"]["workflows"]), list)
        self.assertIs(type(draft["ci_trust"]["workflows"][0]), dict)
        self.assertEqual(draft, {"schema_version": 1, **_synthetic_inputs()})

    def test_document_does_not_alias_inputs(self):
        inputs = _synthetic_inputs()
        draft = build_registration_draft(**inputs)
        expected = copy.deepcopy(draft)

        inputs["repository"]["allowed_origins"].append("synthetic-extra")
        inputs["repository"]["approval_refs"]["retain_release_issues"].append(1)
        inputs["root_identity"]["git_dir"]["inode"] = 99
        inputs["permissions"]["merge"] = True
        inputs["ci_trust"]["workflows"][0]["runner_labels"].append("synthetic")
        inputs["tools"]["git"] = "/synthetic/git"
        self.assertEqual(draft, expected)

        inputs = _synthetic_inputs()
        draft = build_registration_draft(**inputs)
        draft["repository"]["allowed_origins"].clear()
        draft["repository_identity"]["repository_id"] = 5
        draft["github_identity"]["user_id"] = 5
        draft["permissions"]["merge"] = True
        draft["ci_trust"]["workflows"][0]["name"] = "Changed"
        self.assertEqual(inputs, _synthetic_inputs())

    def test_document_does_not_alias_other_mutable_values(self):
        inputs = _synthetic_inputs()
        origins = {"synthetic-origin"}
        inputs["repository"]["allowed_origins"] = origins
        draft = build_registration_draft(**inputs)
        # The invalid type is left for the registration checks to refuse.
        self.assertIs(type(draft["repository"]["allowed_origins"]), set)
        self.assertIsNot(draft["repository"]["allowed_origins"], origins)
        origins.add("synthetic-extra")
        self.assertEqual(
            draft["repository"]["allowed_origins"], {"synthetic-origin"}
        )

    def test_missing_input_refusal_shows_no_value(self):
        inputs = _synthetic_inputs()
        inputs["project_id"] = _MARKER
        del inputs["tools"]
        error = self._assert_refused(inputs, "PROJECT_INPUT_REQUIRED")
        rendered = "".join(
            traceback.format_exception(type(error), error, error.__traceback__)
        )
        self.assertNotIn(_MARKER, rendered)

    def test_uncopyable_value_is_refused_without_showing_it(self):
        inputs = _synthetic_inputs()
        inputs["permissions"]["merge"] = _UncopyableValue()
        error = self._assert_refused(inputs, "TRUST_SCHEMA_INVALID")
        self.assertIsNone(error.__cause__)
        self.assertTrue(error.__suppress_context__)
        rendered = "".join(
            traceback.format_exception(type(error), error, error.__traceback__)
        )
        self.assertNotIn(_MARKER, rendered)

    def test_values_with_caller_code_are_refused_without_running_it(self):
        calls = []
        for label in _hooked_values(calls):
            for place in ("top-level", "nested"):
                with self.subTest(value=label, place=place):
                    value = _hooked_values(calls)[label]
                    inputs = _synthetic_inputs()
                    if place == "top-level":
                        inputs["permissions"] = value
                    else:
                        inputs["permissions"]["merge"] = value
                    # Building the values above may itself hash a key.
                    calls.clear()
                    self._assert_refused(inputs, "TRUST_SCHEMA_INVALID")
                    self.assertEqual(calls, [])

    def test_explicit_ci_trust_with_caller_code_is_refused(self):
        calls = []
        inputs = _synthetic_inputs()
        inputs["ci_trust"] = _hooked_values(calls)["self-copying"]
        # Building the values above may itself hash a key.
        calls.clear()
        self._assert_refused(inputs, "TRUST_SCHEMA_INVALID")
        self.assertEqual(calls, [])

    def test_self_referencing_value_is_refused(self):
        inputs = _synthetic_inputs()
        cyclic = []
        cyclic.append(cyclic)
        inputs["repository"]["allowed_origins"] = cyclic
        self._assert_refused(inputs, "TRUST_SCHEMA_INVALID")

    def test_building_performs_no_file_process_or_network_access(self):
        targets = (
            "builtins.open",
            "io.open",
            "os.open",
            "os.stat",
            "os.lstat",
            "os.listdir",
            "os.scandir",
            "subprocess.Popen",
            "socket.socket",
        )
        inputs = _synthetic_inputs()
        patchers = [
            mock.patch(target, side_effect=AssertionError("unexpected access"))
            for target in targets
        ]
        mocks = []
        try:
            for patcher in patchers:
                mocks.append(patcher.start())
            draft = build_registration_draft(**inputs)
        finally:
            for patcher in reversed(patchers[: len(mocks)]):
                patcher.stop()
        for patched in mocks:
            patched.assert_not_called()
        self.assertEqual(draft["canonical_root"], "/synthetic/canonical")

    def test_module_imports_nothing_that_could_discover_values(self):
        source = Path(project_registration_draft.__file__).read_text(encoding="utf-8")
        imported = set()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add(node.module)
        self.assertEqual(
            imported,
            {"__future__", "gc", "types", "typing", "llmtool.trust"},
        )


if __name__ == "__main__":
    unittest.main()
