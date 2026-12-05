"""Tests for the read-only per-user configuration plan (Issue #3094)."""

from __future__ import annotations

import ast
import copy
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

from llmtool import developer_routes, policy_template, user_config_plan, worker_dispatch
from llmtool.developer_routes.base import ROUTE_LIMIT_KEYS, RouteError
from llmtool.trust import TrustError
from llmtool.user_config_paths import CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE, UserConfigDirError
from llmtool.user_config_plan import (
    COMMAND_NAME,
    INPUT_SCHEMA,
    MAX_INPUT_BYTES,
    MAX_INPUT_DEPTH,
    PLAN_FORMAT_VERSION,
    POLICY_FILENAME,
    ROUTES_FILENAME,
    USER_CONFIG_PLAN_INVALID,
    USER_CONFIG_PLAN_ROUTES_NONCANONICAL,
    WORKER_POLICY_INVALID,
    UserConfigPlanError,
    build_user_config_plan,
)

_LLMTOOL_DIR = Path(__file__).resolve().parents[1] / "llmtool"


def _snapshot(root: Path) -> dict[str, tuple]:
    found: dict[str, tuple] = {}
    if not root.exists():
        return found
    for path in sorted(root.rglob("*")):
        info = path.lstat()
        rel = str(path.relative_to(root))
        if stat.S_ISLNK(info.st_mode):
            found[rel] = ("link", os.readlink(path))
        elif stat.S_ISDIR(info.st_mode):
            found[rel] = ("dir", stat.S_IMODE(info.st_mode))
        else:
            found[rel] = ("file", stat.S_IMODE(info.st_mode), path.read_bytes())
    return found


def _sample_input_doc() -> dict:
    return {
        "schema_version": 1,
        "repository": {
            "slug": "example/synthetic",
            "dispatch_issue": 10,
            "dispatch_evidence_pr": 20,
        },
        "evidence_ref": "https://github.com/example/synthetic/issues/10",
        "decided_at": "2026-01-01",
        "developer_routes": {
            "schema_version": 1,
            "remote_test_timeout": 1800,
            "routes": {
                "agy": {
                    "executable": "agy",
                    "default_model": "gemini-2.5-pro",
                    "default_effort": "medium",
                    "denied_dirs": [".gemini"],
                    "state_dirs": {"policy": "private-temp-only"},
                    "allowed_models": ["gemini-2.5-pro"],
                    "default_timeout": 600,
                    "max_timeout": 1200,
                    "max_diff_bytes": 65536,
                    "max_task_paths": 128,
                    "max_prompt_bytes": 65536,
                    "max_source_file_bytes": 65536,
                    "max_source_total_bytes": 131072,
                },
                "claude": {
                    "executable": "claude",
                    "default_model": "claude-sonnet-4-5",
                    "default_effort": "medium",
                    "denied_dirs": [".claude"],
                    "state_dirs": {"policy": "private-temp-only"},
                    "allowed_models": ["claude-sonnet-4-5"],
                },
                "opencode": {
                    "executable": "opencode",
                    "default_model": "openai/gpt-5",
                    "default_effort": "medium",
                    "allowed_models": ["openai/gpt-5"],
                },
                "gw-agent": {
                    "package_path": "/opt/synthetic-gateway",
                    "default_model": "gw-model-1",
                    "allowed_models": ["gw-model-1"],
                    "default_effort": "low",
                    "profile_name": "synthetic-profile",
                    "authorization_ref": "auth-ref-synthetic-1",
                    "allowed_data_classes": ["synthetic"],
                    "profile": {
                        "auth_env": None,
                        "adapter": "openai-chat-tools",
                        "base_url": "https://example.invalid/v1",
                        "context_cap_tokens": 8192,
                        "max_output_tokens": 2048,
                        "allowed_data_classes": ["synthetic"],
                        "model": "gw-model-1",
                        "data_class_map": {
                            "SYNTHETIC": "synthetic",
                            "PUBLIC_REPO": "public_repo",
                        },
                    },
                    "budgets": {
                        "max_turns": 10,
                        "max_input_tokens": 10000,
                        "max_output_tokens": 2000,
                        "max_wall_seconds": 300,
                        "max_tool_result_bytes": 4096,
                        "max_sent_bytes": 65536,
                    },
                },
            },
            "roles": {
                "agy-reviewer": {
                    "default_model": "claude-sonnet-4-5",
                    "allowed_models": ["claude-sonnet-4-5"],
                    "timeout": 3600,
                },
                "claude-debug": {
                    "default_model": "claude-sonnet-4-5",
                    "allowed_models": ["claude-sonnet-4-5"],
                    "timeout": 3600,
                },
                "claude-reviewer": {
                    "default_model": "claude-sonnet-4-5",
                    "allowed_models": ["claude-sonnet-4-5"],
                    "timeout": 3600,
                },
                "codex-debug": {
                    "default_model": "gpt-5-codex",
                    "allowed_models": ["gpt-5-codex"],
                    "timeout": 3600,
                },
                "codex-reviewer": {
                    "default_model": "gpt-5-codex",
                    "allowed_models": ["gpt-5-codex"],
                    "timeout": 3600,
                },
            },
        },
    }


class UserConfigPlanBase(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.mkdtemp(prefix="llmtool-user-cfg-plan-")
        self.addCleanup(shutil.rmtree, self._temp, True)
        self.home = Path(self._temp).resolve()
        self.config_dir = self.home / ".config" / "llmtool"
        self.scratch = self.home / "scratch"
        self.scratch.mkdir(parents=True, exist_ok=True)
        self.scratch.chmod(0o700)

    def make_private_config_dir(self, path: Path | None = None) -> Path:
        target = self.config_dir if path is None else path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.parent.chmod(0o755)
        target.mkdir(parents=True, exist_ok=True)
        target.chmod(0o700)
        return target

    def write_private_file(self, path: Path, content: bytes) -> None:
        self.make_private_config_dir(path.parent)
        path.write_bytes(content)
        path.chmod(0o600)

    def input_bytes(self, doc: dict | None = None) -> bytes:
        payload = _sample_input_doc() if doc is None else doc
        return json.dumps(payload, sort_keys=True).encode("utf-8")


class ReadOnlyAndScopeTests(UserConfigPlanBase):
    def test_absent_files_plan_writes_nothing_and_uses_no_subprocess_or_network(self):
        self.make_private_config_dir()
        lock_file = self.config_dir / ".lock"
        lock_file.write_bytes(b"lock-bytes")
        lock_file.chmod(0o600)
        before = _snapshot(self.home)

        with (
            mock.patch.object(
                subprocess, "Popen", side_effect=AssertionError("subprocess forbidden")
            ),
            mock.patch.object(
                subprocess, "run", side_effect=AssertionError("subprocess forbidden")
            ),
            mock.patch.object(
                socket, "socket", side_effect=AssertionError("network forbidden")
            ),
        ):
            plan = build_user_config_plan(
                self.input_bytes(), env={}, home=str(self.home)
            )

        self.assertEqual(_snapshot(self.home), before)
        self.assertEqual([f.name for f in plan.files], [ROUTES_FILENAME, POLICY_FILENAME])
        for item in plan.files:
            self.assertEqual(item.status, "absent_create")
            self.assertIsNone(item.current_sha256)
        self.assertIn("developer-routes.json: absent (will be created)", plan.text)
        self.assertIn("worker-dispatch.json: absent (will be created)", plan.text)
        self.assertNotIn(str(self.home), plan.text)
        self.assertIn("config_dir_env=HOME", plan.text)

    def test_xdg_config_home_value_never_appears_in_printed_plan(self):
        xdg = self.home / "custom-xdg-secret-dir"
        self.make_private_config_dir(xdg)
        plan = build_user_config_plan(
            self.input_bytes(),
            env={"XDG_CONFIG_HOME": str(xdg)},
            home=str(self.home),
        )
        self.assertEqual(plan.config_dir_env, "XDG_CONFIG_HOME")
        self.assertIn("config_dir_env=XDG_CONFIG_HOME", plan.text)
        self.assertNotIn(str(xdg), plan.text)
        self.assertNotIn(str(self.home), plan.text)

    def test_planned_policy_is_all_paused_and_accepted_by_worker_dispatch(self):
        doc = _sample_input_doc()
        plan = build_user_config_plan(
            self.input_bytes(doc), env={}, home=str(self.home)
        )
        policy_entry = next(f for f in plan.files if f.name == POLICY_FILENAME)
        patterns = worker_dispatch._build_reference_patterns(doc["repository"])
        parsed = worker_dispatch._parse_policy(policy_entry.planned_bytes, patterns)
        self.assertEqual(
            set(parsed["workers"]),
            worker_dispatch.WORKERS | worker_dispatch.DEBUG_WORKERS,
        )
        for worker in parsed["workers"].values():
            self.assertEqual(worker["dispatch"], "PAUSED")

    def test_planned_routes_accepted_by_load_route_config(self):
        plan = build_user_config_plan(self.input_bytes(), env={}, home=str(self.home))
        routes_entry = next(f for f in plan.files if f.name == ROUTES_FILENAME)
        probe = self.scratch / "routes.json"
        probe.write_bytes(routes_entry.planned_bytes)
        loaded = developer_routes.load_route_config(probe)
        self.assertEqual(loaded["schema_version"], 1)
        self.assertIn("agy", loaded["routes"])

    def test_existing_policy_is_kept_and_untouched_route_keys_preserved(self):
        doc = _sample_input_doc()
        patterns = worker_dispatch._build_reference_patterns(doc["repository"])
        existing_policy = {
            "schema_version": 1,
            "workers": {
                key: {
                    "dispatch": "PAUSED",
                    "decided_by": "Owner",
                    "decided_at": "2026-01-02",
                    "reason": "existing policy kept",
                    "evidence": doc["evidence_ref"],
                }
                for key in sorted(worker_dispatch.WORKERS | worker_dispatch.DEBUG_WORKERS)
            },
        }
        policy_bytes = (json.dumps(existing_policy, sort_keys=True) + "\n").encode("utf-8")
        worker_dispatch._parse_policy(policy_bytes, patterns)
        self.write_private_file(self.config_dir / POLICY_FILENAME, policy_bytes)

        existing_routes = copy.deepcopy(doc["developer_routes"])
        existing_routes["routes"]["agy"]["default_model"] = "gemini-2.0-flash"
        routes_bytes = (
            json.dumps(existing_routes, indent=2, sort_keys=True) + "\n"
        ).encode("utf-8")
        self.write_private_file(self.config_dir / ROUTES_FILENAME, routes_bytes)

        minimal_doc = {
            "schema_version": 1,
            "repository": doc["repository"],
            "evidence_ref": doc["evidence_ref"],
            "developer_routes": {
                "schema_version": 1,
                "routes": {
                    "agy": {
                        "executable": "agy",
                        "default_model": "gemini-2.5-pro",
                        "default_effort": "medium",
                        "denied_dirs": [".gemini"],
                        "state_dirs": {"policy": "private-temp-only"},
                    }
                },
            },
        }

        before = _snapshot(self.home)
        plan = build_user_config_plan(
            self.input_bytes(minimal_doc), env={}, home=str(self.home)
        )
        self.assertEqual(_snapshot(self.home), before)

        policy_plan = next(f for f in plan.files if f.name == POLICY_FILENAME)
        self.assertEqual(policy_plan.status, "present_unchanged")
        self.assertEqual(policy_plan.planned_bytes, policy_bytes)
        self.assertIn("worker-dispatch.json: present (unchanged; kept)", plan.text)

        routes_plan = next(f for f in plan.files if f.name == ROUTES_FILENAME)
        self.assertEqual(routes_plan.status, "present_update")
        self.assertEqual(routes_plan.changed_fields, ("routes.agy.default_model",))
        self.assertIn(
            "developer-routes.json: present (changed fields: routes.agy.default_model)",
            plan.text,
        )
        merged = json.loads(routes_plan.planned_bytes.decode("utf-8"))
        self.assertIn("claude", merged["routes"])
        self.assertIn("roles", merged)
        self.assertEqual(merged["remote_test_timeout"], 1800)

        probe = self.scratch / "merged_routes.json"
        probe.write_bytes(routes_plan.planned_bytes)
        developer_routes.load_route_config(probe)

    def test_present_unchanged_routes_keeps_exact_bytes(self):
        doc = _sample_input_doc()
        routes_bytes = (
            json.dumps(doc["developer_routes"], indent=4, sort_keys=False) + "\n"
        ).encode("utf-8")
        self.write_private_file(self.config_dir / ROUTES_FILENAME, routes_bytes)
        plan = build_user_config_plan(
            self.input_bytes(doc), env={}, home=str(self.home)
        )
        routes_plan = next(f for f in plan.files if f.name == ROUTES_FILENAME)
        self.assertEqual(routes_plan.status, "present_unchanged")
        self.assertEqual(routes_plan.planned_bytes, routes_bytes)
        self.assertEqual(routes_plan.current_sha256, routes_plan.planned_sha256)
        self.assertIn("developer-routes.json: present (unchanged)", plan.text)

    def test_unknown_keys_in_existing_routes_profile_preserved_and_loadable(self):
        doc = _sample_input_doc()
        existing_routes = copy.deepcopy(doc["developer_routes"])
        existing_routes["routes"]["gw-agent"]["profile"]["custom_profile_note"] = {
            "keep": True
        }
        existing_routes["routes"]["agy"]["default_model"] = "gemini-2.0-flash"
        routes_bytes = (
            json.dumps(existing_routes, indent=2, sort_keys=True) + "\n"
        ).encode("utf-8")
        self.write_private_file(self.config_dir / ROUTES_FILENAME, routes_bytes)

        plan = build_user_config_plan(
            self.input_bytes(doc), env={}, home=str(self.home)
        )
        routes_plan = next(f for f in plan.files if f.name == ROUTES_FILENAME)
        self.assertEqual(routes_plan.status, "present_update")
        merged = json.loads(routes_plan.planned_bytes.decode("utf-8"))
        self.assertEqual(
            merged["routes"]["gw-agent"]["profile"]["custom_profile_note"],
            {"keep": True},
        )
        probe = self.scratch / "routes_with_unknown_profile_key.json"
        probe.write_bytes(routes_plan.planned_bytes)
        loaded = developer_routes.load_route_config(probe)
        self.assertEqual(
            loaded["routes"]["gw-agent"]["profile"]["custom_profile_note"],
            {"keep": True},
        )

    def test_unknown_keys_in_existing_routes_profile_preserved_unchanged_for_noncanonical(self):
        doc = _sample_input_doc()
        existing_routes = copy.deepcopy(doc["developer_routes"])
        existing_routes["routes"]["gw-agent"]["profile"]["custom_profile_note"] = {
            "keep": True,
            "nested": [1, 2],
        }
        four_space_bytes = (
            json.dumps(existing_routes, indent=4, sort_keys=False) + "\n"
        ).encode("utf-8")
        canonical_bytes = (
            json.dumps(existing_routes, indent=2, sort_keys=True) + "\n"
        ).encode("utf-8")
        escaped_bytes = canonical_bytes.replace(b'"keep"', b'"\\u006beep"', 1)
        self.assertNotEqual(escaped_bytes, canonical_bytes)

        for label, unchanged_bytes in (
            ("four_space", four_space_bytes),
            ("unicode_escape", escaped_bytes),
        ):
            with self.subTest(representation=label):
                self.write_private_file(self.config_dir / ROUTES_FILENAME, unchanged_bytes)
                plan_unchanged = build_user_config_plan(
                    self.input_bytes(doc), env={}, home=str(self.home)
                )
                routes_unchanged = next(
                    f for f in plan_unchanged.files if f.name == ROUTES_FILENAME
                )
                self.assertEqual(routes_unchanged.status, "present_unchanged")
                self.assertEqual(routes_unchanged.planned_bytes, unchanged_bytes)
                self.assertEqual(
                    routes_unchanged.current_sha256,
                    hashlib.sha256(unchanged_bytes).hexdigest(),
                )
                self.assertEqual(
                    routes_unchanged.planned_sha256, routes_unchanged.current_sha256
                )

    def test_unknown_keys_in_existing_routes_profile_preserved_byte_for_byte_on_update(self):
        doc = _sample_input_doc()
        existing_routes = copy.deepcopy(doc["developer_routes"])
        existing_routes["routes"]["agy"]["default_effort"] = "high"
        existing_routes["routes"]["gw-agent"]["profile"]["custom_profile_note"] = {
            "keep": True,
            "nested": [1, 2],
        }
        original_bytes = (
            json.dumps(existing_routes, indent=2, sort_keys=True) + "\n"
        ).encode("utf-8")
        self.assertEqual(original_bytes.count(b'"high"'), 1)
        self.write_private_file(self.config_dir / ROUTES_FILENAME, original_bytes)

        plan_updated = build_user_config_plan(
            self.input_bytes(doc), env={}, home=str(self.home)
        )
        routes_updated = next(
            f for f in plan_updated.files if f.name == ROUTES_FILENAME
        )
        self.assertEqual(routes_updated.status, "present_update")
        self.assertEqual(
            routes_updated.changed_fields, ("routes.agy.default_effort",)
        )
        expected_bytes = original_bytes.replace(b'"high"', b'"medium"', 1)
        self.assertEqual(routes_updated.planned_bytes, expected_bytes)

        probe = self.scratch / "routes_profile_unknown_updated.json"
        probe.write_bytes(routes_updated.planned_bytes)
        loaded = developer_routes.load_route_config(probe)
        self.assertEqual(
            loaded["routes"]["gw-agent"]["profile"]["custom_profile_note"],
            {"keep": True, "nested": [1, 2]},
        )

    def test_noncanonical_existing_routes_refused_on_update(self):
        doc = _sample_input_doc()
        existing_routes = copy.deepcopy(doc["developer_routes"])
        existing_routes["routes"]["agy"]["default_effort"] = "high"
        existing_routes["routes"]["gw-agent"]["profile"]["custom_profile_note"] = {
            "keep": True,
            "nested": [1, 2],
        }
        four_space_bytes = (
            json.dumps(existing_routes, indent=4, sort_keys=False) + "\n"
        ).encode("utf-8")
        canonical_bytes = (
            json.dumps(existing_routes, indent=2, sort_keys=True) + "\n"
        ).encode("utf-8")
        escaped_bytes = canonical_bytes.replace(b'"keep"', b'"\\u006beep"', 1)
        self.assertNotEqual(escaped_bytes, canonical_bytes)

        for label, noncanonical_bytes in (
            ("four_space", four_space_bytes),
            ("unicode_escape", escaped_bytes),
        ):
            with self.subTest(representation=label):
                self.write_private_file(
                    self.config_dir / ROUTES_FILENAME, noncanonical_bytes
                )
                before = _snapshot(self.home)
                with mock.patch.object(
                    user_config_plan,
                    "_make_plan",
                    side_effect=AssertionError("_make_plan must not be called"),
                ):
                    with self.assertRaises(UserConfigPlanError) as ctx:
                        build_user_config_plan(
                            self.input_bytes(doc), env={}, home=str(self.home)
                        )
                self.assertEqual(
                    ctx.exception.code, USER_CONFIG_PLAN_ROUTES_NONCANONICAL
                )
                self.assertEqual(_snapshot(self.home), before)

    def test_extra_keys_rejected_by_load_route_config_are_refused_in_existing_routes(self):
        doc = _sample_input_doc()
        cases = []
        for label, mutator in (
            ("top_level", lambda d: d.__setitem__("custom_top_level", {"note": "x"})),
            ("routes", lambda d: d["routes"].__setitem__("custom_route", {"enabled": False})),
            ("agy", lambda d: d["routes"]["agy"].__setitem__("custom_agy_key", "x")),
            ("claude", lambda d: d["routes"]["claude"].__setitem__("custom_claude_key", "x")),
            ("gw_agent", lambda d: d["routes"]["gw-agent"].__setitem__("custom_gw_key", "x")),
            ("opencode", lambda d: d["routes"]["opencode"].__setitem__("custom_oc_key", "x")),
            ("roles", lambda d: d["roles"].__setitem__("custom_role", {"default_model": "x"})),
            (
                "role_entry",
                lambda d: d["roles"]["codex-reviewer"].__setitem__("custom_role_key", 42),
            ),
        ):
            cases.append((label, mutator))

        for label, mutator in cases:
            with self.subTest(case=label):
                existing_routes = copy.deepcopy(doc["developer_routes"])
                mutator(existing_routes)
                self.write_private_file(
                    self.config_dir / ROUTES_FILENAME,
                    (json.dumps(existing_routes, sort_keys=True) + "\n").encode("utf-8"),
                )
                with self.assertRaises(RouteError) as ctx:
                    build_user_config_plan(
                        self.input_bytes(doc), env={}, home=str(self.home)
                    )
                self.assertEqual(ctx.exception.code, "ROUTE_CONFIG_INVALID")

    def test_unhashable_fields_in_existing_routes_refused_as_route_config_invalid(self):
        doc = _sample_input_doc()
        for label, mutator in (
            ("agy_effort_dict", lambda d: d["routes"]["agy"].__setitem__("default_effort", {})),
            ("gw_effort_dict", lambda d: d["routes"]["gw-agent"].__setitem__("default_effort", {})),
            (
                "gw_auth_env_dict",
                lambda d: d["routes"]["gw-agent"]["profile"].__setitem__("auth_env", {}),
            ),
        ):
            with self.subTest(case=label):
                existing_routes = copy.deepcopy(doc["developer_routes"])
                mutator(existing_routes)
                self.write_private_file(
                    self.config_dir / ROUTES_FILENAME,
                    (json.dumps(existing_routes, sort_keys=True) + "\n").encode("utf-8"),
                )
                with self.assertRaises(RouteError) as ctx:
                    build_user_config_plan(
                        self.input_bytes(doc), env={}, home=str(self.home)
                    )
                self.assertEqual(ctx.exception.code, "ROUTE_CONFIG_INVALID")


class DigestDeterminismTests(UserConfigPlanBase):
    def test_digest_matches_exact_specification(self):
        raw = self.input_bytes()
        plan = build_user_config_plan(raw, env={}, home=str(self.home))
        expected_payload = {
            "command": COMMAND_NAME,
            "plan_format_version": PLAN_FORMAT_VERSION,
            "input_sha256": hashlib.sha256(raw).hexdigest(),
            "config_dir_sha256": hashlib.sha256(
                str(self.config_dir).encode("utf-8")
            ).hexdigest(),
            "files": [
                {
                    "name": item.name,
                    "current_sha256": item.current_sha256,
                    "planned_sha256": item.planned_sha256,
                }
                for item in sorted(plan.files, key=lambda f: f.name)
            ],
        }
        expected_digest = hashlib.sha256(
            json.dumps(
                expected_payload, sort_keys=True, ensure_ascii=True, separators=(",", ":")
            ).encode("ascii")
        ).hexdigest()
        self.assertEqual(plan.plan_digest, expected_digest)
        self.assertEqual(
            plan.plan_digest,
            build_user_config_plan(raw, env={}, home=str(self.home)).plan_digest,
        )

    def test_digest_changes_when_input_changes(self):
        doc1 = _sample_input_doc()
        doc2 = _sample_input_doc()
        doc2["developer_routes"]["routes"]["agy"]["default_effort"] = "high"
        p1 = build_user_config_plan(self.input_bytes(doc1), env={}, home=str(self.home))
        p2 = build_user_config_plan(self.input_bytes(doc2), env={}, home=str(self.home))
        self.assertNotEqual(p1.plan_digest, p2.plan_digest)

    def test_digest_changes_when_home_changes(self):
        other_home = self.home / "other-home"
        other_home.mkdir()
        raw = self.input_bytes()
        p1 = build_user_config_plan(raw, env={}, home=str(self.home))
        p2 = build_user_config_plan(raw, env={}, home=str(other_home))
        self.assertNotEqual(p1.plan_digest, p2.plan_digest)

    def test_digest_changes_when_xdg_config_home_changes(self):
        xdg1 = self.home / "xdg1"
        xdg2 = self.home / "xdg2"
        raw = self.input_bytes()
        p1 = build_user_config_plan(
            raw, env={"XDG_CONFIG_HOME": str(xdg1)}, home=str(self.home)
        )
        p2 = build_user_config_plan(
            raw, env={"XDG_CONFIG_HOME": str(xdg2)}, home=str(self.home)
        )
        self.assertNotEqual(p1.plan_digest, p2.plan_digest)

    def test_digest_changes_when_existing_policy_changes(self):
        doc = _sample_input_doc()
        raw = self.input_bytes(doc)
        p1 = build_user_config_plan(raw, env={}, home=str(self.home))
        existing_policy = {
            "schema_version": 1,
            "workers": {
                key: {
                    "dispatch": "PAUSED",
                    "decided_by": "Owner",
                    "decided_at": "2026-01-01",
                    "reason": "kept",
                    "evidence": doc["evidence_ref"],
                }
                for key in sorted(worker_dispatch.WORKERS | worker_dispatch.DEBUG_WORKERS)
            },
        }
        self.write_private_file(
            self.config_dir / POLICY_FILENAME,
            (json.dumps(existing_policy, sort_keys=True) + "\n").encode("utf-8"),
        )
        p2 = build_user_config_plan(raw, env={}, home=str(self.home))
        self.assertNotEqual(p1.plan_digest, p2.plan_digest)

    def test_digest_changes_when_existing_routes_changes(self):
        doc = _sample_input_doc()
        raw = self.input_bytes(doc)
        p1 = build_user_config_plan(raw, env={}, home=str(self.home))
        self.write_private_file(
            self.config_dir / ROUTES_FILENAME,
            (json.dumps(doc["developer_routes"], sort_keys=True) + "\n").encode("utf-8"),
        )
        p2 = build_user_config_plan(raw, env={}, home=str(self.home))
        self.assertNotEqual(p1.plan_digest, p2.plan_digest)

    def test_digest_changes_when_command_name_changes(self):
        raw = self.input_bytes()
        p1 = build_user_config_plan(raw, env={}, home=str(self.home))
        with mock.patch.object(user_config_plan, "COMMAND_NAME", "other-user-config-plan"):
            p2 = build_user_config_plan(raw, env={}, home=str(self.home))
        self.assertNotEqual(p1.plan_digest, p2.plan_digest)

    def test_digest_changes_when_format_version_changes(self):
        raw = self.input_bytes()
        p1 = build_user_config_plan(raw, env={}, home=str(self.home))
        with mock.patch.object(
            user_config_plan, "PLAN_FORMAT_VERSION", PLAN_FORMAT_VERSION + 1
        ):
            p2 = build_user_config_plan(raw, env={}, home=str(self.home))
        self.assertNotEqual(p1.plan_digest, p2.plan_digest)

    def test_digest_changes_when_planned_file_name_changes(self):
        raw = self.input_bytes()
        p1 = build_user_config_plan(raw, env={}, home=str(self.home))
        with mock.patch.object(
            user_config_plan, "POLICY_FILENAME", "alt-worker-dispatch.json"
        ):
            p2 = build_user_config_plan(raw, env={}, home=str(self.home))
        self.assertNotEqual(p1.plan_digest, p2.plan_digest)

    def test_digest_changes_when_planned_bytes_change(self):
        raw = self.input_bytes()
        p1 = build_user_config_plan(raw, env={}, home=str(self.home))
        with mock.patch.object(policy_template, "_REASON", "alternate pause reason"):
            p2 = build_user_config_plan(raw, env={}, home=str(self.home))
        f1 = next(f for f in p1.files if f.name == POLICY_FILENAME)
        f2 = next(f for f in p2.files if f.name == POLICY_FILENAME)
        self.assertEqual(f1.current_sha256, f2.current_sha256)
        self.assertNotEqual(f1.planned_bytes, f2.planned_bytes)
        self.assertNotEqual(p1.plan_digest, p2.plan_digest)


class FailClosedExistingFilesTests(UserConfigPlanBase):
    def test_symlink_file_refused(self):
        self.make_private_config_dir()
        target = self.scratch / "real.json"
        target.write_bytes(b"{}")
        (self.config_dir / POLICY_FILENAME).symlink_to(target)
        with self.assertRaises(TrustError) as ctx:
            build_user_config_plan(self.input_bytes(), env={}, home=str(self.home))
        self.assertEqual(ctx.exception.code, "TRUST_FILE_NOT_PRIVATE")

    def test_wrong_file_permissions_refused(self):
        path = self.config_dir / ROUTES_FILENAME
        self.write_private_file(path, b"{}")
        path.chmod(0o666)
        with self.assertRaises(TrustError) as ctx:
            build_user_config_plan(self.input_bytes(), env={}, home=str(self.home))
        self.assertEqual(ctx.exception.code, "TRUST_FILE_NOT_PRIVATE")

    def test_wrong_dir_permissions_refused(self):
        self.write_private_file(self.config_dir / POLICY_FILENAME, b"{}")
        self.config_dir.chmod(0o755)
        with self.assertRaises(TrustError) as ctx:
            build_user_config_plan(self.input_bytes(), env={}, home=str(self.home))
        self.assertEqual(ctx.exception.code, "TRUST_DIRECTORY_NOT_PRIVATE")

    def test_malformed_existing_file_refused(self):
        self.write_private_file(self.config_dir / POLICY_FILENAME, b"{bad json")
        with self.assertRaises(TrustError) as ctx:
            build_user_config_plan(self.input_bytes(), env={}, home=str(self.home))
        self.assertEqual(ctx.exception.code, "TRUST_MALFORMED")

    def test_changed_during_read_refused(self):
        path = self.config_dir / POLICY_FILENAME
        self.write_private_file(path, b"{}")
        real_fstat = os.fstat
        file_calls = 0

        def mutating_fstat(fd):
            nonlocal file_calls
            info = real_fstat(fd)
            if stat.S_ISREG(info.st_mode):
                file_calls += 1
                if file_calls == 2:
                    values = list(info)
                    values[stat.ST_SIZE] = info.st_size + 1
                    return os.stat_result(values)
            return info

        with mock.patch.object(os, "fstat", side_effect=mutating_fstat):
            with self.assertRaises(TrustError) as ctx:
                build_user_config_plan(self.input_bytes(), env={}, home=str(self.home))
        self.assertEqual(ctx.exception.code, "TRUST_CHANGED_DURING_READ")

    def test_routes_changed_during_read_refused_and_not_read_twice(self):
        doc = _sample_input_doc()
        routes_bytes = (
            json.dumps(doc["developer_routes"], sort_keys=True) + "\n"
        ).encode("utf-8")
        path = self.config_dir / ROUTES_FILENAME
        self.write_private_file(path, routes_bytes)

        with (
            mock.patch.object(
                developer_routes,
                "load_route_config",
                side_effect=AssertionError("unprotected second read forbidden"),
            ),
            mock.patch.object(
                Path,
                "read_text",
                side_effect=AssertionError("unprotected second read forbidden"),
            ),
        ):
            plan = build_user_config_plan(
                self.input_bytes(doc), env={}, home=str(self.home)
            )
        self.assertEqual(
            next(f for f in plan.files if f.name == ROUTES_FILENAME).status,
            "present_unchanged",
        )

        real_fstat = os.fstat
        file_calls = 0

        def mutating_fstat(fd):
            nonlocal file_calls
            info = real_fstat(fd)
            if stat.S_ISREG(info.st_mode):
                file_calls += 1
                if file_calls == 2:
                    values = list(info)
                    values[stat.ST_SIZE] = info.st_size + 1
                    return os.stat_result(values)
            return info

        with mock.patch.object(os, "fstat", side_effect=mutating_fstat):
            with self.assertRaises(TrustError) as ctx:
                build_user_config_plan(
                    self.input_bytes(doc), env={}, home=str(self.home)
                )
        self.assertEqual(ctx.exception.code, "TRUST_CHANGED_DURING_READ")

    def test_invalid_existing_policy_refused(self):
        self.write_private_file(self.config_dir / POLICY_FILENAME, b'{"bad": 1}')
        with self.assertRaises(UserConfigPlanError) as ctx:
            build_user_config_plan(self.input_bytes(), env={}, home=str(self.home))
        self.assertEqual(ctx.exception.code, WORKER_POLICY_INVALID)

    def test_invalid_existing_routes_refused(self):
        self.write_private_file(self.config_dir / ROUTES_FILENAME, b'{"bad": 1}')
        with self.assertRaises(RouteError) as ctx:
            build_user_config_plan(self.input_bytes(), env={}, home=str(self.home))
        self.assertEqual(ctx.exception.code, "ROUTE_CONFIG_INVALID")

    def test_relative_xdg_config_home_refused(self):
        with self.assertRaises(UserConfigDirError) as ctx:
            build_user_config_plan(
                self.input_bytes(), env={"XDG_CONFIG_HOME": "relative/dir"}, home=str(self.home)
            )
        self.assertEqual(ctx.exception.code, CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE)


class ExitBoundaryTests(UserConfigPlanBase):
    def test_every_entry_call_unexpected_exception_leaves_as_fixed_refusal(self):
        source = (_LLMTOOL_DIR / "user_config_plan.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        entry = next(
            node
            for node in tree.body
            if isinstance(node, ast.FunctionDef)
            and node.name == "build_user_config_plan"
        )
        call_names = sorted(
            {
                node.func.id
                for node in ast.walk(entry)
                if isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id != "UserConfigPlanError"
            }
        )
        self.assertGreater(len(call_names), 0)
        injected = 0
        raw = self.input_bytes()
        for name in call_names:
            with self.subTest(call=name):
                with mock.patch.object(
                    user_config_plan, name, side_effect=RuntimeError("boom")
                ):
                    with self.assertRaises(UserConfigPlanError) as ctx:
                        build_user_config_plan(raw, env={}, home=str(self.home))
                self.assertEqual(ctx.exception.code, USER_CONFIG_PLAN_INVALID)
                injected += 1
        self.assertEqual(injected, len(call_names))


class DeclaredKeysAlignmentTests(unittest.TestCase):
    def test_route_limit_keys_match_base_declaration(self):
        agy_fields = INPUT_SCHEMA["developer_routes"].fields["routes"].fields["agy"].fields
        declared_limits = set(agy_fields) & set(ROUTE_LIMIT_KEYS)
        self.assertEqual(declared_limits, set(ROUTE_LIMIT_KEYS))

    def test_gw_agent_profile_keys_match_what_modules_read(self):
        declared = set(
            INPUT_SCHEMA["developer_routes"]
            .fields["routes"]
            .fields["gw-agent"]
            .fields["profile"]
            .fields
        )
        read_keys = set()
        for rel in ("developer_routes/__init__.py", "developer_routes/gw_agent.py"):
            tree = ast.parse((_LLMTOOL_DIR / rel).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Subscript)
                    and isinstance(node.value, ast.Name)
                    and node.value.id == "profile"
                    and isinstance(node.slice, ast.Constant)
                    and isinstance(node.slice.value, str)
                ):
                    read_keys.add(node.slice.value)
                elif (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "get"
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "profile"
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)
                ):
                    read_keys.add(node.args[0].value)
                elif (
                    isinstance(node, ast.Compare)
                    and len(node.ops) == 1
                    and isinstance(node.ops[0], (ast.In, ast.NotIn))
                    and isinstance(node.left, ast.Constant)
                    and isinstance(node.left.value, str)
                    and isinstance(node.comparators[0], ast.Name)
                    and node.comparators[0].id == "profile"
                ):
                    read_keys.add(node.left.value)
        self.assertEqual(declared, read_keys)


class InputBoundaryTableTests(UserConfigPlanBase):
    def _set_at(self, doc: dict, path: tuple[str, ...], value) -> None:
        cur = doc
        for part in path[:-1]:
            cur = cur[part]
        cur[path[-1]] = value

    def _del_at(self, doc: dict, path: tuple[str, ...]) -> None:
        cur = doc
        for part in path[:-1]:
            cur = cur[part]
        del cur[path[-1]]

    def _walk_schema_rows(self, fields: dict, prefix: tuple[str, ...] = ()):
        yield ("undeclared", prefix + ("__undeclared__",), 1)
        for key, spec in fields.items():
            path = prefix + (key,)
            if spec.required:
                yield ("missing_required", path, None)
            if type(None) not in spec.types:
                yield ("null", path, None)
            wrong = 123 if str in spec.types else "wrong-type"
            yield ("wrong_type", path, wrong)
            if int in spec.types:
                yield ("bool_for_int", path, True)
            if spec.fields is not None:
                yield from self._walk_schema_rows(spec.fields, path)

    def test_generated_table_refuses_all_invalid_rows_and_writes_nothing(self):
        self.make_private_config_dir()
        before = _snapshot(self.home)
        base = _sample_input_doc()

        for kind, path, value in self._walk_schema_rows(INPUT_SCHEMA):
            with self.subTest(kind=kind, path=".".join(path)):
                doc = copy.deepcopy(base)
                if kind == "missing_required":
                    self._del_at(doc, path)
                else:
                    self._set_at(doc, path, value)
                raw = json.dumps(doc).encode("utf-8")
                with self.assertRaises(UserConfigPlanError) as ctx:
                    build_user_config_plan(raw, env={}, home=str(self.home))
                self.assertEqual(ctx.exception.code, USER_CONFIG_PLAN_INVALID)
                self.assertEqual(_snapshot(self.home), before)

    def test_too_deep_too_large_and_not_json_refused(self):
        self.make_private_config_dir()
        before = _snapshot(self.home)

        nested: dict = {"a": 1}
        for _ in range(MAX_INPUT_DEPTH + 2):
            nested = {"n": nested}
        too_deep = json.dumps(nested).encode("utf-8")
        too_large = b" " * (MAX_INPUT_BYTES + 1)
        not_json = b"{not-json"

        for label, raw in (
            ("too_deep", too_deep),
            ("too_large", too_large),
            ("not_json", not_json),
        ):
            with self.subTest(case=label):
                with self.assertRaises(UserConfigPlanError) as ctx:
                    build_user_config_plan(raw, env={}, home=str(self.home))
                self.assertEqual(ctx.exception.code, USER_CONFIG_PLAN_INVALID)
                self.assertEqual(_snapshot(self.home), before)


if __name__ == "__main__":
    unittest.main()
