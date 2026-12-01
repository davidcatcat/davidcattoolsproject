"""Tests for the project registration draft builder."""

import builtins
import copy
import io
import os
import socket
import subprocess
from types import MappingProxyType
import unittest
from unittest import mock

from llmtool.project_registration_draft import build_registration_draft
from llmtool.trust import MAX_JSON_NESTING, MAX_TRUST_BYTES, TrustError

_FIELDS = (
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
)

_MARKER = "synthetic-marker-value"


def _synthetic_inputs():
    return {
        "schema_version": 1,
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
            "allowed_origins": [
                "git@github.com:example/project.git",
                "https://github.com/example/project.git",
            ],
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
        "checks": [
            {"name": "unit", "mode": "local", "command": ["unit-runner"]},
        ],
        "tools": {"git": None, "gh_path": None, "lsof": None},
    }


def _container_ids(value):
    found = set()
    if type(value) is dict:
        found.add(id(value))
        for item in value.values():
            found |= _container_ids(item)
    elif type(value) is list:
        found.add(id(value))
        for item in value:
            found |= _container_ids(item)
    return found


def _nested_lists(count):
    value = []
    for _ in range(count - 1):
        value = [value]
    return value


class ProjectRegistrationDraftTest(unittest.TestCase):
    def _assert_refused(self, inputs, code):
        with self.assertRaises(TrustError) as caught:
            build_registration_draft(**inputs)
        error = caught.exception
        self.assertEqual(error.code, code)
        self.assertEqual(error.args, (code,))
        self.assertEqual(str(error), code)
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)

    def test_assembles_exactly_the_explicit_inputs(self):
        inputs = _synthetic_inputs()
        draft = build_registration_draft(**inputs)
        self.assertEqual(draft, _synthetic_inputs())
        self.assertEqual(tuple(draft), _FIELDS)

    def test_each_omitted_input_is_refused(self):
        for field in _FIELDS:
            with self.subTest(field=field):
                inputs = _synthetic_inputs()
                del inputs[field]
                self._assert_refused(inputs, "PROJECT_INPUT_REQUIRED")

    def test_no_inputs_is_refused(self):
        self._assert_refused({}, "PROJECT_INPUT_REQUIRED")

    def test_each_none_input_except_ci_trust_is_refused(self):
        for field in _FIELDS:
            if field == "ci_trust":
                continue
            with self.subTest(field=field):
                inputs = _synthetic_inputs()
                inputs[field] = None
                self._assert_refused(inputs, "PROJECT_INPUT_REQUIRED")

    def test_explicit_null_ci_trust_is_kept(self):
        inputs = _synthetic_inputs()
        inputs["ci_trust"] = None
        draft = build_registration_draft(**inputs)
        self.assertIn("ci_trust", draft)
        self.assertIsNone(draft["ci_trust"])

    def test_checks_are_passed_through_and_empty_list_is_kept(self):
        inputs = _synthetic_inputs()
        inputs["checks"] = ()
        draft = build_registration_draft(**inputs)
        self.assertEqual(draft["checks"], [])
        self.assertIs(type(draft["checks"]), list)

        inputs = _synthetic_inputs()
        inputs["checks"][0]["command"] = ("unit-runner",)
        draft = build_registration_draft(**inputs)
        self.assertEqual(draft["checks"], _synthetic_inputs()["checks"])
        self.assertIs(type(draft["checks"][0]["command"]), list)

    def test_absent_input_is_reported_before_unsupported_value(self):
        inputs = _synthetic_inputs()
        inputs["project_id"] = object()
        del inputs["tools"]
        self._assert_refused(inputs, "PROJECT_INPUT_REQUIRED")

    def test_nested_values_are_not_added_or_validated(self):
        inputs = _synthetic_inputs()
        inputs["schema_version"] = 99
        inputs["project_id"] = "Not A Key"
        inputs["permissions"] = {"merge": "yes"}
        del inputs["repository"]["approval_refs"]
        inputs["tools"] = {}
        inputs["target_branch"] = ""
        inputs["github_identity"] = {"user_id": 1.5}
        expected = copy.deepcopy(inputs)
        draft = build_registration_draft(**inputs)
        self.assertEqual(draft, expected)

    def test_tuples_become_lists(self):
        inputs = _synthetic_inputs()
        inputs["repository"]["allowed_origins"] = tuple(
            inputs["repository"]["allowed_origins"]
        )
        inputs["repository"]["approval_refs"]["retain_release_issues"] = (289, 352)
        inputs["ci_trust"]["workflows"] = tuple(inputs["ci_trust"]["workflows"])
        inputs["ci_trust"]["not_run_checks"] = ()
        draft = build_registration_draft(**inputs)
        self.assertEqual(draft, _synthetic_inputs())
        self.assertIs(type(draft["repository"]["allowed_origins"]), list)
        self.assertIs(
            type(draft["repository"]["approval_refs"]["retain_release_issues"]),
            list,
        )
        self.assertIs(type(draft["ci_trust"]["workflows"]), list)
        self.assertIs(type(draft["ci_trust"]["not_run_checks"]), list)

    def test_draft_does_not_alias_inputs(self):
        inputs = _synthetic_inputs()
        draft = build_registration_draft(**inputs)
        input_ids = set()
        for value in inputs.values():
            input_ids |= _container_ids(value)
        self.assertFalse(input_ids & _container_ids(draft))

        inputs["repository"]["allowed_origins"].append(_MARKER)
        inputs["permissions"]["merge"] = True
        inputs["ci_trust"]["workflows"][0]["runner_labels"].clear()
        self.assertEqual(draft, _synthetic_inputs())

        second_inputs = _synthetic_inputs()
        second = build_registration_draft(**second_inputs)
        second["root_identity"]["git_dir"]["inode"] = 999
        second["tools"]["git"] = _MARKER
        self.assertEqual(second_inputs, _synthetic_inputs())

    def test_shared_input_containers_are_copied_separately(self):
        inputs = _synthetic_inputs()
        shared = {"device": 1, "inode": 10}
        inputs["root_identity"] = {"canonical_root": shared, "git_dir": shared}
        draft = build_registration_draft(**inputs)
        self.assertIsNot(
            draft["root_identity"]["canonical_root"],
            draft["root_identity"]["git_dir"],
        )

    def test_caller_object_hooks_are_not_run(self):
        calls = []

        class Hooked:
            def __copy__(self):
                calls.append("copy")
                return self

            def __deepcopy__(self, memo):
                calls.append("deepcopy")
                return self

            def __reduce_ex__(self, protocol):
                calls.append("reduce")
                return (str, ())

            def __iter__(self):
                calls.append("iter")
                return iter(())

            def __eq__(self, other):
                calls.append("eq")
                return True

            def __hash__(self):
                calls.append("hash")
                return 0

            def __bool__(self):
                calls.append("bool")
                return True

            def __repr__(self):
                calls.append("repr")
                return _MARKER

            @property
            def __class__(self):
                calls.append("class")
                return dict

        class HookedDict(dict):
            def items(self):
                calls.append("items")
                return super().items()

            def __iter__(self):
                calls.append("iter")
                return super().__iter__()

        class HookedList(list):
            def __iter__(self):
                calls.append("iter")
                return super().__iter__()

        class HookedTuple(tuple):
            def __iter__(self):
                calls.append("iter")
                return super().__iter__()

        class HookedStr(str):
            def __hash__(self):
                calls.append("hash")
                return super().__hash__()

            def __eq__(self, other):
                calls.append("eq")
                return super().__eq__(other)

        class HookedInt(int):
            def __eq__(self, other):
                calls.append("eq")
                return super().__eq__(other)

            __hash__ = int.__hash__

        class HookedMeta(type):
            def __eq__(cls, other):
                calls.append("meta-eq")
                return True

            def __hash__(cls):
                calls.append("meta-hash")
                return 0

        class MetaHooked(metaclass=HookedMeta):
            pass

        cases = {
            "object": Hooked(),
            "dict-subclass": HookedDict(login=_MARKER),
            "list-subclass": HookedList([_MARKER]),
            "tuple-subclass": HookedTuple((_MARKER,)),
            "str-subclass": HookedStr(_MARKER),
            "int-subclass": HookedInt(1),
            "metaclass": MetaHooked(),
            "mapping-proxy": MappingProxyType(HookedDict(login=_MARKER)),
            "str-subclass-key": {HookedStr("login"): _MARKER},
            "object-key": {Hooked(): _MARKER},
        }
        for label, offending in cases.items():
            for placement in ("top-level", "nested"):
                with self.subTest(case=label, placement=placement):
                    inputs = _synthetic_inputs()
                    if placement == "top-level":
                        inputs["github_identity"] = offending
                    else:
                        inputs["repository"]["allowed_origins"] = [offending]
                    calls.clear()
                    with self.assertRaises(TrustError) as caught:
                        build_registration_draft(**inputs)
                    observed = list(calls)
                    self.assertEqual(observed, [])
                    self.assertEqual(
                        caught.exception.args, ("TRUST_SCHEMA_INVALID",)
                    )

    def test_unsupported_builtin_values_are_refused_without_showing_them(self):
        for offending in (
            _MARKER.encode("ascii"),
            bytearray(b"synthetic"),
            {_MARKER},
            frozenset((_MARKER,)),
            MappingProxyType({"login": _MARKER}),
            {1: _MARKER},
        ):
            with self.subTest(kind=type(offending).__name__):
                inputs = _synthetic_inputs()
                inputs["github_identity"] = offending
                self._assert_refused(inputs, "TRUST_SCHEMA_INVALID")

    def test_nesting_is_bounded(self):
        inputs = _synthetic_inputs()
        # The document is one level, so a field may add the remaining levels.
        inputs["permissions"] = _nested_lists(MAX_JSON_NESTING - 1)
        draft = build_registration_draft(**inputs)
        self.assertEqual(draft["permissions"], inputs["permissions"])

        inputs["permissions"] = _nested_lists(MAX_JSON_NESTING)
        self._assert_refused(inputs, "TRUST_SCHEMA_INVALID")

    def test_cyclic_and_expanding_inputs_are_refused(self):
        cyclic_list = []
        cyclic_list.append(cyclic_list)
        branching_cycle = []
        branching_cycle.extend((branching_cycle, branching_cycle))
        cyclic_dict = {}
        cyclic_dict["self"] = cyclic_dict
        expanding = []
        for _ in range(20):
            expanding = [expanding, expanding]
        oversized = [0] * (MAX_TRUST_BYTES + 1)
        for label, offending in (
            ("cyclic-list", cyclic_list),
            ("branching-cycle", branching_cycle),
            ("cyclic-dict", cyclic_dict),
            ("expanding", expanding),
            ("oversized", oversized),
        ):
            with self.subTest(case=label):
                inputs = _synthetic_inputs()
                inputs["permissions"] = offending
                self._assert_refused(inputs, "TRUST_SCHEMA_INVALID")

    def test_assembly_performs_no_file_process_or_network_access(self):
        inputs = _synthetic_inputs()
        incomplete = _synthetic_inputs()
        del incomplete["tools"]
        blocked = AssertionError("unexpected external access")
        targets = (
            (builtins, "open"),
            (io, "open"),
            (os, "open"),
            (os, "stat"),
            (os, "lstat"),
            (os, "listdir"),
            (os, "scandir"),
            (os, "getcwd"),
            (os, "system"),
            (subprocess, "run"),
            (subprocess, "Popen"),
            (socket, "socket"),
            (socket, "create_connection"),
        )
        patches = [
            mock.patch.object(owner, name, side_effect=blocked)
            for owner, name in targets
        ]
        mocks = []
        try:
            for patcher in patches:
                mocks.append(patcher.start())
            draft = build_registration_draft(**inputs)
            try:
                build_registration_draft(**incomplete)
            except TrustError as error:
                refusal = error.code
            else:
                refusal = None
        finally:
            for patcher in reversed(patches[:len(mocks)]):
                patcher.stop()
        for mocked in mocks:
            mocked.assert_not_called()
        self.assertEqual(draft, _synthetic_inputs())
        self.assertEqual(refusal, "PROJECT_INPUT_REQUIRED")


if __name__ == "__main__":
    unittest.main()
