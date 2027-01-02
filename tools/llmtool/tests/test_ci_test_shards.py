import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest.mock import patch


TOOLS_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS_ROOT))
from scripts import ci_test_shards


class CiTestShardsTests(unittest.TestCase):
    def test_partition_covers_discovered_modules_once_for_one_to_four_shards(self):
        modules = {path.name for path in ci_test_shards.TESTS.glob("test_*.py")}
        for count in range(1, 5):
            with self.subTest(shard_count=count):
                shards = ci_test_shards.partition(count)
                flattened = [module for shard in shards for module in shard]
                self.assertEqual(set(flattened), modules)
                self.assertEqual(len(flattened), len(set(flattened)))
                self.assertEqual(len(shards), count)

    def test_partition_is_deterministic_and_balanced_within_largest_module(self):
        timing_data = json.loads(ci_test_shards.TIMINGS.read_text(encoding="utf-8"))
        weights = timing_data["modules"]
        default = timing_data["default_seconds"]
        for count in range(1, 5):
            first = ci_test_shards.partition(count)
            self.assertEqual(first, ci_test_shards.partition(count))
            totals = [sum(weights.get(module, default) for module in shard) for shard in first]
            largest = max(
                (weights.get(module, default) for shard in first for module in shard),
                default=default,
            )
            self.assertLessEqual(max(totals) - min(totals), largest)

    def test_unknown_module_uses_default_weight(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            test_dir = root / "tests"
            test_dir.mkdir()
            (test_dir / "test_known.py").touch()
            (test_dir / "test_unknown.py").touch()
            timing_path = root / "timings.json"
            timing_path.write_text(
                json.dumps({"default_seconds": 7, "modules": {"test_known.py": 50}}),
                encoding="utf-8",
            )
            with patch.object(ci_test_shards, "TESTS", test_dir), patch.object(
                ci_test_shards, "TIMINGS", timing_path
            ):
                self.assertEqual(
                    ci_test_shards.partition(2),
                    [["test_known.py"], ["test_unknown.py"]],
                )

    def test_output_without_timings_unchanged_versus_default_file(self):
        for count in range(1, 5):
            with self.subTest(shard_count=count):
                self.assertEqual(
                    ci_test_shards.partition(count),
                    ci_test_shards.partition(count, timings=ci_test_shards.TIMINGS),
                )
        for shard in (1, 2, 3):
            with self.subTest(shard=shard):
                proc_default = subprocess.run(
                    [
                        sys.executable,
                        str(TOOLS_ROOT / "scripts" / "ci_test_shards.py"),
                        "3",
                        str(shard),
                    ],
                    capture_output=True,
                    text=True,
                    check=True,
                )
                proc_explicit = subprocess.run(
                    [
                        sys.executable,
                        str(TOOLS_ROOT / "scripts" / "ci_test_shards.py"),
                        "3",
                        str(shard),
                        "--timings",
                        str(ci_test_shards.TIMINGS),
                    ],
                    capture_output=True,
                    text=True,
                    check=True,
                )
                self.assertEqual(proc_default.stdout, proc_explicit.stdout)

    def test_mac_file_loads_with_exact_entries(self):
        mac_path = getattr(
            ci_test_shards,
            "MAC_TIMINGS",
            TOOLS_ROOT / "ci" / "mac-test-module-seconds.json",
        )
        self.assertTrue(mac_path.exists())
        data = json.loads(mac_path.read_text(encoding="utf-8"))
        self.assertEqual(data.get("default_seconds"), 3)
        expected_modules = {
            "test_task_completion.py": 300,
            "test_opencode_worker.py": 269,
            "test_gw_agent_route_wiring.py": 243,
            "test_task_submission_cli.py": 207,
            "test_worktree_env.py": 154,
            "test_chat_tui.py": 127,
            "test_ci_mac_modules.py": 85,
            "test_cli.py": 82,
            "test_developer_route_contract.py": 77,
            "test_task_codex_delegate.py": 66,
            "test_merge_train.py": 61,
            "test_merge_train_build.py": 55,
            "test_test_output_excerpts.py": 50,
            "test_developer_route_gw_agent.py": 41,
            "test_d6_worktree_retire.py": 40,
            "test_d6_worktree_lifecycle.py": 39,
            "test_ci_path_classes.py": 38,
            "test_claude_bg_dispatch.py": 37,
            "test_pm_runtime.py": 36,
            "test_merge_train_ops.py": 35,
            "test_train_member_closure.py": 34,
            "test_developer_route_claude.py": 33,
            "test_review_authority.py": 32,
            "test_github_events.py": 30,
            "test_task_advance.py": 27,
            "test_claude_skill_hook.py": 26,
            "test_cli_provider_lifecycle.py": 25,
            "test_d6_worktree_env.py": 23,
            "test_diagnostics_reader.py": 22,
            "test_active_pm_inbox.py": 20,
            "test_diagnostics_failure_matrix.py": 20,
        }
        self.assertEqual(data.get("modules"), expected_modules)
        self.assertEqual(len(data["modules"]), 31)

    def test_mac_file_disjoint_full_coverage_for_three_shards(self):
        mac_path = getattr(
            ci_test_shards,
            "MAC_TIMINGS",
            TOOLS_ROOT / "ci" / "mac-test-module-seconds.json",
        )
        shards = ci_test_shards.partition(3, timings=mac_path)
        self.assertEqual(len(shards), 3)
        modules = {path.name for path in ci_test_shards.TESTS.glob("test_*.py")}
        flattened = [module for shard in shards for module in shard]
        self.assertEqual(set(flattened), modules)
        self.assertEqual(len(flattened), len(set(flattened)))
        for i in range(len(shards)):
            for j in range(i + 1, len(shards)):
                self.assertTrue(set(shards[i]).isdisjoint(set(shards[j])))

    def test_mac_file_max_min_summed_seconds_within_sixty(self):
        mac_path = getattr(
            ci_test_shards,
            "MAC_TIMINGS",
            TOOLS_ROOT / "ci" / "mac-test-module-seconds.json",
        )
        data = json.loads(mac_path.read_text(encoding="utf-8"))
        weights = data["modules"]
        default = data["default_seconds"]
        shards = ci_test_shards.partition(3, timings=mac_path)

        summed_listed = [
            sum(weights[module] for module in shard if module in weights)
            for shard in shards
        ]
        self.assertLessEqual(max(summed_listed) - min(summed_listed), 60)

        summed_totals = [
            sum(weights.get(module, default) for module in shard)
            for shard in shards
        ]
        self.assertLessEqual(max(summed_totals) - min(summed_totals), 60)

    def test_mac_file_unlisted_module_uses_default_seconds(self):
        mac_path = getattr(
            ci_test_shards,
            "MAC_TIMINGS",
            TOOLS_ROOT / "ci" / "mac-test-module-seconds.json",
        )
        data = json.loads(mac_path.read_text(encoding="utf-8"))
        self.assertEqual(data["default_seconds"], 3)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            test_dir = root / "tests"
            test_dir.mkdir()
            (test_dir / "test_listed.py").touch()
            (test_dir / "test_unlisted.py").touch()
            timing_path = root / "custom_timings.json"
            timing_path.write_text(
                json.dumps(
                    {
                        "default_seconds": 3,
                        "modules": {"test_listed.py": 20},
                    }
                ),
                encoding="utf-8",
            )
            with patch.object(ci_test_shards, "TESTS", test_dir):
                shards = ci_test_shards.partition(2, timings=timing_path)
                self.assertEqual(
                    shards,
                    [["test_listed.py"], ["test_unlisted.py"]],
                )

    def test_nan_default_timing_file_rejected_by_partition_and_cli(self):
        with tempfile.TemporaryDirectory() as directory:
            timing_path = Path(directory) / "nan_timings.json"
            timing_path.write_text(
                '{"default_seconds": NaN, "modules": {}}',
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                ci_test_shards.partition(3, timings=timing_path)
            proc = subprocess.run(
                [
                    sys.executable,
                    str(TOOLS_ROOT / "scripts" / "ci_test_shards.py"),
                    "3",
                    "1",
                    "--timings",
                    str(timing_path),
                ],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertEqual(proc.stdout, "")
            self.assertEqual(proc.stderr.strip(), ci_test_shards.INVALID_TIMING_DIAGNOSTIC)

    def test_invalid_timing_files_rejected_by_partition_and_cli(self):
        invalid_payloads = {
            "default_inf": '{"default_seconds": Infinity, "modules": {}}',
            "default_neg_inf": '{"default_seconds": -Infinity, "modules": {}}',
            "module_nan": '{"default_seconds": 3, "modules": {"test_cli.py": NaN}}',
            "module_inf": '{"default_seconds": 3, "modules": {"test_cli.py": Infinity}}',
            "default_bool_true": json.dumps({"default_seconds": True, "modules": {}}),
            "default_bool_false": json.dumps({"default_seconds": False, "modules": {}}),
            "module_bool_true": json.dumps({"default_seconds": 3, "modules": {"test_cli.py": True}}),
            "module_bool_false": json.dumps({"default_seconds": 3, "modules": {"test_cli.py": False}}),
            "default_zero": json.dumps({"default_seconds": 0, "modules": {}}),
            "default_zero_float": json.dumps({"default_seconds": 0.0, "modules": {}}),
            "default_negative": json.dumps({"default_seconds": -5, "modules": {}}),
            "module_negative": json.dumps({"default_seconds": 3, "modules": {"test_cli.py": -1}}),
            "default_string": json.dumps({"default_seconds": "10", "modules": {}}),
            "default_null": json.dumps({"default_seconds": None, "modules": {}}),
            "module_string": json.dumps({"default_seconds": 3, "modules": {"test_cli.py": "5"}}),
            "module_null": json.dumps({"default_seconds": 3, "modules": {"test_cli.py": None}}),
            "shape_list": json.dumps([1, 2, 3]),
            "shape_missing_default": json.dumps({"modules": {}}),
            "shape_missing_modules": json.dumps({"default_seconds": 3}),
            "shape_modules_list": json.dumps({"default_seconds": 3, "modules": []}),
            "shape_empty_module_key": json.dumps({"default_seconds": 3, "modules": {"": 1}}),
            "default_huge_int": '{"default_seconds": ' + ("1" + "0" * 400) + ', "modules": {}}',
            "module_huge_int": (
                '{"default_seconds": 3, "modules": {"test_cli.py": '
                + ("1" + "0" * 400)
                + "}}"
            ),
            "duplicate_default_malformed_then_valid": (
                '{"default_seconds": "bad", "default_seconds": 3, "modules": {}}'
            ),
            "duplicate_default_valid": (
                '{"default_seconds": 3, "default_seconds": 5, "modules": {}}'
            ),
            "duplicate_modules_key": (
                '{"default_seconds": 3, "modules": {}, "modules": {"test_cli.py": 1}}'
            ),
            "duplicate_module_weight_valid": (
                '{"default_seconds": 3, "modules": {"test_cli.py": 5, "test_cli.py": 10}}'
            ),
            "duplicate_module_weight_malformed_then_valid": (
                '{"default_seconds": 3, "modules": {"test_cli.py": -1, "test_cli.py": 10}}'
            ),
            "malformed_json": "{not json",
        }
        cli_checked = {
            "module_nan",
            "default_bool_true",
            "module_negative",
            "shape_modules_list",
            "default_huge_int",
            "module_huge_int",
            "duplicate_default_malformed_then_valid",
            "duplicate_default_valid",
            "duplicate_modules_key",
            "duplicate_module_weight_valid",
            "malformed_json",
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, payload in invalid_payloads.items():
                with self.subTest(case=name):
                    timing_path = root / f"{name}.json"
                    timing_path.write_text(payload, encoding="utf-8")
                    with self.assertRaises(ValueError):
                        ci_test_shards.partition(3, timings=timing_path)
                    if name in cli_checked:
                        proc = subprocess.run(
                            [
                                sys.executable,
                                str(TOOLS_ROOT / "scripts" / "ci_test_shards.py"),
                                "3",
                                "1",
                                "--timings",
                                str(timing_path),
                            ],
                            capture_output=True,
                            text=True,
                        )
                        self.assertNotEqual(proc.returncode, 0)
                        self.assertEqual(proc.stdout, "")
                        self.assertEqual(
                            proc.stderr.strip(),
                            ci_test_shards.INVALID_TIMING_DIAGNOSTIC,
                        )

    def test_duplicate_timing_keys_rejected_before_planning_shards(self):
        payloads = {
            "duplicate_top_level": '{"default_seconds": 3, "default_seconds": 5, "modules": {}}',
            "duplicate_module": '{"default_seconds": 3, "modules": {"test_cli.py": 5, "test_cli.py": 10}}',
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, payload in payloads.items():
                with self.subTest(case=name):
                    timing_path = root / f"{name}.json"
                    timing_path.write_text(payload, encoding="utf-8")
                    with patch.object(ci_test_shards, "TESTS") as mock_tests:
                        with self.assertRaises(ValueError):
                            ci_test_shards.partition(3, timings=timing_path)
                        mock_tests.glob.assert_not_called()

    def test_valid_zero_module_weight_and_float_weights_accepted(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            test_dir = root / "tests"
            test_dir.mkdir()
            (test_dir / "test_zero.py").touch()
            (test_dir / "test_heavy.py").touch()
            timing_path = root / "float_timings.json"
            timing_path.write_text(
                json.dumps(
                    {
                        "default_seconds": 1.5,
                        "modules": {"test_zero.py": 0, "test_heavy.py": 2.5},
                    }
                ),
                encoding="utf-8",
            )
            with patch.object(ci_test_shards, "TESTS", test_dir):
                shards = ci_test_shards.partition(2, timings=timing_path)
                self.assertEqual(shards, [["test_heavy.py"], ["test_zero.py"]])

    def test_large_finite_weights_do_not_overflow_shard_totals(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            test_dir = root / "tests"
            test_dir.mkdir()
            for index in range(6):
                (test_dir / f"test_mod_{index}.py").touch()
            timing_path = root / "large_timings.json"
            timing_path.write_text(
                '{"default_seconds": 1e308, "modules": {"test_mod_0.py": 1e308}}',
                encoding="utf-8",
            )
            with patch.object(ci_test_shards, "TESTS", test_dir):
                shards = ci_test_shards.partition(3, timings=timing_path)
            self.assertEqual([len(shard) for shard in shards], [2, 2, 2])
            self.assertEqual(
                shards,
                [
                    ["test_mod_0.py", "test_mod_3.py"],
                    ["test_mod_1.py", "test_mod_4.py"],
                    ["test_mod_2.py", "test_mod_5.py"],
                ],
            )

    def test_workflow_has_aggregate_gate_and_third_runner_mapping(self):
        workflow = (TOOLS_ROOT.parent.parent / ".github/workflows/llmtool-linux-ci.yml").read_text(
            encoding="utf-8"
        )
        self.assertIn("check (Linux ${{ matrix.python }})", workflow)
        self.assertIn("needs: [changes, shards]", workflow)
        self.assertIn("needs.shards.result", workflow)
        self.assertIn("always()", workflow)
        # #1253: GitHub-hosted runners only; the hosted boundary replaces the EC2 one.
        self.assertNotIn("self-hosted", workflow.split("jobs:", 1)[1])
        self.assertEqual(workflow.count("runs-on: ubuntu-24.04"), 6)
        self.assertEqual(workflow.count("- name: Check GitHub-hosted runner boundary"), 3)
        self.assertEqual(workflow.count('test "$RUNNER_ENVIRONMENT" = github-hosted'), 3)
        self.assertIn("name: check (docs)", workflow)
        self.assertIn("needs: changes", workflow)
        self.assertIn("tools/llmtool/scripts/docs_check.py", workflow)
        self.assertIn("needs.changes.outputs.code == 'true'", workflow)
        classify_match = re.search(
            r"(?ms)^      - name: Classify changed paths\n.*?^        run: \|\n"
            r"(?P<script>(?:^          [^\n]*\n|^          \n)*)",
            workflow,
        )
        self.assertIsNotNone(classify_match)
        classify_script = textwrap.dedent(classify_match.group("script"))
        cases = [
            (["tools/llmtool/README.md"], (False, True)),
            (["tools/llmtool/x/y.md"], (True, True)),
            (["tools/llmtool/llmtool/cli.py"], (True, False)),
            (["AGENTS.md"], (False, True)),
            (
                ["tools/llmtool/README.md", "tools/llmtool/llmtool/cli.py"],
                (True, True),
            ),
            (
                ["tools/llmtool/llmtool/cli.py", "tools/llmtool/README.md"],
                (True, True),
            ),
        ]
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            bin_dir = temp / "bin"
            bin_dir.mkdir()
            git_stub = bin_dir / "git"
            fake_sha = "0123456789abcdef0123456789abcdef01234567"
            git_stub.write_text(
                "#!/bin/sh\n"
                'case "$1" in\n'
                f'  rev-parse) echo "{fake_sha}" ;;\n'
                f'  merge-base) echo "{fake_sha}" ;;\n'
                "  diff)\n"
                '    if [ -n "${CLASSIFY_GIT_FAIL:-}" ]; then exit 1; fi\n'
                '    cat "$CLASSIFY_PATHS"\n'
                "    ;;\n"
                "  *) exit 1 ;;\n"
                "esac\n",
                encoding="utf-8",
            )
            git_stub.chmod(0o755)
            for paths, expected in cases:
                with self.subTest(paths=paths):
                    paths_file = temp / "input-paths"
                    paths_file.write_bytes(b"".join(path.encode() + b"\0" for path in paths))
                    output_file = temp / "github-output"
                    env = os.environ.copy()
                    env.update(
                        {
                            "PATH": f"{bin_dir}{os.pathsep}{env['PATH']}",
                            "GITHUB_EVENT_NAME": "pull_request",
                            "GITHUB_OUTPUT": str(output_file),
                            "RUNNER_TEMP": directory,
                            "CLASSIFY_PATHS": str(paths_file),
                            "BASE_SHA": fake_sha,
                            "EXPECTED_SHA": fake_sha,
                        }
                    )
                    subprocess.run(
                        ["bash", "-c", classify_script],
                        cwd=TOOLS_ROOT.parent.parent,
                        env=env,
                        check=True,
                        capture_output=True,
                        text=True,
                    )
                    result = dict(
                        line.split("=", 1)
                        for line in output_file.read_text(encoding="utf-8").splitlines()
                    )
                    self.assertEqual((result["code"] == "true", result["docs"] == "true"), expected)
            with self.subTest(changed_paths_unavailable=True):
                paths_file = temp / "input-paths"
                paths_file.write_bytes(b"tools/llmtool/README.md\0")
                output_file = temp / "github-output"
                env = os.environ.copy()
                env.update(
                    {
                        "PATH": f"{bin_dir}{os.pathsep}{env['PATH']}",
                        "GITHUB_EVENT_NAME": "pull_request",
                        "GITHUB_OUTPUT": str(output_file),
                        "RUNNER_TEMP": directory,
                        "CLASSIFY_PATHS": str(paths_file),
                        "BASE_SHA": fake_sha,
                        "EXPECTED_SHA": fake_sha,
                        "CLASSIFY_GIT_FAIL": "1",
                    }
                )
                completed = subprocess.run(
                    ["bash", "-c", classify_script],
                    cwd=TOOLS_ROOT.parent.parent,
                    env=env,
                    check=True,
                    capture_output=True,
                    text=True,
                )
                result = dict(
                    line.split("=", 1)
                    for line in output_file.read_text(encoding="utf-8").splitlines()
                )
                self.assertEqual(
                    (
                        result["code"],
                        result["docs"],
                        result["gateway"],
                        result["ai_loop"],
                    ),
                    ("true", "true", "false", "true"),
                )
                self.assertEqual(completed.stdout.count("::notice::"), 1)
                self.assertIn("changed paths were unavailable", completed.stdout)
                self.assertIn("full set", completed.stdout)
        self.assertIn(
            'unittest discover -s tools/llmtool/tests -p "$module" < /dev/null',
            workflow,
        )

    def test_offline_test_shard_step_runs_every_module_and_reports_failures(self):
        if shutil.which("bash") is None:
            self.skipTest("bash is missing")

        workflow = (TOOLS_ROOT.parent.parent / ".github/workflows/llmtool-linux-ci.yml").read_text(
            encoding="utf-8"
        )
        step_match = re.search(
            r"(?ms)^      - name: Offline test shard\n.*?^        run: \|\n"
            r"(?P<script>(?:^          [^\n]*\n|^          \n)*)",
            workflow,
        )
        self.assertIsNotNone(step_match)
        step_script = textwrap.dedent(step_match.group("script")).replace(
            "${{ matrix.shard }}", "1"
        )
        modules = ["test_alpha.py", "test_beta.py", "test_gamma.py"]

        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            bin_dir = temp / "bin"
            bin_dir.mkdir()
            log = temp / "commands.log"
            fake_make = bin_dir / "make"
            fake_make.write_text(
                "#!/bin/sh\n"
                "printf 'make %s\\n' \"$*\" >> \"$FAKE_COMMAND_LOG\"\n"
                "exit 0\n",
                encoding="utf-8",
            )
            fake_make.chmod(0o755)
            fake_python = temp / "fake_python"
            fake_python.write_text(
                "#!/bin/sh\n"
                "if [ \"$1\" = \"tools/llmtool/scripts/ci_test_shards.py\" ]; then\n"
                "  printf '%s\\n' test_alpha.py test_beta.py test_gamma.py\n"
                "  exit 0\n"
                "fi\n"
                "printf 'python %s\\n' \"$*\" >> \"$FAKE_COMMAND_LOG\"\n"
                "previous=''\n"
                "module=''\n"
                "for argument in \"$@\"; do\n"
                "  if [ \"$previous\" = '-p' ]; then module=\"$argument\"; fi\n"
                "  previous=\"$argument\"\n"
                "done\n"
                "case \" ${FAKE_PYTHON_FAIL:-} \" in\n"
                "  *\" $module \"*) exit 1 ;;\n"
                "esac\n"
                "exit 0\n",
                encoding="utf-8",
            )
            fake_python.chmod(0o755)

            def run_step(failing):
                log.write_text("", encoding="utf-8")
                env = os.environ.copy()
                env.update(
                    {
                        "PATH": f"{bin_dir}{os.pathsep}{env['PATH']}",
                        "JOB_PYTHON": str(fake_python),
                        "FAKE_COMMAND_LOG": str(log),
                        "FAKE_PYTHON_FAIL": failing,
                    }
                )
                return subprocess.run(
                    ["bash", "-e", "-c", step_script],
                    cwd=temp,
                    env=env,
                    capture_output=True,
                    text=True,
                )

            passing = run_step("")
            self.assertEqual(passing.returncode, 0, msg=passing.stdout + passing.stderr)
            command_lines = log.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(command_lines), 1 + len(modules))
            self.assertTrue(command_lines[0].startswith("make -C tools/llmtool syntax "))
            for index, module in enumerate(modules, start=1):
                self.assertIn(f"-p {module}", command_lines[index])
            self.assertNotIn("failed modules", passing.stdout)

            failing = run_step("test_alpha.py test_gamma.py")
            self.assertNotEqual(failing.returncode, 0)
            command_lines = log.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(command_lines), 1 + len(modules))
            self.assertTrue(command_lines[0].startswith("make -C tools/llmtool syntax "))
            for index, module in enumerate(modules, start=1):
                self.assertIn(f"-p {module}", command_lines[index])
            output_lines = [line for line in failing.stdout.splitlines() if line.strip()]
            self.assertIn(
                "failed modules: test_alpha.py test_gamma.py",
                output_lines[-1],
            )

    def test_workflow_paths_include_scripts_and_workflows_preserving_order(self):
        workflow = (TOOLS_ROOT.parent.parent / ".github/workflows/llmtool-linux-ci.yml").read_text(
            encoding="utf-8"
        )
        expected_paths = [
            "tools/llmtool/**",
            "!tools/llmtool/*.md",
            ".github/workflows/llmtool-linux-ci.yml",
            "tools/ec2-runner/**",
            "tools/safe-git/**",
            "tools/api-agent-gateway/**",
            "tools/ai-loop/**",
            "tools/treeguard/**",
            "AGENTS.md",
            "CLAUDE.md",
            ".claude/skills/**",
            "docs/**",
            "tools/llmtool/*.md",
            "*.md",
            "scripts/**",
            ".github/workflows/**",
            "**/*.md",
            "reports/**",
        ]
        header = workflow.split("jobs:", 1)[0]
        # Under push there are a branches list and a comment line before paths:,
        # and under pull_request a comment line comes before paths:.
        # Parse the lines between each paths: key and the next key without assuming
        # the trigger and paths: are adjacent.
        paths_matches = list(
            re.finditer(
                r"(?ms)^\s+paths:\n(?P<entries>.*?)(?=^\s+[a-zA-Z0-9_-]+:|\Z)",
                header,
            )
        )
        self.assertEqual(len(paths_matches), 2)
        self.assertIn("push:", header[: paths_matches[0].start()])
        self.assertIn(
            "pull_request:",
            header[paths_matches[0].end() : paths_matches[1].start()],
        )

        push_paths = [
            line.strip().lstrip("- ").strip("'\"")
            for line in paths_matches[0].group("entries").splitlines()
            if line.strip().startswith("-")
        ]
        self.assertEqual(push_paths, expected_paths)
        self.assertEqual(push_paths[-2:], ["**/*.md", "reports/**"])
        idx_llmtool = push_paths.index("tools/llmtool/**")
        self.assertEqual(push_paths[idx_llmtool + 1], "!tools/llmtool/*.md")

        pr_paths = [
            line.strip().lstrip("- ").strip("'\"")
            for line in paths_matches[1].group("entries").splitlines()
            if line.strip().startswith("-")
        ]
        self.assertEqual(pr_paths, expected_paths)
        self.assertEqual(pr_paths[-2:], ["**/*.md", "reports/**"])
        idx_llmtool_pr = pr_paths.index("tools/llmtool/**")
        self.assertEqual(pr_paths[idx_llmtool_pr + 1], "!tools/llmtool/*.md")

    def test_repository_script_tests_step_contract(self):
        workflow = (TOOLS_ROOT.parent.parent / ".github/workflows/llmtool-linux-ci.yml").read_text(
            encoding="utf-8"
        )
        shards_section = workflow.split("shards:", 1)[1].split("check:", 1)[0]
        self.assertIn("name: Repository script tests", shards_section)
        step_pos = shards_section.index("name: Repository script tests")
        clean_pos = shards_section.index("name: Working tree is clean")
        self.assertLess(step_pos, clean_pos)
        if "name: Safe-git preflight tests" in shards_section:
            safe_git_pos = shards_section.index("name: Safe-git preflight tests")
            self.assertLess(safe_git_pos, step_pos)

        step_match = re.search(
            r"(?ms)(?P<comment>(?:^[ ]*#[^\n]*\n)+)?[ ]*- name: Repository script tests\n(?P<body>.*?)(?=^[ ]*- name:|\Z)",
            shards_section,
        )
        self.assertIsNotNone(step_match)
        comment = step_match.group("comment") or ""
        body = step_match.group("body")

        self.assertIn("#1174", comment)
        self.assertIn("3.9", comment)
        self.assertIn("matrix.shard == 1 && matrix.python == '3.14'", body)
        self.assertIn("shell: bash", body)
        self.assertIn("PYTHONDONTWRITEBYTECODE: '1'", body)
        self.assertIn(
            '"$JOB_PYTHON" -B -m unittest discover -s scripts -p \'test_*.py\' < /dev/null',
            body,
        )

    def test_repository_script_tests_run_script_execution(self):
        if shutil.which("bash") is None:
            self.skipTest("bash is missing")

        workflow = (TOOLS_ROOT.parent.parent / ".github/workflows/llmtool-linux-ci.yml").read_text(
            encoding="utf-8"
        )
        step_match = re.search(
            r"(?ms)^      - name: Repository script tests\n.*?^        run: \|\n"
            r"(?P<script>(?:^          [^\n]*\n|^          \n)*)",
            workflow,
        )
        self.assertIsNotNone(step_match)
        step_script = textwrap.dedent(step_match.group("script"))

        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            (temp / "scripts").mkdir()
            skills_dir = temp / ".claude" / "skills"
            skills_dir.mkdir(parents=True)

            fake_python = temp / "fake_python"
            fake_python.write_text(
                "#!/bin/sh\n"
                "if [ -n \"$FAKE_PYTHON_LOG\" ]; then\n"
                "  echo \"$@\" >> \"$FAKE_PYTHON_LOG\"\n"
                "fi\n"
                "if [ \"$FAKE_PYTHON_FAIL\" = \"scripts\" ]; then\n"
                "  for arg in \"$@\"; do\n"
                "    if [ \"$arg\" = \"scripts\" ]; then\n"
                "      exit 1\n"
                "    fi\n"
                "  done\n"
                "fi\n"
                "if [ \"$FAKE_PYTHON_FAIL\" = \"skills\" ]; then\n"
                "  for arg in \"$@\"; do\n"
                "    case \"$arg\" in\n"
                "      .claude/skills*) exit 1 ;;\n"
                "    esac\n"
                "  done\n"
                "fi\n"
                "exit 0\n",
                encoding="utf-8",
            )
            fake_python.chmod(0o755)

            # Case 1: no skills tests gives exit 0 and 'nothing to run'
            log1 = temp / "log1.txt"
            env1 = os.environ.copy()
            env1["JOB_PYTHON"] = str(fake_python)
            env1["FAKE_PYTHON_LOG"] = str(log1)
            proc1 = subprocess.run(
                ["bash", "-e", "-c", step_script],
                cwd=temp,
                env=env1,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc1.returncode, 0)
            self.assertIn("nothing to run", proc1.stdout)
            lines1 = log1.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines1), 1)
            self.assertIn("discover -s scripts", lines1[0])

            # Case 2: a failing scripts run gives nonzero
            log2 = temp / "log2.txt"
            env2 = os.environ.copy()
            env2["JOB_PYTHON"] = str(fake_python)
            env2["FAKE_PYTHON_LOG"] = str(log2)
            env2["FAKE_PYTHON_FAIL"] = "scripts"
            proc2 = subprocess.run(
                ["bash", "-e", "-c", step_script],
                cwd=temp,
                env=env2,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(proc2.returncode, 0)

            # Case 3: a skills folder with a test_*.py file is discovered
            skill_folder = skills_dir / "my_skill"
            skill_folder.mkdir(parents=True)
            (skill_folder / "test_sample.py").touch()

            log3 = temp / "log3.txt"
            env3 = os.environ.copy()
            env3["JOB_PYTHON"] = str(fake_python)
            env3["FAKE_PYTHON_LOG"] = str(log3)
            proc3 = subprocess.run(
                ["bash", "-e", "-c", step_script],
                cwd=temp,
                env=env3,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc3.returncode, 0)
            self.assertNotIn("nothing to run", proc3.stdout)
            lines3 = log3.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines3), 2)
            self.assertIn("discover -s scripts", lines3[0])
            self.assertIn("discover -s .claude/skills/my_skill", lines3[1])

            # Case 4: a failing skills run gives nonzero
            log4 = temp / "log4.txt"
            env4 = os.environ.copy()
            env4["JOB_PYTHON"] = str(fake_python)
            env4["FAKE_PYTHON_LOG"] = str(log4)
            env4["FAKE_PYTHON_FAIL"] = "skills"
            proc4 = subprocess.run(
                ["bash", "-e", "-c", step_script],
                cwd=temp,
                env=env4,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(proc4.returncode, 0)
            lines4 = log4.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines4), 2)
            self.assertIn("discover -s scripts", lines4[0])
            self.assertIn("discover -s .claude/skills/my_skill", lines4[1])


import shutil


class SourceRevisionLooseMergeTests(unittest.TestCase):
    """Verifies loose merge and exact-head assertions in CI Source revision steps."""

    @classmethod
    def setUpClass(cls):
        mac_workflow = (
            TOOLS_ROOT.parent.parent / ".github/workflows/llmtool-mac-ci.yml"
        ).read_text(encoding="utf-8")
        linux_workflow = (
            TOOLS_ROOT.parent.parent / ".github/workflows/llmtool-linux-ci.yml"
        ).read_text(encoding="utf-8")
        cls.mac_scripts = cls._extract_scripts(mac_workflow)
        cls.linux_scripts = cls._extract_scripts(linux_workflow)
        cls.all_scripts = cls.mac_scripts + cls.linux_scripts

    @staticmethod
    def _extract_scripts(workflow: str) -> list[str]:
        # Extract each '- name: Source revision' step's run script after 'run: |'
        pattern = re.compile(
            r"(?ms)^ +- name: Source revision\b.*?^ +run: \|\n"
            r"(?P<script>(?:^ {10}[^\n]*\n)+)"
        )
        return [textwrap.dedent(m.group("script")) for m in pattern.finditer(workflow)]

    def test_extracted_script_counts(self):
        # Two Source revision steps in Mac workflow (check and shards), three in Linux workflow.
        self.assertEqual(len(self.mac_scripts), 2)
        self.assertEqual(len(self.linux_scripts), 3)

    def test_text_requirements_in_extracted_scripts(self):
        notice_line = (
            'echo "::notice::head does not contain base $BASE_SHA; CI tested the exact PR head '
            '(loose merge rule, Issue #1317); the merge gate checks GitHub mergeability"'
        )
        for i, script in enumerate(self.all_scripts):
            with self.subTest(script_index=i):
                self.assertIn("::notice::", script)
                self.assertIn("does not contain base", script)
                self.assertIn(notice_line, script)
                self.assertIn('test "$head" = "$EXPECTED_SHA"', script)
                self.assertIn('test "$head" != "$GITHUB_SHA"', script)
                self.assertIn('git merge-base --is-ancestor "$BASE_SHA" "$head"', script)
                self.assertIn("cannot compare head with base", script)
                self.assertNotIn("update the branch", script)
                self.assertNotIn('fail "head does not contain base', script)

    def test_bash_loose_merge_and_head_refusals(self):
        # Skip only if bash or git is missing.
        if shutil.which("bash") is None or shutil.which("git") is None:
            self.skipTest("bash or git is missing")

        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            repo = temp_path / "repo"
            repo.mkdir()

            git_env = {
                "PATH": os.environ.get("PATH", ""),
                "HOME": str(temp_path),
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_CONFIG_NOSYSTEM": "1",
            }

            def run_git(*args):
                subprocess.run(
                    ["git", *args],
                    cwd=repo,
                    env=git_env,
                    check=True,
                    capture_output=True,
                    text=True,
                )

            # Local identity and gpgsign disabled without reading global git config
            run_git("init")
            run_git("config", "user.name", "Test User")
            run_git("config", "user.email", "test@example.com")
            run_git("config", "commit.gpgsign", "false")

            # Commit A parent
            (repo / "file.txt").write_text("initial content\n", encoding="utf-8")
            run_git("add", "file.txt")
            run_git("commit", "-m", "initial commit")
            parent_sha = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=repo,
                env=git_env,
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()

            # Commit A
            (repo / "file.txt").write_text("commit A content\n", encoding="utf-8")
            run_git("commit", "-am", "commit A")
            sha_a = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=repo,
                env=git_env,
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()

            # Commit B from A's parent on another branch so B does not contain A
            run_git("checkout", "-b", "branch-b", parent_sha)
            (repo / "file_b.txt").write_text("commit B content\n", encoding="utf-8")
            run_git("add", "file_b.txt")
            run_git("commit", "-m", "commit B")
            sha_b = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=repo,
                env=git_env,
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()

            dummy_github_sha = "f" * 40

            for i, script in enumerate(self.all_scripts):
                with self.subTest(script_index=i):
                    # B does not contain A: exit 0 and stdout contains ::notice::
                    env_loose = {
                        "PATH": os.environ.get("PATH", ""),
                        "HOME": str(temp_path),
                        "GITHUB_EVENT_NAME": "pull_request",
                        "EXPECTED_SHA": sha_b,
                        "BASE_SHA": sha_a,
                        "GITHUB_SHA": dummy_github_sha,
                    }
                    proc = subprocess.run(
                        ["bash", "-c", script],
                        cwd=repo,
                        env=env_loose,
                        capture_output=True,
                        text=True,
                    )
                    self.assertEqual(
                        proc.returncode,
                        0,
                        msg=f"script {i} failed: stdout={proc.stdout}, stderr={proc.stderr}",
                    )
                    self.assertIn("::notice::", proc.stdout)

                    # Contained base (parent of B): exit 0 and stdout contains 'merge coverage'
                    env_contained = dict(env_loose, BASE_SHA=parent_sha)
                    proc = subprocess.run(
                        ["bash", "-c", script],
                        cwd=repo,
                        env=env_contained,
                        capture_output=True,
                        text=True,
                    )
                    self.assertEqual(
                        proc.returncode,
                        0,
                        msg=f"script {i} failed: stdout={proc.stdout}, stderr={proc.stderr}",
                    )
                    self.assertIn("merge coverage", proc.stdout)

                    # EXPECTED_SHA does not match checked-out HEAD: nonzero exit
                    env_wrong_expected = dict(env_loose, EXPECTED_SHA=sha_a)
                    proc = subprocess.run(
                        ["bash", "-c", script],
                        cwd=repo,
                        env=env_wrong_expected,
                        capture_output=True,
                        text=True,
                    )
                    self.assertNotEqual(proc.returncode, 0)

                    # GITHUB_SHA matches HEAD (merge-ref check): nonzero exit
                    env_merge_ref = dict(env_loose, GITHUB_SHA=sha_b)
                    proc = subprocess.run(
                        ["bash", "-c", script],
                        cwd=repo,
                        env=env_merge_ref,
                        capture_output=True,
                        text=True,
                    )
                    self.assertNotEqual(proc.returncode, 0)


if __name__ == "__main__":
    unittest.main()
