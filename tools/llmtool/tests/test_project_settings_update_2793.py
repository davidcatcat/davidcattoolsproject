"""Tests for ``project_settings_update`` (#2793).

Every test passes a temporary home explicitly; the process environment is not
changed.  Cuts and write failures are injected for the duration of one call.
All fixture values are synthetic.
"""

import hashlib
import json
import os
from pathlib import Path
import unittest
from unittest import mock

from llmtool import project_atomic_write, project_settings_update as update
from llmtool.project_active_selection import load_selected
from llmtool.project_registry_lock import acquire_registry_lock
from llmtool.trust import TrustError
from test_trust import TrustFixture

CHECKS = [{"name": "unit", "mode": "local", "command": ["make", "test"]}]
CHANGES = {"checks": CHECKS, "data_class": "PUBLIC",
           "allowed_providers": ["claude", "codex"],
           "security_files": ["src/sign_in.py", ".github/workflows/"]}


class Interrupted(BaseException):
    """Stands for a process cut; no handler in the code catches it."""


class SettingsUpdateTests(TrustFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.registry_path = self.trust_dir / "registry.json"
        self.config_path = self.home / "update.json"
        self.projects = {}
        (self.trust_dir / "projects").mkdir(mode=0o700)
        for key in ("alpha", "beta"):
            self.register(key)
        self.write(self.registry_path, {
            "schema_version": 1, "projects": self.projects,
            "legacy_migration": {"project_id": "beta",
                                 "legacy_trust_sha256": "a" * 64}})
        self.folder = self.trust_dir / "projects" / "alpha"
        self.settings = self.folder / "trust.json"
        self.kept = self.folder / update.SETTINGS_COPY_NAME
        # The lock file is part of the starting state, so a refusal that
        # took the lock leaves the tree byte-identical.
        acquire_registry_lock(self.trust_dir).release()

    def write(self, path, value):
        raw = json.dumps(value).encode()
        path.write_bytes(raw)
        path.chmod(0o600)
        return raw

    def register(self, key):
        root = self.home / key
        root.mkdir(mode=0o700)
        folder = self.trust_dir / "projects" / key
        folder.mkdir(mode=0o700)
        raw = self.write(folder / "trust.json", dict(
            self.data, project_id=key, canonical_root=str(root),
            repository={"slug": "example/" + key, "allowed_origins": [
                "https://github.com/example/" + key + ".git"]},
            repository_identity={"host": "github.com", "repository_id": 12},
            root_identity={name: {"device": 1, "inode": 2}
                           for name in ("canonical_root", "git_dir")},
            target_branch="main",
            github_identity={"login": "example", "user_id": 3},
            permissions={name: False for name in (
                "worktree_write", "branch_push", "pull_request_write",
                "issue_write", "merge")},
            checks=[], ci_trust=None, data_class="INTERNAL",
            allowed_providers=["claude"]))
        self.projects[key] = {"trust_sha256": hashlib.sha256(raw).hexdigest()}

    def plan(self, changes=None):
        if changes is not None:
            self.write(self.config_path, changes)
        return update.build_settings_update_plan(
            "alpha", str(self.config_path), home=str(self.home))

    def commit(self, plan, digest=None, **options):
        return update.commit_settings_update_plan(
            plan, plan.plan_digest if digest is None else digest,
            str(self.config_path), home=str(self.home), **options)

    def select(self, key="alpha"):
        return load_selected(key, str(self.home), os.geteuid())

    def tree(self):
        return {str(path.relative_to(self.trust_dir)): path.read_bytes()
                for path in self.trust_dir.rglob("*") if path.is_file()}

    def assert_refused(self, code, call, *args, **kwargs):
        """The call is refused with only ``code`` and writes nothing."""
        before = self.tree()
        with self.assertRaises(update.SettingsUpdateError) as caught:
            call(*args, **kwargs)
        self.assertEqual(caught.exception.args, (code,))
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(self.tree(), before)

    def assert_project_refused(self):
        with self.assertRaises(TrustError) as caught:
            self.select()
        self.assertEqual(caught.exception.code,
                         "PROJECT_TRUST_DIGEST_MISMATCH")

    def fail_write(self, name, *, after, error):
        """Raise ``error`` at the write of ``name``, before or after it."""
        real = update.write_project_file

        def write(path, raw):
            if Path(path).name != name:
                return real(path, raw)
            if after:
                real(path, raw)
            raise error

        return mock.patch.object(update, "write_project_file",
                                 side_effect=write)

    def cut_after(self, name):
        return self.fail_write(name, after=True, error=Interrupted())

    def test_each_field_is_changed_and_the_project_is_selected_with_it(self):
        beta = (self.trust_dir / "projects" / "beta" / "trust.json")
        beta_raw = beta.read_bytes()
        for name in update.UPDATE_FIELDS:
            with self.subTest(field=name):
                old_raw = self.settings.read_bytes()
                old = json.loads(old_raw)
                old_registry = json.loads(self.registry_path.read_bytes())
                before = self.tree()
                plan = self.plan({name: CHANGES[name]})
                self.assertEqual(self.tree(), before)
                for label, fields in (("before", old), ("after", CHANGES)):
                    shown = json.dumps(
                        fields[name], sort_keys=True, separators=(",", ":")
                    ) if name in fields else "(not set)"
                    self.assertIn("%s %s=%s" % (name, label, shown),
                                  plan.text.splitlines())
                for other in set(update.UPDATE_FIELDS) - {name}:
                    self.assertNotIn(other + " before=", plan.text)
                self.assertIn("consent for external writes", plan.text)
                self.assertIn("lapses", plan.text)

                result = self.commit(plan)

                self.assertEqual(result.durability,
                                 update.DURABILITY_CONFIRMED)
                self.assertEqual(json.loads(self.settings.read_bytes()),
                                 {**old, name: CHANGES[name]})
                self.assertEqual(self.kept.read_bytes(), old_raw)
                registry = json.loads(self.registry_path.read_bytes())
                old_registry["projects"]["alpha"] = {
                    "trust_sha256": result.trust_sha256}
                self.assertEqual(registry, old_registry)
                self.assertEqual(self.select().sha256, result.trust_sha256)
        selected = self.select()
        self.assertEqual(selected.checks[0]["command"], ("make", "test"))
        self.assertEqual(selected.data_class, "PUBLIC")
        self.assertEqual(selected.allowed_providers, ("claude", "codex"))
        self.assertEqual(selected.security_files,
                         ("src/sign_in.py", ".github/workflows/"))
        self.assertEqual(beta.read_bytes(), beta_raw)
        self.assertEqual(sorted(p.name for p in beta.parent.iterdir()),
                         ["trust.json"])
        self.assertEqual(self.select("beta").data_class, "INTERNAL")

    def test_a_check_gets_its_containment_fields(self):
        checks = [dict(CHECKS[0], tool_folders=["/opt/example"], internet=False)]
        self.commit(self.plan({"checks": checks}))
        self.assertEqual(json.loads(self.settings.read_bytes())["checks"], checks)
        selected, = self.select().checks
        self.assertEqual((selected["tool_folders"], selected["internet"]),
                         (("/opt/example",), False))

    def test_plan_refusals(self):
        for code, changes in (
                ("PLAN_CONFIG_INVALID", {**CHANGES, "target_branch": "dev"}),
                ("PLAN_CONFIG_INVALID", {"permissions": {}}),
                ("PROJECT_SETTINGS_UNCHANGED", {}),
                ("PROJECT_SETTINGS_UNCHANGED", {"data_class": "INTERNAL",
                                                "checks": []}),
                ("TRUST_SCHEMA_INVALID", {"data_class": "OTHER"}),
                ("PROJECT_CHECK_TARGET_MISSING",
                 {"checks": [{"name": "unit", "mode": "local"}]}),
                ("PROJECT_CHECK_TOOL_FOLDERS_INVALID",
                 {"checks": [dict(CHECKS[0], tool_folders=["tools"])]})):
            with self.subTest(changes=changes):
                self.assert_refused(code, self.plan, changes)

    def test_a_config_inside_the_project_repository_is_refused(self):
        self.config_path = self.home / "alpha" / "update.json"
        self.assert_refused("PLAN_CONFIG_INVALID", self.plan, CHANGES)

    def test_commit_refusals(self):
        plan = self.plan(CHANGES)
        self.assert_refused("PROJECT_INPUT_REQUIRED", self.commit, plan,
                            "0" * 64)
        with acquire_registry_lock(self.trust_dir):
            self.assert_refused("PROJECT_REGISTRY_LOCKED", self.commit, plan,
                                lock_timeout=0)
        self.write(self.config_path, {"data_class": "RESTRICTED"})
        self.assert_refused("TRUST_CHANGED_DURING_RUN", self.commit, plan)

    def test_a_state_changed_before_the_lock_is_held_is_refused(self):
        plan = self.plan(CHANGES)
        real = update.acquire_registry_lock
        changed = json.loads(self.registry_path.read_bytes())
        changed["projects"]["beta"]["trust_sha256"] = "b" * 64
        expected = self.tree()

        def acquire(*args, **kwargs):
            # Another writer finishes while this commit waits for the lock.
            expected["registry.json"] = self.write(self.registry_path, changed)
            return real(*args, **kwargs)

        with mock.patch.object(update, "acquire_registry_lock", acquire), \
                self.assertRaises(update.SettingsUpdateError) as caught:
            self.commit(plan)
        self.assertEqual(caught.exception.args, ("TRUST_CHANGED_DURING_RUN",))
        self.assertEqual(self.tree(), expected)

    def test_a_settings_file_edited_by_hand_is_never_adopted(self):
        plan = self.plan(CHANGES)
        edited = {**json.loads(self.settings.read_bytes()),
                  "data_class": "PUBLIC"}
        self.write(self.settings, edited)
        self.assert_refused("PROJECT_TRUST_DIGEST_MISMATCH", self.plan)
        self.assert_refused("PROJECT_TRUST_DIGEST_MISMATCH", self.commit,
                            plan)
        # Nor with a kept copy that is older than the registered settings.
        self.write(self.kept, {**edited, "data_class": "RESTRICTED"})
        self.assert_refused("PROJECT_TRUST_DIGEST_MISMATCH", self.plan)

    def test_a_cut_after_the_copy_leaves_the_project_as_it_was(self):
        old = self.settings.read_bytes()
        plan = self.plan(CHANGES)
        with self.cut_after(update.SETTINGS_COPY_NAME), \
                self.assertRaises(Interrupted):
            self.commit(plan)
        self.assertEqual(self.kept.read_bytes(), old)
        self.assertEqual(self.select().data_class, "INTERNAL")
        self.commit(self.plan())
        self.assertEqual(self.select().data_class, "PUBLIC")

    def test_a_cut_after_the_settings_is_completed_by_the_same_update(self):
        old = self.settings.read_bytes()
        plan = self.plan(CHANGES)
        # The second round cuts the completing update at the same place.
        for _ in range(2):
            with self.cut_after("trust.json"), \
                    self.assertRaises(Interrupted):
                self.commit(plan)
            self.assert_project_refused()
            self.assertEqual(self.kept.read_bytes(), old)
            plan = self.plan()
            self.assertIn("base=projects/alpha/" + update.SETTINGS_COPY_NAME,
                          plan.text)
            self.assertIn('data_class before="INTERNAL"', plan.text)
        result = self.commit(plan)
        self.assertEqual(self.select().sha256, result.trust_sha256)
        self.assertEqual(self.select().data_class, "PUBLIC")
        self.assertEqual(self.kept.read_bytes(), old)

    def test_a_cut_after_the_registry_leaves_a_complete_update(self):
        plan = self.plan(CHANGES)
        with self.cut_after("registry.json"), self.assertRaises(Interrupted):
            self.commit(plan)
        self.assertEqual(self.select().data_class, "PUBLIC")
        self.assert_refused("PROJECT_SETTINGS_UNCHANGED", self.plan)

    def test_a_failed_write_reports_whether_the_update_is_incomplete(self):
        plan = self.plan(CHANGES)
        registry = self.registry_path.read_bytes()

        def failing(name, replaced):
            return self.fail_write(
                name, after=replaced,
                error=project_atomic_write.ProjectWriteError(
                    "PROJECT_WRITE_FAILED", replaced=replaced))

        for name in (update.SETTINGS_COPY_NAME, "trust.json"):
            with self.subTest(name=name), failing(name, False), \
                    self.assertRaises(update.SettingsUpdateError) as caught:
                self.commit(plan)
            self.assertEqual(caught.exception.code, "PROJECT_WRITE_FAILED")
            self.assertEqual(self.select().data_class, "INTERNAL")
        # An unconfirmed sync of the settings never reaches the registry.
        for name, replaced in (("trust.json", True), ("registry.json", False)):
            with self.subTest(name=name), failing(name, replaced), \
                    self.assertRaises(update.SettingsUpdateError) as caught:
                self.commit(plan)
            self.assertEqual(caught.exception.code,
                             update.PROJECT_SETTINGS_UPDATE_INCOMPLETE)
            self.assertEqual(self.registry_path.read_bytes(), registry)
            self.assert_project_refused()
            plan = self.plan()
        # The registry replaced without a confirmed sync is a result.
        with failing("registry.json", True):
            result = self.commit(plan)
        self.assertEqual(result.durability, update.DURABILITY_UNKNOWN)
        self.assertEqual(self.select().sha256, result.trust_sha256)


if __name__ == "__main__":
    unittest.main()
