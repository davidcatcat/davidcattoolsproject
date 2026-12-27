"""Issue #3989: TreeGuard command arguments from plain facts."""

import sys
import unittest
from pathlib import Path

from llmtool import treeguard_command

_TREEGUARD_ROOT = Path(__file__).resolve().parents[2] / "treeguard"
if str(_TREEGUARD_ROOT) not in sys.path:
    sys.path.insert(0, str(_TREEGUARD_ROOT))

from treeguard import cli as treeguard_cli  # noqa: E402

BASE = "0" * 40
DIGEST = "d" * 64


def build(operation, facts):
    return treeguard_command.build_arguments(operation, facts)


class AcceptedOperationsTests(unittest.TestCase):
    """Correct facts give arguments the TreeGuard parser accepts."""

    def parse(self, arguments):
        return treeguard_cli._parser().parse_args(arguments)

    def test_create_arguments_are_accepted(self):
        arguments = build("create", {
            "name": "task1", "path": "/work/task1",
            "branch": "feat/task1", "base": BASE,
        })
        self.assertEqual(arguments, [
            "create", "task1", "--path", "/work/task1",
            "--branch", "feat/task1", "--base", BASE,
        ])
        parsed = self.parse(arguments)
        self.assertEqual(parsed.command, "create")
        self.assertEqual(
            (parsed.name, parsed.path, parsed.branch, parsed.base),
            ("task1", "/work/task1", "feat/task1", BASE),
        )

    def test_retire_plan_arguments_are_accepted(self):
        arguments = build("retire-plan", {
            "name": "task1", "generation": 2,
            "integrated_into": ["refs/heads/main", "refs/heads/release"],
        })
        self.assertEqual(arguments, [
            "retire-plan", "task1", "--generation", "2",
            "--integrated-into", "refs/heads/main",
            "--integrated-into", "refs/heads/release",
        ])
        parsed = self.parse(arguments)
        self.assertEqual(parsed.command, "retire-plan")
        self.assertEqual(parsed.name, "task1")
        self.assertEqual(parsed.generation, 2)
        self.assertEqual(parsed.integrated_into,
                         ["refs/heads/main", "refs/heads/release"])

    def test_retire_execute_arguments_are_accepted(self):
        arguments = build("retire-execute", {
            "name": "task1", "generation": 3,
            "integrated_into": ["refs/heads/main"],
            "digest": DIGEST, "backup_to": "/backups/task1",
        })
        self.assertEqual(arguments, [
            "retire-execute", "task1", "--generation", "3",
            "--integrated-into", "refs/heads/main",
            "--digest", DIGEST, "--backup-to", "/backups/task1",
        ])
        parsed = self.parse(arguments)
        self.assertEqual(parsed.command, "retire-execute")
        self.assertEqual((parsed.name, parsed.generation, parsed.digest,
                          parsed.backup_to),
                         ("task1", 3, DIGEST, "/backups/task1"))
        self.assertEqual(parsed.integrated_into, ["refs/heads/main"])

    def test_retirement_binds_paths_and_head_and_limits_only_removal(self):
        facts = {"name": "task1", "expected_head": BASE,
                 "regenerable": ["build/", "__pycache__/module.pyc"]}
        plan = self.parse(build("retire-plan", facts))
        execute = self.parse(build("retire-execute", dict(
            facts, digest=DIGEST, backup_to="/backups/task1", remove_seconds=300)))
        for parsed in (plan, execute):
            self.assertEqual(parsed.expected_head, BASE)
            self.assertEqual(parsed.regenerable, facts["regenerable"])
        self.assertEqual(execute.remove_seconds, 300)

    def test_rebind_arguments_are_accepted(self):
        arguments = build("rebind", {"name": "task1"})
        self.assertEqual(arguments, ["rebind", "task1"])
        parsed = self.parse(arguments)
        self.assertEqual((parsed.command, parsed.name), ("rebind", "task1"))

    def test_rebind_of_a_moved_computer_is_accepted(self):
        arguments = build("rebind", {"name": "task1", "moved_computer": True})
        self.assertEqual(arguments, ["rebind", "task1", "--moved-computer"])
        self.assertTrue(self.parse(arguments).moved_computer)
        self.assertEqual(build("rebind", {"name": "task1", "moved_computer": False}),
                         ["rebind", "task1"])

    def test_worktree_name_commands_are_accepted(self):
        for operation in ("verify", "status", "repair"):
            with self.subTest(operation=operation):
                arguments = build(operation, {"name": "task1"})
                self.assertEqual(arguments, [operation, "task1"])
                parsed = self.parse(arguments)
                self.assertEqual((parsed.command, parsed.name),
                                 (operation, "task1"))

    def test_reconcile_arguments_are_accepted(self):
        arguments = build("reconcile", {})
        self.assertEqual(arguments, ["reconcile"])
        parsed = self.parse(arguments)
        self.assertEqual(parsed.command, "reconcile")
        self.assertIsNone(getattr(parsed, "name", None))

    def test_optional_retire_facts_may_be_absent(self):
        cases = (
            ("retire-plan", {"name": "task1"}),
            ("retire-execute", {"name": "task1", "digest": DIGEST,
                                "backup_to": "/backups/task1"}),
        )
        for operation, facts in cases:
            with self.subTest(operation=operation):
                parsed = self.parse(build(operation, facts))
                self.assertEqual(parsed.command, operation)
                self.assertIsNone(parsed.generation)
                self.assertEqual(parsed.integrated_into, [])


class RefusalTests(unittest.TestCase):
    """Missing, malformed or unexpected facts and unknown operations refuse."""

    def assertRefusal(self, result, code, detail):
        self.assertIsInstance(result, treeguard_command.Refusal)
        self.assertEqual(result.code, code)
        self.assertEqual(result.detail, detail)
        self.assertFalse(hasattr(result, "arguments"))

    def test_missing_required_fact_is_refused(self):
        cases = (
            ("create", {"path": "/p", "branch": "b", "base": BASE}, "name"),
            ("create", {"name": "task1", "branch": "b", "base": BASE}, "path"),
            ("create", {"name": "task1", "path": "/p", "base": BASE}, "branch"),
            ("create", {"name": "task1", "path": "/p", "branch": "b"}, "base"),
            ("retire-plan", {}, "name"),
            ("retire-execute", {"name": "task1", "backup_to": "/b"}, "digest"),
            ("retire-execute", {"name": "task1", "digest": DIGEST}, "backup_to"),
            ("rebind", {}, "name"),
            ("verify", {}, "name"),
            ("status", {}, "name"),
            ("repair", {}, "name"),
        )
        for operation, facts, detail in cases:
            with self.subTest(operation=operation, detail=detail):
                self.assertRefusal(build(operation, facts),
                                   treeguard_command.MISSING_FACT, detail)

    def test_malformed_fact_is_refused(self):
        cases = (
            ("create", {"name": "task1", "path": "/p", "branch": "b",
                        "base": "a" * 39}, "base"),
            ("create", {"name": "task1", "path": "/p", "branch": "b",
                        "base": "A" * 40}, "base"),
            ("create", {"name": "", "path": "/p", "branch": "b",
                        "base": BASE}, "name"),
            ("create", {"name": "-task1", "path": "/p", "branch": "b",
                        "base": BASE}, "name"),
            ("create", {"name": "task1", "path": 7, "branch": "b",
                        "base": BASE}, "path"),
            ("retire-plan", {"name": "task1", "generation": 0}, "generation"),
            ("retire-plan", {"name": "task1", "generation": True}, "generation"),
            ("retire-plan", {"name": "task1", "generation": "1"}, "generation"),
            ("retire-plan", {"name": "task1",
                             "integrated_into": "refs/heads/main"},
             "integrated_into"),
            ("retire-plan", {"name": "task1",
                             "integrated_into": ["main"]}, "integrated_into"),
            ("retire-plan", {"name": "task1",
                             "integrated_into": ["refs/heads/main", 5]},
             "integrated_into"),
            ("retire-execute", {"name": "task1", "digest": "",
                                "backup_to": "/b"}, "digest"),
            ("retire-execute", {"name": "task1", "digest": "d d",
                                "backup_to": "/b"}, "digest"),
            ("retire-execute", {"name": "task1", "digest": DIGEST,
                                "backup_to": ""}, "backup_to"),
            ("verify", {"name": ""}, "name"),
            ("verify", {"name": "-task1"}, "name"),
            ("verify", {"name": 5}, "name"),
            ("status", {"name": ""}, "name"),
            ("status", {"name": "-task1"}, "name"),
            ("status", {"name": 5}, "name"),
            ("repair", {"name": ""}, "name"),
            ("repair", {"name": "-task1"}, "name"),
            ("repair", {"name": 5}, "name"),
        )
        for operation, facts, detail in cases:
            with self.subTest(operation=operation, detail=detail, facts=facts):
                self.assertRefusal(build(operation, facts),
                                   treeguard_command.MALFORMED_FACT, detail)

    def test_unexpected_fact_is_refused(self):
        cases = (
            ("create", {"name": "task1", "path": "/p", "branch": "b",
                        "base": BASE, "digest": DIGEST}, "digest"),
            ("retire-plan", {"name": "task1", "digest": DIGEST}, "digest"),
            ("retire-execute", {"name": "task1", "digest": DIGEST,
                                "backup_to": "/b", "branch": "b"}, "branch"),
            ("rebind", {"name": "task1", "path": "/p"}, "path"),
            ("verify", {"name": "task1", "path": "/p"}, "path"),
            ("status", {"name": "task1", "digest": DIGEST}, "digest"),
            ("repair", {"name": "task1", "branch": "b"}, "branch"),
            ("reconcile", {"name": "task1"}, "name"),
        )
        for operation, facts, detail in cases:
            with self.subTest(operation=operation, detail=detail):
                self.assertRefusal(build(operation, facts),
                                   treeguard_command.UNEXPECTED_FACT, detail)

    def test_unknown_operation_is_refused(self):
        for operation in ("retire", "create ", "CREATE", "", None, 7):
            with self.subTest(operation=operation):
                detail = (operation if isinstance(operation, str)
                          else type(operation).__name__)
                self.assertRefusal(build(operation, {}),
                                   treeguard_command.UNKNOWN_OPERATION, detail)

    def test_facts_must_be_a_mapping(self):
        for facts in (None, [], "name=task1"):
            with self.subTest(facts=facts):
                self.assertRefusal(build("rebind", facts),
                                   treeguard_command.MALFORMED_FACT, "facts")

    def test_moved_computer_must_be_a_boolean(self):
        for value in (1, "true", None):
            with self.subTest(value=value):
                self.assertRefusal(build("rebind", {"name": "task1", "moved_computer": value}),
                                   treeguard_command.MALFORMED_FACT, "moved_computer")


if __name__ == "__main__":
    unittest.main()
