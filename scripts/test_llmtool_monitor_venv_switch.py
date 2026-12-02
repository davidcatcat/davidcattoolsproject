"""The monitor, started by an interpreter without PyYAML, switches once to the
checkout's own venv interpreter; with none usable it names the missing
dependency as an environment problem, never as an unreadable policy.

No test here holds a credential-shaped string. PyYAML's absence is simulated
(sys.modules entry None) and the configuration refusal is injected."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = os.path.dirname(os.path.abspath(__file__))
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import llmtool_monitor as mon

NOW = 1_800_000_000.0


class MissingPyYamlTests(unittest.TestCase):
    def setUp(self):
        mon.waiting_scan_reset()
        self.addCleanup(mon.waiting_scan_reset)
        self.config = mon._checkout_llmtool_module("config", "repository_config")

    def _rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "worker-dispatch.json")
            Path(path).write_bytes(b"{}")
            rows = mon.office_rows([], NOW, codex_root=tmp, claude_root=tmp, canonical=tmp,
                                   opencode_db=os.path.join(tmp, "none.db"),
                                   cwd_of=lambda pid: None, cpu_of=lambda pid: 0.0,
                                   dispatch=path, llmtool_tasks=os.path.join(tmp, "tasks"))
        return {row.name: row for row in rows}

    def test_missing_pyyaml_is_an_environment_problem_not_unreadable(self):
        refusal = self.config.LLMToolError("PyYAML is required; install tools/llmtool in a virtualenv")
        with patch.dict(sys.modules, {"yaml": None}), \
                patch.object(self.config, "repository_config", side_effect=refusal):
            self.assertEqual(mon.worker_dispatch(b"{}"), ({}, "environment"))
            self.assertEqual(mon.worker_dispatch(None), ({}, "environment"))
            rows = self._rows()
        text = mon.DISPATCH_PROBLEMS["environment"]
        self.assertIn("PyYAML", text)
        self.assertNotIn(mon.DISPATCH_PROBLEMS["unreadable"], text)
        self.assertNotIn("派工政策無法讀取", text)
        self.assertEqual(rows["agy"].state, mon.UNCHECKED)
        self.assertTrue(rows["agy"].detail.startswith(text))
        self.assertNotIn("派工政策無法讀取", rows["agy"].detail)
        self.assertEqual(rows["agy"].authority, "")

    def test_a_real_configuration_refusal_stays_unreadable(self):
        with patch.object(self.config, "repository_config", side_effect=RuntimeError("synthetic")):
            self.assertEqual(mon.worker_dispatch(b"{}"), ({}, "unreadable"))

    def test_module_that_cannot_be_loaded_is_unreadable_when_pyyaml_is_present(self):
        load = mon._checkout_llmtool_module
        with patch.object(mon, "_checkout_llmtool_module",
                          side_effect=lambda name, required: (
                              None if name == "config" else load(name, required))):
            self.assertEqual(mon.worker_dispatch(b"{}")[1], "unreadable")


class VenvSwitchTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = os.path.realpath(self._tmp.name)
        self.script = os.path.join(self.root, "scripts", "llmtool_monitor.py")
        self.venv = os.path.join(self.root, "tools", "llmtool", ".venv")
        self.calls = []
        self.environ = {}

    def _make_venv(self, venv=None):
        python = os.path.join(venv or self.venv, "bin", "python")
        os.makedirs(os.path.dirname(python), exist_ok=True)
        Path(python).write_text("#!/bin/sh\n", encoding="utf-8")
        os.chmod(python, 0o755)
        return python

    def _switch(self, argv=("--once", "--no-github"), *, missing=True, executable="/usr/bin/python3",
                execv=None, probe=lambda path: True):
        # probe=None uses the real interpreter probe (runs the target once).
        return mon.switch_to_checkout_venv(
            list(argv), script=self.script, executable=executable, environ=self.environ,
            execv=execv or (lambda path, args: self.calls.append((path, args))),
            pyyaml_missing=lambda config: missing, probe=probe)

    def test_switches_to_the_checkout_venv_with_the_same_arguments(self):
        target = self._make_venv()
        argv = ["--interval", "2", "--plain"]
        self.assertTrue(self._switch(argv))
        self.assertEqual(self.calls, [(target, [target, self.script, *argv])])

    def test_switches_at_most_once(self):
        self._make_venv()
        self.assertTrue(self._switch())
        self.assertTrue(self.environ.get(mon.VENV_SWITCH_MARK))
        # The new process inherits the mark: even if PyYAML is still missing, no second switch.
        self.assertFalse(self._switch())
        self.assertFalse(self._switch())
        self.assertEqual(len(self.calls), 1)

    def test_no_switch_when_pyyaml_loads(self):
        self._make_venv()
        self.assertFalse(self._switch(missing=False))
        self.assertEqual(self.calls, [])

    def test_no_switch_without_a_checkout_venv(self):
        self.assertFalse(self._switch())
        self.assertEqual(self.calls, [])
        self.assertNotIn(mon.VENV_SWITCH_MARK, self.environ)

    def test_no_switch_when_already_running_the_checkout_venv_interpreter(self):
        target = self._make_venv()
        self.assertFalse(self._switch(executable=target))
        self.assertEqual(self.calls, [])

    def test_only_an_interpreter_inside_this_checkout(self):
        with tempfile.TemporaryDirectory() as outside_dir:
            outside = os.path.realpath(outside_dir)
            self._make_venv(os.path.join(outside, "venv"))
            os.makedirs(os.path.dirname(self.venv))
            os.symlink(os.path.join(outside, "venv"), self.venv)   # .venv leads out of the checkout
            self.assertIsNone(mon.checkout_venv_python(self.root))
            self.assertFalse(self._switch())
            self.assertEqual(self.calls, [])

    def test_a_bin_directory_that_leads_out_is_refused(self):
        with tempfile.TemporaryDirectory() as outside_dir:
            outside = os.path.realpath(outside_dir)
            self._make_venv(os.path.join(outside, "venv"))
            os.makedirs(self.venv)
            os.symlink(os.path.join(outside, "venv", "bin"), os.path.join(self.venv, "bin"))
            self.assertIsNone(mon.checkout_venv_python(self.root))
            self.assertFalse(self._switch())
            self.assertEqual(self.calls, [])

    def test_a_non_executable_interpreter_is_refused(self):
        target = self._make_venv()
        os.chmod(target, 0o644)
        self.assertIsNone(mon.checkout_venv_python(self.root))
        self.assertFalse(self._switch())

    def test_an_executable_that_is_not_python_is_not_switched_to(self):
        # The stand-in is an executable shell script that exits quietly; the real
        # probe runs it once and must refuse it, so execv is never reached.
        self._make_venv()
        self.assertFalse(self._switch(probe=None))
        self.assertEqual(self.calls, [])
        self.assertNotIn(mon.VENV_SWITCH_MARK, self.environ)

    def test_an_executable_that_cannot_start_is_not_switched_to(self):
        target = self._make_venv()
        Path(target).write_text("#!/nonexistent/interpreter\n", encoding="utf-8")
        self.assertFalse(self._switch(probe=None))
        self.assertEqual(self.calls, [])
        self.assertNotIn(mon.VENV_SWITCH_MARK, self.environ)

    def test_a_probe_refusal_means_no_switch_and_no_mark(self):
        self._make_venv()
        self.assertFalse(self._switch(probe=lambda path: False))
        self.assertEqual(self.calls, [])
        self.assertNotIn(mon.VENV_SWITCH_MARK, self.environ)

    def test_a_script_that_prints_a_fixed_answer_and_ignores_its_arguments_is_refused(self):
        # F1: a script that ignores -I and -c and prints a fixed string (even
        # the right digest for some other nonce) is not Python and never wins.
        target = self._make_venv()
        stale = mon._venv_probe_answer("n-some-other-nonce").decode("ascii")
        Path(target).write_text(f"#!/bin/sh\nprintf %s {stale}\n", encoding="utf-8")
        self.assertFalse(mon.interpreter_loads_pyyaml(target))
        self.assertFalse(self._switch(probe=None))
        self.assertEqual(self.calls, [])
        self.assertNotIn(mon.VENV_SWITCH_MARK, self.environ)

    def test_the_probe_nonce_is_fresh_for_every_run(self):
        target = self._make_venv()
        seen = []
        real_run = mon.subprocess.run

        def record(cmd, **kwargs):
            seen.append(cmd[-1])
            return real_run(cmd, **kwargs)
        with patch.object(mon.subprocess, "run", side_effect=record):
            mon.interpreter_loads_pyyaml(target)
            mon.interpreter_loads_pyyaml(target)
        self.assertEqual(len(seen), 2)
        self.assertNotEqual(seen[0], seen[1])

    def test_the_probe_refuses_an_interpreter_that_fails(self):
        target = self._make_venv()
        nonce = "n-fixed"
        answer = mon._venv_probe_answer(nonce).decode("ascii")
        Path(target).write_text(f"#!/bin/sh\nprintf %s {answer}\nexit 1\n", encoding="utf-8")
        self.assertFalse(mon.interpreter_loads_pyyaml(target, nonce))

    def test_the_probe_accepts_a_real_python_with_pyyaml(self):
        # A real interpreter runs the probe code; only meaningful where PyYAML loads.
        try:
            import yaml   # noqa: F401
        except ImportError:
            self.skipTest("PyYAML is not installed in this interpreter")
        target = self._make_venv()
        Path(target).write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
        self.assertTrue(mon.interpreter_loads_pyyaml(target))
        self.assertTrue(self._switch(probe=None))
        self.assertEqual(len(self.calls), 1)

    def test_the_probe_refuses_a_real_python_without_pyyaml(self):
        # -S leaves out site-packages, where PyYAML lives, so the real Python
        # runs the probe code but cannot import yaml.
        target = self._make_venv()
        Path(target).write_text(f'#!/bin/sh\nexec "{sys.executable}" -S "$@"\n', encoding="utf-8")
        try:
            import subprocess
            has_stdlib_yaml = subprocess.run(
                [sys.executable, "-S", "-c", "import yaml"], capture_output=True).returncode == 0
        except OSError:
            has_stdlib_yaml = True
        if has_stdlib_yaml:
            self.skipTest("PyYAML loads even without site-packages here")
        self.assertFalse(mon.interpreter_loads_pyyaml(target))

    def test_the_probe_is_the_default_before_exec(self):
        self._make_venv()
        with patch.object(mon, "interpreter_loads_pyyaml", return_value=False) as probe:
            self.assertFalse(self._switch(probe=None))
        probe.assert_called_once()
        self.assertEqual(self.calls, [])

    def test_a_failed_exec_does_not_switch_and_leaves_no_mark(self):
        self._make_venv()

        def refuse(path, args):
            raise OSError("synthetic")
        self.assertFalse(self._switch(execv=refuse))
        self.assertNotIn(mon.VENV_SWITCH_MARK, self.environ)


if __name__ == "__main__":
    unittest.main()
