"""Tests for committing a confirmed project registration plan.

Every test uses a temporary HOME only.  Git, ``gh``, the legacy trust file and
the GitHub permission probes are the fakes of the plan tests, passed through
the keyword seams; interruptions are injected through the commit function's
own ``create_directory`` and ``write_file`` seams.  The lock-order tests wrap
the shared registry reader with a spy that calls the real reader and only
records whether the writer lock was held; no production check is disabled.
All fixture values are synthetic.
"""

import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import threading
import unittest
from unittest import mock

import test_project_register_plan as fixture
from llmtool import (
    project_atomic_write,
    project_files_read,
    project_register_plan,
)
from llmtool.project_register_commit import (
    RegisterCommitError,
    commit_register_plan,
)
from llmtool.project_register_plan import build_register_plan
from llmtool.project_registry_lock import (
    RegistryLockError,
    acquire_registry_lock,
)

_SAME = object()
_ROOT = ".config/llmtool"


class _Interrupted(Exception):
    """Stands in for a crash or signal at one write step."""


def _planned_trust_bytes(plan):
    line = next(item for item in plan.text.splitlines()
                if item.startswith("trust_file="))
    return line[len("trust_file="):].encode("ascii")


class CommitBase(fixture.RegisterPlanBase):
    def setUp(self):
        super().setUp()
        self.root = self.make_root()
        self.write_config()

    def seams(self, **overrides):
        values = {
            "readers": self.readers(),
            "check_ref_format": fixture._fake_ref_format,
            "load_legacy": fixture._no_legacy_file,
            "verify_legacy_repository": fixture._unexpected_legacy_verify,
            "permission_probes": fixture.ALL_PASS,
        }
        values.update(overrides)
        return values

    def build(self, key="demo", **overrides):
        return build_register_plan(key, str(self.config_path),
                                   home=str(self.home),
                                   **self.seams(**overrides))

    def commit(self, plan, digest=_SAME, **overrides):
        digest = plan.plan_digest if digest is _SAME else digest
        return commit_register_plan(
            plan, digest, config_path=str(self.config_path),
            home=str(self.home), **self.seams(**overrides))

    def registry_bytes(self):
        path = self.root / "registry.json"
        return path.read_bytes() if path.exists() else None

    def prepare_lock(self):
        # The existing lock module creates the empty lock file on first use;
        # create it here so snapshots compare only the commit's own writes.
        acquire_registry_lock(str(self.root), timeout=0).release()

    def assert_lock_free(self):
        acquire_registry_lock(str(self.root), timeout=0).release()

    def lock_is_held(self, config_directory=None):
        """Return whether another holder has ``registry.lock`` right now.

        ``flock`` locks belong to the open file description, so a second
        non-blocking attempt in this process fails while the commit holds it.
        """
        directory = self.root if config_directory is None else config_directory
        try:
            acquire_registry_lock(str(directory), timeout=0).release()
        except RegistryLockError:
            return True
        return False

    def spy_registry_reads(self, config_directory=None):
        """Record, for each shared registry read, whether the lock was held.

        The spy calls the real reader with the real arguments and returns its
        result unchanged; it only observes the order of read and lock.
        """
        observed = []
        real = project_files_read.read_registry

        def spy(*args, **kwargs):
            observed.append(self.lock_is_held(config_directory))
            return real(*args, **kwargs)

        patcher = mock.patch.object(project_files_read, "read_registry", spy)
        patcher.start()
        self.addCleanup(patcher.stop)
        return observed

    def spy_rebuilt_plans(self):
        """Record each plan the commit rebuilds, once it has been returned.

        The spy calls the real ``build_register_plan`` with the real
        arguments and returns its result unchanged; a seam can use the list to
        act only on its invocations after the repeated plan.
        """
        built = []
        real = project_register_plan.build_register_plan

        def spy(*args, **kwargs):
            result = real(*args, **kwargs)
            built.append(result)
            return result

        patcher = mock.patch.object(project_register_plan,
                                    "build_register_plan", spy)
        patcher.start()
        self.addCleanup(patcher.stop)
        return built

    def assert_refused(self, code, call):
        error = self.assert_refused_code(call)
        self.assertEqual(error.code, code)
        return error

    def assert_refused_code(self, call):
        """Assert a sanitized refusal: a fixed code and nothing else."""
        with self.assertRaises(RegisterCommitError) as caught:
            call()
        error = caught.exception
        self.assertIsInstance(error.code, str)
        self.assertEqual(error.args, (error.code,))
        self.assertFalse(getattr(error, "probe", None))
        for text in (str(error), repr(error)):
            self.assertNotIn(str(self.home), text)
        self.assertIsNone(error.__cause__)
        return error

    def register_other(self):
        self.register_project("other", 99, "example/other", self.other_base())


class SuccessfulCommitTests(CommitBase):
    def test_a_commit_writes_the_trust_file_then_names_it_in_the_registry(self):
        plan = self.build()
        self.prepare_lock()
        before = fixture._snapshot(self.home)
        self.calls.clear()

        result = self.commit(plan)

        planned = _planned_trust_bytes(plan)
        digest = hashlib.sha256(planned).hexdigest()
        self.assertEqual(result.project_id, "demo")
        self.assertEqual(result.trust_sha256, digest)
        registry_raw = self.registry_bytes()
        self.assertEqual(result.registry_sha256,
                         hashlib.sha256(registry_raw).hexdigest())
        self.assertEqual(
            json.loads(registry_raw),
            {"schema_version": 1, "projects": {"demo": {"trust_sha256": digest}},
             "legacy_migration": None})

        # The shared readers accept what was written.
        read = project_files_read.read_registry(str(self.home))
        self.assertEqual(read.document["projects"],
                         {"demo": {"trust_sha256": digest}})
        trust_read = project_files_read.read_project_trust(
            str(self.home), "demo")
        self.assertEqual(trust_read.raw, planned)
        self.assertEqual(json.loads(trust_read.raw), plan.document)

        # Modes of design section 2.3.
        for relative, mode in (("projects", 0o700), ("projects/demo", 0o700),
                               ("projects/demo/trust.json", 0o600),
                               ("registry.json", 0o600)):
            info = os.lstat(self.root / relative)
            self.assertEqual(stat.S_IMODE(info.st_mode), mode, relative)

        # Writes only under the configuration directory; nothing else moved.
        after = fixture._snapshot(self.home)
        changed = {name for name in set(before) | set(after)
                   if before.get(name) != after.get(name)}
        self.assertEqual(changed, {
            _ROOT + "/registry.json",
            _ROOT + "/projects",
            _ROOT + "/projects/demo",
            _ROOT + "/projects/demo/trust.json",
        })
        self.assertFalse(any(".project." in name for name in after))

        # The repeated checks asked Git only read-only questions.
        git_calls = {call[1] for call in self.calls if call[0] == "git"}
        self.assertTrue(git_calls)
        self.assertLessEqual(git_calls, fixture.ALLOWED_GIT_QUERIES)
        self.assert_lock_free()

    def test_a_plan_built_again_reports_the_key_as_taken(self):
        plan = self.build()
        self.commit(plan)
        with self.assertRaises(Exception) as caught:
            self.build()
        self.assertEqual(caught.exception.code, "PROJECT_KEY_COLLISION")

    def test_a_commit_into_an_existing_registry_keeps_the_other_project(self):
        self.register_other()
        other_entry = json.loads(self.registry_bytes())["projects"]["other"]
        other_trust = (self.root / "projects/other/trust.json").read_bytes()
        plan = self.build()

        self.commit(plan)

        document = json.loads(self.registry_bytes())
        self.assertEqual(list(document["projects"]), ["other", "demo"])
        self.assertEqual(document["projects"]["other"], other_entry)
        self.assertIsNone(document["legacy_migration"])
        self.assertEqual(
            (self.root / "projects/other/trust.json").read_bytes(), other_trust)
        self.assertEqual(
            (self.root / "projects/demo/trust.json").read_bytes(),
            _planned_trust_bytes(plan))


class LockOrderTests(CommitBase):
    """Design 2.3: the writer holds the lock from reading the registry."""

    def check_every_read_under_the_lock(self):
        plan = self.build()
        self.prepare_lock()
        self.assertFalse(self.lock_is_held())
        reads = self.spy_registry_reads()

        self.commit(plan)

        # The first registry read, and every later one, saw the lock held.
        self.assertTrue(reads)
        self.assertTrue(reads[0])
        self.assertEqual(reads, [True] * len(reads))
        self.assert_lock_free()

    def test_with_an_existing_registry_the_first_read_holds_the_lock(self):
        self.register_other()
        self.check_every_read_under_the_lock()

    def test_for_a_first_registration_the_first_read_holds_the_lock(self):
        self.check_every_read_under_the_lock()

    def test_a_refused_commit_reads_the_registry_only_under_the_lock(self):
        self.register_other()
        plan = self.build()
        self.prepare_lock()
        reads = self.spy_registry_reads()

        self.assert_refused(
            "TRUST_CHANGED_DURING_RUN",
            lambda: self.commit(plan, readers=self.readers(
                repository_ids={fixture.SLUG: fixture.REPOSITORY_ID + 1})))

        self.assertTrue(reads)
        self.assertEqual(reads, [True] * len(reads))
        self.assert_lock_free()


class RefusalBeforeWriteTests(CommitBase):
    def setUp(self):
        super().setUp()
        self.register_other()
        self.prepare_lock()

    def assert_refused_unchanged(self, code, call, before=None):
        before = fixture._snapshot(self.home) if before is None else before
        error = self.assert_refused(code, call)
        self.assertEqual(fixture._snapshot(self.home), before)
        self.assertFalse((self.root / "projects/demo").exists())
        self.assert_lock_free()
        return error

    def test_a_digest_that_is_not_the_plans_is_refused_before_any_io(self):
        plan = self.build()
        self.calls.clear()
        for digest in ("0" * 64, plan.plan_digest.upper(), None, "",
                       plan.plan_digest + "\n", plan.plan_digest[:-1]):
            with self.subTest(digest=digest):
                self.assert_refused_unchanged(
                    "PROJECT_INPUT_REQUIRED",
                    lambda: self.commit(plan, digest))
        self.assertEqual(self.calls, [])

    def test_something_that_is_not_a_plan_is_refused(self):
        self.assert_refused_unchanged(
            "PROJECT_INPUT_REQUIRED",
            lambda: commit_register_plan(
                object(), "0" * 64, config_path=str(self.config_path),
                home=str(self.home)))

    def test_a_lock_held_by_another_writer_is_refused_before_any_check(self):
        plan = self.build()
        held = acquire_registry_lock(str(self.root), timeout=0)
        self.addCleanup(held.release)
        before = fixture._snapshot(self.home)
        self.calls.clear()
        self.assert_refused(
            "PROJECT_REGISTRY_LOCKED",
            lambda: self.commit(plan, lock_timeout=0))
        self.assertEqual(fixture._snapshot(self.home), before)
        self.assertEqual(self.calls, [])

    def test_a_missing_configuration_directory_is_refused_before_any_write(self):
        plan = self.build()
        shutil.rmtree(self.root)
        before = fixture._snapshot(self.home)
        reads = self.spy_registry_reads()
        self.calls.clear()
        # The directory walk before the lock cannot open ``llmtool``.
        self.assert_refused("TRUST_ANCESTOR_INVALID",
                            lambda: self.commit(plan))
        self.assertEqual(fixture._snapshot(self.home), before)
        self.assertEqual(self.calls, [])
        self.assertEqual(reads, [])

    def test_a_home_inside_a_repository_is_refused_before_the_lock(self):
        # A valid plan, but a home whose configuration directory lies below
        # a synthetic repository (``repo`` has a ``.git`` directory).
        plan = self.build()
        nested = self.repo / "nested-home"
        config_directory = nested / ".config" / "llmtool"
        config_directory.mkdir(parents=True)
        for path in (nested, nested / ".config"):
            path.chmod(0o755)
        config_directory.chmod(0o700)
        # A registry exists there, and the refusal must not come from reading
        # it: the walk refuses the directory without opening any file.
        registry = config_directory / "registry.json"
        registry.write_bytes(json.dumps(
            {"schema_version": 1, "projects": {},
             "legacy_migration": None}).encode("ascii"))
        registry.chmod(0o600)
        before = fixture._snapshot(nested)
        reads = self.spy_registry_reads(config_directory)
        self.calls.clear()

        error = self.assert_refused_code(lambda: commit_register_plan(
            plan, plan.plan_digest, config_path=str(self.config_path),
            home=str(nested), **self.seams()))

        self.assertTrue(error.code.startswith("TRUST_"), error.code)
        self.assertNotIn(str(nested), str(error))
        self.assertFalse((config_directory / "registry.lock").exists())
        self.assertEqual(fixture._snapshot(nested), before)
        self.assertEqual(self.calls, [])
        self.assertEqual(reads, [])

    def test_the_checks_are_repeated_and_their_own_code_is_kept(self):
        plan = self.build()
        cases = (
            ("PROJECT_GITHUB_IDENTITY_MISMATCH",
             {"readers": self.readers(
                 user={"login": "other-user", "user_id": 8})}),
            ("TRUST_REPOSITORY_INVALID",
             {"readers": self.readers(push=[])}),
            ("GITHUB_PERMISSIONS_UNVERIFIABLE", {"permission_probes": None}),
            ("TRUST_SCHEMA_INVALID",
             {"check_ref_format": lambda branch, project: False}),
        )
        for code, seams in cases:
            with self.subTest(code=code):
                self.assert_refused_unchanged(
                    code, lambda: self.commit(plan, **seams))

    def test_a_changed_repository_identity_is_refused(self):
        plan = self.build()
        self.assert_refused_unchanged(
            "TRUST_CHANGED_DURING_RUN",
            lambda: self.commit(plan, readers=self.readers(
                repository_ids={fixture.SLUG: fixture.REPOSITORY_ID + 1})))

    def test_a_changed_config_is_refused(self):
        plan = self.build()
        self.write_config(self.config(target_branch="release"))
        self.assert_refused_unchanged(
            "TRUST_CHANGED_DURING_RUN", lambda: self.commit(plan))

    def test_a_key_taken_since_the_plan_is_refused(self):
        plan = self.build()
        orphan = self.root / "projects" / "Demo"
        orphan.mkdir()
        orphan.chmod(0o700)
        before = fixture._snapshot(self.home)
        error = self.assert_refused(
            "PROJECT_KEY_COLLISION", lambda: self.commit(plan))
        self.assertEqual(error.code, "PROJECT_KEY_COLLISION")
        self.assertEqual(fixture._snapshot(self.home), before)

    def test_a_uniqueness_change_since_the_plan_is_refused(self):
        plan = self.build()
        self.register_project("another", fixture.REPOSITORY_ID,
                              "example/another", str(self.home / "another"))
        self.assert_refused_unchanged(
            "PROJECT_IDENTITY_COLLISION", lambda: self.commit(plan))

    def test_a_legacy_change_since_the_plan_is_refused(self):
        plan = self.build()
        legacy = self.legacy("Example/Synthetic")
        self.assert_refused_unchanged(
            "PROJECT_LEGACY_MIGRATION_REQUIRED",
            lambda: self.commit(
                plan,
                readers=self.readers(repository_ids={
                    fixture.SLUG: fixture.REPOSITORY_ID,
                    "Example/Synthetic": 11}),
                load_legacy=lambda home: legacy,
                verify_legacy_repository=lambda cfg: True))

        # A legacy file the checks accept is still a changed observation.
        separate = self.legacy("example/legacy")
        self.assert_refused_unchanged(
            "TRUST_CHANGED_DURING_RUN",
            lambda: self.commit(
                plan,
                readers=self.readers(repository_ids={
                    fixture.SLUG: fixture.REPOSITORY_ID,
                    "example/legacy": 11}),
                load_legacy=lambda home: separate,
                verify_legacy_repository=lambda cfg: True))


class RegistryChangedTests(CommitBase):
    def test_a_registry_changed_between_plan_and_commit_is_refused(self):
        self.register_other()
        plan = self.build()
        # Another registration committed in between; the checks still pass.
        self.register_project("another", 98, "example/another",
                              str(self.home / "another"))
        self.prepare_lock()
        changed = self.registry_bytes()
        before = fixture._snapshot(self.home)

        self.assert_refused("TRUST_CHANGED_DURING_RUN",
                            lambda: self.commit(plan))

        self.assertEqual(self.registry_bytes(), changed)
        self.assertEqual(fixture._snapshot(self.home), before)

    def test_a_registry_changed_during_a_later_plan_check_is_refused(self):
        # The repeated plan reads the registry in its step 3; a writer that
        # ignores the lock changes it while a later permission probe runs.
        # The repeated digest still equals the confirmed one, so only the
        # comparison with the first read under the lock can refuse it.
        self.register_other()
        plan = self.build()
        self.prepare_lock()
        changed = []

        def changing_probe(name):
            original = fixture.ALL_PASS[name]

            def probe(project):
                if not changed:
                    self.register_project("another", 98, "example/another",
                                          str(self.home / "another"))
                    changed.append(fixture._snapshot(self.home))
                return original(project)
            return probe

        probes = dict(fixture.ALL_PASS)
        last = list(probes)[-1]
        probes[last] = changing_probe(last)
        self.calls.clear()

        self.assert_refused(
            "TRUST_CHANGED_DURING_RUN",
            lambda: self.commit(plan, permission_probes=probes))

        self.assertEqual(len(changed), 1)
        # Nothing was written after the change: no project directory and the
        # registry is the one the other writer left.
        self.assertEqual(fixture._snapshot(self.home), changed[0])
        self.assertFalse((self.root / "projects/demo").exists())
        self.assertEqual(
            list(json.loads(self.registry_bytes())["projects"]), ["another"])
        self.assert_lock_free()

    def test_a_registry_changed_by_the_entry_listing_is_refused_unwritten(self):
        # The commit lists ``projects/`` after the repeated plan and after its
        # second registry read.  A listing that changes the registry on that
        # post-plan invocation must be refused before any file is written.
        self.register_other()
        plan = self.build()
        self.prepare_lock()
        built = self.spy_rebuilt_plans()
        changed = []

        def changing_listing(home):
            names = project_register_plan._list_project_entries(home)
            if built and not changed:
                self.register_project("another", 98, "example/another",
                                      str(self.home / "another"))
                changed.append(fixture._snapshot(self.home))
            return names

        self.assert_refused(
            "TRUST_CHANGED_DURING_RUN",
            lambda: self.commit(plan, list_project_entries=changing_listing))

        self.assertEqual(len(built), 1)
        self.assertEqual(len(changed), 1)
        self.assertEqual(fixture._snapshot(self.home), changed[0])
        self.assertFalse((self.root / "projects/demo").exists())
        self.assertNotIn("demo", json.loads(self.registry_bytes())["projects"])
        self.assert_lock_free()

    def test_a_registry_changed_before_the_commit_point_is_not_replaced(self):
        # A writer that ignores the lock replaces the registry after the
        # repeated checks; the commit point sees it and refuses.
        self.register_other()
        plan = self.build()
        registry = self.root / "registry.json"
        tampered = b'{"schema_version": 1, "projects": {}, ' \
                   b'"legacy_migration": null}'

        def write_then_tamper(path, raw):
            result = project_atomic_write.write_project_file(path, raw)
            if Path(path).name == "trust.json":
                registry.write_bytes(tampered)
            return result

        self.assert_refused(
            "TRUST_CHANGED_DURING_RUN",
            lambda: self.commit(plan, write_file=write_then_tamper))
        self.assertEqual(registry.read_bytes(), tampered)
        self.assert_lock_free()


class DocumentSnapshotTests(CommitBase):
    """The written trust file is the repeated, validated, confirmed content."""

    def test_a_document_changed_after_the_comparison_is_not_written(self):
        # The entry listing runs after the rebuilt plan was compared with the
        # confirmed one; on that invocation it alters both document dicts.
        self.register_other()
        plan = self.build()
        planned = _planned_trust_bytes(plan)
        self.prepare_lock()
        built = self.spy_rebuilt_plans()
        mutated = []

        def mutating_listing(home):
            names = project_register_plan._list_project_entries(home)
            if built and not mutated:
                for document in (plan.document, built[0].document):
                    document["target_branch"] = "synthetic-unconfirmed"
                    document["synthetic_extra"] = "unvalidated"
                mutated.append(True)
            return names

        result = self.commit(plan, list_project_entries=mutating_listing)

        self.assertEqual(mutated, [True])
        written = (self.root / "projects/demo/trust.json").read_bytes()
        self.assertEqual(written, planned)
        digest = hashlib.sha256(planned).hexdigest()
        self.assertEqual(result.trust_sha256, digest)
        self.assertEqual(
            json.loads(self.registry_bytes())["projects"]["demo"],
            {"trust_sha256": digest})
        self.assertNotIn(b"synthetic-unconfirmed", written)
        self.assertNotIn(b"synthetic_extra", written)
        self.assert_lock_free()

    def test_a_document_changed_before_the_commit_is_refused(self):
        self.register_other()
        plan = self.build()
        self.prepare_lock()
        plan.document["target_branch"] = "synthetic-unconfirmed"
        before = fixture._snapshot(self.home)

        self.assert_refused("TRUST_CHANGED_DURING_RUN",
                            lambda: self.commit(plan))

        self.assertEqual(fixture._snapshot(self.home), before)
        self.assertFalse((self.root / "projects/demo").exists())
        self.assert_lock_free()


class LostRaceTests(CommitBase):
    def test_the_second_commit_of_the_same_key_is_refused(self):
        self.register_other()
        first = self.build()
        second = self.build()
        self.assertEqual(first.plan_digest, second.plan_digest)

        self.commit(first)
        committed = self.registry_bytes()
        trust_raw = (self.root / "projects/demo/trust.json").read_bytes()

        self.assert_refused("PROJECT_KEY_COLLISION",
                            lambda: self.commit(second))
        self.assertEqual(self.registry_bytes(), committed)
        self.assertEqual(
            (self.root / "projects/demo/trust.json").read_bytes(), trust_raw)

    def test_two_concurrent_commits_of_one_key_commit_once(self):
        plan = self.build()
        barrier = threading.Barrier(2)
        outcomes = []
        lock = threading.Lock()

        def run():
            seams = self.seams()
            barrier.wait()
            try:
                result = commit_register_plan(
                    plan, plan.plan_digest, config_path=str(self.config_path),
                    home=str(self.home), lock_timeout=30, **seams)
                outcome = ("ok", result.project_id)
            except RegisterCommitError as error:
                outcome = ("refused", error.code)
            with lock:
                outcomes.append(outcome)

        threads = [threading.Thread(target=run) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        self.assertEqual(sorted(outcomes),
                         [("ok", "demo"), ("refused", "PROJECT_KEY_COLLISION")])
        document = json.loads(self.registry_bytes())
        self.assertEqual(list(document["projects"]), ["demo"])


class InterruptionTests(CommitBase):
    def seams_interrupting_at(self, step, operations):
        def create_directory(path):
            operations.append(("mkdir", Path(path).name))
            if len(operations) - 1 == step:
                raise _Interrupted()
            return project_atomic_write.create_project_directory(path)

        def write_file(path, raw):
            operations.append(("write", Path(path).name))
            if len(operations) - 1 == step:
                raise _Interrupted()
            return project_atomic_write.write_project_file(path, raw)

        return {"create_directory": create_directory,
                "write_file": write_file}

    def check_interruptions(self, expected_operations, later_refusal):
        plan = self.build()
        self.prepare_lock()
        registry_before = self.registry_bytes()
        projects_existed = (self.root / "projects").exists()
        before = fixture._snapshot(self.home)
        allowed_new = {_ROOT + "/projects", _ROOT + "/projects/demo",
                       _ROOT + "/projects/demo/trust.json"}

        for step in range(len(expected_operations)):
            with self.subTest(step=expected_operations[step]):
                operations = []
                with self.assertRaises(_Interrupted):
                    self.commit(plan, **self.seams_interrupting_at(
                        step, operations))
                self.assertEqual(operations, expected_operations[:step + 1])
                self.assertEqual(self.registry_bytes(), registry_before)
                after = fixture._snapshot(self.home)
                for name in set(before) | set(after):
                    if before.get(name) != after.get(name):
                        self.assertIn(name, allowed_new | {_ROOT}, name)
                self.assertFalse(any(".project." in name for name in after))
                self.assert_lock_free()

                orphan = self.root / "projects" / "demo"
                if orphan.exists():
                    # A later call neither adopts nor deletes the orphan.
                    orphan_state = fixture._snapshot(orphan)
                    self.assert_refused(later_refusal,
                                        lambda: self.commit(plan))
                    self.assertEqual(fixture._snapshot(orphan), orphan_state)
                    self.assertEqual(self.registry_bytes(), registry_before)
                    shutil.rmtree(orphan)
                else:
                    self.commit(plan)
                    self.assertIn(
                        "demo", json.loads(self.registry_bytes())["projects"])
                    shutil.rmtree(orphan)
                    self.restore_registry(registry_before)
                if not projects_existed and (self.root / "projects").exists():
                    shutil.rmtree(self.root / "projects")

    def restore_registry(self, raw):
        path = self.root / "registry.json"
        if raw is None:
            path.unlink()
        else:
            path.write_bytes(raw)
            path.chmod(0o600)

    def test_an_interruption_before_the_commit_point_keeps_the_registry(self):
        self.register_other()
        self.check_interruptions(
            [("mkdir", "demo"), ("write", "trust.json"),
             ("write", "registry.json")],
            "PROJECT_KEY_COLLISION")

    def test_an_interruption_of_a_first_registration_creates_no_registry(self):
        self.check_interruptions(
            [("mkdir", "projects"), ("mkdir", "demo"),
             ("write", "trust.json"), ("write", "registry.json")],
            "PROJECT_REGISTRY_MISSING")

    def test_a_failed_registry_write_is_refused_with_its_write_code(self):
        self.register_other()
        plan = self.build()
        registry_before = self.registry_bytes()

        def failing_registry_write(path, raw):
            if Path(path).name == "registry.json":
                raise project_atomic_write.ProjectWriteError(
                    "PROJECT_WRITE_FAILED")
            return project_atomic_write.write_project_file(path, raw)

        self.assert_refused(
            "PROJECT_WRITE_FAILED",
            lambda: self.commit(plan, write_file=failing_registry_write))
        self.assertEqual(self.registry_bytes(), registry_before)
        self.assert_lock_free()


if __name__ == "__main__":
    unittest.main()
