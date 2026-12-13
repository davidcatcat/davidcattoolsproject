"""Explicit project trust and command boundaries in one shared Task store."""

import contextlib
import hashlib
import io
import json
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

from llmtool import task_submission_cli as cli, trust
from llmtool.errors import LLMToolError
from llmtool.task_store import PROJECT_BINDING_FIELDS, TaskStore
from test_trust import TrustFixture, load_trust


class SelectionTests(TrustFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ))
        os.environ.pop(trust.PROJECT_ENV, None)
        self.enterContext(mock.patch.object(
            trust.pwd, "getpwuid", return_value=SimpleNamespace(pw_dir=str(self.home))))
        if self.allow_root:
            self.enterContext(mock.patch.object(
                trust, "load_trust", wraps=lambda: load_trust(_allow_root=True)))
        self._write()
        self.store = TaskStore(self.home / "state")
        self.projects = {}
        self.register("alpha")

    def register(self, key, **changes):
        root = self.home / key
        root.mkdir(mode=0o700, exist_ok=True)
        document = dict(
            self.data, project_id=key, canonical_root=str(root),
            repository={"slug": "example/" + key,
                        "allowed_origins": ["https://github.com/example/" + key + ".git"]},
            repository_identity={"host": "github.com", "repository_id": 12},
            root_identity={k: {"device": 1, "inode": 2}
                           for k in ("canonical_root", "git_dir")},
            target_branch="main", github_identity={"login": "example", "user_id": 3},
            permissions={k: False for k in ("worktree_write", "branch_push",
                                            "pull_request_write", "issue_write", "merge")},
            checks=[], ci_trust=None)
        document.update(changes)
        folder = self.trust_dir / "projects" / key
        folder.parent.mkdir(mode=0o700, exist_ok=True)
        folder.mkdir(mode=0o700, exist_ok=True)
        path = folder / "trust.json"
        raw = json.dumps(document).encode()
        path.write_bytes(raw)
        path.chmod(0o600)
        self.projects[key] = {"trust_sha256": hashlib.sha256(raw).hexdigest()}
        registry = self.trust_dir / "registry.json"
        registry.write_text(json.dumps(dict(schema_version=1, projects=self.projects,
                                            legacy_migration=None)), encoding="utf-8")
        registry.chmod(0o600)
        return document

    def create(self, *, continues=None):
        response = dict(schema_version=1, summary="Ready.", developer_assignment=dict(
            route="opencode", risk="LOW", goal="Do task.", acceptance=["A test passes."]))
        envelope = dict(request="Do task.", response=json.dumps(response))
        return cli.run_task_record_pm(SimpleNamespace(continues=continues), store=self.store,
                                      input_stream=io.StringIO(json.dumps(envelope)),
                                      return_record=True)

    def show(self, record):
        return cli.run_task_show(SimpleNamespace(task_id=record["task_id"]),
                                 store=self.store, stdout=io.StringIO())

    def test_explicit_selection_and_legacy_cache_are_separate(self):
        document = self.register("alpha")
        root = self.home / "alpha"
        (root / "trust.json").write_text(json.dumps(document), encoding="utf-8")
        with contextlib.chdir(root):
            self.assertEqual(trust.load_trust().repository["slug"], "example/project")
            os.environ[trust.PROJECT_ENV] = "alpha"
            selected = trust.load_trust()
            self.assertEqual(selected.canonical_root, str(root))
            self.assertEqual(selected.repository["slug"], "example/alpha")
            self.assertIsNone(selected.ci_trust)
            self.assertEqual(selected.checks, ())
            self.assertEqual(selected.sha256, self.projects["alpha"]["trust_sha256"])
            self.assertEqual(selected.binding_sha256, trust._binding(document))
            del os.environ[trust.PROJECT_ENV]
            self.assertEqual(trust.load_trust().canonical_root, str(self.canonical))

    def test_refusals_precede_creation(self):
        def refused(code):
            with self.assertRaises(LLMToolError) as caught:
                self.create()
            self.assertEqual(caught.exception.task_store_error_code, code)
            self.assertFalse(self.store.root.exists())

        os.environ[trust.PROJECT_ENV] = "missing"
        refused("PROJECT_NOT_REGISTERED")
        os.environ[trust.PROJECT_ENV] = "alpha"
        path = self.trust_dir / "projects" / "alpha" / "trust.json"
        path.write_bytes(path.read_bytes() + b" ")
        refused("PROJECT_TRUST_DIGEST_MISMATCH")
        self.register("alpha", project_id="beta")
        refused("PROJECT_CONTEXT_MISMATCH")
        self.register("alpha", target_branch="")
        refused("TRUST_SCHEMA_INVALID")

    def test_commands_share_storage_and_require_agreement(self):
        legacy = self.create()
        self.assertFalse(PROJECT_BINDING_FIELDS.intersection(legacy))
        self.register("beta")
        os.environ[trust.PROJECT_ENV] = "alpha"
        bound = self.create()
        selected = trust.load_trust()
        self.assertEqual(bound["project_id"], "alpha")
        self.assertEqual(bound["trust_sha256"], selected.sha256)
        self.assertEqual(bound["trust_binding_sha256"], selected.binding_sha256)
        self.assertEqual(self.show(bound), 0)
        self.assertEqual(self.store.task_ids(), [bound["task_id"]])
        for key, record in (("alpha", legacy), ("beta", bound), (None, bound)):
            with self.subTest(key=key):
                if key is None:
                    del os.environ[trust.PROJECT_ENV]
                else:
                    os.environ[trust.PROJECT_ENV] = key
                with self.assertRaises(LLMToolError) as caught:
                    self.show(record)
                self.assertEqual(caught.exception.task_store_error_code,
                                 "PROJECT_CONTEXT_MISMATCH")
        self.assertEqual(self.show(legacy), 0)

    def test_explicit_task_targets_are_checked_before_filtered_scans(self):
        task_id = self.create()["task_id"]
        os.environ[trust.PROJECT_ENV] = "alpha"
        before = set(self.store.root.iterdir())
        for command in (
                lambda: self.create(continues=task_id),
                lambda: cli.run_task_worktree_second_look(
                    SimpleNamespace(task_id=task_id), store=self.store, stdout=io.StringIO()),
                lambda: cli.run_task_ack(
                    SimpleNamespace(task=task_id), store=self.store, stdout=io.StringIO())):
            with self.subTest(command=command), self.assertRaises(LLMToolError) as caught:
                command()
            self.assertEqual(caught.exception.task_store_error_code, "PROJECT_CONTEXT_MISMATCH")
            self.assertEqual(set(self.store.root.iterdir()), before)

    def test_child_inherits_explicit_selection(self):
        os.environ[trust.PROJECT_ENV] = "alpha"
        child = [sys.executable, "-c",
                 "import os, sys; sys.exit(os.environ.get('LLMTOOL_PROJECT') != 'alpha')"]
        self.assertEqual(cli._launch_drive_process(child, cli._drive_restart_environment([])), 0)
