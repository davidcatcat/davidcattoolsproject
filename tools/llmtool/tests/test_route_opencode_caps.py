"""#2281, #3643: prompt size cap tests for OpenCode Developer route (read-size limits removed)."""

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from llmtool.developer_routes import (
    RouteError,
    load_route_config,
    max_prompt_bytes_ok,
    resolve_route_max_prompt_bytes,
)
from llmtool.developer_routes.base import DEFAULT_OPENCODE_MAX_PROMPT_BYTES
from llmtool.opencode_direct_developer import (
    DirectOpenCodeError,
    _read_scoped_file,
    _screen_prompt,
    _screen_sources,
    resolved_max_prompt_bytes,
)

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "guidance_drift_check.py"
SPEC = importlib.util.spec_from_file_location("guidance_drift_check", SCRIPT)
guidance_drift_check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(guidance_drift_check)


class RouteOpenCodeCapsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_validators_ok(self):
        for valid in (1, 100, 65536, 1048576, 2097152, 5242880):
            with self.subTest(valid=valid):
                self.assertTrue(max_prompt_bytes_ok(valid))

        for invalid in (0, -1, -500, True, False, "1048576", 1048576.0, None, [], {},
                        5242881):
            with self.subTest(invalid=invalid):
                self.assertFalse(max_prompt_bytes_ok(invalid))

    def test_loader_accepts_repository_keys(self):
        config = load_route_config()
        opencode = config["routes"]["opencode"]
        self.assertEqual(opencode["max_prompt_bytes"], 5242880)
        self.assertNotIn("max_source_file_bytes", opencode)
        self.assertNotIn("max_source_total_bytes", opencode)

    def test_loader_refuses_bad_prompt_bytes_and_retired_source_keys(self):
        base_config = load_route_config()
        bad_values = (0, -1, -100, True, False, "1048576", 1048576.0, None, [1048576])
        for bad in bad_values:
            with self.subTest(key="max_prompt_bytes", bad=bad):
                broken = json.loads(json.dumps(base_config))
                broken["routes"]["opencode"]["max_prompt_bytes"] = bad
                path = self.root / "broken.json"
                path.write_text(json.dumps(broken), encoding="utf-8")
                with self.assertRaises(RouteError) as caught:
                    load_route_config(path)
                self.assertEqual(caught.exception.code, "ROUTE_CONFIG_INVALID")

        for retired_key in ("max_source_file_bytes", "max_source_total_bytes"):
            with self.subTest(retired_key=retired_key):
                retired = json.loads(json.dumps(base_config))
                retired["routes"]["opencode"][retired_key] = 5242880
                path = self.root / f"retired_{retired_key}.json"
                path.write_text(json.dumps(retired), encoding="utf-8")
                with self.assertRaises(RouteError) as caught:
                    load_route_config(path)
                self.assertEqual(caught.exception.code, "ROUTE_CONFIG_INVALID")

    def test_resolver_default_and_configured_values(self):
        config_without_caps = {"routes": {"opencode": {}}}
        self.assertEqual(
            resolve_route_max_prompt_bytes("opencode", config=config_without_caps),
            DEFAULT_OPENCODE_MAX_PROMPT_BYTES,
        )

        config_with_caps = {
            "routes": {
                "opencode": {
                    "max_prompt_bytes": 32768,
                }
            }
        }
        self.assertEqual(
            resolve_route_max_prompt_bytes("opencode", config=config_with_caps),
            32768,
        )
        self.assertEqual(resolved_max_prompt_bytes(config=config_with_caps), 32768)

    def test_resolver_refuses_invalid_routes_and_values(self):
        with self.assertRaises(RouteError) as caught:
            resolve_route_max_prompt_bytes("unknown_route", config={"routes": {}})
        self.assertEqual(caught.exception.code, "ROUTE_CONFIG_INVALID")

        with self.assertRaises(RouteError) as caught:
            resolve_route_max_prompt_bytes(
                "opencode", config={"routes": {"opencode": {"max_prompt_bytes": 0}}}
            )
        self.assertEqual(caught.exception.code, "ROUTE_CONFIG_INVALID")

    def test_configured_smaller_value_enforced_prompt(self):
        custom_config = {
            "routes": {
                "opencode": {
                    "max_prompt_bytes": 100,
                }
            }
        }
        with patch("llmtool.developer_routes.load_route_config", return_value=custom_config):
            payload = _screen_prompt("x" * 100)
            self.assertEqual(payload, b"x" * 100)

            with self.assertRaises(DirectOpenCodeError) as caught:
                _screen_prompt("x" * 101)
            self.assertEqual(caught.exception.direct_opencode_code, "OPENCODE_PROMPT_TOO_LARGE")

    def test_source_files_over_5_mib_pass_without_size_limit(self):
        over_5_mib = 5 * 1024 * 1024 + 1
        big_file = self.root / "big.py"
        big_file.write_bytes(b"x" * over_5_mib)
        captured = _read_scoped_file(self.root, "big.py")
        self.assertIsNotNone(captured)
        self.assertEqual(captured[1], over_5_mib)

        file1 = self.root / "file1.py"
        file2 = self.root / "file2.py"
        half_plus = 3 * 1024 * 1024
        file1.write_bytes(b"a" * half_plus)
        file2.write_bytes(b"b" * half_plus)
        total, count, digest, entries = _screen_sources(self.root, ["file1.py", "file2.py"])
        self.assertEqual(total, 2 * half_plus)
        self.assertEqual(count, 2)
        self.assertEqual(len(digest), 64)
        self.assertEqual(len(entries), 2)

    def test_drift_check_schema_accepts_keys_and_rejects_retired_source_keys(self):
        schema = guidance_drift_check.DEVELOPER_ROUTE
        valid_entry = {
            "executable": "opencode",
            "default_model": "opencode/deepseek-v4.1-flash-free",
            "allowed_models": ["opencode/deepseek-v4.1-flash-free"],
            "default_effort": "high",
            # #2281 (Owner 2026-11-19): the shipped opencode limits.
            "default_timeout": 10800,
            "max_timeout": 18000,
            "max_prompt_bytes": 5242880,
        }
        self.assertEqual(schema.errors(valid_entry, "route"), [])

        for key in ("max_source_file_bytes", "max_source_total_bytes"):
            with self.subTest(key=key):
                retired_entry = dict(valid_entry, **{key: 5242880})
                errors = schema.errors(retired_entry, "route")
                self.assertTrue(
                    any(f'unknown key "{key}"' in err for err in errors),
                    errors,
                )

    def test_fresh_process_startup_without_route_config(self):
        malformed_path = self.root / "malformed_routes.json"
        malformed_path.write_text("{ malformed json", encoding="utf-8")

        tools_llmtool = str(Path(__file__).resolve().parents[1])
        code = (
            "import sys\n"
            "from pathlib import Path\n"
            f"tools_llmtool = {tools_llmtool!r}\n"
            "if tools_llmtool not in sys.path:\n"
            "    sys.path.insert(0, tools_llmtool)\n"
            "from llmtool import developer_routes\n"
            "orig_load = developer_routes.load_route_config\n"
            f"substitute_path = Path({str(malformed_path)!r})\n"
            "developer_routes.load_route_config = lambda path=None: orig_load(substitute_path if path is None else path)\n"
            "assert 'llmtool.opencode_direct_developer' not in sys.modules\n"
            "from llmtool import opencode_direct_developer\n"
            "assert opencode_direct_developer.DEFAULT_MAX_PROMPT_BYTES == 5242880\n"
            "try:\n"
            "    opencode_direct_developer.resolved_max_prompt_bytes()\n"
            "    sys.exit(101)\n"
            "except opencode_direct_developer.DirectOpenCodeError as exc:\n"
            "    if exc.direct_opencode_code != 'ROUTE_CONFIG_INVALID':\n"
            "        sys.exit(102)\n"
            "sys.exit(0)\n"
        )
        env = dict(os.environ, PYTHONPATH=tools_llmtool)
        proc = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(proc.returncode, 0, f"Process failed: {proc.stderr}\n{proc.stdout}")


if __name__ == "__main__":
    unittest.main()
