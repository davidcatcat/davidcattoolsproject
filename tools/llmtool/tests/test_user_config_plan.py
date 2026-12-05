"""Tests for read-only per-user configuration planning (``user_config_plan``).

All fixtures use temporary directories and synthetic values only.  No test
writes to the user's real home, starts a subprocess, or uses the network.
"""

from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import stat
import subprocess
import tempfile
import unittest
from unittest import mock

from llmtool import (
    developer_routes,
    policy_template,
    user_config_plan,
    worker_dispatch,
)
from llmtool.developer_routes.base import RouteError
from llmtool.trust import TrustError
from llmtool.user_config_paths import (
    CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE,
    UserConfigDirError,
)
from llmtool.user_config_plan import (
    DEVELOPER_ROUTES_FILENAME,
    PLAN_COMMAND,
    PLAN_CONFIG_INVALID,
    PLAN_FORMAT_VERSION,
    ROUTE_CONFIG_INVALID,
    STATUS_CREATE,
    STATUS_UNCHANGED,
    STATUS_UPDATE,
    UserConfigPlanError,
    WORKER_POLICY_FILENAME,
    WORKER_POLICY_INVALID,
    build_user_config_plan,
)

SLUG = "example/synthetic"
EVIDENCE_REF = "https://github.com/example/synthetic/issues/1"


def _snapshot(root):
    found = {}
    for path in sorted(root.rglob("*")):
        info = path.lstat()
        relative = str(path.relative_to(root))
        if stat.S_ISLNK(info.st_mode):
            found[relative] = ("link", os.readlink(path))
        elif stat.S_ISDIR(info.st_mode):
            found[relative] = ("dir", stat.S_IMODE(info.st_mode))
        else:
            found[relative] = (
                "file",
                stat.S_IMODE(info.st_mode),
                path.read_bytes(),
            )
    return found


def _repository():
    return {
        "slug": SLUG,
        "dispatch_issue": 1,
        "dispatch_evidence_pr": 2,
    }


def _agy_route(default_model="gemini-2.5-pro", default_effort="medium"):
    return {
        "executable": "agy",
        "default_model": default_model,
        "default_effort": default_effort,
        "denied_dirs": [".gemini"],
        "state_dirs": {"policy": "private-temp-only"},
    }


def _claude_route(default_model="claude-sonnet-4-5", default_effort="medium"):
    return {
        "executable": "claude",
        "default_model": default_model,
        "default_effort": default_effort,
        "denied_dirs": [".claude"],
        "state_dirs": {"policy": "private-temp-only"},
    }


def _gw_agent_route(extra_profile=None):
    profile = {
        "auth_env": None,
        "model": "qwen-2.5-coder-32b",
    }
    if extra_profile:
        profile.update(extra_profile)
    return {
        "package_path": "/opt/synthetic-gw-agent",
        "default_model": "qwen-2.5-coder-32b",
        "allowed_models": ["qwen-2.5-coder-32b"],
        "default_effort": "medium",
        "profile_name": "synthetic-profile",
        "profile": profile,
        "authorization_ref": EVIDENCE_REF,
        "allowed_data_classes": ["public"],
        "budgets": {
            "max_turns": 10,
            "max_input_tokens": 10000,
            "max_output_tokens": 2000,
            "max_wall_seconds": 10800,
            "max_tool_result_bytes": 4096,
            "max_sent_bytes": 65536,
        },
    }


def _roles_registry():
    return {
        "codex-reviewer": {"default_model": "gpt-5.4"},
        "claude-reviewer": {"default_model": "claude-sonnet-4-5"},
        "agy-reviewer": {"default_model": "claude-sonnet-4-5"},
        "codex-debug": {"default_model": "gpt-5.4"},
        "claude-debug": {"default_model": "claude-sonnet-4-5"},
    }


class UserConfigPlanTests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.mkdtemp(prefix="llmtool-user-cfg-plan-")
        self.addCleanup(shutil.rmtree, self._temp, True)
        # Resolve /var -> /private/var on macOS so no ancestor is a symlink.
        self.root = Path(self._temp).resolve()
        self.home = self.root / "home"
        self.home.mkdir(mode=0o755)
        self.config_path = self.root / "outside-input-config.json"

    def _write_input_config(
        self,
        *,
        evidence_ref=EVIDENCE_REF,
        default_model="gemini-2.5-pro",
        default_effort="medium",
        extra_routes=None,
        decided_at=None,
    ):
        routes = {"agy": _agy_route(default_model, default_effort)}
        if extra_routes:
            routes.update(extra_routes)
        doc = {
            "repository": _repository(),
            "evidence_ref": evidence_ref,
            "developer_routes": {
                "schema_version": 1,
                "routes": routes,
            },
        }
        if decided_at is not None:
            doc["decided_at"] = decided_at
        raw = (json.dumps(doc, indent=2, sort_keys=True) + "\n").encode("utf-8")
        self.config_path.write_bytes(raw)
        self.config_path.chmod(0o600)
        return raw

    def _config_dir(self, env=None):
        if env and "XDG_CONFIG_HOME" in env:
            return Path(env["XDG_CONFIG_HOME"])
        return self.home / ".config" / "llmtool"

    def _ensure_config_dir(self, env=None):
        cfg_dir = self._config_dir(env)
        cfg_dir.parent.mkdir(parents=True, exist_ok=True)
        cfg_dir.parent.chmod(0o755)
        cfg_dir.mkdir(exist_ok=True)
        cfg_dir.chmod(0o700)
        return cfg_dir

    def _write_private_json(self, path, doc):
        raw = (json.dumps(doc, indent=2, sort_keys=True) + "\n").encode("utf-8")
        path.write_bytes(raw)
        path.chmod(0o600)
        return raw

    def test_plan_writes_nothing_and_uses_no_subprocess_or_network(self):
        self._write_input_config()
        cfg_dir = self._ensure_config_dir()
        lock_file = cfg_dir / ".lock"
        lock_file.write_bytes(b"lock-state")
        lock_file.chmod(0o600)

        before = _snapshot(self.home)
        with (
            mock.patch.object(
                subprocess, "run", side_effect=AssertionError("subprocess used")
            ) as mock_run,
            mock.patch.object(
                subprocess, "Popen", side_effect=AssertionError("subprocess used")
            ) as mock_popen,
            mock.patch.object(
                socket, "socket", side_effect=AssertionError("network used")
            ) as mock_socket,
            mock.patch.object(
                socket,
                "create_connection",
                side_effect=AssertionError("network used"),
            ) as mock_create_connection,
            mock.patch.object(
                socket,
                "getaddrinfo",
                side_effect=AssertionError("network used"),
            ) as mock_getaddrinfo,
        ):
            plan = build_user_config_plan(
                str(self.config_path), env={}, home=str(self.home)
            )
        after = _snapshot(self.home)

        mock_run.assert_not_called()
        mock_popen.assert_not_called()
        mock_socket.assert_not_called()
        mock_create_connection.assert_not_called()
        mock_getaddrinfo.assert_not_called()
        self.assertEqual(before, after)
        self.assertEqual(
            [item.name for item in plan.files],
            [WORKER_POLICY_FILENAME, DEVELOPER_ROUTES_FILENAME],
        )

    def test_absent_files_are_planned_to_create_all_paused_policy(self):
        self._write_input_config()
        plan = build_user_config_plan(
            str(self.config_path), env={}, home=str(self.home)
        )

        self.assertEqual(len(plan.files), 2)
        policy_plan, routes_plan = plan.files
        self.assertEqual(policy_plan.name, WORKER_POLICY_FILENAME)
        self.assertEqual(policy_plan.status, STATUS_CREATE)
        self.assertFalse(policy_plan.kept)
        self.assertIsNone(policy_plan.current_bytes)
        self.assertIsNone(policy_plan.current_sha256)

        patterns = worker_dispatch._build_reference_patterns(_repository())
        parsed_policy = worker_dispatch._parse_policy(
            policy_plan.planned_bytes, patterns
        )
        expected_workers = worker_dispatch.WORKERS | worker_dispatch.DEBUG_WORKERS
        self.assertEqual(set(parsed_policy["workers"]), expected_workers)
        for worker in parsed_policy["workers"].values():
            self.assertEqual(worker["dispatch"], "PAUSED")

        self.assertEqual(routes_plan.name, DEVELOPER_ROUTES_FILENAME)
        self.assertEqual(routes_plan.status, STATUS_CREATE)
        self.assertIsNone(routes_plan.current_bytes)
        self.assertIsNone(routes_plan.current_sha256)

        temp_routes = self.root / "verify-routes.json"
        temp_routes.write_bytes(routes_plan.planned_bytes)
        loaded = developer_routes.load_route_config(temp_routes)
        self.assertEqual(loaded["routes"]["agy"]["default_model"], "gemini-2.5-pro")

    def test_existing_policy_is_kept_and_never_replaced(self):
        self._write_input_config()
        cfg_dir = self._ensure_config_dir()
        existing_policy = policy_template.build_all_paused_policy(
            _repository(), EVIDENCE_REF, decided_at="2026-02-02"
        )
        existing_policy["workers"]["agy"]["dispatch"] = "ALLOWED"
        existing_bytes = self._write_private_json(
            cfg_dir / WORKER_POLICY_FILENAME, existing_policy
        )

        plan = build_user_config_plan(
            str(self.config_path), env={}, home=str(self.home)
        )
        policy_plan = plan.files[0]
        self.assertEqual(policy_plan.status, STATUS_UNCHANGED)
        self.assertTrue(policy_plan.kept)
        self.assertEqual(policy_plan.changed_fields, ())
        self.assertEqual(policy_plan.current_bytes, existing_bytes)
        self.assertEqual(policy_plan.planned_bytes, existing_bytes)
        self.assertEqual(policy_plan.current_sha256, policy_plan.planned_sha256)
        self.assertIn("worker-dispatch.json: present (kept, unchanged)", plan.text)

    def test_existing_routes_preserves_untouched_keys_and_reports_changed_fields(self):
        self._write_input_config(
            default_model="gemini-2.5-flash", default_effort="high"
        )
        cfg_dir = self._ensure_config_dir()
        existing_routes = {
            "schema_version": 1,
            "routes": {
                "agy": {
                    **_agy_route("gemini-2.5-pro", "medium"),
                    "allowed_models": ["gemini-2.5-pro", "gemini-2.5-flash"],
                    "default_timeout": 600,
                    "max_timeout": 1800,
                    "max_diff_bytes": 65536,
                },
                "claude": _claude_route(),
            },
            "roles": _roles_registry(),
            "remote_test_timeout": 1200,
        }
        existing_bytes = self._write_private_json(
            cfg_dir / DEVELOPER_ROUTES_FILENAME, existing_routes
        )

        plan = build_user_config_plan(
            str(self.config_path), env={}, home=str(self.home)
        )
        routes_plan = plan.files[1]
        self.assertEqual(routes_plan.status, STATUS_UPDATE)
        self.assertFalse(routes_plan.kept)
        self.assertEqual(
            routes_plan.changed_fields,
            ("routes.agy.default_effort", "routes.agy.default_model"),
        )
        self.assertEqual(routes_plan.current_bytes, existing_bytes)

        planned_doc = json.loads(routes_plan.planned_bytes.decode("utf-8"))
        self.assertEqual(
            planned_doc["routes"]["agy"]["default_model"], "gemini-2.5-flash"
        )
        self.assertEqual(planned_doc["routes"]["agy"]["default_effort"], "high")
        self.assertEqual(
            planned_doc["routes"]["agy"]["allowed_models"],
            ["gemini-2.5-pro", "gemini-2.5-flash"],
        )
        self.assertEqual(planned_doc["routes"]["agy"]["default_timeout"], 600)
        self.assertEqual(planned_doc["routes"]["agy"]["max_timeout"], 1800)
        self.assertEqual(planned_doc["routes"]["agy"]["max_diff_bytes"], 65536)
        self.assertEqual(planned_doc["routes"]["claude"], _claude_route())
        self.assertEqual(planned_doc["roles"], _roles_registry())
        self.assertEqual(planned_doc["remote_test_timeout"], 1200)

        temp_routes = self.root / "verify-merged-routes.json"
        temp_routes.write_bytes(routes_plan.planned_bytes)
        loaded = developer_routes.load_route_config(temp_routes)
        self.assertEqual(loaded["remote_test_timeout"], 1200)

    def test_existing_routes_unchanged_keeps_current_bytes(self):
        self._write_input_config()
        cfg_dir = self._ensure_config_dir()
        existing_routes = {
            "schema_version": 1,
            "routes": {"agy": _agy_route()},
        }
        existing_bytes = self._write_private_json(
            cfg_dir / DEVELOPER_ROUTES_FILENAME, existing_routes
        )

        plan = build_user_config_plan(
            str(self.config_path), env={}, home=str(self.home)
        )
        routes_plan = plan.files[1]
        self.assertEqual(routes_plan.status, STATUS_UNCHANGED)
        self.assertEqual(routes_plan.changed_fields, ())
        self.assertEqual(routes_plan.planned_bytes, existing_bytes)
        self.assertEqual(routes_plan.current_sha256, routes_plan.planned_sha256)

    def test_existing_routes_detects_bool_vs_int_field_change(self):
        cfg_dir = self._ensure_config_dir()
        existing_routes = {
            "schema_version": 1,
            "routes": {
                "agy": _agy_route(),
                "gw-agent": _gw_agent_route(
                    extra_profile={
                        "custom_flag": 1,
                        "custom_zero": 0,
                        "custom_list": [1],
                    }
                ),
            },
        }
        self._write_private_json(
            cfg_dir / DEVELOPER_ROUTES_FILENAME, existing_routes
        )
        self._write_input_config(
            extra_routes={
                "gw-agent": _gw_agent_route(
                    extra_profile={
                        "custom_flag": True,
                        "custom_zero": False,
                        "custom_list": [True],
                    }
                )
            }
        )

        plan = build_user_config_plan(
            str(self.config_path), env={}, home=str(self.home)
        )
        routes_plan = plan.files[1]
        self.assertEqual(routes_plan.status, STATUS_UPDATE)
        self.assertFalse(routes_plan.kept)
        self.assertEqual(
            routes_plan.changed_fields,
            (
                "routes.gw-agent.profile.custom_flag",
                "routes.gw-agent.profile.custom_list",
                "routes.gw-agent.profile.custom_zero",
            ),
        )
        planned_doc = json.loads(routes_plan.planned_bytes.decode("utf-8"))
        profile = planned_doc["routes"]["gw-agent"]["profile"]
        self.assertIs(profile["custom_flag"], True)
        self.assertIs(profile["custom_zero"], False)
        self.assertIs(profile["custom_list"][0], True)

    def test_digest_matches_exact_canonical_json_specification(self):
        config_raw = self._write_input_config()
        xdg_dir = self.root / "xdg-cfg"
        plan = build_user_config_plan(
            str(self.config_path),
            env={"XDG_CONFIG_HOME": str(xdg_dir)},
            home=str(self.home),
        )
        expected_payload = {
            "command": PLAN_COMMAND,
            "plan_format_version": PLAN_FORMAT_VERSION,
            "input_config_sha256": hashlib.sha256(config_raw).hexdigest(),
            "config_dir_identity": hashlib.sha256(
                str(xdg_dir).encode("utf-8")
            ).hexdigest(),
            "files": [
                {
                    "name": item.name,
                    "current_sha256": item.current_sha256,
                    "planned_sha256": item.planned_sha256,
                }
                for item in plan.files
            ],
        }
        expected_digest = hashlib.sha256(
            json.dumps(
                expected_payload,
                sort_keys=True,
                ensure_ascii=True,
                separators=(",", ":"),
            ).encode("ascii")
        ).hexdigest()
        self.assertEqual(plan.plan_digest, expected_digest)

    def test_plan_is_deterministic(self):
        self._write_input_config()
        first = build_user_config_plan(
            str(self.config_path), env={}, home=str(self.home)
        )
        second = build_user_config_plan(
            str(self.config_path), env={}, home=str(self.home)
        )
        self.assertEqual(first, second)

    def test_digest_changes_when_command_changes(self):
        self._write_input_config()
        base = build_user_config_plan(
            str(self.config_path), env={}, home=str(self.home)
        )
        with mock.patch.object(
            user_config_plan, "PLAN_COMMAND", "other-user-config-plan"
        ):
            changed = build_user_config_plan(
                str(self.config_path), env={}, home=str(self.home)
            )
        self.assertNotEqual(base.plan_digest, changed.plan_digest)

    def test_digest_changes_when_plan_format_version_changes(self):
        self._write_input_config()
        base = build_user_config_plan(
            str(self.config_path), env={}, home=str(self.home)
        )
        with mock.patch.object(
            user_config_plan, "PLAN_FORMAT_VERSION", PLAN_FORMAT_VERSION + 1
        ):
            changed = build_user_config_plan(
                str(self.config_path), env={}, home=str(self.home)
            )
        self.assertNotEqual(base.plan_digest, changed.plan_digest)

    def test_digest_changes_when_input_config_changes(self):
        self._write_input_config(default_model="gemini-2.5-pro")
        base = build_user_config_plan(
            str(self.config_path), env={}, home=str(self.home)
        )
        self._write_input_config(default_model="gemini-2.5-flash")
        changed = build_user_config_plan(
            str(self.config_path), env={}, home=str(self.home)
        )
        self.assertNotEqual(base.plan_digest, changed.plan_digest)

    def test_digest_changes_when_input_config_bytes_change(self):
        raw = self._write_input_config()
        base = build_user_config_plan(
            str(self.config_path), env={}, home=str(self.home)
        )
        compact_raw = json.dumps(
            json.loads(raw.decode("utf-8")), separators=(",", ":")
        ).encode("utf-8")
        self.config_path.write_bytes(compact_raw)
        self.config_path.chmod(0o600)
        changed = build_user_config_plan(
            str(self.config_path), env={}, home=str(self.home)
        )
        self.assertEqual(base.files, changed.files)
        self.assertNotEqual(base.plan_digest, changed.plan_digest)

    def test_digest_changes_when_xdg_config_home_changes(self):
        self._write_input_config()
        first = build_user_config_plan(
            str(self.config_path),
            env={"XDG_CONFIG_HOME": str(self.root / "xdg-a")},
            home=str(self.home),
        )
        second = build_user_config_plan(
            str(self.config_path),
            env={"XDG_CONFIG_HOME": str(self.root / "xdg-b")},
            home=str(self.home),
        )
        self.assertNotEqual(first.plan_digest, second.plan_digest)

    def test_digest_changes_when_home_changes(self):
        self._write_input_config()
        first = build_user_config_plan(
            str(self.config_path), env={}, home=str(self.root / "home-a")
        )
        second = build_user_config_plan(
            str(self.config_path), env={}, home=str(self.root / "home-b")
        )
        self.assertNotEqual(first.plan_digest, second.plan_digest)

    def test_digest_changes_when_existing_worker_policy_changes(self):
        self._write_input_config()
        base = build_user_config_plan(
            str(self.config_path), env={}, home=str(self.home)
        )
        cfg_dir = self._ensure_config_dir()
        policy = policy_template.build_all_paused_policy(
            _repository(), EVIDENCE_REF, decided_at="2026-03-03"
        )
        self._write_private_json(cfg_dir / WORKER_POLICY_FILENAME, policy)
        changed = build_user_config_plan(
            str(self.config_path), env={}, home=str(self.home)
        )
        self.assertNotEqual(base.plan_digest, changed.plan_digest)

    def test_digest_changes_when_worker_policy_name_changes(self):
        raw = self._write_input_config()
        base = build_user_config_plan(
            str(self.config_path), env={}, home=str(self.home)
        )
        modified_files = (
            replace(base.files[0], name="other-worker-dispatch.json"),
            base.files[1],
        )
        self.assertNotEqual(
            base.plan_digest,
            user_config_plan._digest(raw, base.config_dir, modified_files),
        )

    def test_digest_changes_when_worker_policy_current_sha256_changes(self):
        raw = self._write_input_config()
        base = build_user_config_plan(
            str(self.config_path), env={}, home=str(self.home)
        )
        modified_files = (
            replace(base.files[0], current_sha256="a" * 64),
            base.files[1],
        )
        self.assertNotEqual(
            base.plan_digest,
            user_config_plan._digest(raw, base.config_dir, modified_files),
        )

    def test_digest_changes_when_worker_policy_planned_sha256_changes(self):
        raw = self._write_input_config()
        base = build_user_config_plan(
            str(self.config_path), env={}, home=str(self.home)
        )
        modified_files = (
            replace(base.files[0], planned_sha256="b" * 64),
            base.files[1],
        )
        self.assertNotEqual(
            base.plan_digest,
            user_config_plan._digest(raw, base.config_dir, modified_files),
        )

    def test_digest_changes_when_existing_developer_routes_changes(self):
        self._write_input_config()
        base = build_user_config_plan(
            str(self.config_path), env={}, home=str(self.home)
        )
        cfg_dir = self._ensure_config_dir()
        self._write_private_json(
            cfg_dir / DEVELOPER_ROUTES_FILENAME,
            {"schema_version": 1, "routes": {"agy": _agy_route()}},
        )
        changed = build_user_config_plan(
            str(self.config_path), env={}, home=str(self.home)
        )
        self.assertNotEqual(base.plan_digest, changed.plan_digest)

    def test_digest_changes_when_only_existing_routes_bytes_change(self):
        self._write_input_config(default_effort="medium")
        cfg_dir = self._ensure_config_dir()
        routes_path = cfg_dir / DEVELOPER_ROUTES_FILENAME
        existing_doc = {
            "schema_version": 1,
            "routes": {"agy": _agy_route(default_effort="low")},
        }
        self._write_private_json(routes_path, existing_doc)
        first = build_user_config_plan(
            str(self.config_path), env={}, home=str(self.home)
        )

        compact_bytes = (
            json.dumps(existing_doc, sort_keys=True, separators=(",", ":"))
            + "\n"
        ).encode("utf-8")
        routes_path.write_bytes(compact_bytes)
        routes_path.chmod(0o600)
        second = build_user_config_plan(
            str(self.config_path), env={}, home=str(self.home)
        )

        self.assertEqual(first.config_dir, second.config_dir)
        self.assertEqual(first.files[0], second.files[0])
        self.assertEqual(first.files[1].status, STATUS_UPDATE)
        self.assertEqual(second.files[1].status, STATUS_UPDATE)
        self.assertNotEqual(
            first.files[1].current_bytes, second.files[1].current_bytes
        )
        self.assertNotEqual(
            first.files[1].current_sha256, second.files[1].current_sha256
        )
        self.assertEqual(
            first.files[1].planned_bytes, second.files[1].planned_bytes
        )
        self.assertEqual(
            first.files[1].planned_sha256, second.files[1].planned_sha256
        )
        self.assertNotEqual(first.plan_digest, second.plan_digest)

    def test_digest_changes_when_developer_routes_name_changes(self):
        raw = self._write_input_config()
        base = build_user_config_plan(
            str(self.config_path), env={}, home=str(self.home)
        )
        modified_files = (
            base.files[0],
            replace(base.files[1], name="other-developer-routes.json"),
        )
        self.assertNotEqual(
            base.plan_digest,
            user_config_plan._digest(raw, base.config_dir, modified_files),
        )

    def test_digest_changes_when_developer_routes_planned_sha256_changes(self):
        raw = self._write_input_config()
        base = build_user_config_plan(
            str(self.config_path), env={}, home=str(self.home)
        )
        modified_files = (
            base.files[0],
            replace(base.files[1], planned_sha256="c" * 64),
        )
        self.assertNotEqual(
            base.plan_digest,
            user_config_plan._digest(raw, base.config_dir, modified_files),
        )

    def test_printed_plan_contains_env_names_only_and_no_external_paths(self):
        self._write_input_config()
        secret_xdg = self.root / "secret-xdg-dir-value"
        plan = build_user_config_plan(
            str(self.config_path),
            env={"XDG_CONFIG_HOME": str(secret_xdg)},
            home=str(self.home),
        )
        self.assertIn("XDG_CONFIG_HOME", plan.text)
        self.assertNotIn(str(secret_xdg), plan.text)
        self.assertNotIn("secret-xdg-dir-value", plan.text)
        self.assertNotIn(str(self.home), plan.text)
        self.assertNotIn(str(self.config_path), plan.text)
        self.assertNotIn("outside-input-config.json", plan.text)

        home_plan = build_user_config_plan(
            str(self.config_path), env={}, home=str(self.home)
        )
        self.assertIn("HOME", home_plan.text)
        self.assertNotIn(str(self.home), home_plan.text)

    def test_printed_plan_redacts_arbitrary_gw_profile_keys(self):
        cfg_dir = self._ensure_config_dir()
        existing_routes = {
            "schema_version": 1,
            "routes": {
                "agy": _agy_route(),
                "gw-agent": _gw_agent_route(),
            },
        }
        self._write_private_json(
            cfg_dir / DEVELOPER_ROUTES_FILENAME, existing_routes
        )

        outside_key = "/tmp/outside-profile-path/entry"
        newline_key = "custom\nmultiline-key"
        custom_key = "custom_extra_label"
        self._write_input_config(
            extra_routes={
                "gw-agent": _gw_agent_route(
                    extra_profile={
                        outside_key: "v1",
                        newline_key: "v2",
                        custom_key: "v3",
                    }
                )
            }
        )

        plan = build_user_config_plan(
            str(self.config_path), env={}, home=str(self.home)
        )
        routes_plan = plan.files[1]
        self.assertEqual(routes_plan.status, STATUS_UPDATE)

        self.assertNotIn(outside_key, plan.text)
        self.assertNotIn("outside-profile-path", plan.text)
        self.assertNotIn("multiline-key", plan.text)
        self.assertNotIn(custom_key, plan.text)
        self.assertEqual(len(plan.text.splitlines()), 5)
        self.assertIn("routes.gw-agent.profile.<redacted:", plan.text)

        expected_redacted = [
            "routes.gw-agent.profile.<redacted:"
            + hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]
            + ">"
            for key in sorted([outside_key, newline_key, custom_key])
        ]
        self.assertIn(
            f"changed_fields={','.join(expected_redacted)}",
            plan.text,
        )

    def test_refuses_symlink_existing_file(self):
        self._write_input_config()
        cfg_dir = self._ensure_config_dir()
        target = self.root / "target.json"
        target.write_text("{}", encoding="utf-8")
        (cfg_dir / WORKER_POLICY_FILENAME).symlink_to(target)

        with self.assertRaises(TrustError) as raised:
            build_user_config_plan(
                str(self.config_path), env={}, home=str(self.home)
            )
        self.assertEqual(raised.exception.code, "TRUST_FILE_NOT_PRIVATE")

    def test_refuses_wrong_permissions_on_existing_file_and_dir(self):
        self._write_input_config()
        cfg_dir = self._ensure_config_dir()
        policy_path = cfg_dir / WORKER_POLICY_FILENAME
        self._write_private_json(
            policy_path,
            policy_template.build_all_paused_policy(_repository(), EVIDENCE_REF),
        )
        policy_path.chmod(0o622)
        with self.assertRaises(TrustError) as raised:
            build_user_config_plan(
                str(self.config_path), env={}, home=str(self.home)
            )
        self.assertEqual(raised.exception.code, "TRUST_FILE_NOT_PRIVATE")

        policy_path.chmod(0o600)
        cfg_dir.chmod(0o755)
        with self.assertRaises(TrustError) as raised_dir:
            build_user_config_plan(
                str(self.config_path), env={}, home=str(self.home)
            )
        self.assertEqual(raised_dir.exception.code, "TRUST_DIRECTORY_NOT_PRIVATE")

    def test_refuses_malformed_existing_files(self):
        self._write_input_config()
        cfg_dir = self._ensure_config_dir()
        bad_policy = cfg_dir / WORKER_POLICY_FILENAME
        bad_policy.write_bytes(b"{not-json")
        bad_policy.chmod(0o600)
        with self.assertRaises(UserConfigPlanError) as raised_policy:
            build_user_config_plan(
                str(self.config_path), env={}, home=str(self.home)
            )
        self.assertEqual(raised_policy.exception.code, WORKER_POLICY_INVALID)

        bad_policy.unlink()
        bad_routes = cfg_dir / DEVELOPER_ROUTES_FILENAME
        bad_routes.write_bytes(b'{"schema_version": 99, "routes": {}}')
        bad_routes.chmod(0o600)
        with self.assertRaises(RouteError) as raised_routes:
            build_user_config_plan(
                str(self.config_path), env={}, home=str(self.home)
            )
        self.assertEqual(raised_routes.exception.code, ROUTE_CONFIG_INVALID)

    def test_refuses_deeply_nested_existing_worker_policy(self):
        self._write_input_config()
        cfg_dir = self._ensure_config_dir()
        bad_policy = cfg_dir / WORKER_POLICY_FILENAME
        nested = b"[" * 4000 + b"0" + b"]" * 4000
        bad_policy.write_bytes(nested)
        bad_policy.chmod(0o600)

        before = _snapshot(self.home)
        with self.assertRaises(UserConfigPlanError) as raised:
            build_user_config_plan(
                str(self.config_path), env={}, home=str(self.home)
            )
        self.assertEqual(raised.exception.code, WORKER_POLICY_INVALID)
        self.assertEqual(str(raised.exception), WORKER_POLICY_INVALID)
        self.assertEqual(_snapshot(self.home), before)

    def test_refuses_file_changed_during_read(self):
        self._write_input_config()
        cfg_dir = self._ensure_config_dir()
        routes_path = cfg_dir / DEVELOPER_ROUTES_FILENAME
        raw = self._write_private_json(
            routes_path,
            {"schema_version": 1, "routes": {"agy": _agy_route()}},
        )

        real_read = os.read

        def mutating_read(fd, length):
            data = real_read(fd, length)
            if data == raw:
                routes_path.write_bytes(raw + b"\n")
            return data

        with mock.patch("os.read", side_effect=mutating_read):
            with self.assertRaises(TrustError) as raised:
                build_user_config_plan(
                    str(self.config_path), env={}, home=str(self.home)
                )
        self.assertEqual(raised.exception.code, "TRUST_CHANGED_DURING_READ")

    def test_refuses_input_config_changed_during_read(self):
        raw = self._write_input_config(default_model="gemini-2.5-pro")

        real_read = os.read

        def mutating_read(fd, length):
            data = real_read(fd, length)
            if data == raw:
                self.config_path.write_bytes(raw + b"\n")
            return data

        with mock.patch("os.read", side_effect=mutating_read):
            with self.assertRaises(UserConfigPlanError) as raised:
                build_user_config_plan(
                    str(self.config_path), env={}, home=str(self.home)
                )
        self.assertEqual(raised.exception.code, PLAN_CONFIG_INVALID)

    def test_refuses_relative_xdg_config_home_and_invalid_input_config(self):
        self._write_input_config()
        with self.assertRaises(UserConfigDirError) as raised_xdg:
            build_user_config_plan(
                str(self.config_path),
                env={"XDG_CONFIG_HOME": "relative/dir"},
                home=str(self.home),
            )
        self.assertEqual(
            raised_xdg.exception.code, CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE
        )

        self.config_path.write_bytes(
            json.dumps({"unknown": True}).encode("utf-8")
        )
        with self.assertRaises(UserConfigPlanError) as raised_cfg:
            build_user_config_plan(
                str(self.config_path), env={}, home=str(self.home)
            )
        self.assertEqual(raised_cfg.exception.code, PLAN_CONFIG_INVALID)


if __name__ == "__main__":
    unittest.main()
