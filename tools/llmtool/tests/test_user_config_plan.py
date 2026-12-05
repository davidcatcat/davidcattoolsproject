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
    trust,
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

    def test_input_boundary_table_refuses_all_malformed_inputs(self):
        def base_doc():
            return {
                "repository": _repository(),
                "evidence_ref": EVIDENCE_REF,
                "decided_at": "2026-01-01",
                "developer_routes": {
                    "schema_version": 1,
                    "remote_test_timeout": 1200,
                    "routes": {
                        "agy": {
                            **_agy_route(),
                            "allowed_models": ["gemini-2.5-pro"],
                            "default_timeout": 600,
                            "max_timeout": 1800,
                            "max_diff_bytes": 65536,
                            "max_task_paths": 10,
                            "max_prompt_bytes": 4096,
                            "max_source_file_bytes": 4096,
                            "max_source_total_bytes": 8192,
                        },
                        "claude": _claude_route(),
                        "gw-agent": _gw_agent_route(),
                        "opencode": {
                            "executable": "opencode",
                            "default_model": "openai/gpt-5",
                            "default_effort": "medium",
                        },
                    },
                    "roles": {
                        **_roles_registry(),
                        "codex-reviewer": {
                            "default_model": "gpt-5.4",
                            "timeout": 1800,
                        },
                    },
                },
            }

        def mutate(fn):
            doc = base_doc()
            fn(doc)
            return (json.dumps(doc) + "\n").encode("utf-8")

        def mutate_gw_multiplier(fn):
            doc = base_doc()
            gw = doc["developer_routes"]["routes"]["gw-agent"]
            gw["profile"]["context_cap_tokens"] = 32768
            gw["profile"]["max_output_tokens"] = 4096
            gw["budgets"] = {
                "max_turns": 10,
                "max_input_tokens_multiplier": 2,
                "max_output_tokens_multiplier": 1,
                "max_wall_seconds": 10800,
                "max_tool_result_bytes": 4096,
                "max_sent_bytes": 65536,
            }
            fn(doc)
            return (json.dumps(doc) + "\n").encode("utf-8")

        cases = [
            # Top-level keys
            ("repository missing", mutate(lambda d: d.pop("repository"))),
            ("repository null", mutate(lambda d: d.__setitem__("repository", None))),
            ("repository wrong type", mutate(lambda d: d.__setitem__("repository", []))),
            ("evidence_ref missing", mutate(lambda d: d.pop("evidence_ref"))),
            ("evidence_ref null", mutate(lambda d: d.__setitem__("evidence_ref", None))),
            ("evidence_ref wrong type", mutate(lambda d: d.__setitem__("evidence_ref", 123))),
            ("decided_at null", mutate(lambda d: d.__setitem__("decided_at", None))),
            ("decided_at wrong type", mutate(lambda d: d.__setitem__("decided_at", 20260101))),
            ("developer_routes missing", mutate(lambda d: d.pop("developer_routes"))),
            ("developer_routes null", mutate(lambda d: d.__setitem__("developer_routes", None))),
            ("developer_routes wrong type", mutate(lambda d: d.__setitem__("developer_routes", []))),
            # repository keys
            ("repository.slug missing", mutate(lambda d: d["repository"].pop("slug"))),
            ("repository.slug null", mutate(lambda d: d["repository"].__setitem__("slug", None))),
            ("repository.slug wrong type", mutate(lambda d: d["repository"].__setitem__("slug", 123))),
            ("repository without dispatch_issue", mutate(lambda d: d["repository"].pop("dispatch_issue"))),
            ("repository.dispatch_issue null", mutate(lambda d: d["repository"].__setitem__("dispatch_issue", None))),
            ("repository.dispatch_issue wrong type", mutate(lambda d: d["repository"].__setitem__("dispatch_issue", "1"))),
            ("repository.dispatch_issue bool", mutate(lambda d: d["repository"].__setitem__("dispatch_issue", True))),
            ("repository.dispatch_evidence_pr missing", mutate(lambda d: d["repository"].pop("dispatch_evidence_pr"))),
            ("repository.dispatch_evidence_pr null", mutate(lambda d: d["repository"].__setitem__("dispatch_evidence_pr", None))),
            ("repository.dispatch_evidence_pr wrong type", mutate(lambda d: d["repository"].__setitem__("dispatch_evidence_pr", "2"))),
            ("repository.dispatch_evidence_pr bool", mutate(lambda d: d["repository"].__setitem__("dispatch_evidence_pr", True))),
            # developer_routes top-level keys
            ("schema_version missing", mutate(lambda d: d["developer_routes"].pop("schema_version"))),
            ("schema_version null", mutate(lambda d: d["developer_routes"].__setitem__("schema_version", None))),
            ("schema_version wrong type", mutate(lambda d: d["developer_routes"].__setitem__("schema_version", "1"))),
            ("schema_version bool", mutate(lambda d: d["developer_routes"].__setitem__("schema_version", True))),
            ("remote_test_timeout null", mutate(lambda d: d["developer_routes"].__setitem__("remote_test_timeout", None))),
            ("remote_test_timeout wrong type", mutate(lambda d: d["developer_routes"].__setitem__("remote_test_timeout", "60"))),
            ("remote_test_timeout bool", mutate(lambda d: d["developer_routes"].__setitem__("remote_test_timeout", True))),
            ("routes missing", mutate(lambda d: d["developer_routes"].pop("routes"))),
            ("routes null", mutate(lambda d: d["developer_routes"].__setitem__("routes", None))),
            ("routes wrong type", mutate(lambda d: d["developer_routes"].__setitem__("routes", []))),
            ("roles null", mutate(lambda d: d["developer_routes"].__setitem__("roles", None))),
            ("roles wrong type", mutate(lambda d: d["developer_routes"].__setitem__("roles", []))),
            *(
                row
                for role, wrong_model in (
                    ("codex-reviewer", "claude-sonnet-4-5"),
                    ("claude-reviewer", "gpt-5.4"),
                    ("agy-reviewer", "gpt-5.4"),
                    ("codex-debug", "claude-sonnet-4-5"),
                    ("claude-debug", "gpt-5.4"),
                )
                for row in (
                    (f"roles.{role} missing", mutate(lambda d, r=role: d["developer_routes"]["roles"].pop(r))),
                    (f"roles.{role} null", mutate(lambda d, r=role: d["developer_routes"]["roles"].__setitem__(r, None))),
                    (f"roles.{role} wrong type", mutate(lambda d, r=role: d["developer_routes"]["roles"].__setitem__(r, []))),
                    (f"roles.{role}.default_model null", mutate(lambda d, r=role: d["developer_routes"]["roles"][r].__setitem__("default_model", None))),
                    (f"roles.{role}.default_model wrong type", mutate(lambda d, r=role, m=wrong_model: d["developer_routes"]["roles"][r].__setitem__("default_model", m))),
                    (f"roles.{role}.allowed_models null", mutate(lambda d, r=role: d["developer_routes"]["roles"][r].__setitem__("allowed_models", None))),
                    (f"roles.{role}.allowed_models wrong type", mutate(lambda d, r=role: d["developer_routes"]["roles"][r].__setitem__("allowed_models", "bad"))),
                    (f"roles.{role}.timeout null", mutate(lambda d, r=role: d["developer_routes"]["roles"][r].__setitem__("timeout", None))),
                    (f"roles.{role}.timeout wrong type", mutate(lambda d, r=role: d["developer_routes"]["roles"][r].__setitem__("timeout", "60"))),
                    (f"roles.{role}.timeout bool", mutate(lambda d, r=role: d["developer_routes"]["roles"][r].__setitem__("timeout", True))),
                )
            ),
            # routes.agy keys
            ("routes.agy missing", mutate(lambda d: d["developer_routes"]["routes"].pop("agy"))),
            ("routes.agy null", mutate(lambda d: d["developer_routes"]["routes"].__setitem__("agy", None))),
            ("routes.agy wrong type", mutate(lambda d: d["developer_routes"]["routes"].__setitem__("agy", []))),
            ("agy.executable missing", mutate(lambda d: d["developer_routes"]["routes"]["agy"].pop("executable"))),
            ("agy.executable null", mutate(lambda d: d["developer_routes"]["routes"]["agy"].__setitem__("executable", None))),
            ("agy.executable wrong type", mutate(lambda d: d["developer_routes"]["routes"]["agy"].__setitem__("executable", 1))),
            ("agy.default_model missing", mutate(lambda d: d["developer_routes"]["routes"]["agy"].pop("default_model"))),
            ("agy.default_model null", mutate(lambda d: d["developer_routes"]["routes"]["agy"].__setitem__("default_model", None))),
            ("agy.default_model wrong type", mutate(lambda d: d["developer_routes"]["routes"]["agy"].__setitem__("default_model", 1))),
            ("agy.default_effort missing", mutate(lambda d: d["developer_routes"]["routes"]["agy"].pop("default_effort"))),
            ("agy.default_effort null", mutate(lambda d: d["developer_routes"]["routes"]["agy"].__setitem__("default_effort", None))),
            ("agy.default_effort wrong type", mutate(lambda d: d["developer_routes"]["routes"]["agy"].__setitem__("default_effort", 1))),
            ("agy.denied_dirs missing", mutate(lambda d: d["developer_routes"]["routes"]["agy"].pop("denied_dirs"))),
            ("agy.denied_dirs null", mutate(lambda d: d["developer_routes"]["routes"]["agy"].__setitem__("denied_dirs", None))),
            ("agy.denied_dirs wrong type", mutate(lambda d: d["developer_routes"]["routes"]["agy"].__setitem__("denied_dirs", ".gemini"))),
            ("agy.state_dirs missing", mutate(lambda d: d["developer_routes"]["routes"]["agy"].pop("state_dirs"))),
            ("agy.state_dirs null", mutate(lambda d: d["developer_routes"]["routes"]["agy"].__setitem__("state_dirs", None))),
            ("agy.state_dirs wrong type", mutate(lambda d: d["developer_routes"]["routes"]["agy"].__setitem__("state_dirs", []))),
            ("agy.state_dirs.policy missing", mutate(lambda d: d["developer_routes"]["routes"]["agy"]["state_dirs"].pop("policy"))),
            ("agy.state_dirs.policy null", mutate(lambda d: d["developer_routes"]["routes"]["agy"]["state_dirs"].__setitem__("policy", None))),
            ("agy.state_dirs.policy wrong type", mutate(lambda d: d["developer_routes"]["routes"]["agy"]["state_dirs"].__setitem__("policy", 1))),
            ("agy.allowed_models null", mutate(lambda d: d["developer_routes"]["routes"]["agy"].__setitem__("allowed_models", None))),
            ("agy.allowed_models wrong type", mutate(lambda d: d["developer_routes"]["routes"]["agy"].__setitem__("allowed_models", "gemini-2.5-pro"))),
            # Route limit keys (including bool in place of number)
            ("agy.default_timeout null", mutate(lambda d: d["developer_routes"]["routes"]["agy"].__setitem__("default_timeout", None))),
            ("agy.default_timeout wrong type", mutate(lambda d: d["developer_routes"]["routes"]["agy"].__setitem__("default_timeout", "600"))),
            ("agy.default_timeout bool", mutate(lambda d: d["developer_routes"]["routes"]["agy"].__setitem__("default_timeout", True))),
            ("agy.max_timeout null", mutate(lambda d: d["developer_routes"]["routes"]["agy"].__setitem__("max_timeout", None))),
            ("agy.max_timeout wrong type", mutate(lambda d: d["developer_routes"]["routes"]["agy"].__setitem__("max_timeout", "1800"))),
            ("agy.max_timeout bool", mutate(lambda d: d["developer_routes"]["routes"]["agy"].__setitem__("max_timeout", True))),
            ("agy.max_diff_bytes null", mutate(lambda d: d["developer_routes"]["routes"]["agy"].__setitem__("max_diff_bytes", None))),
            ("agy.max_diff_bytes wrong type", mutate(lambda d: d["developer_routes"]["routes"]["agy"].__setitem__("max_diff_bytes", "65536"))),
            ("agy.max_diff_bytes bool", mutate(lambda d: d["developer_routes"]["routes"]["agy"].__setitem__("max_diff_bytes", True))),
            ("agy.max_task_paths null", mutate(lambda d: d["developer_routes"]["routes"]["agy"].__setitem__("max_task_paths", None))),
            ("agy.max_task_paths wrong type", mutate(lambda d: d["developer_routes"]["routes"]["agy"].__setitem__("max_task_paths", "10"))),
            ("agy.max_task_paths bool", mutate(lambda d: d["developer_routes"]["routes"]["agy"].__setitem__("max_task_paths", True))),
            ("agy.max_prompt_bytes null", mutate(lambda d: d["developer_routes"]["routes"]["agy"].__setitem__("max_prompt_bytes", None))),
            ("agy.max_prompt_bytes wrong type", mutate(lambda d: d["developer_routes"]["routes"]["agy"].__setitem__("max_prompt_bytes", "4096"))),
            ("agy.max_prompt_bytes bool", mutate(lambda d: d["developer_routes"]["routes"]["agy"].__setitem__("max_prompt_bytes", True))),
            ("agy.max_source_file_bytes null", mutate(lambda d: d["developer_routes"]["routes"]["agy"].__setitem__("max_source_file_bytes", None))),
            ("agy.max_source_file_bytes wrong type", mutate(lambda d: d["developer_routes"]["routes"]["agy"].__setitem__("max_source_file_bytes", "4096"))),
            ("agy.max_source_file_bytes bool", mutate(lambda d: d["developer_routes"]["routes"]["agy"].__setitem__("max_source_file_bytes", True))),
            ("agy.max_source_total_bytes null", mutate(lambda d: d["developer_routes"]["routes"]["agy"].__setitem__("max_source_total_bytes", None))),
            ("agy.max_source_total_bytes wrong type", mutate(lambda d: d["developer_routes"]["routes"]["agy"].__setitem__("max_source_total_bytes", "8192"))),
            ("agy.max_source_total_bytes bool", mutate(lambda d: d["developer_routes"]["routes"]["agy"].__setitem__("max_source_total_bytes", True))),
            # routes.claude, routes.opencode, routes.gw-agent
            ("routes.claude null", mutate(lambda d: d["developer_routes"]["routes"].__setitem__("claude", None))),
            ("routes.claude wrong type", mutate(lambda d: d["developer_routes"]["routes"].__setitem__("claude", []))),
            ("claude.executable missing", mutate(lambda d: d["developer_routes"]["routes"]["claude"].pop("executable"))),
            ("claude.executable null", mutate(lambda d: d["developer_routes"]["routes"]["claude"].__setitem__("executable", None))),
            ("claude.executable wrong type", mutate(lambda d: d["developer_routes"]["routes"]["claude"].__setitem__("executable", 1))),
            ("claude.default_model missing", mutate(lambda d: d["developer_routes"]["routes"]["claude"].pop("default_model"))),
            ("claude.default_model null", mutate(lambda d: d["developer_routes"]["routes"]["claude"].__setitem__("default_model", None))),
            ("claude.default_model wrong type", mutate(lambda d: d["developer_routes"]["routes"]["claude"].__setitem__("default_model", 1))),
            ("claude.default_effort missing", mutate(lambda d: d["developer_routes"]["routes"]["claude"].pop("default_effort"))),
            ("claude.default_effort null", mutate(lambda d: d["developer_routes"]["routes"]["claude"].__setitem__("default_effort", None))),
            ("claude.default_effort wrong type", mutate(lambda d: d["developer_routes"]["routes"]["claude"].__setitem__("default_effort", 1))),
            ("claude.denied_dirs missing", mutate(lambda d: d["developer_routes"]["routes"]["claude"].pop("denied_dirs"))),
            ("claude.denied_dirs null", mutate(lambda d: d["developer_routes"]["routes"]["claude"].__setitem__("denied_dirs", None))),
            ("claude.denied_dirs wrong type", mutate(lambda d: d["developer_routes"]["routes"]["claude"].__setitem__("denied_dirs", ".claude"))),
            ("claude.state_dirs missing", mutate(lambda d: d["developer_routes"]["routes"]["claude"].pop("state_dirs"))),
            ("claude.state_dirs null", mutate(lambda d: d["developer_routes"]["routes"]["claude"].__setitem__("state_dirs", None))),
            ("claude.state_dirs wrong type", mutate(lambda d: d["developer_routes"]["routes"]["claude"].__setitem__("state_dirs", []))),
            ("claude.state_dirs.policy missing", mutate(lambda d: d["developer_routes"]["routes"]["claude"]["state_dirs"].pop("policy"))),
            ("claude.state_dirs.policy null", mutate(lambda d: d["developer_routes"]["routes"]["claude"]["state_dirs"].__setitem__("policy", None))),
            ("claude.state_dirs.policy wrong type", mutate(lambda d: d["developer_routes"]["routes"]["claude"]["state_dirs"].__setitem__("policy", 1))),
            ("claude.allowed_models null", mutate(lambda d: d["developer_routes"]["routes"]["claude"].__setitem__("allowed_models", None))),
            ("claude.allowed_models wrong type", mutate(lambda d: d["developer_routes"]["routes"]["claude"].__setitem__("allowed_models", "claude-sonnet-4-5"))),
            ("routes.opencode null", mutate(lambda d: d["developer_routes"]["routes"].__setitem__("opencode", None))),
            ("routes.opencode wrong type", mutate(lambda d: d["developer_routes"]["routes"].__setitem__("opencode", []))),
            ("opencode.executable missing", mutate(lambda d: d["developer_routes"]["routes"]["opencode"].pop("executable"))),
            ("opencode.executable null", mutate(lambda d: d["developer_routes"]["routes"]["opencode"].__setitem__("executable", None))),
            ("opencode.executable wrong type", mutate(lambda d: d["developer_routes"]["routes"]["opencode"].__setitem__("executable", 1))),
            ("opencode.default_model missing", mutate(lambda d: d["developer_routes"]["routes"]["opencode"].pop("default_model"))),
            ("opencode.default_model null", mutate(lambda d: d["developer_routes"]["routes"]["opencode"].__setitem__("default_model", None))),
            ("opencode.default_model wrong type", mutate(lambda d: d["developer_routes"]["routes"]["opencode"].__setitem__("default_model", 1))),
            ("opencode.default_effort missing", mutate(lambda d: d["developer_routes"]["routes"]["opencode"].pop("default_effort"))),
            ("opencode.default_effort null", mutate(lambda d: d["developer_routes"]["routes"]["opencode"].__setitem__("default_effort", None))),
            ("opencode.default_effort wrong type", mutate(lambda d: d["developer_routes"]["routes"]["opencode"].__setitem__("default_effort", 1))),
            ("opencode.allowed_models null", mutate(lambda d: d["developer_routes"]["routes"]["opencode"].__setitem__("allowed_models", None))),
            ("opencode.allowed_models wrong type", mutate(lambda d: d["developer_routes"]["routes"]["opencode"].__setitem__("allowed_models", "openai/gpt-5"))),
            ("routes.gw-agent null", mutate(lambda d: d["developer_routes"]["routes"].__setitem__("gw-agent", None))),
            ("routes.gw-agent wrong type", mutate(lambda d: d["developer_routes"]["routes"].__setitem__("gw-agent", []))),
            ("gw-agent.package_path missing", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"].pop("package_path"))),
            ("gw-agent.package_path null", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"].__setitem__("package_path", None))),
            ("gw-agent.package_path wrong type", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"].__setitem__("package_path", 1))),
            ("gw-agent.default_model missing", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"].pop("default_model"))),
            ("gw-agent.default_model null", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"].__setitem__("default_model", None))),
            ("gw-agent.default_model wrong type", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"].__setitem__("default_model", 1))),
            ("gw-agent.allowed_models missing", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"].pop("allowed_models"))),
            ("gw-agent.allowed_models null", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"].__setitem__("allowed_models", None))),
            ("gw-agent.allowed_models wrong type", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"].__setitem__("allowed_models", "qwen-2.5-coder-32b"))),
            ("gw-agent.default_effort missing", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"].pop("default_effort"))),
            ("gw-agent.default_effort null", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"].__setitem__("default_effort", None))),
            ("gw-agent.default_effort wrong type", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"].__setitem__("default_effort", 1))),
            ("gw-agent.profile_name missing", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"].pop("profile_name"))),
            ("gw-agent.profile_name null", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"].__setitem__("profile_name", None))),
            ("gw-agent.profile_name wrong type", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"].__setitem__("profile_name", 1))),
            ("gw-agent.profile missing", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"].pop("profile"))),
            ("gw-agent.profile null", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"].__setitem__("profile", None))),
            ("gw-agent.profile wrong type", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"].__setitem__("profile", []))),
            ("gw-agent.profile.auth_env missing", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"]["profile"].pop("auth_env"))),
            ("gw-agent.profile.auth_env wrong type", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"]["profile"].__setitem__("auth_env", 123))),
            ("gw-agent.profile.model missing", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"]["profile"].pop("model"))),
            ("gw-agent.profile.model null", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"]["profile"].__setitem__("model", None))),
            ("gw-agent.profile.model wrong type", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"]["profile"].__setitem__("model", 1))),
            ("gw-agent.authorization_ref missing", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"].pop("authorization_ref"))),
            ("gw-agent.authorization_ref null", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"].__setitem__("authorization_ref", None))),
            ("gw-agent.authorization_ref wrong type", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"].__setitem__("authorization_ref", 1))),
            ("gw-agent.allowed_data_classes missing", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"].pop("allowed_data_classes"))),
            ("gw-agent.allowed_data_classes null", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"].__setitem__("allowed_data_classes", None))),
            ("gw-agent.allowed_data_classes wrong type", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"].__setitem__("allowed_data_classes", "public"))),
            ("gw-agent.budgets missing", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"].pop("budgets"))),
            ("gw-agent.budgets null", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"].__setitem__("budgets", None))),
            ("gw-agent.budgets wrong type", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"].__setitem__("budgets", []))),
            ("gw-agent.budgets.max_turns missing", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"]["budgets"].pop("max_turns"))),
            ("gw-agent.budgets.max_turns null", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"]["budgets"].__setitem__("max_turns", None))),
            ("gw-agent.budgets.max_turns wrong type", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"]["budgets"].__setitem__("max_turns", "10"))),
            ("gw-agent.budgets.max_turns bool", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"]["budgets"].__setitem__("max_turns", True))),
            ("gw-agent.budgets.max_input_tokens missing", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"]["budgets"].pop("max_input_tokens"))),
            ("gw-agent.budgets.max_input_tokens null", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"]["budgets"].__setitem__("max_input_tokens", None))),
            ("gw-agent.budgets.max_input_tokens wrong type", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"]["budgets"].__setitem__("max_input_tokens", "10000"))),
            ("gw-agent.budgets.max_input_tokens bool", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"]["budgets"].__setitem__("max_input_tokens", True))),
            ("gw-agent.budgets.max_output_tokens missing", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"]["budgets"].pop("max_output_tokens"))),
            ("gw-agent.budgets.max_output_tokens null", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"]["budgets"].__setitem__("max_output_tokens", None))),
            ("gw-agent.budgets.max_output_tokens wrong type", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"]["budgets"].__setitem__("max_output_tokens", "2000"))),
            ("gw-agent.budgets.max_output_tokens bool", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"]["budgets"].__setitem__("max_output_tokens", True))),
            ("gw-agent.budgets.max_wall_seconds missing", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"]["budgets"].pop("max_wall_seconds"))),
            ("gw-agent.budgets.max_wall_seconds null", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"]["budgets"].__setitem__("max_wall_seconds", None))),
            ("gw-agent.budgets.max_wall_seconds wrong type", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"]["budgets"].__setitem__("max_wall_seconds", "10800"))),
            ("gw-agent.budgets.max_wall_seconds bool", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"]["budgets"].__setitem__("max_wall_seconds", True))),
            ("gw-agent.budgets.max_tool_result_bytes missing", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"]["budgets"].pop("max_tool_result_bytes"))),
            ("gw-agent.budgets.max_tool_result_bytes null", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"]["budgets"].__setitem__("max_tool_result_bytes", None))),
            ("gw-agent.budgets.max_tool_result_bytes wrong type", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"]["budgets"].__setitem__("max_tool_result_bytes", "4096"))),
            ("gw-agent.budgets.max_tool_result_bytes bool", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"]["budgets"].__setitem__("max_tool_result_bytes", True))),
            ("gw-agent.budgets.max_sent_bytes missing", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"]["budgets"].pop("max_sent_bytes"))),
            ("gw-agent.budgets.max_sent_bytes null", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"]["budgets"].__setitem__("max_sent_bytes", None))),
            ("gw-agent.budgets.max_sent_bytes wrong type", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"]["budgets"].__setitem__("max_sent_bytes", "65536"))),
            ("gw-agent.budgets.max_sent_bytes bool", mutate(lambda d: d["developer_routes"]["routes"]["gw-agent"]["budgets"].__setitem__("max_sent_bytes", True))),
            ("gw-agent.budgets.max_input_tokens_multiplier missing", mutate_gw_multiplier(lambda d: d["developer_routes"]["routes"]["gw-agent"]["budgets"].pop("max_input_tokens_multiplier"))),
            ("gw-agent.budgets.max_input_tokens_multiplier null", mutate_gw_multiplier(lambda d: d["developer_routes"]["routes"]["gw-agent"]["budgets"].__setitem__("max_input_tokens_multiplier", None))),
            ("gw-agent.budgets.max_input_tokens_multiplier wrong type", mutate_gw_multiplier(lambda d: d["developer_routes"]["routes"]["gw-agent"]["budgets"].__setitem__("max_input_tokens_multiplier", "2"))),
            ("gw-agent.budgets.max_input_tokens_multiplier bool", mutate_gw_multiplier(lambda d: d["developer_routes"]["routes"]["gw-agent"]["budgets"].__setitem__("max_input_tokens_multiplier", True))),
            ("gw-agent.budgets.max_output_tokens_multiplier missing", mutate_gw_multiplier(lambda d: d["developer_routes"]["routes"]["gw-agent"]["budgets"].pop("max_output_tokens_multiplier"))),
            ("gw-agent.budgets.max_output_tokens_multiplier null", mutate_gw_multiplier(lambda d: d["developer_routes"]["routes"]["gw-agent"]["budgets"].__setitem__("max_output_tokens_multiplier", None))),
            ("gw-agent.budgets.max_output_tokens_multiplier wrong type", mutate_gw_multiplier(lambda d: d["developer_routes"]["routes"]["gw-agent"]["budgets"].__setitem__("max_output_tokens_multiplier", "1"))),
            ("gw-agent.budgets.max_output_tokens_multiplier bool", mutate_gw_multiplier(lambda d: d["developer_routes"]["routes"]["gw-agent"]["budgets"].__setitem__("max_output_tokens_multiplier", True))),
            ("gw-agent.profile.context_cap_tokens missing", mutate_gw_multiplier(lambda d: d["developer_routes"]["routes"]["gw-agent"]["profile"].pop("context_cap_tokens"))),
            ("gw-agent.profile.context_cap_tokens null", mutate_gw_multiplier(lambda d: d["developer_routes"]["routes"]["gw-agent"]["profile"].__setitem__("context_cap_tokens", None))),
            ("gw-agent.profile.context_cap_tokens wrong type", mutate_gw_multiplier(lambda d: d["developer_routes"]["routes"]["gw-agent"]["profile"].__setitem__("context_cap_tokens", "32768"))),
            ("gw-agent.profile.context_cap_tokens bool", mutate_gw_multiplier(lambda d: d["developer_routes"]["routes"]["gw-agent"]["profile"].__setitem__("context_cap_tokens", True))),
            ("gw-agent.profile.max_output_tokens missing", mutate_gw_multiplier(lambda d: d["developer_routes"]["routes"]["gw-agent"]["profile"].pop("max_output_tokens"))),
            ("gw-agent.profile.max_output_tokens null", mutate_gw_multiplier(lambda d: d["developer_routes"]["routes"]["gw-agent"]["profile"].__setitem__("max_output_tokens", None))),
            ("gw-agent.profile.max_output_tokens wrong type", mutate_gw_multiplier(lambda d: d["developer_routes"]["routes"]["gw-agent"]["profile"].__setitem__("max_output_tokens", "4096"))),
            ("gw-agent.profile.max_output_tokens bool", mutate_gw_multiplier(lambda d: d["developer_routes"]["routes"]["gw-agent"]["profile"].__setitem__("max_output_tokens", True))),
            # Raw byte bounds & JSON decoding
            ("too deep", b"[" * 4000 + b"0" + b"]" * 4000),
            ("too large", b" " * (trust.MAX_TRUST_BYTES + 1)),
            ("not JSON", b"{not-json"),
            ("empty bytes", b""),
            ("UTF-8 BOM", b"\xef\xbb\xbf{}"),
        ]

        for label, payload in cases:
            with self.subTest(case=label):
                self.config_path.write_bytes(payload)
                self.config_path.chmod(0o600)
                before = _snapshot(self.home)
                with self.assertRaises(UserConfigPlanError) as raised:
                    build_user_config_plan(
                        str(self.config_path), env={}, home=str(self.home)
                    )
                self.assertEqual(raised.exception.code, PLAN_CONFIG_INVALID)
                self.assertEqual(_snapshot(self.home), before)

    def test_unexpected_helper_errors_refuse_with_plan_config_invalid(self):
        self._write_input_config(
            decided_at="2026-01-01",
            extra_routes={"claude": _claude_route(), "gw-agent": _gw_agent_route()},
        )
        doc = json.loads(self.config_path.read_text(encoding="utf-8"))
        doc["developer_routes"]["remote_test_timeout"] = 1200
        doc["developer_routes"]["roles"] = _roles_registry()
        doc["developer_routes"]["routes"]["agy"]["default_timeout"] = 600
        doc["developer_routes"]["routes"]["agy"]["max_timeout"] = 1800
        doc["developer_routes"]["routes"]["agy"]["max_diff_bytes"] = 65536
        self.config_path.write_bytes(
            (json.dumps(doc, indent=2, sort_keys=True) + "\n").encode("utf-8")
        )
        self.config_path.chmod(0o600)

        helpers = [
            (json, "loads"),
            (trust, "_check_json_nesting"),
            (worker_dispatch, "_build_reference_patterns"),
            (policy_template, "build_all_paused_policy"),
            (worker_dispatch, "_parse_policy"),
            (developer_routes, "_timeout_value_ok"),
            (developer_routes, "_route_timeouts_ok"),
            (developer_routes, "max_diff_bytes_ok"),
            (developer_routes, "_agy_model_ok"),
            (developer_routes, "_role_models"),
        ]

        for target, attr in helpers:
            with self.subTest(helper=f"{target.__name__}.{attr}"):
                before = _snapshot(self.home)
                with mock.patch.object(
                    target, attr, side_effect=RuntimeError("unexpected helper failure")
                ):
                    with self.assertRaises(UserConfigPlanError) as raised:
                        build_user_config_plan(
                            str(self.config_path), env={}, home=str(self.home)
                        )
                self.assertEqual(raised.exception.code, PLAN_CONFIG_INVALID)
                self.assertEqual(_snapshot(self.home), before)

        cfg_dir = self._ensure_config_dir()
        self._write_private_json(
            cfg_dir / WORKER_POLICY_FILENAME,
            policy_template.build_all_paused_policy(_repository(), EVIDENCE_REF),
        )
        real_parse_policy = worker_dispatch._parse_policy
        parse_calls = 0

        def fail_second_parse_policy(raw, patterns=None):
            nonlocal parse_calls
            parse_calls += 1
            if parse_calls >= 2:
                raise RuntimeError("unexpected helper failure")
            return real_parse_policy(raw, patterns)

        with self.subTest(helper="worker_dispatch._parse_policy[existing]"):
            before = _snapshot(self.home)
            with mock.patch.object(
                worker_dispatch, "_parse_policy", side_effect=fail_second_parse_policy
            ):
                with self.assertRaises(UserConfigPlanError) as raised:
                    build_user_config_plan(
                        str(self.config_path), env={}, home=str(self.home)
                    )
            self.assertEqual(parse_calls, 2)
            self.assertEqual(raised.exception.code, PLAN_CONFIG_INVALID)
            self.assertEqual(_snapshot(self.home), before)


if __name__ == "__main__":
    unittest.main()
