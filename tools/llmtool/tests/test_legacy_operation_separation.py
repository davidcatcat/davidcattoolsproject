"""Tests for the per-operation legacy separation check (A13.1 section 5.1).

All values are synthetic.
"""

import hashlib
import traceback
import unittest
from unittest import mock

from llmtool import legacy_operation_separation
from llmtool.legacy_operation_separation import (
    RegisteredProjectData,
    check_legacy_operation_separation,
)
from llmtool.project_legacy_separation import ProjectRoots, RepositoryIdentity
from llmtool.trust import TrustError

_UNVERIFIED = "PROJECT_UNIQUENESS_UNVERIFIED"
_OVERLAP = "PROJECT_LEGACY_MIGRATION_REQUIRED"
_FIRST = "first-project"
_SECOND = "second-project"


def _roots(base):
    return ProjectRoots(
        canonical_root=f"{base}/canonical",
        workspace_root=f"{base}/workspace",
        tasks_root=f"{base}/workspace/tasks",
    )


_LEGACY_IDENTITY = RepositoryIdentity(repository_id=101, slug="example/legacy-repo")
_LEGACY_ROOTS = _roots("/srv/legacy")


def _project(key, repository_id, *, identity=None, roots=None, project_id=None):
    return RegisteredProjectData(
        trust_bytes=f"synthetic trust file for {key}".encode("ascii"),
        project_id=key if project_id is None else project_id,
        identity=identity
        or RepositoryIdentity(repository_id=repository_id, slug=f"example/{key}"),
        roots=roots or _roots(f"/srv/projects/{key}"),
    )


def _registry(projects):
    return {
        key: hashlib.sha256(data.trust_bytes).hexdigest()
        for key, data in projects.items()
    }


def _two_projects():
    return {_FIRST: _project(_FIRST, 201), _SECOND: _project(_SECOND, 202)}


class LegacyOperationSeparationTest(unittest.TestCase):
    def _assert_refused(
        self,
        code,
        registry,
        projects,
        legacy_identity=_LEGACY_IDENTITY,
        legacy_roots=_LEGACY_ROOTS,
    ):
        with self.assertRaises(TrustError) as caught:
            check_legacy_operation_separation(
                legacy_identity, legacy_roots, registry, projects
            )
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(caught.exception.args, (code,))
        return caught.exception

    def _check(self, registry, projects):
        return check_legacy_operation_separation(
            _LEGACY_IDENTITY, _LEGACY_ROOTS, registry, projects
        )

    def test_separate_registered_projects_pass(self):
        projects = _two_projects()
        self.assertIsNone(self._check(_registry(projects), projects))

    def test_empty_registry_passes(self):
        self.assertIsNone(self._check({}, {}))

    def test_absent_or_non_mapping_registry_refuses(self):
        for registry in (None, [], (), ""):
            with self.subTest(registry=registry):
                self._assert_refused(_UNVERIFIED, registry, {})

    def test_registered_project_without_data_refuses(self):
        projects = _two_projects()
        registry = _registry(projects)
        del projects[_SECOND]
        self._assert_refused(_UNVERIFIED, registry, projects)

    def test_absent_or_wrongly_typed_data_refuses(self):
        registry = _registry(_two_projects())
        for projects in (None, [], {_FIRST: None}, {_FIRST: {"project_id": _FIRST}}):
            with self.subTest(projects=projects):
                self._assert_refused(_UNVERIFIED, registry, projects)

    def test_changed_trust_bytes_fail_binding(self):
        projects = _two_projects()
        registry = _registry(projects)
        registry[_SECOND] = hashlib.sha256(b"different synthetic content").hexdigest()
        error = self._assert_refused(_UNVERIFIED, registry, projects)
        self.assertTrue(error.__suppress_context__)

    def test_non_bytes_trust_content_refuses(self):
        for content in (None, "synthetic text", bytearray(b"synthetic content")):
            with self.subTest(content=content):
                data = RegisteredProjectData(
                    trust_bytes=content,
                    project_id=_FIRST,
                    identity=RepositoryIdentity(201, "example/first-project"),
                    roots=_roots("/srv/projects/first-project"),
                )
                self._assert_refused(
                    _UNVERIFIED, {_FIRST: "0" * 8}, {_FIRST: data}
                )

    def test_project_id_mismatch_fails_binding(self):
        projects = _two_projects()
        projects[_SECOND] = _project(_SECOND, 202, project_id=_FIRST)
        self._assert_refused(_UNVERIFIED, _registry(projects), projects)

    def test_binding_uses_project_selection_for_every_project(self):
        projects = _two_projects()
        registry = _registry(projects)
        with mock.patch.object(
            legacy_operation_separation,
            "check_project_selection",
            wraps=legacy_operation_separation.check_project_selection,
        ) as binding:
            self._check(registry, projects)
        self.assertEqual(
            binding.call_args_list,
            [
                mock.call(key, registry, data.trust_bytes, data.project_id)
                for key, data in projects.items()
            ],
        )

    def test_every_call_checks_every_project_again(self):
        projects = _two_projects()
        registry = _registry(projects)
        with mock.patch.object(
            legacy_operation_separation,
            "check_legacy_separation",
            wraps=legacy_operation_separation.check_legacy_separation,
        ) as separation:
            self._check(registry, projects)
            self._check(registry, projects)
        expected = [
            mock.call(
                _LEGACY_IDENTITY,
                _LEGACY_ROOTS,
                data.identity,
                data.roots,
                migration_marker_set=False,
            )
            for data in projects.values()
        ]
        self.assertEqual(separation.call_args_list, expected * 2)

    def test_changed_legacy_values_are_not_covered_by_earlier_pass(self):
        projects = _two_projects()
        registry = _registry(projects)
        self.assertIsNone(self._check(registry, projects))
        self._assert_refused(
            _OVERLAP,
            registry,
            projects,
            legacy_roots=_roots("/srv/projects/second-project"),
        )

    def test_changed_trust_bytes_after_earlier_pass_refuse(self):
        projects = _two_projects()
        registry = _registry(projects)
        self.assertIsNone(self._check(registry, projects))
        original = projects[_FIRST]
        projects[_FIRST] = RegisteredProjectData(
            trust_bytes=b"edited synthetic content",
            project_id=original.project_id,
            identity=original.identity,
            roots=original.roots,
        )
        self._assert_refused(_UNVERIFIED, registry, projects)

    def test_overlap_with_any_project_returns_separation_code(self):
        cases = {
            "repository_id": {
                "identity": RepositoryIdentity(101, "example/second-project")
            },
            "slug": {"identity": RepositoryIdentity(202, "Example/Legacy-Repo")},
            "equal_roots": {"roots": _LEGACY_ROOTS},
            "inside_legacy_root": {"roots": _roots("/srv/legacy/workspace/nested")},
            "containing_legacy_root": {
                "roots": ProjectRoots(
                    canonical_root="/srv/legacy",
                    workspace_root="/srv/other/workspace",
                    tasks_root="/srv/other/workspace/tasks",
                )
            },
        }
        for name, overrides in cases.items():
            with self.subTest(case=name):
                projects = _two_projects()
                projects[_SECOND] = _project(_SECOND, 202, **overrides)
                self._assert_refused(_OVERLAP, _registry(projects), projects)

    def test_invalid_legacy_values_refuse(self):
        projects = _two_projects()
        registry = _registry(projects)
        cases = (
            {"legacy_identity": None},
            {"legacy_identity": RepositoryIdentity(None, "example/legacy-repo")},
            {"legacy_roots": None},
            {"legacy_roots": _roots("/srv/legacy/../other")},
        )
        for overrides in cases:
            with self.subTest(overrides=overrides):
                self._assert_refused(_UNVERIFIED, registry, projects, **overrides)

    def test_invalid_project_values_refuse(self):
        cases = {
            "repository_id": {
                "identity": RepositoryIdentity(True, "example/second-project")
            },
            "slug": {"identity": RepositoryIdentity(202, None)},
            "relative_root": {"roots": _roots("relative/path")},
        }
        for name, overrides in cases.items():
            with self.subTest(case=name):
                projects = _two_projects()
                projects[_SECOND] = _project(_SECOND, 202, **overrides)
                self._assert_refused(_UNVERIFIED, _registry(projects), projects)

    def test_missing_tasks_root_refuses_on_either_side(self):
        without_tasks = ProjectRoots(
            canonical_root="/srv/other/canonical",
            workspace_root="/srv/other/workspace",
        )
        projects = _two_projects()
        self._assert_refused(
            _UNVERIFIED, _registry(projects), projects, legacy_roots=without_tasks
        )
        projects[_SECOND] = _project(_SECOND, 202, roots=without_tasks)
        self._assert_refused(_UNVERIFIED, _registry(projects), projects)

    def test_double_slash_root_refuses_on_either_side(self):
        doubled = _roots("//srv/legacy")
        projects = _two_projects()
        self._assert_refused(
            _UNVERIFIED, _registry(projects), projects, legacy_roots=doubled
        )
        projects[_SECOND] = _project(_SECOND, 202, roots=doubled)
        self._assert_refused(_UNVERIFIED, _registry(projects), projects)

    def test_refusal_does_not_show_offending_value(self):
        marker = "visible-marker"
        cases = (
            _project(_FIRST, 201, project_id=marker),
            _project(_FIRST, 201, roots=_roots(f"{marker}/relative")),
            _project(_FIRST, 201, roots=_roots(f"/srv/legacy/workspace/{marker}")),
        )
        for index, data in enumerate(cases):
            with self.subTest(case=index):
                projects = {_FIRST: data}
                code = _OVERLAP if index == 2 else _UNVERIFIED
                error = self._assert_refused(code, _registry(projects), projects)
                rendered = "".join(
                    traceback.format_exception(
                        type(error), error, error.__traceback__
                    )
                )
                self.assertNotIn(marker, str(error))
                self.assertNotIn(marker, rendered)


if __name__ == "__main__":
    unittest.main()
