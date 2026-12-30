"""Tests for the read-only ``llmtool project register --plan`` command.

Every test uses a temporary HOME only.  Git, ``gh``, the legacy trust file and
the GitHub permission probes are fakes passed through the command's keyword
seams; no test needs Git, the network or a prompt, and none leaves the state
of a shared module changed.  All fixture values are synthetic.
"""

import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import site
import stat
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

from llmtool import (cli, project_cli, project_files_read, project_observers,
                     project_register_plan, trust)
from llmtool.github_permission_summary import REQUIRED_PROBES
from llmtool.project_github_permissions import PASS
from llmtool.trust import TrustError

ENTRYPOINT = Path(__file__).resolve().parents[1] / "llmtool.py"
SLUG = "example/synthetic"
ORIGIN = "https://github.com/example/synthetic.git"
REPOSITORY_ID = 4242
USER = {"login": "synthetic-user", "user_id": 7}
ALL_PASS = {name: (lambda project: PASS) for name in REQUIRED_PROBES}
ALLOWED_GIT_QUERIES = {
    ("rev-parse", "--show-toplevel"),
    ("rev-parse", "--path-format=absolute", "--git-common-dir"),
    ("rev-parse", "--absolute-git-dir"),
}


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
            found[relative] = ("file", stat.S_IMODE(info.st_mode),
                               path.read_bytes())
    return found


def _no_legacy_file(home):
    raise TrustError("TRUST_MISSING")


def _unexpected_legacy_verify(legacy):
    raise AssertionError("no legacy file exists in this test")


def _fake_ref_format(branch, project):
    """A fake of the Git ref-format reader that applies Git's main rules.

    It starts no process.  The rules are those of ``git check-ref-format``
    that the character pattern of the trust validator does not cover.
    """
    parts = branch.split("/")
    return not (
        ".." in branch or "@{" in branch or "//" in branch or
        branch.endswith((".", "/")) or
        any(part.startswith(".") or part.endswith(".lock") for part in parts)
    )


class RegisterPlanBase(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.mkdtemp(prefix="llmtool-register-plan-")
        self.addCleanup(shutil.rmtree, self._temp, True)
        # Resolve the macOS /var -> /private/var symlink: the readers and the
        # root checks refuse every symlink on their walk.
        self.home = Path(self._temp).resolve()
        self.repo = self.home / "repo"
        self.work = self.home / "work"
        self.tasks = self.work / "tasks"
        for path in (self.repo, self.repo / ".git", self.work, self.tasks,
                     self.home / "cfg"):
            path.mkdir(parents=True, exist_ok=True)
            path.chmod(0o755)
        self.config_path = self.home / "cfg" / "config.json"
        self.calls = []

    # -- fixtures --------------------------------------------------------

    def config(self, **overrides):
        document = {
            "canonical_root": str(self.repo),
            "workspace_root": str(self.work),
            "tasks_root": str(self.tasks),
            "repository": {"slug": SLUG, "allowed_origins": [ORIGIN]},
            "target_branch": "main",
            "github_identity": dict(USER),
            "permissions": {
                "worktree_write": False,
                "branch_push": False,
                "pull_request_write": False,
                "issue_write": False,
                "merge": False,
            },
            "ci_trust": None,
            "checks": [],
            "tools": {"git": None, "gh_path": None, "lsof": None},
        }
        for name, value in overrides.items():
            if value is _OMIT:
                del document[name]
            else:
                document[name] = value
        return document

    def write_config(self, document=None, path=None, raw=None):
        path = self.config_path if path is None else path
        if raw is None:
            raw = json.dumps(self.config() if document is None else document,
                             sort_keys=True).encode("utf-8")
        path.write_bytes(raw)
        path.chmod(0o600)
        return path

    def gh_folder(self, name="ghbin", with_gh=True):
        """Return a synthetic folder, optionally holding a stand-in gh."""
        folder = self.home / name
        folder.mkdir(parents=True, exist_ok=True)
        folder.chmod(0o755)
        if with_gh:
            gh = folder / "gh"
            gh.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            gh.chmod(0o755)
        return str(folder)

    def readers(self, *, fetch=None, push=None, repository_ids=None,
                user=None):
        """Fake observers; every call is recorded in ``self.calls``."""
        calls = self.calls
        root = str(self.repo)
        git_values = {
            ("rev-parse", "--show-toplevel"): root + "\n",
            ("rev-parse", "--path-format=absolute",
             "--git-common-dir"): root + "/.git\n",
            ("rev-parse", "--absolute-git-dir"): root + "/.git\n",
        }
        fetch_urls = [ORIGIN] if fetch is None else fetch
        push_urls = [ORIGIN] if push is None else push
        ids = {SLUG: REPOSITORY_ID} if repository_ids is None else repository_ids
        probed_user = dict(USER) if user is None else user

        def make_git_reader(project):
            def git_reader(*args):
                calls.append(("git", args))
                return git_values[args]
            return git_reader

        def make_origin_urls_reader(project):
            def origin_urls_reader():
                calls.append(("origin",))
                return list(fetch_urls), list(push_urls)
            return origin_urls_reader

        def make_repository_reader(project):
            def repository_reader(slug):
                calls.append(("repository", slug))
                return {"host": "github.com", "repository_id": ids[slug],
                        "slug": slug}
            return repository_reader

        def make_github_user_reader(project):
            def github_user_reader():
                calls.append(("user",))
                return dict(probed_user)
            return github_user_reader

        return types.SimpleNamespace(
            make_git_reader=make_git_reader,
            make_origin_urls_reader=make_origin_urls_reader,
            make_repository_reader=make_repository_reader,
            make_github_user_reader=make_github_user_reader,
        )

    def legacy(self, id_slug, digest="c" * 64):
        """A fake loaded legacy trust configuration with real root directories.

        The roots exist because the plan compares roots by device and inode
        and refuses a root it cannot observe.
        """
        base = self.home / "legacy"
        for sub in ("canonical", "workspace", "workspace/tasks"):
            path = base / sub
            path.mkdir(parents=True, exist_ok=True)
            path.chmod(0o755)
        return types.SimpleNamespace(
            canonical_root=str(base / "canonical"),
            workspace_root=str(base / "workspace"),
            tasks_root=str(base / "workspace" / "tasks"),
            repository={"slug": id_slug, "allowed_origins": []},
            tools={"git": None, "gh_path": None, "lsof": None},
            sha256=digest,
        )

    def plan(self, *argv, **seams):
        seams.setdefault("readers", self.readers())
        seams.setdefault("check_ref_format", _fake_ref_format)
        seams.setdefault("load_legacy", _no_legacy_file)
        seams.setdefault("verify_legacy_repository", _unexpected_legacy_verify)
        args = cli.parser_for_cli().parse_args(["project", "register", *argv])
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = project_cli.run_project_register(
                args, home=str(self.home), **seams)
        return code, out.getvalue(), err.getvalue()

    def plan_with_config(self, key="demo", **seams):
        self.write_config()
        return self.plan(key, "--plan", "--config", str(self.config_path),
                         **seams)

    # -- registry fixtures -----------------------------------------------

    def other_base(self):
        return str(self.home / "other")

    def make_root(self):
        root = self.home / ".config" / "llmtool"
        root.mkdir(parents=True, exist_ok=True)
        root.parent.chmod(0o755)
        root.chmod(0o700)
        return root

    def write_registry(self, projects, legacy=None):
        document = {"schema_version": 1, "projects": projects,
                    "legacy_migration": legacy}
        path = self.make_root() / "registry.json"
        path.write_bytes(json.dumps(document, sort_keys=True).encode("utf-8"))
        path.chmod(0o600)

    def write_trust(self, key, document):
        projects = self.make_root() / "projects"
        projects.mkdir(exist_ok=True)
        projects.chmod(0o700)
        directory = projects / key
        directory.mkdir(exist_ok=True)
        directory.chmod(0o700)
        raw = json.dumps(document, sort_keys=True).encode("utf-8")
        path = directory / "trust.json"
        path.write_bytes(raw)
        path.chmod(0o600)
        return hashlib.sha256(raw).hexdigest()

    def registered(self, key, repository_id, slug, base):
        return {
            "project_id": key,
            "repository_identity": {"host": "github.com",
                                    "repository_id": repository_id},
            "repository": {"slug": slug, "allowed_origins": []},
            "canonical_root": base + "/canonical",
            "workspace_root": base + "/workspace",
            "tasks_root": base + "/workspace/tasks",
        }

    def make_project_roots(self, base):
        """Create real, private-enough roots under ``base`` for a fixture."""
        for sub in ("canonical", "workspace", "workspace/tasks"):
            path = Path(base) / sub
            path.mkdir(parents=True, exist_ok=True)
            path.chmod(0o755)

    def register_project(self, key, repository_id, slug, base,
                         make_roots=True):
        if make_roots:
            self.make_project_roots(base)
        digest = self.write_trust(
            key, self.registered(key, repository_id, slug, base))
        self.write_registry({key: {"trust_sha256": digest}})


_OMIT = object()


class PermissionProbeRemovalTests(RegisterPlanBase):
    def test_missing_probe_does_not_refuse_and_no_probe_result_is_reported(self):
        probes = dict(ALL_PASS)
        del probes["branch_protection_bypass"]
        self.write_config()
        before = _snapshot(self.home)

        code, out, err = self.plan(
            "demo", "--plan", "--config", str(self.config_path),
            permission_probes=probes)

        self.assertEqual(code, 0, err)
        self.assertEqual(err, "")
        self.assertNotIn("GITHUB_PERMISSIONS_UNVERIFIABLE", out)
        self.assertNotIn("probe=", out)
        # Every other composed check ran and passed.
        self.assertIn(("user",), self.calls)
        self.assertIn(("origin",), self.calls)
        # Nothing was written and Git was only asked read-only questions.
        self.assertEqual(_snapshot(self.home), before)
        git_calls = {call[1] for call in self.calls if call[0] == "git"}
        self.assertTrue(git_calls)
        self.assertLessEqual(git_calls, ALLOWED_GIT_QUERIES)

    def test_no_probes_supplied_returns_the_plan_and_invalid_input_still_refuses(self):
        self.write_config()
        before = _snapshot(self.home)

        code, out, err = self.plan(
            "demo", "--plan", "--config", str(self.config_path))

        self.assertEqual(code, 0, err)
        self.assertEqual(err, "")
        lines = out.splitlines()
        self.assertEqual(lines[0], "project register plan")
        self.assertRegex(lines[-1], r"\Aplan_digest=[0-9a-f]{64}\Z")
        self.assertEqual(_snapshot(self.home), before)

        # Another invalid input still refuses with the same code as before.
        self.write_config(raw=b"{")
        code, out, err = self.plan(
            "demo", "--plan", "--config", str(self.config_path))
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertEqual(
            err,
            "llmtool: PLAN_CONFIG_INVALID\n"
            "llmtool: the config file is not strict JSON\n")

    def test_a_raising_or_invalid_probe_is_never_called(self):
        for name in ("issues", "checks", "actions"):
            with self.subTest(probe=name):
                calls = []

                def bad(project, marker=name):
                    calls.append(marker)
                    if marker == "issues":
                        raise RuntimeError("synthetic probe failure")
                    return None if marker == "checks" else "free text"

                probes = dict(ALL_PASS)
                probes[name] = bad
                code, out, err = self.plan_with_config(
                    permission_probes=probes)
                self.assertEqual(code, 0, err)
                self.assertEqual(err, "")
                self.assertEqual(calls, [])

    def test_a_refusing_probe_is_never_called_and_changes_nothing(self):
        calls = []

        def refusing(project):
            calls.append(1)
            return "OWNER_PERMISSION_MISSING"

        probes = {name: refusing for name in ALL_PASS}
        baseline = self.plan_with_config()
        with_probes = self.plan_with_config(permission_probes=probes)
        self.assertEqual(with_probes, baseline)
        self.assertEqual(calls, [])


class PlanOutputTests(RegisterPlanBase):
    def test_all_checks_passing_prints_the_plan_and_writes_nothing(self):
        self.write_config()
        before = _snapshot(self.home)

        code, out, err = self.plan(
            "demo", "--plan", "--config", str(self.config_path),
            permission_probes=ALL_PASS)

        self.assertEqual(code, 0, err)
        self.assertEqual(err, "")
        self.assertEqual(_snapshot(self.home), before)
        lines = out.splitlines()
        self.assertEqual(lines[0], "project register plan")
        self.assertRegex(lines[-1], r"\Aplan_digest=[0-9a-f]{64}\Z")
        document = json.loads(
            next(line for line in lines
                 if line.startswith("trust_file="))[len("trust_file="):])
        self.assertEqual(document["project_id"], "demo")
        self.assertEqual(
            document["repository_identity"],
            {"host": "github.com", "repository_id": REPOSITORY_ID})
        repo_info = os.lstat(self.repo)
        git_info = os.lstat(self.repo / ".git")
        self.assertEqual(
            document["root_identity"],
            {"canonical_root": {"device": repo_info.st_dev,
                                "inode": repo_info.st_ino},
             "git_dir": {"device": git_info.st_dev, "inode": git_info.st_ino}})

    def test_the_digest_is_stable_and_binds_the_config_bytes(self):
        first = self.plan_with_config(permission_probes=ALL_PASS)
        second = self.plan_with_config(permission_probes=ALL_PASS)
        self.assertEqual(first, second)

        # Same values, different bytes: the digest changes.
        self.write_config(raw=json.dumps(
            self.config(), sort_keys=True, indent=2).encode("utf-8"))
        third = self.plan(
            "demo", "--plan", "--config", str(self.config_path),
            permission_probes=ALL_PASS)
        self.assertEqual(third[0], 0)
        self.assertNotEqual(first[1].splitlines()[-1],
                            third[1].splitlines()[-1])

    def digest_of(self, **seams):
        code, out, err = self.plan_with_config(
            permission_probes=ALL_PASS, **seams)
        self.assertEqual(code, 0, err)
        last = out.splitlines()[-1]
        self.assertRegex(last, r"\Aplan_digest=[0-9a-f]{64}\Z")
        return last

    def test_the_digest_binds_the_observed_device_and_inode_pairs(self):
        # A registered project makes the plan observe ancestor identities.
        self.register_project("other", 99, "example/other", self.other_base())
        first = self.digest_of()
        self.assertEqual(self.digest_of(), first)

        def shifted(path):
            info = os.stat(path)
            if path == "/":
                return (info.st_dev, info.st_ino + 1)
            return (info.st_dev, info.st_ino)

        self.assertNotEqual(self.digest_of(stat_identity=shifted), first)

    def test_the_digest_binds_the_observed_origin_urls(self):
        ssh = "git@github.com:example/synthetic.git"
        self.write_config(self.config(
            repository={"slug": SLUG, "allowed_origins": [ORIGIN, ssh]}))

        def digest(**kwargs):
            code, out, err = self.plan(
                "demo", "--plan", "--config", str(self.config_path),
                readers=self.readers(**kwargs), permission_probes=ALL_PASS)
            self.assertEqual(code, 0, err)
            return out.splitlines()[-1]

        one = digest()
        both = digest(fetch=[ORIGIN, ssh], push=[ORIGIN, ssh])
        self.assertNotEqual(one, both)
        self.assertEqual(digest(), one)

    def test_the_digest_binds_the_observed_repository_and_user(self):
        first = self.digest_of()
        self.assertEqual(self.digest_of(), first)

        # Values the checks accept but that were observed differently.
        readers = self.readers()
        real = readers.make_repository_reader

        def extra_field(project):
            reader = real(project)

            def repository_reader(slug):
                value = reader(slug)
                value["node"] = "synthetic-node"
                return value
            return repository_reader

        readers.make_repository_reader = extra_field
        self.assertNotEqual(self.digest_of(readers=readers), first)

        # The user comparison ignores ASCII case in the login, so a login
        # that differs only in case passes the check but is a different
        # observed value.
        cased = self.digest_of(readers=self.readers(
            user={"login": USER["login"].upper(), "user_id": USER["user_id"]}))
        self.assertNotEqual(cased, first)

    def test_the_digest_binds_the_legacy_file_digest(self):
        def digest(legacy_digest):
            legacy = self.legacy("example/legacy", digest=legacy_digest)
            return self.digest_of(
                readers=self.readers(repository_ids={
                    SLUG: REPOSITORY_ID, "example/legacy": 11}),
                load_legacy=lambda home: legacy,
                verify_legacy_repository=lambda cfg: True)

        first = digest("a" * 64)
        self.assertEqual(digest("a" * 64), first)
        self.assertNotEqual(digest("b" * 64), first)
        # No legacy file at all is a different observed state.
        self.assertNotEqual(self.digest_of(), first)

    def test_the_digest_binds_the_registered_projects(self):
        self.register_project("other", 99, "example/other", self.other_base())
        first = self.digest_of()
        self.register_project("other", 99, "example/other", self.other_base())
        self.assertEqual(self.digest_of(), first)
        self.register_project("another", 98, "example/another",
                              str(self.home / "another"))
        self.assertNotEqual(self.digest_of(), first)

    def test_an_existing_registry_is_planned_as_an_update(self):
        self.register_project("other", 99, "example/other", self.other_base())
        code, out, err = self.plan_with_config(permission_probes=ALL_PASS)
        self.assertEqual(code, 0, err)
        self.assertIn("registry=update", out.splitlines())


class OriginCheckTests(RegisterPlanBase):
    def assert_origin_refused(self, **kwargs):
        probe_calls = []
        probes = {name: (lambda project: probe_calls.append(1) or PASS)
                  for name in REQUIRED_PROBES}
        self.calls.clear()
        self.write_config()
        before = _snapshot(self.home)
        code, out, err = self.plan(
            "demo", "--plan", "--config", str(self.config_path),
            readers=self.readers(**kwargs), permission_probes=probes)
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertEqual(err, "llmtool: TRUST_REPOSITORY_INVALID\n")
        self.assertEqual(probe_calls, [])
        self.assertEqual(_snapshot(self.home), before)

    def test_a_fetch_url_that_differs_is_refused_exactly(self):
        for url in ("https://github.com/Example/synthetic.git",
                    "https://github.com/example/synthetic",
                    "https://github.com/example/synthetic.git/",
                    " " + ORIGIN,
                    "git@github.com:example/synthetic.git"):
            with self.subTest(url=url):
                self.assert_origin_refused(fetch=[url])

    def test_a_push_url_that_differs_is_refused_exactly(self):
        for url in ("https://github.com/example/synthetic.git\n",
                    "https://github.com/example/other.git"):
            with self.subTest(url=url):
                self.assert_origin_refused(push=[url])

    def test_one_extra_url_among_several_is_refused(self):
        self.assert_origin_refused(
            fetch=[ORIGIN, "https://example.invalid/synthetic.git"])
        self.assert_origin_refused(push=[])


class SharedStateTests(RegisterPlanBase):
    def shared_state(self):
        return {
            "trust.subprocess": trust.subprocess,
            "trust._TRUST_CACHE": trust._TRUST_CACHE,
            "trust.load_trust": trust.load_trust,
            "trust.verify_repository": trust.verify_repository,
            "trust.os": trust.os,
            "files.trust": project_files_read.trust,
            "observers.subprocess": project_observers.subprocess,
            "observers.trust": project_observers.trust,
            "subprocess.run": subprocess.run,
            "os.lstat": os.lstat,
            "os.stat": os.stat,
        }

    def test_shared_module_state_is_unchanged_after_the_plan(self):
        before = self.shared_state()
        for probes in (None, ALL_PASS):
            code, _, _ = self.plan_with_config(permission_probes=probes)
            self.assertEqual(code, 0)
        after = self.shared_state()
        self.assertEqual(set(before), set(after))
        for name, value in before.items():
            self.assertIs(after[name], value, name)

    def test_shared_state_is_unchanged_when_a_legacy_check_runs(self):
        legacy = self.legacy(id_slug="example/legacy")
        before = self.shared_state()
        code, _, err = self.plan_with_config(
            permission_probes=ALL_PASS,
            readers=self.readers(repository_ids={
                SLUG: REPOSITORY_ID, "example/legacy": 11}),
            load_legacy=lambda home: legacy,
            verify_legacy_repository=lambda cfg: True)
        self.assertEqual(code, 0, err)
        for name, value in before.items():
            self.assertIs(self.shared_state()[name], value, name)


class LegacySeparationTests(RegisterPlanBase):
    def run_with_legacy(self, legacy, ids):
        return self.plan_with_config(
            permission_probes=ALL_PASS,
            readers=self.readers(repository_ids=ids),
            load_legacy=lambda home: legacy,
            verify_legacy_repository=lambda cfg: True)

    def test_a_legacy_repository_with_the_same_id_is_refused(self):
        legacy = self.legacy("example/legacy")
        code, out, err = self.run_with_legacy(
            legacy, {SLUG: REPOSITORY_ID, "example/legacy": REPOSITORY_ID})
        self.assertEqual(code, 1)
        self.assertEqual(err, "llmtool: PROJECT_LEGACY_MIGRATION_REQUIRED\n")

    def test_a_legacy_repository_with_the_same_slug_is_refused(self):
        legacy = self.legacy("Example/Synthetic")
        code, out, err = self.run_with_legacy(
            legacy, {SLUG: REPOSITORY_ID, "Example/Synthetic": 11})
        self.assertEqual(code, 1)
        self.assertEqual(err, "llmtool: PROJECT_LEGACY_MIGRATION_REQUIRED\n")

    def test_overlapping_legacy_roots_are_refused(self):
        legacy = self.legacy("example/legacy")
        legacy.canonical_root = str(self.repo)
        code, out, err = self.run_with_legacy(
            legacy, {SLUG: REPOSITORY_ID, "example/legacy": 11})
        self.assertEqual(code, 1)
        self.assertEqual(err, "llmtool: PROJECT_LEGACY_MIGRATION_REQUIRED\n")

    def test_a_separate_legacy_repository_passes(self):
        legacy = self.legacy("example/legacy")
        code, out, err = self.run_with_legacy(
            legacy, {SLUG: REPOSITORY_ID, "example/legacy": 11})
        self.assertEqual(code, 0, err)

    def run_aliased(self, legacy, alias_of, alias_path):
        """Run with a stat observer that reports ``alias_path`` as ``alias_of``.

        The strings differ, as for a mount or bind alias, so only the device
        and inode comparison can see the overlap.
        """
        def aliased(path):
            info = os.stat(alias_of if path == alias_path else path)
            return (info.st_dev, info.st_ino)

        self.write_config()
        before = _snapshot(self.home)
        result = self.plan(
            "demo", "--plan", "--config", str(self.config_path),
            permission_probes=ALL_PASS,
            readers=self.readers(
                repository_ids={SLUG: REPOSITORY_ID, "example/legacy": 11}),
            load_legacy=lambda home: legacy,
            verify_legacy_repository=lambda cfg: True,
            stat_identity=aliased)
        self.assertEqual(_snapshot(self.home), before)
        return result

    def test_a_legacy_root_that_aliases_the_new_root_is_refused(self):
        legacy = self.legacy("example/legacy")
        for name in ("canonical_root", "workspace_root", "tasks_root"):
            with self.subTest(root=name):
                code, out, err = self.run_aliased(
                    legacy, str(self.repo), getattr(legacy, name))
                self.assertEqual(code, 1)
                self.assertEqual(out, "")
                self.assertEqual(
                    err, "llmtool: PROJECT_LEGACY_MIGRATION_REQUIRED\n")

    def test_a_legacy_root_below_an_alias_of_the_new_workspace_is_refused(self):
        legacy = self.legacy("example/legacy")
        code, out, err = self.run_aliased(
            legacy, str(self.work), str(self.home / "legacy"))
        self.assertEqual(code, 1)
        self.assertEqual(err, "llmtool: PROJECT_LEGACY_MIGRATION_REQUIRED\n")

    def test_a_legacy_root_that_aliases_a_registered_root_is_refused(self):
        self.register_project("other", 99, "example/other", self.other_base())
        legacy = self.legacy("example/legacy")
        code, out, err = self.run_aliased(
            legacy, self.other_base() + "/workspace", legacy.canonical_root)
        self.assertEqual(code, 1)
        self.assertEqual(err, "llmtool: PROJECT_LEGACY_MIGRATION_REQUIRED\n")

    def test_a_legacy_root_that_cannot_be_observed_is_unverified(self):
        legacy = self.legacy("example/legacy")
        legacy.tasks_root = str(self.home / "legacy" / "absent")
        code, out, err = self.run_with_legacy(
            legacy, {SLUG: REPOSITORY_ID, "example/legacy": 11})
        self.assertEqual(code, 1)
        self.assertEqual(err, "llmtool: PROJECT_UNIQUENESS_UNVERIFIED\n")

    def test_a_legacy_file_without_a_digest_is_unverified(self):
        legacy = self.legacy("example/legacy", digest="not-a-digest")
        code, out, err = self.run_with_legacy(
            legacy, {SLUG: REPOSITORY_ID, "example/legacy": 11})
        self.assertEqual(code, 1)
        self.assertEqual(err, "llmtool: PROJECT_UNIQUENESS_UNVERIFIED\n")

    def test_a_legacy_file_that_fails_to_load_is_refused(self):
        def broken(home):
            raise TrustError("TRUST_MALFORMED")

        code, out, err = self.plan_with_config(
            permission_probes=ALL_PASS, load_legacy=broken)
        self.assertEqual(code, 1)
        self.assertEqual(err, "llmtool: TRUST_MALFORMED\n")

    def test_a_legacy_repository_that_fails_verification_is_refused(self):
        def refuse(cfg):
            raise TrustError("TRUST_REPOSITORY_INVALID")

        code, out, err = self.plan_with_config(
            permission_probes=ALL_PASS,
            load_legacy=lambda home: self.legacy("example/legacy"),
            verify_legacy_repository=refuse)
        self.assertEqual(code, 1)
        self.assertEqual(err, "llmtool: TRUST_REPOSITORY_INVALID\n")

    def test_the_migration_marker_skips_the_legacy_file(self):
        self.register_project("other", 99, "example/other", self.other_base())
        registry_path =self.home / ".config" / "llmtool" / "registry.json"
        document = json.loads(registry_path.read_bytes())
        document["legacy_migration"] = {"project_id": "other",
                                        "legacy_trust_sha256": "a" * 64}
        registry_path.write_bytes(json.dumps(document).encode("utf-8"))

        def must_not_load(home):
            raise AssertionError("legacy file must not be read")

        code, out, err = self.plan_with_config(
            permission_probes=ALL_PASS, load_legacy=must_not_load)
        self.assertEqual(code, 0, err)


class RegistryTests(RegisterPlanBase):
    def test_a_registered_project_with_the_same_repository_id_is_refused(self):
        self.register_project("other", REPOSITORY_ID, "example/other",
                              self.other_base())
        code, out, err = self.plan_with_config(permission_probes=ALL_PASS)
        self.assertEqual(code, 1)
        self.assertEqual(err, "llmtool: PROJECT_IDENTITY_COLLISION\n")

    def test_a_registered_project_with_the_same_slug_is_refused(self):
        self.register_project("other", 99, "Example/Synthetic",
                              self.other_base())
        code, out, err = self.plan_with_config(permission_probes=ALL_PASS)
        self.assertEqual(code, 1)
        self.assertEqual(err, "llmtool: PROJECT_IDENTITY_COLLISION\n")

    def test_a_registered_project_with_an_overlapping_root_is_refused(self):
        self.register_project("other", 99, "example/other", str(self.repo))
        code, out, err = self.plan_with_config(permission_probes=ALL_PASS)
        self.assertEqual(code, 1)
        self.assertEqual(err, "llmtool: PROJECT_IDENTITY_COLLISION\n")

    def test_two_spellings_of_one_directory_are_refused_by_identity(self):
        # The registered root is a different string, but the fake observer
        # reports the same device and inode as the new canonical root (as a
        # mount or bind alias would).
        self.register_project("other", 99, "example/other", self.other_base())
        alias = self.other_base() + "/canonical"
        new_root = str(self.repo)

        def aliased(path):
            if path == alias:
                path = new_root
            info = os.stat(path)
            return (info.st_dev, info.st_ino)

        code, out, err = self.plan_with_config(
            permission_probes=ALL_PASS, stat_identity=aliased)
        self.assertEqual(code, 1)
        self.assertEqual(err, "llmtool: PROJECT_IDENTITY_COLLISION\n")

    def test_a_registered_root_below_an_alias_of_the_new_root_is_refused(self):
        # An ancestor of the registered roots has the identity of the new
        # canonical root under a different string, so the registered roots
        # lie inside the new root.
        self.register_project("other", 99, "example/other", self.other_base())
        alias_parent = self.other_base()
        new_root = str(self.repo)

        def aliased(path):
            if path == alias_parent:
                path = new_root
            info = os.stat(path)
            return (info.st_dev, info.st_ino)

        code, out, err = self.plan_with_config(
            permission_probes=ALL_PASS, stat_identity=aliased)
        self.assertEqual(code, 1)
        self.assertEqual(err, "llmtool: PROJECT_IDENTITY_COLLISION\n")

    def test_an_unobservable_root_identity_is_unverified(self):
        self.register_project("other", 99, "example/other", self.other_base())

        def failing(path):
            raise TrustError("PROJECT_UNIQUENESS_UNVERIFIED")

        code, out, err = self.plan_with_config(
            permission_probes=ALL_PASS, stat_identity=failing)
        self.assertEqual(code, 1)
        self.assertEqual(err, "llmtool: PROJECT_UNIQUENESS_UNVERIFIED\n")

    def test_a_registered_root_that_is_missing_is_unverified(self):
        self.register_project("other", 99, "example/other", self.other_base())
        shutil.rmtree(self.other_base() + "/workspace/tasks")
        code, out, err = self.plan_with_config(permission_probes=ALL_PASS)
        self.assertEqual(code, 1)
        self.assertEqual(err, "llmtool: PROJECT_UNIQUENESS_UNVERIFIED\n")

    def test_a_registered_root_that_does_not_exist_is_unverified(self):
        self.register_project("other", 99, "example/other",
                              "/synthetic/other", make_roots=False)
        code, out, err = self.plan_with_config(permission_probes=ALL_PASS)
        self.assertEqual(code, 1)
        self.assertEqual(err, "llmtool: PROJECT_UNIQUENESS_UNVERIFIED\n")

    def test_a_registered_root_group_writable_is_unverified(self):
        self.register_project("other", 99, "example/other", self.other_base())
        Path(self.other_base() + "/canonical").chmod(0o775)
        code, out, err = self.plan_with_config(permission_probes=ALL_PASS)
        self.assertEqual(code, 1)
        self.assertEqual(err, "llmtool: PROJECT_UNIQUENESS_UNVERIFIED\n")

    def test_distinct_real_directories_pass_the_identity_check(self):
        self.register_project("other", 99, "example/other", self.other_base())
        code, out, err = self.plan_with_config(permission_probes=ALL_PASS)
        self.assertEqual(code, 0, err)

    def test_a_registered_project_with_a_changed_trust_file_is_unverified(self):
        digest = self.write_trust(
            "other", self.registered("other", 99, "example/other", "/s/o"))
        self.write_registry({"other": {"trust_sha256": "b" * 64}})
        self.assertNotEqual(digest, "b" * 64)
        code, out, err = self.plan_with_config(permission_probes=ALL_PASS)
        self.assertEqual(code, 1)
        self.assertEqual(err, "llmtool: PROJECT_UNIQUENESS_UNVERIFIED\n")

    def test_the_key_of_a_registered_project_is_a_collision(self):
        self.register_project("demo", 99, "example/other", self.other_base())
        code, out, err = self.plan_with_config(permission_probes=ALL_PASS)
        self.assertEqual(code, 1)
        self.assertEqual(err, "llmtool: PROJECT_KEY_COLLISION\n")

    def test_an_orphan_trust_file_with_the_same_key_is_a_collision(self):
        self.write_registry({})
        self.write_trust(
            "demo", self.registered("demo", 99, "example/other", "/s/o"))
        code, out, err = self.plan_with_config(permission_probes=ALL_PASS)
        self.assertEqual(code, 1)
        self.assertEqual(err, "llmtool: PROJECT_KEY_COLLISION\n")

    def test_a_differently_cased_orphan_directory_is_a_collision(self):
        # The orphan "Demo" is not a valid key and has no registry entry; the
        # real directory listing still folds it against the new key "demo".
        self.write_registry({})
        projects = self.make_root() / "projects"
        projects.mkdir()
        projects.chmod(0o700)
        (projects / "Demo").mkdir()
        (projects / "Demo").chmod(0o700)
        # The config fixture is part of the starting state; only the plan's
        # own effects may change the tree after this snapshot.
        self.write_config()
        before = _snapshot(self.home)
        code, out, err = self.plan("demo", "--plan", "--config",
                                   str(self.config_path),
                                   permission_probes=ALL_PASS)
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertEqual(err, "llmtool: PROJECT_KEY_COLLISION\n")
        self.assertEqual(_snapshot(self.home), before)

    def test_a_differently_cased_stray_file_is_a_collision(self):
        self.write_registry({})
        projects = self.make_root() / "projects"
        projects.mkdir()
        projects.chmod(0o700)
        (projects / "DEMO").write_bytes(b"x")
        code, out, err = self.plan_with_config(permission_probes=ALL_PASS)
        self.assertEqual(code, 1)
        self.assertEqual(err, "llmtool: PROJECT_KEY_COLLISION\n")

    def test_entry_names_from_the_listing_are_folded_against_the_key(self):
        self.write_registry({})
        seen = []

        def listing(home):
            seen.append(home)
            return ("Demo",)

        code, out, err = self.plan_with_config(
            permission_probes=ALL_PASS, list_project_entries=listing)
        self.assertEqual(code, 1)
        self.assertEqual(err, "llmtool: PROJECT_KEY_COLLISION\n")
        self.assertEqual(seen, [str(self.home)])

    def test_an_unrelated_entry_name_is_not_a_collision(self):
        self.write_registry({})
        projects = self.make_root() / "projects"
        projects.mkdir()
        projects.chmod(0o700)
        (projects / "other").mkdir()
        (projects / "other").chmod(0o700)
        code, out, err = self.plan_with_config(permission_probes=ALL_PASS)
        self.assertEqual(code, 0, err)

    def test_projects_without_a_registry_are_refused(self):
        projects = self.make_root() / "projects"
        projects.mkdir()
        projects.chmod(0o700)
        (projects / "orphan").mkdir()
        (projects / "orphan").chmod(0o700)
        code, out, err = self.plan_with_config(permission_probes=ALL_PASS)
        self.assertEqual(code, 1)
        self.assertEqual(err, "llmtool: PROJECT_REGISTRY_MISSING\n")


class KeyAndConfigTests(RegisterPlanBase):
    def test_a_missing_key_is_refused(self):
        self.write_config()
        code, out, err = self.plan(
            "--plan", "--config", str(self.config_path),
            permission_probes=ALL_PASS)
        self.assertEqual(code, 1)
        self.assertEqual(err, "llmtool: PROJECT_SELECTION_REQUIRED\n")

    def test_an_invalid_key_is_refused_before_anything_is_read(self):
        for key in ("Demo", "a_b", "-a", "a-", "a" * 65, "a.b"):
            with self.subTest(key=key):
                # The key follows "--" so that a key starting with a hyphen
                # reaches the plan code as a key, not as an unknown option.
                code, out, err = self.plan(
                    "--plan", "--config", str(self.config_path), "--", key,
                    permission_probes=ALL_PASS)
                self.assertEqual(code, 1)
                self.assertEqual(err, "llmtool: PROJECT_KEY_INVALID\n")
        self.assertEqual(self.calls, [])

    def test_unknown_config_fields_are_refused(self):
        document = self.config()
        document["unexpected_field"] = "value"
        self.write_config(document)
        code, out, err = self.plan(
            "demo", "--plan", "--config", str(self.config_path),
            permission_probes=ALL_PASS)
        self.assertEqual(code, 1)
        self.assertEqual(
            err,
            "llmtool: PLAN_CONFIG_INVALID\n"
            "llmtool: the config file has an unknown field\n")

    def test_identity_fields_cannot_be_supplied(self):
        for name, value in (("project_id", "demo"),
                            ("repository_identity",
                             {"host": "github.com", "repository_id": 1}),
                            ("root_identity", {}),
                            ("schema_version", 1)):
            with self.subTest(field=name):
                document = self.config()
                document[name] = value
                self.write_config(document)
                code, out, err = self.plan(
                    "demo", "--plan", "--config", str(self.config_path),
                    permission_probes=ALL_PASS)
                self.assertEqual(code, 1)
                self.assertEqual(
                    err,
                    "llmtool: PLAN_CONFIG_INVALID\n"
                    "llmtool: the field " + name +
                    " is set by llmtool and cannot be supplied\n")

    def test_a_missing_config_value_is_input_required(self):
        self.write_config(self.config(target_branch=_OMIT))
        code, out, err = self.plan(
            "demo", "--plan", "--config", str(self.config_path),
            permission_probes=ALL_PASS)
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertEqual(
            err,
            "llmtool: PROJECT_INPUT_REQUIRED\n"
            "llmtool: the config file is missing required fields: "
            "target_branch\n")

    def test_several_missing_config_fields_are_named(self):
        self.write_config(self.config(
            target_branch=_OMIT, checks=_OMIT, tools=_OMIT))
        code, out, err = self.plan(
            "demo", "--plan", "--config", str(self.config_path),
            permission_probes=ALL_PASS)
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertEqual(
            err,
            "llmtool: PROJECT_INPUT_REQUIRED\n"
            "llmtool: the config file is missing required fields: "
            "checks, target_branch, tools\n")

    def test_a_null_config_value_counts_as_missing(self):
        self.write_config(self.config(target_branch=None))
        code, out, err = self.plan(
            "demo", "--plan", "--config", str(self.config_path),
            permission_probes=ALL_PASS)
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertEqual(
            err,
            "llmtool: PROJECT_INPUT_REQUIRED\n"
            "llmtool: the config file is missing required fields: "
            "target_branch\n")

    def test_null_ci_trust_is_not_missing(self):
        self.write_config(self.config(ci_trust=None))
        code, out, err = self.plan(
            "demo", "--plan", "--config", str(self.config_path),
            permission_probes=ALL_PASS)
        self.assertEqual(code, 0, err)
        self.assertEqual(err, "")

    def test_a_hidden_config_value_is_not_named(self):
        sample = "quiet meadow lantern"
        self.write_config(self.config(
            target_branch=_OMIT,
            tools={"git": sample, "gh_path": None, "lsof": None}))
        code, out, err = self.plan(
            "demo", "--plan", "--config", str(self.config_path),
            permission_probes=ALL_PASS)
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        lines = err.splitlines()
        self.assertEqual(lines[0], "llmtool: PROJECT_INPUT_REQUIRED")
        self.assertEqual(len(lines), 2)
        self.assertIn("target_branch", lines[1])
        self.assertNotIn("tools", lines[1])
        self.assertNotIn(sample, err)

    def test_no_form_has_no_missing_fields_line(self):
        self.write_config(self.config(target_branch=_OMIT))
        code, out, err = self.plan("demo")
        self.assertEqual(
            (code, out, err),
            (1, "", "llmtool: PROJECT_INPUT_REQUIRED\n"))

    def test_a_malformed_config_is_refused(self):
        for raw in (b"{", b"[]", b"\xef\xbb\xbf{}", b"\xff",
                    b'{"checks": [], "checks": []}', b'{"checks": NaN}'):
            with self.subTest(raw=raw):
                self.write_config(raw=raw)
                code, out, err = self.plan(
                    "demo", "--plan", "--config", str(self.config_path),
                    permission_probes=ALL_PASS)
                self.assertEqual(code, 1)
                self.assertEqual(
                    err,
                    "llmtool: PLAN_CONFIG_INVALID\n"
                    "llmtool: the config file is not strict JSON\n")

    def test_a_config_that_is_missing_or_a_link_is_refused(self):
        code, out, err = self.plan(
            "demo", "--plan", "--config", str(self.home / "cfg" / "absent"),
            permission_probes=ALL_PASS)
        self.assertEqual(
            (code, err),
            (1, "llmtool: PLAN_CONFIG_INVALID\n"
                "llmtool: the config file does not exist\n"))

        target = self.write_config()
        link = self.home / "cfg" / "link.json"
        link.symlink_to(target)
        code, out, err = self.plan(
            "demo", "--plan", "--config", str(link),
            permission_probes=ALL_PASS)
        self.assertEqual(
            (code, err),
            (1, "llmtool: PLAN_CONFIG_INVALID\n"
                "llmtool: the config file is not a regular file\n"))

    def test_a_config_inside_the_repository_or_workspace_is_refused(self):
        for directory in (self.repo, self.work, self.tasks):
            with self.subTest(directory=directory.name):
                path = self.write_config(path=directory / "config.json")
                code, out, err = self.plan(
                    "demo", "--plan", "--config", str(path),
                    permission_probes=ALL_PASS)
                self.assertEqual(code, 1)
                self.assertEqual(
                    err,
                    "llmtool: PLAN_CONFIG_INVALID\n"
                    "llmtool: the config file lies inside a folder of the "
                    "project\n")

    def test_an_invalid_trust_value_is_refused_with_its_trust_code(self):
        self.write_config(self.config(target_branch="bad branch"))
        code, out, err = self.plan(
            "demo", "--plan", "--config", str(self.config_path),
            permission_probes=ALL_PASS)
        self.assertEqual(code, 1)
        self.assertEqual(
            err,
            "llmtool: TRUST_SCHEMA_INVALID\n"
            "llmtool: the value of field target_branch was refused\n")
        self.assertEqual(self.calls, [])


class RefusalReasonTests(RegisterPlanBase):
    """One further refusal line gives the reason without showing values."""

    SAMPLE = "quiet meadow lantern"
    UNKNOWN_NAME = "harbor viola quilt"

    def assert_both_forms(self, expected_code, expected_reason, *,
                          config_path=None, seams=None, hidden=()):
        path = self.config_path if config_path is None else config_path
        seams = {} if seams is None else seams
        for form, argv in (
                ("plan", ("demo", "--plan", "--config", str(path))),
                ("apply", ("demo", "--apply", "--config", str(path),
                           "--plan-digest", "0" * 64))):
            with self.subTest(form=form):
                code, out, err = self.plan(*argv, **seams)
                self.assertEqual(code, 1)
                self.assertEqual(out, "")
                self.assertEqual(
                    err,
                    "llmtool: " + expected_code + "\n"
                    "llmtool: " + expected_reason + "\n")
                for text in hidden:
                    self.assertNotIn(text, err)

    def test_config_file_faults_have_their_own_reason_in_both_forms(self):
        absent = self.home / "cfg" / "absent.json"
        self.assert_both_forms(
            "PLAN_CONFIG_INVALID", "the config file does not exist",
            config_path=absent)

        directory = self.home / "cfg" / "folder.json"
        directory.mkdir()
        directory.chmod(0o700)
        self.assert_both_forms(
            "PLAN_CONFIG_INVALID", "the config file is not a regular file",
            config_path=directory)

        path = self.write_config()
        with mock.patch.object(
                project_register_plan.os, "geteuid",
                return_value=os.geteuid() + 1):
            self.assert_both_forms(
                "PLAN_CONFIG_INVALID",
                "the config file belongs to another user",
                config_path=path)
        for mode in (0o620, 0o602):
            with self.subTest(mode=oct(mode)):
                path.chmod(mode)
                self.assert_both_forms(
                    "PLAN_CONFIG_INVALID",
                    "the config file may be written to by group or others",
                    config_path=path)
        path.chmod(0o600)

        self.write_config(raw=b"")
        self.assert_both_forms(
            "PLAN_CONFIG_INVALID", "the config file is empty")
        self.write_config(raw=b"{" + b" " * trust.MAX_TRUST_BYTES + b"}")
        self.assert_both_forms(
            "PLAN_CONFIG_INVALID", "the config file is too large")

    def test_half_declaration_has_its_own_reason_in_both_forms(self):
        for extra in ({"data_class": "PUBLIC"},
                      {"allowed_providers": ["claude"]}):
            with self.subTest(extra=extra):
                self.write_config(self.config(**extra))
                self.assert_both_forms(
                    "PLAN_CONFIG_INVALID",
                    "the config file must give both data_class and "
                    "allowed_providers or neither")

    def test_unknown_field_name_and_unsafe_value_stay_hidden(self):
        document = self.config()
        document[self.UNKNOWN_NAME] = self.SAMPLE
        self.write_config(document)
        self.assert_both_forms(
            "PLAN_CONFIG_INVALID",
            "the config file has an unknown field",
            hidden=(self.UNKNOWN_NAME, self.SAMPLE))

    def test_observed_field_is_named_and_its_value_stays_hidden(self):
        for name in ("project_id", "schema_version",
                     "repository_identity", "root_identity"):
            with self.subTest(field=name):
                document = self.config()
                document[name] = self.SAMPLE
                self.write_config(document)
                self.assert_both_forms(
                    "PLAN_CONFIG_INVALID",
                    "the field " + name +
                    " is set by llmtool and cannot be supplied",
                    hidden=(self.SAMPLE,))

    def test_trust_schema_reasons_name_fields_and_hide_values(self):
        permissions = self.config()["permissions"]
        permissions["merge"] = self.SAMPLE
        cases = (
            ("target_branch", self.config(target_branch=self.SAMPLE),
             "the value of field target_branch was refused"),
            ("permissions", self.config(permissions=permissions),
             "the value of field permissions was refused"),
            ("github_identity",
             self.config(github_identity={"login": self.SAMPLE,
                                          "user_id": 7}),
             "the value of field github_identity was refused"),
            ("data_class",
             self.config(data_class=self.SAMPLE,
                         allowed_providers=["claude"]),
             "the value of field data_class was refused"),
            ("allowed_providers",
             self.config(data_class="PUBLIC",
                         allowed_providers=[self.SAMPLE]),
             "the value of field allowed_providers was refused"),
            ("repository",
             self.config(repository={"slug": SLUG,
                                     "allowed_origins": [self.SAMPLE]}),
             "the value of one of the fields canonical_root, "
             "workspace_root, tasks_root, repository, ci_trust or tools "
             "was refused"),
        )
        for label, document, reason in cases:
            with self.subTest(field=label):
                self.write_config(document)
                self.assert_both_forms(
                    "TRUST_SCHEMA_INVALID", reason, hidden=(self.SAMPLE,))

    def test_git_refusal_of_target_branch_names_the_field_and_hides_it(self):
        branch = "quiet..meadow..lantern"
        self.write_config(self.config(target_branch=branch))
        self.assert_both_forms(
            "TRUST_SCHEMA_INVALID",
            "the value of field target_branch was refused",
            seams={"check_ref_format": lambda name, project: False},
            hidden=(branch,))


class RefFormatTests(RegisterPlanBase):
    """The target branch must pass Git's ref-format rule, not only a pattern."""

    def run_branch(self, branch, reader=_fake_ref_format):
        asked = []

        def recording(name, project):
            asked.append((name, project["tools"]["git"]))
            return reader(name, project)

        self.write_config(self.config(target_branch=branch))
        before = _snapshot(self.home)
        result = self.plan(
            "demo", "--plan", "--config", str(self.config_path),
            permission_probes=ALL_PASS, check_ref_format=recording)
        self.assertEqual(_snapshot(self.home), before)
        return result, asked

    def test_a_branch_the_pattern_accepts_but_git_rejects_is_refused(self):
        for branch in ("feature..x", "feature.lock", "a//b", "a/.b", "a.",
                       "a@{b"):
            with self.subTest(branch=branch):
                self.calls.clear()
                (code, out, err), asked = self.run_branch(branch)
                if "@" in branch:
                    # The character pattern itself refuses "@"; Git is not asked.
                    self.assertEqual(asked, [])
                else:
                    self.assertEqual(asked, [(branch, None)])
                self.assertEqual(code, 1)
                self.assertEqual(out, "")
                self.assertEqual(
                    err,
                    "llmtool: TRUST_SCHEMA_INVALID\n"
                    "llmtool: the value of field target_branch was refused\n")
                # Refused before any Git, origin or GitHub observation.
                self.assertEqual(self.calls, [])

    def test_a_valid_branch_is_asked_once_and_passes(self):
        (code, out, err), asked = self.run_branch("release/1.2")
        self.assertEqual(code, 0, err)
        self.assertEqual(asked, [("release/1.2", None)])

    def test_a_reader_that_fails_or_does_not_accept_refuses(self):
        def raising(name, project):
            raise RuntimeError("synthetic failure")

        for label, reader in (("raises", raising),
                              ("false", lambda name, project: False),
                              ("none", lambda name, project: None),
                              ("truthy", lambda name, project: "yes")):
            with self.subTest(reader=label):
                self.calls.clear()
                (code, out, err), asked = self.run_branch(
                    "main", reader=reader)
                self.assertEqual(code, 1)
                self.assertEqual(
                    err,
                    "llmtool: TRUST_SCHEMA_INVALID\n"
                    "llmtool: the value of field target_branch was refused\n")
                self.assertEqual(self.calls, [])

    def test_the_default_reader_refuses_without_starting_a_process(self):
        from llmtool import project_register_plan

        for project in ({"tools": {"git": "relative/git"}},
                        {"tools": {"git": 7}},
                        {"tools": {}},
                        {}):
            with self.subTest(project=project):
                self.assertIs(
                    project_register_plan._git_check_ref_format(
                        "main", project), False)
        self.assertIs(
            project_register_plan._git_check_ref_format(
                7, {"tools": {"git": None}}), False)


class IdentityRefusalTests(RegisterPlanBase):
    def run_plan(self, **reader_options):
        return self.plan_with_config(
            permission_probes=ALL_PASS, readers=self.readers(**reader_options))

    def test_a_different_github_user_is_refused(self):
        code, out, err = self.run_plan(
            user={"login": "other-user", "user_id": 8})
        self.assertEqual(code, 1)
        self.assertEqual(err, "llmtool: PROJECT_GITHUB_IDENTITY_MISMATCH\n")

    def test_a_failing_repository_query_is_unverified(self):
        readers = self.readers()

        def failing(project):
            def reader(slug):
                raise RuntimeError("synthetic outage")
            return reader

        readers.make_repository_reader = failing
        self.write_config(self.config(tools={
            "git": None, "gh_path": self.gh_folder(), "lsof": None}))
        code, out, err = self.plan(
            "demo", "--plan", "--config", str(self.config_path),
            permission_probes=ALL_PASS, readers=readers)
        self.assertEqual(code, 1)
        self.assertEqual(err, "llmtool: PROJECT_IDENTITY_UNVERIFIED\n")

    def test_a_missing_git_directory_is_unverified(self):
        reason = ("the folder in canonical_root is not the main folder of a "
                  "Git checkout because it holds no .git folder of its own")
        sample = "quietmeadowlantern"
        shutil.rmtree(self.repo / ".git")
        empty_gh = self.gh_folder("empty", with_gh=False)
        self.write_config(self.config(
            github_identity={"login": sample, "user_id": 7},
            tools={"git": None, "gh_path": empty_gh, "lsof": None}))
        before = _snapshot(self.home)
        for form, argv in (
                ("plan", ("demo", "--plan")),
                ("apply", ("demo", "--apply",
                           "--plan-digest", "0" * 64))):
            with self.subTest(form=form):
                code, out, err = self.plan(
                    *argv, "--config", str(self.config_path),
                    permission_probes=ALL_PASS)
                self.assertEqual(code, 1)
                self.assertEqual(out, "")
                self.assertEqual(
                    err,
                    "llmtool: PROJECT_IDENTITY_UNVERIFIED\n"
                    "llmtool: " + reason + "\n")
                self.assertNotIn(str(self.repo), err)
                self.assertNotIn(empty_gh, err)
                self.assertNotIn("gh", err)
                self.assertNotIn(sample, err)
        self.assertEqual(_snapshot(self.home), before)

    def test_a_wrong_git_top_level_is_refused(self):
        readers = self.readers()
        real = readers.make_git_reader

        def wrong_top_level(project):
            reader = real(project)

            def git_reader(*args):
                if args == ("rev-parse", "--show-toplevel"):
                    return "/synthetic/elsewhere\n"
                return reader(*args)
            return git_reader

        readers.make_git_reader = wrong_top_level
        code, out, err = self.plan_with_config(
            permission_probes=ALL_PASS, readers=readers)
        self.assertEqual(code, 1)
        self.assertEqual(err, "llmtool: TRUST_REPOSITORY_INVALID\n")


class IdentityGhHintTests(RegisterPlanBase):
    """A missing gh is named in one more line of a PROJECT_IDENTITY_UNVERIFIED
    refusal, coming from the same search rule as the registration readers."""

    def failing_readers(self):
        readers = self.readers()

        def failing(project):
            def reader(slug):
                raise RuntimeError("synthetic outage")
            return reader

        readers.make_repository_reader = failing
        return readers

    def write_gh_config(self, gh_path):
        self.write_config(self.config(tools={
            "git": None, "gh_path": gh_path, "lsof": None}))

    def run_failing_plan(self, *argv):
        return self.plan(
            *argv, "--config", str(self.config_path),
            permission_probes=ALL_PASS, readers=self.failing_readers())

    def refusal(self, config_path):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            status = project_cli._register_refusal(
                TrustError("PROJECT_IDENTITY_UNVERIFIED"),
                str(self.home), str(config_path))
        return status, out.getvalue(), err.getvalue()

    def test_a_missing_gh_adds_one_line_with_the_searched_folders(self):
        empty = self.gh_folder("empty", with_gh=False)
        self.write_gh_config(empty)
        before = _snapshot(self.home)
        for argv in (("demo", "--plan"),
                     ("demo", "--apply", "--plan-digest", "0" * 64)):
            with self.subTest(argv=argv):
                code, out, err = self.run_failing_plan(*argv)
                lines = err.splitlines()
                self.assertEqual(code, 1)
                self.assertEqual(out, "")
                self.assertEqual(lines[0],
                                 "llmtool: PROJECT_IDENTITY_UNVERIFIED")
                self.assertEqual(len(lines), 2)
                self.assertIn(empty, lines[1])
                self.assertIn("gh_path", lines[1])
                self.assertIn("tools", lines[1])
                self.assertIn("project's config file", lines[1])
                self.assertIn("colon-separated", lines[1])
                self.assertNotIn("PATH", lines[1])
        self.assertEqual(_snapshot(self.home), before)

    def test_a_stand_in_gh_adds_no_line(self):
        with_gh = self.gh_folder(with_gh=True)
        self.write_gh_config(with_gh)
        code, out, err = self.run_failing_plan("demo", "--plan")
        self.assertEqual((code, out, err),
                         (1, "", "llmtool: PROJECT_IDENTITY_UNVERIFIED\n"))

    def test_a_config_list_is_searched_in_order_and_named(self):
        empty = self.gh_folder("empty", with_gh=False)
        with_gh = self.gh_folder(with_gh=True)
        search = empty + ":" + with_gh
        self.write_gh_config(search)
        code, out, err = self.run_failing_plan("demo", "--plan")
        self.assertEqual((code, out, err),
                         (1, "", "llmtool: PROJECT_IDENTITY_UNVERIFIED\n"))
        os.remove(Path(with_gh) / "gh")
        code, out, err = self.run_failing_plan("demo", "--plan")
        lines = err.splitlines()
        self.assertEqual(code, 1)
        self.assertEqual(lines[0], "llmtool: PROJECT_IDENTITY_UNVERIFIED")
        self.assertEqual(len(lines), 2)
        self.assertIn(search, lines[1])

    def test_null_gh_path_names_the_fixed_package_list(self):
        fixed = self.gh_folder("fixed", with_gh=False)
        self.write_gh_config(None)
        with mock.patch.object(project_observers.task_completion,
                               "_GH_PATH", fixed):
            code, out, err = self.run_failing_plan("demo", "--plan")
            lines = err.splitlines()
            self.assertEqual(code, 1)
            self.assertEqual(lines[0], "llmtool: PROJECT_IDENTITY_UNVERIFIED")
            self.assertIn(fixed, lines[1])
            self.gh_folder("fixed", with_gh=True)
            code, out, err = self.run_failing_plan("demo", "--plan")
            self.assertEqual((code, out, err),
                             (1, "", "llmtool: PROJECT_IDENTITY_UNVERIFIED\n"))

    def test_no_line_for_an_unsafe_config_value_or_unreadable_config(self):
        for value in ("relative/bin", "",
                      ":" + self.gh_folder("empty", with_gh=False)):
            with self.subTest(gh_path=value):
                self.write_gh_config(value)
                self.assertEqual(
                    self.refusal(self.config_path),
                    (1, "", "llmtool: PROJECT_IDENTITY_UNVERIFIED\n"))
        self.write_gh_config(self.gh_folder("empty2", with_gh=False))
        self.assertEqual(
            self.refusal(self.home / "cfg" / "absent.json"),
            (1, "", "llmtool: PROJECT_IDENTITY_UNVERIFIED\n"))

    def test_a_failing_hint_leaves_the_refusal_as_it_is(self):
        self.write_gh_config(self.gh_folder("empty", with_gh=False))
        with mock.patch.object(project_observers, "missing_gh_line",
                               side_effect=OSError):
            self.assertEqual(
                self.refusal(self.config_path),
                (1, "", "llmtool: PROJECT_IDENTITY_UNVERIFIED\n"))
        with mock.patch.object(project_observers.shutil, "which",
                               side_effect=OSError):
            self.assertEqual(
                self.refusal(self.config_path),
                (1, "", "llmtool: PROJECT_IDENTITY_UNVERIFIED\n"))


class UsageTests(RegisterPlanBase):
    def test_apply_needs_both_a_config_and_a_digest(self):
        self.write_config()
        before = _snapshot(self.home)
        for argv in (("demo", "--apply"),
                     ("--apply",),
                     ("demo", "--apply", "--config", str(self.config_path)),
                     ("demo", "--apply", "--plan-digest", "0" * 64)):
            with self.subTest(argv=argv):
                code, out, err = self.plan(*argv,
                                           permission_probes=ALL_PASS)
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertEqual(
                    err,
                    "llmtool: invalid command or options; use --help\n")
        self.assertEqual(self.calls, [])
        self.assertEqual(_snapshot(self.home), before)

    def test_no_mode_flag_never_prompts_and_needs_input(self):
        code, out, err = self.plan("demo")
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertEqual(err, "llmtool: PROJECT_INPUT_REQUIRED\n")

    def test_plan_needs_a_config_and_takes_no_digest(self):
        for argv in (("demo", "--plan"),
                     ("demo", "--plan", "--config", "x",
                      "--plan-digest", "0" * 64)):
            with self.subTest(argv=argv):
                code, out, err = self.plan(*argv)
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertEqual(
                    err, "llmtool: invalid command or options; use --help\n")

    def test_plan_and_apply_together_are_a_parse_error(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as caught:
                cli.parser_for_cli().parse_args(
                    ["project", "register", "demo", "--plan", "--apply"])
        self.assertEqual(caught.exception.code, 2)


class RegisterCommandProcessTests(RegisterPlanBase):
    def setUp(self):
        super().setUp()
        self.env = {
            "PYTHONUSERBASE": site.getuserbase(),
            "HOME": str(self.home),
            "PATH": os.environ.get("PATH", ""),
            "PYTHONIOENCODING": "utf-8",
            "PYTHONDONTWRITEBYTECODE": "1",
        }

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(ENTRYPOINT), *args],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, cwd=str(self.home), env=self.env,
            timeout=20, check=False,
        )

    def test_apply_refuses_a_bad_config_without_a_terminal(self):
        # Warm any platform housekeeping so the measured run is judged alone.
        self.run_cli("project", "register", "--help")
        before = _snapshot(self.home)
        result = self.run_cli(
            "project", "register", "demo", "--apply",
            "--config", str(self.home / "absent.json"),
            "--plan-digest", "0" * 64)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, b"")
        self.assertEqual(
            result.stderr,
            b"llmtool: PLAN_CONFIG_INVALID\n"
            b"llmtool: the config file does not exist\n")
        self.assertEqual(_snapshot(self.home), before)

    def test_plan_and_apply_together_exit_2_through_the_entry_point(self):
        result = self.run_cli(
            "project", "register", "demo", "--plan", "--apply")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, b"")
        self.assertTrue(result.stderr.startswith(b"llmtool:"))

    def test_project_list_is_unchanged_by_the_new_action(self):
        result = self.run_cli("project", "list", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout), {"schema_version": 1, "projects": []})


if __name__ == "__main__":
    unittest.main()
