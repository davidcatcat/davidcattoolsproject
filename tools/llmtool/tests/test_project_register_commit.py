"""Tests for ``project_register_commit.commit_register_plan``.

Every test uses a temporary HOME and the synthetic repositories and fake
readers of the plan tests; no test needs Git, ``gh``, the network or a
prompt.  Failures and interruptions are injected by patching the commit
module's own imports or the file-system call of the shared writer for the
duration of one call.  All fixture values are synthetic.
"""

import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import unittest
from unittest import mock

from llmtool import project_atomic_write, project_files_read
from llmtool import project_register_commit
from llmtool.project_register_commit import (
    DURABILITY_CONFIRMED,
    DURABILITY_UNKNOWN,
    RegisterCommit,
    RegisterCommitError,
    commit_register_plan,
)
from llmtool.project_register_plan import build_register_plan
from llmtool.project_registry_lock import acquire_registry_lock

from test_project_register_plan import (
    ALL_PASS,
    REPOSITORY_ID,
    SLUG,
    RegisterPlanBase,
    _fake_ref_format,
    _no_legacy_file,
    _snapshot,
    _unexpected_legacy_verify,
)


class Interrupted(BaseException):
    """Stands for a process interruption; no handler in the code catches it."""


class CommitBase(RegisterPlanBase):
    def setUp(self):
        super().setUp()
        self.root = self.make_root()
        # The lock file is part of the starting state, so a refusal that
        # took the lock leaves the tree byte-identical.
        acquire_registry_lock(self.root).release()
        self.write_config()

    @property
    def registry_path(self):
        return self.root / "registry.json"

    @property
    def key_directory(self):
        return self.root / "projects" / "demo"

    def seams(self, **overrides):
        seams = {
            "readers": self.readers(),
            "check_ref_format": _fake_ref_format,
            "load_legacy": _no_legacy_file,
            "verify_legacy_repository": _unexpected_legacy_verify,
            "permission_probes": ALL_PASS,
        }
        seams.update(overrides)
        return seams

    def build(self, key="demo", **overrides):
        return build_register_plan(key, str(self.config_path),
                                   home=str(self.home),
                                   **self.seams(**overrides))

    def commit(self, plan, digest=None, **overrides):
        timeout = overrides.pop("lock_timeout", 1.0)
        return commit_register_plan(
            plan, plan.plan_digest if digest is None else digest,
            str(self.config_path), home=str(self.home), lock_timeout=timeout,
            **self.seams(**overrides))

    def assert_refused(self, code, plan, digest=None, **overrides):
        with self.assertRaises(RegisterCommitError) as caught:
            self.commit(plan, digest, **overrides)
        self.assertEqual(caught.exception.code, code)
        # Code only: no path, value or probe name travels with a refusal.
        self.assertEqual(caught.exception.args, (code,))
        self.assertEqual(str(caught.exception), code)
        self.assertIsNone(getattr(caught.exception, "probe", None))
        return caught.exception

    def registry_bytes(self):
        try:
            return self.registry_path.read_bytes()
        except FileNotFoundError:
            return None

    def trust_line(self, plan):
        return next(line for line in plan.text.splitlines()
                    if line.startswith("trust_file="))[len("trust_file="):]


class SuccessfulCommitTests(CommitBase):
    def test_first_registration_commits_and_reports_confirmed(self):
        plan = self.build()
        outside_before = {
            name: value for name, value in _snapshot(self.home).items()
            if not name.startswith(".config")}

        result = self.commit(plan)

        self.assertIsInstance(result, RegisterCommit)
        self.assertEqual(result.durability, DURABILITY_CONFIRMED)
        self.assertEqual(result.project_id, "demo")
        # The trust file holds exactly the planned content.
        trust_path = self.key_directory / "trust.json"
        raw = trust_path.read_bytes()
        self.assertEqual(raw.decode("ascii"), self.trust_line(plan))
        self.assertEqual(json.loads(raw), plan.document)
        self.assertEqual(result.trust_sha256, hashlib.sha256(raw).hexdigest())
        # The registry names the project with the digest of that file.
        registry = project_files_read.read_registry(str(self.home))
        self.assertEqual(registry.document, {
            "schema_version": 1,
            "projects": {"demo": {"trust_sha256": result.trust_sha256}},
            "legacy_migration": None,
        })
        self.assertEqual(registry.sha256, result.registry_sha256)
        # Owner-only directories and files.
        for path in (self.root / "projects", self.key_directory):
            self.assertEqual(stat.S_IMODE(path.lstat().st_mode), 0o700)
        for path in (trust_path, self.registry_path):
            self.assertEqual(stat.S_IMODE(path.lstat().st_mode), 0o600)
        # No temporary file remains.
        self.assertEqual(sorted(p.name for p in self.root.iterdir()),
                         ["projects", "registry.json", "registry.lock"])
        self.assertEqual(sorted(p.name for p in self.key_directory.iterdir()),
                         ["trust.json"])
        # Nothing outside the llmtool configuration directory changed.
        outside_after = {
            name: value for name, value in _snapshot(self.home).items()
            if not name.startswith(".config")}
        self.assertEqual(outside_after, outside_before)

    def test_a_plan_built_again_reports_the_key_as_taken(self):
        self.commit(self.build())
        with self.assertRaises(Exception) as caught:
            self.build()
        self.assertEqual(caught.exception.code, "PROJECT_KEY_COLLISION")
        # Another key for the same repository now meets the registered,
        # valid trust file of the committed project.
        with self.assertRaises(Exception) as caught:
            self.build(key="second")
        self.assertEqual(caught.exception.code, "PROJECT_IDENTITY_COLLISION")

    def test_an_existing_registry_keeps_its_projects_and_order(self):
        self.register_project("other", 99, "example/other", self.other_base())
        other = json.loads(self.registry_bytes())["projects"]["other"]

        result = self.commit(self.build())

        self.assertEqual(result.durability, DURABILITY_CONFIRMED)
        document = json.loads(self.registry_bytes())
        self.assertEqual(list(document["projects"]), ["other", "demo"])
        self.assertEqual(document["projects"]["other"], other)
        self.assertEqual(document["projects"]["demo"],
                         {"trust_sha256": result.trust_sha256})

    def test_the_commit_repeats_the_checks_under_the_lock(self):
        plan = self.build()
        self.calls.clear()
        held = []
        real_build = project_register_commit.build_register_plan

        def observing_build(*args, **kwargs):
            # A second writer cannot take the lock while the checks run.
            with self.assertRaises(Exception) as caught:
                acquire_registry_lock(self.root, timeout=0)
            held.append(caught.exception.code)
            return real_build(*args, **kwargs)

        with mock.patch.object(project_register_commit, "build_register_plan",
                               side_effect=observing_build):
            self.commit(plan)
        self.assertEqual(held, ["PROJECT_REGISTRY_LOCKED"])
        self.assertIn(("user",), self.calls)
        self.assertIn(("origin",), self.calls)
        # The lock is released after the commit.
        acquire_registry_lock(self.root, timeout=0).release()


class RefusalTests(CommitBase):
    def test_a_digest_other_than_the_confirmed_one_is_refused(self):
        plan = self.build()
        self.calls.clear()
        before = _snapshot(self.home)
        for digest in ("0" * 64, plan.plan_digest.upper(), "", None):
            with self.subTest(digest=digest):
                with self.assertRaises(RegisterCommitError) as caught:
                    commit_register_plan(
                        plan, digest, str(self.config_path),
                        home=str(self.home), **self.seams())
                self.assertEqual(caught.exception.args,
                                 ("PROJECT_INPUT_REQUIRED",))
        self.assertEqual(self.calls, [])
        self.assertEqual(_snapshot(self.home), before)

    def test_something_other_than_a_plan_is_refused(self):
        plan = self.build()
        before = _snapshot(self.home)
        self.assert_refused("PROJECT_INPUT_REQUIRED",
                            {"plan_digest": plan.plan_digest},
                            digest=plan.plan_digest)
        self.assertEqual(_snapshot(self.home), before)

    def test_a_held_writer_lock_is_refused(self):
        self.register_project("other", 99, "example/other", self.other_base())
        plan = self.build()
        self.calls.clear()
        before = _snapshot(self.home)
        with acquire_registry_lock(self.root):
            self.assert_refused("PROJECT_REGISTRY_LOCKED", plan,
                                lock_timeout=0)
        self.assertEqual(self.calls, [])
        self.assertEqual(_snapshot(self.home), before)

    def test_a_registry_changed_between_plan_and_commit_is_refused(self):
        plan = self.build()
        # Another, unrelated project is registered after the plan.
        self.register_project("other", 99, "example/other", self.other_base())
        before = _snapshot(self.home)
        changed = self.registry_bytes()
        self.assert_refused("TRUST_CHANGED_DURING_RUN", plan)
        self.assertEqual(self.registry_bytes(), changed)
        self.assertEqual(_snapshot(self.home), before)

    def assert_no_longer_accepted(self, code, prepare=None, **overrides):
        plan = self.build()
        if prepare is not None:
            prepare()
        before = _snapshot(self.home)
        registry = self.registry_bytes()
        self.assert_refused(code, plan, **overrides)
        self.assertEqual(self.registry_bytes(), registry)
        self.assertEqual(_snapshot(self.home), before)

    def test_a_registered_repository_collision_is_refused(self):
        self.assert_no_longer_accepted(
            "PROJECT_IDENTITY_COLLISION",
            prepare=lambda: self.register_project(
                "other", REPOSITORY_ID, "example/other", self.other_base()))

    def test_a_key_taken_by_an_orphan_after_the_plan_is_refused(self):
        def orphan():
            self.write_registry({})
            projects = self.root / "projects"
            projects.mkdir()
            projects.chmod(0o700)
            (projects / "Demo").mkdir()
            (projects / "Demo").chmod(0o700)

        self.assert_no_longer_accepted("PROJECT_KEY_COLLISION", prepare=orphan)
        self.assertTrue((self.root / "projects" / "Demo").is_dir())

    def test_a_changed_repository_identity_is_refused(self):
        self.assert_no_longer_accepted(
            "TRUST_CHANGED_DURING_RUN",
            readers=self.readers(repository_ids={SLUG: REPOSITORY_ID + 1}))

    def test_a_failing_identity_query_is_refused_with_its_code(self):
        readers = self.readers()

        def failing(project):
            def reader(slug):
                raise RuntimeError("synthetic outage")
            return reader

        readers.make_repository_reader = failing
        self.assert_no_longer_accepted("PROJECT_IDENTITY_UNVERIFIED",
                                       readers=readers)

    def test_a_changed_legacy_separation_is_refused(self):
        legacy = self.legacy("example/legacy")
        legacy.canonical_root = str(self.repo)
        self.assert_no_longer_accepted(
            "PROJECT_LEGACY_MIGRATION_REQUIRED",
            readers=self.readers(repository_ids={
                SLUG: REPOSITORY_ID, "example/legacy": 11}),
            load_legacy=lambda home: legacy,
            verify_legacy_repository=lambda cfg: True)

    def test_a_permission_probe_is_never_called_and_changes_nothing(self):
        calls = []

        def refusing(project):
            calls.append(1)
            return "GITHUB_PERMISSIONS_UNVERIFIABLE"

        probes = {name: refusing for name in ALL_PASS}
        baseline = self.build()
        plan = self.build(permission_probes=probes)
        self.assertEqual(plan.plan_digest, baseline.plan_digest)
        self.assertEqual(plan.text, baseline.text)
        result = self.commit(plan, permission_probes=probes)
        self.assertEqual(result.durability, DURABILITY_CONFIRMED)
        self.assertEqual(calls, [])

    def test_a_config_changed_after_the_plan_is_refused(self):
        self.assert_no_longer_accepted(
            "TRUST_CHANGED_DURING_RUN",
            prepare=lambda: self.write_config(
                self.config(target_branch="release")))

    def test_a_missing_configuration_directory_is_refused_as_locked(self):
        plan = self.build()
        shutil.rmtree(self.root)
        before = _snapshot(self.home)
        self.assert_refused("PROJECT_REGISTRY_LOCKED", plan)
        self.assertEqual(_snapshot(self.home), before)


class LostRaceTests(CommitBase):
    def test_the_second_commit_for_the_same_key_is_refused(self):
        self.register_project("other", 99, "example/other", self.other_base())
        first = self.build()
        second = self.build()
        self.assertEqual(first.plan_digest, second.plan_digest)

        self.commit(first)
        after_first = _snapshot(self.home)

        self.assert_refused("PROJECT_KEY_COLLISION", second)
        self.assertEqual(_snapshot(self.home), after_first)

    def test_a_commit_waiting_for_the_lock_sees_the_winner(self):
        plan = self.build()
        winner = {}
        real_acquire = project_register_commit.acquire_registry_lock

        def acquire_after_winner(directory, **kwargs):
            # The winner commits first; this caller then takes the lock.
            # The winner's own call reaches this patched name too; the flag
            # lets it take the real lock.
            if not winner:
                winner["started"] = True
                winner["result"] = self.commit(self.build())
            return real_acquire(directory, **kwargs)

        with mock.patch.object(project_register_commit,
                               "acquire_registry_lock",
                               side_effect=acquire_after_winner):
            with self.assertRaises(RegisterCommitError) as caught:
                self.commit(plan)
        self.assertEqual(caught.exception.code, "PROJECT_KEY_COLLISION")
        self.assertEqual(winner["result"].durability, DURABILITY_CONFIRMED)


class InterruptionTests(CommitBase):
    """An interruption before the commit point leaves the registry unchanged."""

    def setUp(self):
        super().setUp()
        self.register_project("other", 99, "example/other", self.other_base())

    def interrupt(self, target, name, when):
        real = getattr(target, name)

        def wrapper(*args, **kwargs):
            if when(*args):
                raise Interrupted()
            return real(*args, **kwargs)

        return mock.patch.object(target, name, side_effect=wrapper)

    def run_interrupted(self, patcher):
        plan = self.build()
        registry = self.registry_bytes()
        with patcher:
            with self.assertRaises(Interrupted):
                self.commit(plan)
        self.assertEqual(self.registry_bytes(), registry)
        # The lock was released by the interrupted call.
        acquire_registry_lock(self.root, timeout=0).release()
        # Only the orphan may remain; no temporary file is left.
        self.assertEqual(sorted(p.name for p in self.root.iterdir()),
                         ["projects", "registry.json", "registry.lock"])
        return plan, registry

    def assert_orphan_kept_on_a_later_call(self, plan, registry):
        before = _snapshot(self.home)
        self.assert_refused("PROJECT_KEY_COLLISION", plan)
        self.assertEqual(_snapshot(self.home), before)
        self.assertEqual(self.registry_bytes(), registry)

    def test_interrupted_before_the_key_directory_is_created(self):
        plan, registry = self.run_interrupted(self.interrupt(
            project_register_commit, "create_project_directory",
            lambda path: Path(path).name == "demo"))
        self.assertFalse(self.key_directory.exists())
        # Nothing was left behind, so the same confirmed plan commits.
        self.assertEqual(self.commit(plan).durability, DURABILITY_CONFIRMED)

    def test_interrupted_before_the_trust_file_is_written(self):
        plan, registry = self.run_interrupted(self.interrupt(
            project_register_commit, "write_project_file",
            lambda path, raw: Path(path).name == "trust.json"))
        self.assertEqual(list(self.key_directory.iterdir()), [])
        self.assert_orphan_kept_on_a_later_call(plan, registry)
        self.assertTrue(self.key_directory.is_dir())

    def test_interrupted_at_the_registry_replacement(self):
        plan, registry = self.run_interrupted(self.interrupt(
            project_atomic_write.os, "replace",
            lambda source, destination: Path(destination).name ==
            "registry.json"))
        trust = (self.key_directory / "trust.json").read_bytes()
        self.assertEqual(trust.decode("ascii"), self.trust_line(plan))
        self.assert_orphan_kept_on_a_later_call(plan, registry)
        self.assertEqual((self.key_directory / "trust.json").read_bytes(),
                         trust)


class ThreeResultsTests(CommitBase):
    """Each of the three registration results, told apart by the caller."""

    def setUp(self):
        super().setUp()
        self.register_project("other", 99, "example/other", self.other_base())

    def test_result_1_refused_before_the_replacement(self):
        plan = self.build()
        registry = self.registry_bytes()

        def fail_registry_replace(source, destination):
            if Path(destination).name == "registry.json":
                raise OSError("synthetic replace failure")
            return real_replace(source, destination)

        real_replace = os.replace
        with mock.patch.object(project_atomic_write.os, "replace",
                               side_effect=fail_registry_replace):
            self.assert_refused("PROJECT_WRITE_FAILED", plan)
        self.assertEqual(self.registry_bytes(), registry)
        # At most the orphan remains, with no temporary file.
        self.assertTrue(self.key_directory.is_dir())
        self.assertEqual(sorted(p.name for p in self.root.iterdir()),
                         ["projects", "registry.json", "registry.lock"])

    def test_result_1_a_failed_trust_write_is_refused(self):
        plan = self.build()
        registry = self.registry_bytes()

        def fail_trust(path, raw):
            raise project_atomic_write.ProjectWriteError(
                "PROJECT_WRITE_FAILED")

        with mock.patch.object(project_register_commit, "write_project_file",
                               side_effect=fail_trust):
            self.assert_refused("PROJECT_WRITE_FAILED", plan)
        self.assertEqual(self.registry_bytes(), registry)

    def test_result_2_registered_with_the_sync_done(self):
        result = self.commit(self.build())
        self.assertIsInstance(result, RegisterCommit)
        self.assertEqual(result.durability, DURABILITY_CONFIRMED)
        self.assertIn("demo", json.loads(self.registry_bytes())["projects"])

    def test_result_3_registered_with_durability_unknown(self):
        plan = self.build()
        identity = (self.root.lstat().st_dev, self.root.lstat().st_ino)
        replaced = []
        real_replace = os.replace
        real_fsync = os.fsync

        def record_replace(source, destination):
            result = real_replace(source, destination)
            if Path(destination).name == "registry.json":
                replaced.append(True)
            return result

        def fail_sync_after_replacement(descriptor):
            info = os.fstat(descriptor)
            if (replaced and stat.S_ISDIR(info.st_mode) and
                    (info.st_dev, info.st_ino) == identity):
                raise OSError("synthetic directory sync failure")
            return real_fsync(descriptor)

        with mock.patch.object(project_atomic_write.os, "replace",
                               side_effect=record_replace), \
             mock.patch.object(project_atomic_write.os, "fsync",
                               side_effect=fail_sync_after_replacement):
            result = self.commit(plan)

        self.assertEqual(replaced, [True])
        # A result, not a refusal; the registry was really replaced.
        self.assertIsInstance(result, RegisterCommit)
        self.assertEqual(result.durability, DURABILITY_UNKNOWN)
        registry = project_files_read.read_registry(str(self.home))
        self.assertEqual(registry.sha256, result.registry_sha256)
        self.assertEqual(registry.document["projects"]["demo"],
                         {"trust_sha256": result.trust_sha256})
        # Nothing rolled back or deleted, and no temporary file remains.
        self.assertEqual(
            (self.key_directory / "trust.json").read_bytes().decode("ascii"),
            self.trust_line(plan))
        self.assertEqual(sorted(p.name for p in self.root.iterdir()),
                         ["projects", "registry.json", "registry.lock"])
        # Nothing is replayed: a second call is refused and changes nothing.
        before = _snapshot(self.home)
        self.assert_refused("PROJECT_KEY_COLLISION", plan)
        self.assertEqual(_snapshot(self.home), before)


if __name__ == "__main__":
    unittest.main()
