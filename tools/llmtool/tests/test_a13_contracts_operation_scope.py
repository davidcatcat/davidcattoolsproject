"""Cumulative integration guard for A13 project operation scope (#2793, H4).

Verifies that the four A13 project-scope modules agree on the same inputs:
- llmtool.project_selection.check_project_selection
- llmtool.project_ownership.require_project_ownership
- llmtool.project_operation_scope.check_project_operation_scope
- llmtool.project_operation_checks (check_project_operation,
  check_trust_digest_unchanged)
"""

from __future__ import annotations

import hashlib
import unittest
from unittest import mock

from llmtool.project_operation_checks import (
    check_project_operation,
    check_trust_digest_unchanged,
)
from llmtool.project_operation_scope import (
    PROJECT_CONTEXT_MISMATCH,
    ProjectOwnershipError,
    check_project_operation_scope,
)
from llmtool.project_ownership import require_project_ownership
from llmtool.project_selection import check_project_selection


def _make_project(key, trust_bytes, roots, repository_slug):
    return {
        "key": key,
        "trust_bytes": trust_bytes,
        "digest_hex": hashlib.sha256(trust_bytes).hexdigest(),
        "digest_bytes": hashlib.sha256(trust_bytes).digest(),
        "roots": tuple(roots),
        "repository_slug": repository_slug,
    }


def _separate_scope_accepts(
    selected_key,
    registry,
    trust_bytes,
    project_id,
    roots,
    repository_slug,
    paths,
    slugs,
):
    try:
        check_project_selection(selected_key, registry, trust_bytes, project_id)
    except Exception:
        return False

    if type(paths) not in (tuple, list) or type(slugs) not in (tuple, list):
        return False
    if not paths and not slugs:
        return False

    for path in paths:
        try:
            require_project_ownership(roots, repository_slug, path=path)
        except ProjectOwnershipError:
            return False

    for slug in slugs:
        try:
            require_project_ownership(roots, repository_slug, slug=slug)
        except ProjectOwnershipError:
            return False

    return True


class TestA13ContractsOperationScope(unittest.TestCase):
    def setUp(self):
        self.project_a = _make_project(
            key="alpha-project",
            trust_bytes=b"synthetic-trust-payload-alpha-v1",
            roots=(
                "/synthetic/alpha/canonical",
                "/synthetic/alpha/workspace",
                "/synthetic/alpha/tasks",
            ),
            repository_slug="ExampleOrg/AlphaRepo",
        )
        self.project_b = _make_project(
            key="beta-project",
            trust_bytes=b"synthetic-trust-payload-beta-v1",
            roots=(
                "/synthetic/beta/canonical",
                "/synthetic/beta/workspace",
                "/synthetic/beta/tasks",
            ),
            repository_slug="ExampleOrg/BetaRepo",
        )
        self.registry = {
            self.project_a["key"]: self.project_a["digest_hex"],
            self.project_b["key"]: self.project_b["digest_hex"],
        }

    def test_combined_scope_agrees_with_separate_selection_and_ownership(self):
        a = self.project_a
        b = self.project_b
        operations = [
            # Valid single path (canonical root itself and nested paths)
            (
                a["key"],
                a["trust_bytes"],
                a["key"],
                (a["roots"][0],),
                (),
            ),
            (
                a["key"],
                a["trust_bytes"],
                a["key"],
                (f"{a['roots'][1]}/subdir/file.py", f"{a['roots'][2]}/task-1"),
                (),
            ),
            # Valid slug (exact and ASCII casefold)
            (
                a["key"],
                a["trust_bytes"],
                a["key"],
                (),
                (a["repository_slug"], "exampleorg/alpharepo"),
            ),
            # Valid combined paths and slugs
            (
                a["key"],
                a["trust_bytes"],
                a["key"],
                [f"{a['roots'][0]}/README.md"],
                ["EXAMPLEORG/ALPHAREPO"],
            ),
            # Project B valid operation
            (
                b["key"],
                b["trust_bytes"],
                b["key"],
                (f"{b['roots'][2]}/task-2",),
                (b["repository_slug"],),
            ),
            # Selection failures
            (
                None,
                a["trust_bytes"],
                a["key"],
                (a["roots"][0],),
                (a["repository_slug"],),
            ),
            (
                "unregistered-project",
                a["trust_bytes"],
                "unregistered-project",
                (a["roots"][0],),
                (),
            ),
            (
                a["key"],
                b["trust_bytes"],
                a["key"],
                (a["roots"][0],),
                (),
            ),
            (
                a["key"],
                a["trust_bytes"],
                b["key"],
                (a["roots"][0],),
                (),
            ),
            # Empty paths and slugs
            (
                a["key"],
                a["trust_bytes"],
                a["key"],
                (),
                (),
            ),
            # Non-sequence paths / slugs
            (
                a["key"],
                a["trust_bytes"],
                a["key"],
                {a["roots"][0]},
                (),
            ),
            (
                a["key"],
                a["trust_bytes"],
                a["key"],
                (a["roots"][0],),
                {a["repository_slug"]},
            ),
            # Path outside roots / relative / unnormalized
            (
                a["key"],
                a["trust_bytes"],
                a["key"],
                ("/synthetic/other/file.py",),
                (),
            ),
            (
                a["key"],
                a["trust_bytes"],
                a["key"],
                ("relative/path.py",),
                (),
            ),
            (
                a["key"],
                a["trust_bytes"],
                a["key"],
                (f"{a['roots'][0]}/../beta/canonical",),
                (),
            ),
            # Second path invalid after valid first path
            (
                a["key"],
                a["trust_bytes"],
                a["key"],
                (a["roots"][0], b["roots"][0]),
                (a["repository_slug"],),
            ),
            # Invalid slug after valid path
            (
                a["key"],
                a["trust_bytes"],
                a["key"],
                (a["roots"][0],),
                (a["repository_slug"], b["repository_slug"]),
            ),
        ]

        for selected_key, trust_bytes, project_id, paths, slugs in operations:
            target = b if selected_key == b["key"] else a
            expected = _separate_scope_accepts(
                selected_key,
                self.registry,
                trust_bytes,
                project_id,
                target["roots"],
                target["repository_slug"],
                paths,
                slugs,
            )
            try:
                result = check_project_operation_scope(
                    selected_key,
                    self.registry,
                    trust_bytes,
                    project_id,
                    target["roots"],
                    target["repository_slug"],
                    paths=paths,
                    slugs=slugs,
                )
            except Exception:
                actual = False
            else:
                self.assertIsNone(result)
                actual = True

            self.assertEqual(
                actual,
                expected,
                msg=(
                    f"Disagreement for key={selected_key!r}, "
                    f"project_id={project_id!r}, paths={paths!r}, slugs={slugs!r}"
                ),
            )

    def test_order_selection_before_ownership_and_short_circuit_on_first_refusal(self):
        a = self.project_a
        b = self.project_b

        selection_cases = [
            (None, a["trust_bytes"], a["key"], "PROJECT_SELECTION_REQUIRED"),
            ("missing-key", a["trust_bytes"], "missing-key", "PROJECT_NOT_REGISTERED"),
            (a["key"], b["trust_bytes"], a["key"], "PROJECT_TRUST_DIGEST_MISMATCH"),
            (a["key"], a["trust_bytes"], b["key"], "PROJECT_CONTEXT_MISMATCH"),
        ]

        for bad_key, bad_bytes, bad_pid, expected_code in selection_cases:
            # Capture the exception type produced directly by check_project_selection
            with self.assertRaises(Exception) as sel_ctx:
                check_project_selection(bad_key, self.registry, bad_bytes, bad_pid)

            with mock.patch(
                "llmtool.project_operation_scope.require_project_ownership",
                wraps=require_project_ownership,
            ) as ownership_spy:
                with self.assertRaises(type(sel_ctx.exception)) as scope_ctx:
                    # Both selection AND ownership (bad path, bad slug) would fail
                    check_project_operation_scope(
                        bad_key,
                        self.registry,
                        bad_bytes,
                        bad_pid,
                        a["roots"],
                        a["repository_slug"],
                        paths=(b["roots"][0],),
                        slugs=(b["repository_slug"],),
                    )
                self.assertEqual(str(scope_ctx.exception), expected_code)
                self.assertNotIsInstance(scope_ctx.exception, ProjectOwnershipError)
                ownership_spy.assert_not_called()

        # Refused first path stops before later path or slug is checked
        with mock.patch(
            "llmtool.project_operation_scope.require_project_ownership",
            wraps=require_project_ownership,
        ) as ownership_spy:
            with self.assertRaises(ProjectOwnershipError) as ctx:
                check_project_operation_scope(
                    a["key"],
                    self.registry,
                    a["trust_bytes"],
                    a["key"],
                    a["roots"],
                    a["repository_slug"],
                    paths=(b["roots"][0], a["roots"][0]),
                    slugs=(b["repository_slug"],),
                )
            self.assertEqual(ctx.exception.code, PROJECT_CONTEXT_MISMATCH)
            self.assertEqual(ownership_spy.call_count, 1)
            self.assertEqual(
                ownership_spy.call_args.kwargs,
                {"path": b["roots"][0]},
            )

        # Refused first slug stops before later slug is checked
        with mock.patch(
            "llmtool.project_operation_scope.require_project_ownership",
            wraps=require_project_ownership,
        ) as ownership_spy:
            with self.assertRaises(ProjectOwnershipError) as ctx:
                check_project_operation_scope(
                    a["key"],
                    self.registry,
                    a["trust_bytes"],
                    a["key"],
                    a["roots"],
                    a["repository_slug"],
                    paths=(a["roots"][0],),
                    slugs=(b["repository_slug"], a["repository_slug"]),
                )
            self.assertEqual(ctx.exception.code, PROJECT_CONTEXT_MISMATCH)
            self.assertEqual(ownership_spy.call_count, 2)
            self.assertEqual(
                ownership_spy.call_args_list[0].kwargs,
                {"path": a["roots"][0]},
            )
            self.assertEqual(
                ownership_spy.call_args_list[1].kwargs,
                {"slug": b["repository_slug"]},
            )

    def test_two_projects_never_match_even_with_equal_names_or_numbers(self):
        proj_1 = _make_project(
            key="proj-one",
            trust_bytes=b"synthetic-trust-shared-42-one",
            roots=(
                "/synthetic/one/canonical/issue-42",
                "/synthetic/one/workspace/branch-99",
                "/synthetic/one/tasks/task-7",
            ),
            repository_slug="org-one/shared-service-42",
        )
        proj_2 = _make_project(
            key="proj-two",
            trust_bytes=b"synthetic-trust-shared-42-two",
            roots=(
                "/synthetic/two/canonical/issue-42",
                "/synthetic/two/workspace/branch-99",
                "/synthetic/two/tasks/task-7",
            ),
            repository_slug="org-two/shared-service-42",
        )
        registry = {
            proj_1["key"]: proj_1["digest_hex"],
            proj_2["key"]: proj_2["digest_hex"],
        }

        for selected, other in ((proj_1, proj_2), (proj_2, proj_1)):
            # Other project's root paths (with identical trailing names/numbers)
            for other_root in other["roots"]:
                with self.assertRaises(ProjectOwnershipError):
                    check_project_operation_scope(
                        selected["key"],
                        registry,
                        selected["trust_bytes"],
                        selected["key"],
                        selected["roots"],
                        selected["repository_slug"],
                        paths=(f"{other_root}/item-100",),
                    )

            # Other project's repository slug (with identical repo name and number)
            with self.assertRaises(ProjectOwnershipError):
                check_project_operation_scope(
                    selected["key"],
                    registry,
                    selected["trust_bytes"],
                    selected["key"],
                    selected["roots"],
                    selected["repository_slug"],
                    slugs=(other["repository_slug"],),
                )

            # Other project's trust bytes
            with self.assertRaises(Exception) as ctx:
                check_project_operation_scope(
                    selected["key"],
                    registry,
                    other["trust_bytes"],
                    selected["key"],
                    selected["roots"],
                    selected["repository_slug"],
                    paths=(selected["roots"][0],),
                )
            self.assertEqual(str(ctx.exception), "PROJECT_TRUST_DIGEST_MISMATCH")

            # Other project's registry entry only
            other_only_registry = {other["key"]: other["digest_hex"]}
            with self.assertRaises(Exception) as ctx:
                check_project_operation_scope(
                    selected["key"],
                    other_only_registry,
                    selected["trust_bytes"],
                    selected["key"],
                    selected["roots"],
                    selected["repository_slug"],
                    paths=(selected["roots"][0],),
                )
            self.assertEqual(str(ctx.exception), "PROJECT_NOT_REGISTERED")

            # Other project's key as project_id
            with self.assertRaises(Exception) as ctx:
                check_project_operation_scope(
                    selected["key"],
                    registry,
                    selected["trust_bytes"],
                    other["key"],
                    selected["roots"],
                    selected["repository_slug"],
                    paths=(selected["roots"][0],),
                )
            self.assertEqual(str(ctx.exception), "PROJECT_CONTEXT_MISMATCH")

    def test_trust_digest_agreement_and_unsupported_operations(self):
        a = self.project_a
        start_digest = a["digest_bytes"]

        # Same bytes: selection binding accepts and digest check reports unchanged
        same_bytes = bytes(a["trust_bytes"])
        end_digest_same = hashlib.sha256(same_bytes).digest()
        self.assertIsNone(
            check_project_selection(a["key"], self.registry, same_bytes, a["key"])
        )
        self.assertIsNone(check_trust_digest_unchanged(start_digest, end_digest_same))

        # Changed bytes: both refuse
        changed_bytes = a["trust_bytes"] + b"-modified"
        end_digest_changed = hashlib.sha256(changed_bytes).digest()
        with self.assertRaises(Exception) as sel_ctx:
            check_project_selection(a["key"], self.registry, changed_bytes, a["key"])
        self.assertEqual(str(sel_ctx.exception), "PROJECT_TRUST_DIGEST_MISMATCH")

        with self.assertRaises(Exception) as dig_ctx:
            check_trust_digest_unchanged(start_digest, end_digest_changed)
        self.assertEqual(str(dig_ctx.exception), "TRUST_CHANGED_DURING_RUN")

        # Every operation name documented as unsupported, plus names outside the set
        documented_unsupported = (
            "update_project",
            "revalidate_project",
            "unregister_project",
            "rollback_migration",
        )
        outside_set = (
            "create_project",
            "inspect_project",
            "",
            None,
            42,
        )
        for op in documented_unsupported + outside_set:
            with self.assertRaises(Exception) as op_ctx:
                check_project_operation(op)
            self.assertEqual(str(op_ctx.exception), "PROJECT_OPERATION_UNSUPPORTED")

    def test_refusals_expose_only_error_code_and_no_input_values(self):
        sentinel_key = "sentinel-proj-key-3397"
        sentinel_pid = "sentinel-proj-ctx-2286"
        sentinel_bytes = b"sentinel-trust-bytes-4408"
        sentinel_digest_hex = hashlib.sha256(sentinel_bytes).hexdigest()
        sentinel_root = "/synthetic/sentinel-root-9182"
        sentinel_bad_path = "/synthetic/sentinel-outside-path-7741"
        sentinel_slug = "sentinel-org-6632/sentinel-repo-5519"
        sentinel_bad_slug = "sentinel-other-org-8814/sentinel-other-repo-9925"
        sentinel_op = "sentinel-operation-1175"
        sentinel_start_digest = b"sentinel-start-digest-0001-bytes"
        sentinel_end_digest = b"sentinel-end-digest-000002-bytes"

        registry = {sentinel_key: sentinel_digest_hex}
        forbidden_fragments = (
            sentinel_key,
            sentinel_pid,
            "sentinel-trust-bytes-4408",
            sentinel_digest_hex,
            sentinel_root,
            sentinel_bad_path,
            sentinel_slug,
            sentinel_bad_slug,
            sentinel_op,
            "sentinel-start-digest",
            "sentinel-end-digest",
        )

        refusal_calls = [
            (
                "PROJECT_SELECTION_REQUIRED",
                lambda: check_project_selection(None, registry, sentinel_bytes, sentinel_pid),
            ),
            (
                "PROJECT_NOT_REGISTERED",
                lambda: check_project_selection(
                    "sentinel-missing-key-0000", registry, sentinel_bytes, sentinel_pid
                ),
            ),
            (
                "PROJECT_TRUST_DIGEST_MISMATCH",
                lambda: check_project_selection(
                    sentinel_key, registry, b"sentinel-wrong-bytes-9999", sentinel_key
                ),
            ),
            (
                "PROJECT_CONTEXT_MISMATCH",
                lambda: check_project_selection(
                    sentinel_key, registry, sentinel_bytes, sentinel_pid
                ),
            ),
            (
                PROJECT_CONTEXT_MISMATCH,
                lambda: require_project_ownership(
                    (sentinel_root,), sentinel_slug, path=sentinel_bad_path
                ),
            ),
            (
                PROJECT_CONTEXT_MISMATCH,
                lambda: require_project_ownership(
                    (sentinel_root,), sentinel_slug, slug=sentinel_bad_slug
                ),
            ),
            (
                PROJECT_CONTEXT_MISMATCH,
                lambda: check_project_operation_scope(
                    sentinel_key,
                    registry,
                    sentinel_bytes,
                    sentinel_key,
                    (sentinel_root,),
                    sentinel_slug,
                    paths=(sentinel_bad_path,),
                    slugs=(sentinel_bad_slug,),
                ),
            ),
            (
                "PROJECT_OPERATION_UNSUPPORTED",
                lambda: check_project_operation(sentinel_op),
            ),
            (
                "TRUST_CHANGED_DURING_RUN",
                lambda: check_trust_digest_unchanged(
                    sentinel_start_digest, sentinel_end_digest
                ),
            ),
        ]

        for expected_code, fn in refusal_calls:
            with self.assertRaises(Exception) as ctx:
                fn()
            exc = ctx.exception
            self.assertEqual(str(exc), expected_code)
            self.assertEqual(exc.args, (expected_code,))
            rendered = f"{exc!s} {exc!r}"
            for fragment in forbidden_fragments:
                self.assertNotIn(fragment, rendered)


if __name__ == "__main__":
    unittest.main()
