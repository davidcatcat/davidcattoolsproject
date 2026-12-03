"""#3330: refuse a new task CLI action unless tools/llmtool/llmtool/cli.py is in write.

The detection rule is deterministic text matching on the spec's goal and
acceptance fields only. Existing task commands such as task advance and task
delegate are not refused, and the check never reads repository code.
"""

import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "spec_preflight.py"

SPEC = importlib.util.spec_from_file_location("spec_preflight_cli_action_3330", SCRIPT)
spec_preflight = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(spec_preflight)

CLI_WRITE = "tools/llmtool/llmtool/cli.py"
FAIL = "SPEC_PREFLIGHT_FAIL:new_task_cli_action_write_missing\n"
OK = "SPEC_PREFLIGHT_OK\n"

BASE_SPEC = {
    "request": "Add a bounded helper.",
    "summary": "Screen a dispatch spec locally.",
    "goal": "Print field names only.",
    "acceptance": ["Return a clean result."],
    "write": ["tools/llmtool/scripts/spec_preflight.py"],
}


class NewTaskCliActionTests(unittest.TestCase):
    def run_main(self, spec):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "spec.json"
            path.write_text(json.dumps(spec), encoding="utf-8")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                status = spec_preflight.main([str(path)])
            return status, output.getvalue()

    def test_goal_new_task_sub_command_without_cli_write_is_refused(self):
        spec = dict(BASE_SPEC, goal="Add a new task sub-command named archive.")
        self.assertEqual(spec_preflight.check_new_task_cli_action(spec),
                         ["new_task_cli_action_write_missing"])
        self.assertEqual(spec_preflight.check(spec), ["new_task_cli_action_write_missing"])
        self.assertEqual(self.run_main(spec), (1, FAIL))

    def test_acceptance_new_task_cli_action_without_cli_write_is_refused(self):
        spec = dict(BASE_SPEC,
                    acceptance=["The CLI gains a new task CLI action for archiving."])
        self.assertEqual(spec_preflight.check_new_task_cli_action(spec),
                         ["new_task_cli_action_write_missing"])
        self.assertEqual(self.run_main(spec), (1, FAIL))

    def test_cli_write_allows_the_new_task_sub_command(self):
        for key in ("write", "write_paths"):
            with self.subTest(key=key):
                spec = dict(BASE_SPEC, goal="Introduce a new task action.",
                            acceptance=["The new task action is wired."])
                spec.pop("write", None)
                spec[key] = [CLI_WRITE]
                self.assertEqual(spec_preflight.check_new_task_cli_action(spec), [])
                self.assertEqual(self.run_main(spec), (0, OK))

    def test_existing_task_commands_are_not_refused(self):
        specs = (
            dict(BASE_SPEC,
                 goal="Document the existing task advance and task delegate commands."),
            dict(BASE_SPEC,
                 acceptance=["Add tests for the task advance command."]),
            dict(BASE_SPEC,
                 acceptance=["No new sub-command is added; task advance stays as is."]),
            dict(BASE_SPEC,
                 goal="Add a task command example for the existing task advance."),
        )
        for spec in specs:
            with self.subTest(goal=spec["goal"], acceptance=spec["acceptance"]):
                self.assertEqual(spec_preflight.check_new_task_cli_action(spec), [])
                self.assertEqual(self.run_main(spec), (0, OK))

    def test_only_goal_and_acceptance_are_matched(self):
        spec = dict(BASE_SPEC,
                    request="Add a new task sub-command.",
                    summary="Introduce a new task CLI action.")
        self.assertEqual(spec_preflight.check_new_task_cli_action(spec), [])
        self.assertEqual(self.run_main(spec), (0, OK))

    def test_module_docstring_states_the_detection_rule(self):
        docstring = spec_preflight.__doc__ or ""
        self.assertIn("goal and acceptance", docstring)
        self.assertIn("cli.py", docstring)
        self.assertIn("never reads repository code", docstring)


if __name__ == "__main__":
    unittest.main()
