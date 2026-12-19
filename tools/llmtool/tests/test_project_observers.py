"""Tests for the real pre-mutation check readers (#2793).

Every test injects a fake runner: no real git or gh process is started and no
network is used. ``subprocess.run`` itself is patched to fail if reached.
"""

from concurrent.futures import ThreadPoolExecutor
import json
import os
import subprocess
import tempfile
import threading
import traceback
import unittest
from types import SimpleNamespace
from unittest import mock

from llmtool import ai_github_exec, github_identity, project_observers
from llmtool.project_github_user import ProjectGitHubUserError
from llmtool.project_mutation_preflight import verify_project_mutation_preflight
from llmtool.project_root_stat import observe_root_identity
from llmtool.trust import TrustError


SLUG = "example-owner/example-repo"
ORIGIN = "https://github.com/example-owner/example-repo.git"
SSH_ORIGIN = "git@github.com:example-owner/example-repo.git"
REPOSITORY_ID = 1234
USER_ID = 42
MARKER = "private-output-marker"

TOP_LEVEL = ("rev-parse", "--show-toplevel")
COMMON_DIR = ("rev-parse", "--path-format=absolute", "--git-common-dir")
GIT_DIR = ("rev-parse", "--absolute-git-dir")
FETCH_URLS = ("remote", "get-url", "--all", "origin")
PUSH_URLS = ("remote", "get-url", "--push", "--all", "origin")

def _login_argv(gh):
    return (gh, "api", "user", "--jq", ".login")


def _repository_argv(gh):
    return (
        gh, "api", "--hostname", "github.com", "--method", "GET",
        "repos/" + SLUG, "--jq", "{id: .id, full_name: .full_name}",
    )


def _user_argv(gh):
    return (
        gh, "api", "--hostname", "github.com", "--method", "GET",
        "user", "--jq", "{login: .login, id: .id}",
    )


def _make_fake_gh(directory):
    """Create an executable file named gh; it is never run."""
    os.makedirs(directory)
    path = os.path.join(directory, "gh")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("#!/bin/sh\n")
    os.chmod(path, 0o755)
    return path

GIT_ENV = {
    "PATH": "/usr/bin:/bin", "HOME": os.devnull, "LC_ALL": "C",
    "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0",
    "GIT_PAGER": "cat", "PAGER": "cat",
}

# Variable names only; their value is an obvious non-secret marker.
INHERITED_NAMES = (
    "GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN",
    "GITHUB_ENTERPRISE_TOKEN", "GH_HOST", "GH_CONFIG_DIR",
)
INHERITED_VALUE = "inherited-marker"


def _git_argv(root, query, executable="/usr/bin/git"):
    return (executable, "-c", "core.hooksPath=/dev/null", "-C", root) + query


def _ok(text):
    return SimpleNamespace(returncode=0, stdout=text.encode("utf-8"))


class FakeRunner:
    """Answer exact argument vectors and record every call."""

    def __init__(self, responses):
        self.responses = dict(responses)
        self.calls = []

    def __call__(self, argv, **kwargs):
        self.calls.append((tuple(argv), kwargs))
        if tuple(argv) not in self.responses:
            raise AssertionError("unexpected argument vector")
        response = self.responses[tuple(argv)]
        if isinstance(response, BaseException):
            raise response
        return response

    @property
    def vectors(self):
        return [argv for argv, _ in self.calls]


class _ReaderCase(unittest.TestCase):
    def setUp(self):
        github_identity.set_test_login_seam("fixture-owner", "fixture-ai")
        self.addCleanup(github_identity.clear_test_login_seam)
        ai_github_exec.clear_verified_ai_env_cache()
        self.addCleanup(ai_github_exec.clear_verified_ai_env_cache)
        real_process = mock.patch.object(
            subprocess, "run", side_effect=AssertionError("real process")
        )
        real_process.start()
        self.addCleanup(real_process.stop)

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = os.path.realpath(temporary.name)
        self.home = os.path.join(base, "user")
        self.config_dir = os.path.join(self.home, ".config", "gh-ai")
        os.makedirs(self.config_dir)
        self.root = os.path.join(base, "checkout")
        os.makedirs(os.path.join(self.root, ".git"))

        self.trusted_dir = os.path.join(base, "trusted", "bin")
        self.fallback_dir = os.path.join(base, "fallback", "bin")
        self.caller_dir = os.path.join(base, "caller", "bin")
        self.trusted_gh = _make_fake_gh(self.trusted_dir)
        self.fallback_gh = _make_fake_gh(self.fallback_dir)
        self.caller_gh = _make_fake_gh(self.caller_dir)
        self.login_argv = _login_argv(self.trusted_gh)
        self.repository_argv = _repository_argv(self.trusted_gh)
        self.user_argv = _user_argv(self.trusted_gh)

        self.base_env = {
            "HOME": self.home, "PATH": self.caller_dir + ":/usr/bin:/bin",
        }
        self.base_env.update(dict.fromkeys(INHERITED_NAMES, INHERITED_VALUE))
        self.project = {
            "canonical_root": self.root,
            "repository": {"slug": SLUG, "allowed_origins": [ORIGIN, SSH_ORIGIN]},
            "repository_identity": {
                "host": "github.com", "repository_id": REPOSITORY_ID,
            },
            "root_identity": observe_root_identity(self.root),
            "github_identity": {
                "login": github_identity.ai_login(), "user_id": USER_ID,
            },
            "tools": {"git": None, "gh_path": self.trusted_dir, "lsof": None},
        }

    def expected_env(self, base_env, home, search_path=None):
        """The AI identity environment with only PATH replaced."""
        env = github_identity.ai_github_env(base_env, home)
        env["PATH"] = self.trusted_dir if search_path is None else search_path
        return env

    def responses(self):
        git_dir = os.path.join(self.root, ".git")
        return {
            _git_argv(self.root, TOP_LEVEL): _ok(self.root + "\n"),
            _git_argv(self.root, COMMON_DIR): _ok(git_dir + "\n"),
            _git_argv(self.root, GIT_DIR): _ok(git_dir + "\n"),
            _git_argv(self.root, FETCH_URLS): _ok(ORIGIN + "\n"),
            _git_argv(self.root, PUSH_URLS): _ok(SSH_ORIGIN + "\n" + ORIGIN + "\n"),
            self.login_argv: _ok(github_identity.ai_login() + "\n"),
            self.repository_argv: _ok(json.dumps(
                {"id": REPOSITORY_ID, "full_name": SLUG}
            )),
            self.user_argv: _ok(json.dumps(
                {"login": github_identity.ai_login(), "id": USER_ID}
            )),
        }

    def bare_login_runner(self):
        """A runner for code outside this module that starts gh by name."""
        return FakeRunner({
            ("gh", "api", "user", "--jq", ".login"):
                _ok(github_identity.ai_login() + "\n"),
        })

    def repository_reader(self, runner):
        return project_observers.make_repository_reader(
            self.project, base_env=self.base_env, home=self.home, runner=runner
        )

    def user_reader(self, runner):
        return project_observers.make_github_user_reader(
            self.project, base_env=self.base_env, home=self.home, runner=runner
        )

    def assert_bounded_call(self, kwargs, timeout):
        self.assertIs(kwargs["shell"], False)
        self.assertIs(kwargs["check"], False)
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(kwargs["timeout"], timeout)

    def assert_refused(self, error_type, code, call):
        with self.assertRaises(error_type) as raised:
            call()
        error = raised.exception
        self.assertEqual(error.code, code)
        self.assertEqual(str(error), code)
        shown = "".join(traceback.format_exception(
            type(error), error, error.__traceback__
        ))
        self.assertNotIn(MARKER, shown)


class GitReaderTests(_ReaderCase):
    def test_each_allowed_vector_runs_on_the_canonical_root(self):
        for query in (TOP_LEVEL, COMMON_DIR, GIT_DIR):
            with self.subTest(query=query):
                runner = FakeRunner(self.responses())
                reader = project_observers.make_git_reader(
                    self.project, runner=runner
                )
                expected = self.responses()[_git_argv(self.root, query)]
                self.assertEqual(reader(*query), expected.stdout.decode("utf-8"))
                self.assertEqual(runner.vectors, [_git_argv(self.root, query)])
                kwargs = runner.calls[0][1]
                self.assert_bounded_call(kwargs, 10)
                self.assertEqual(kwargs["env"], GIT_ENV)

    def test_trusted_git_path_is_used(self):
        trusted = "/opt/trusted/bin/git"
        self.project["tools"]["git"] = trusted
        argv = _git_argv(self.root, TOP_LEVEL, trusted)
        runner = FakeRunner({argv: _ok(self.root + "\n")})
        reader = project_observers.make_git_reader(self.project, runner=runner)
        self.assertEqual(reader(*TOP_LEVEL), self.root + "\n")
        self.assertEqual(runner.vectors, [argv])

    def test_other_vectors_are_refused_without_a_process(self):
        refused = (
            (),
            ("rev-parse",),
            ("rev-parse", "HEAD"),
            TOP_LEVEL + ("--quiet",),
            ("-C", "elsewhere") + TOP_LEVEL,
            ("config", "--list"),
            ("remote", "get-url", "origin"),
            FETCH_URLS,
            PUSH_URLS,
            ("push", "origin"),
            (["rev-parse"], "--show-toplevel"),
        )
        runner = FakeRunner({})
        reader = project_observers.make_git_reader(self.project, runner=runner)
        for args in refused:
            with self.subTest(args=args):
                self.assert_refused(
                    TrustError, "TRUST_REPOSITORY_INVALID", lambda: reader(*args)
                )
        self.assertEqual(runner.calls, [])

    def test_malformed_project_is_refused_without_a_process(self):
        broken = (
            {},
            {"canonical_root": self.root},
            dict(self.project, tools=None),
            dict(self.project, tools={}),
            dict(self.project, tools={"git": ""}),
            dict(self.project, tools={"git": "git"}),
            dict(self.project, canonical_root="relative"),
            dict(self.project, canonical_root=None),
        )
        runner = FakeRunner({})
        for project in broken:
            with self.subTest(keys=sorted(project)):
                reader = project_observers.make_git_reader(project, runner=runner)
                self.assert_refused(
                    TrustError, "TRUST_REPOSITORY_INVALID",
                    lambda: reader(*TOP_LEVEL),
                )
        self.assertEqual(runner.calls, [])

    def test_timeout_non_zero_exit_and_undecodable_output_are_refused(self):
        failures = (
            subprocess.TimeoutExpired([MARKER], 10, output=MARKER),
            OSError(MARKER),
            SimpleNamespace(returncode=1, stdout=MARKER.encode("ascii")),
            SimpleNamespace(returncode=0, stdout=b"\xff"),
        )
        for failure in failures:
            with self.subTest(failure=type(failure).__name__):
                runner = FakeRunner({_git_argv(self.root, TOP_LEVEL): failure})
                reader = project_observers.make_git_reader(
                    self.project, runner=runner
                )
                self.assert_refused(
                    TrustError, "TRUST_REPOSITORY_INVALID",
                    lambda: reader(*TOP_LEVEL),
                )
                self.assertEqual(len(runner.calls), 1)

    def test_results_are_not_cached(self):
        runner = FakeRunner(self.responses())
        reader = project_observers.make_git_reader(self.project, runner=runner)
        reader(*TOP_LEVEL)
        reader(*TOP_LEVEL)
        self.assertEqual(len(runner.calls), 2)


class OriginUrlsReaderTests(_ReaderCase):
    def reader(self, runner):
        return project_observers.make_origin_urls_reader(
            self.project, runner=runner
        )

    def test_returns_fetch_and_push_lists(self):
        runner = FakeRunner(self.responses())
        self.assertEqual(
            self.reader(runner)(), ([ORIGIN], [SSH_ORIGIN, ORIGIN])
        )
        self.assertEqual(runner.vectors, [
            _git_argv(self.root, FETCH_URLS), _git_argv(self.root, PUSH_URLS),
        ])
        for _, kwargs in runner.calls:
            self.assert_bounded_call(kwargs, 10)
            self.assertEqual(kwargs["env"], GIT_ENV)

    def test_lines_are_not_modified_and_empty_output_is_an_empty_list(self):
        responses = self.responses()
        responses[_git_argv(self.root, FETCH_URLS)] = _ok(" " + ORIGIN + " \n\n")
        responses[_git_argv(self.root, PUSH_URLS)] = _ok("")
        self.assertEqual(
            self.reader(FakeRunner(responses))(),
            ([" " + ORIGIN + " ", ""], []),
        )

    def test_timeout_and_non_zero_exit_of_either_query_are_refused(self):
        failures = (
            subprocess.TimeoutExpired([MARKER], 10, output=MARKER),
            SimpleNamespace(returncode=2, stdout=MARKER.encode("ascii")),
        )
        for query in (FETCH_URLS, PUSH_URLS):
            for failure in failures:
                with self.subTest(query=query, failure=type(failure).__name__):
                    responses = self.responses()
                    responses[_git_argv(self.root, query)] = failure
                    self.assert_refused(
                        TrustError, "TRUST_REPOSITORY_INVALID",
                        self.reader(FakeRunner(responses)),
                    )


class GitHubReaderTests(_ReaderCase):
    def cases(self):
        """Yield each GitHub reader with its API vector and refusal."""
        return (
            ("repository", self.repository_argv, TrustError,
             lambda runner: lambda: self.repository_reader(runner)(SLUG)),
            ("user", self.user_argv, ProjectGitHubUserError,
             lambda runner: lambda: self.user_reader(runner)()),
        )

    def test_repository_reader_returns_only_the_identity_fields(self):
        responses = self.responses()
        responses[self.repository_argv] = _ok(json.dumps(
            {"id": REPOSITORY_ID, "full_name": SLUG, "extra": MARKER}
        ))
        runner = FakeRunner(responses)
        self.assertEqual(self.repository_reader(runner)(SLUG), {
            "host": "github.com",
            "repository_id": REPOSITORY_ID,
            "slug": SLUG,
        })
        self.assertEqual(
            runner.vectors, [self.login_argv, self.repository_argv]
        )

    def test_user_reader_returns_only_login_and_user_id(self):
        runner = FakeRunner(self.responses())
        self.assertEqual(self.user_reader(runner)(), {
            "login": github_identity.ai_login(), "user_id": USER_ID,
        })
        self.assertEqual(runner.vectors, [self.login_argv, self.user_argv])

    def test_environment_is_the_ai_identity_without_inherited_variables(self):
        expected = self.expected_env(self.base_env, self.home)
        for name, argv, _, make in self.cases():
            with self.subTest(reader=name):
                runner = FakeRunner(self.responses())
                make(runner)()
                self.assertEqual(runner.vectors, [self.login_argv, argv])
                for _, kwargs in runner.calls:
                    self.assert_bounded_call(kwargs, 30)
                    env = kwargs["env"]
                    self.assertEqual(env, expected)
                    self.assertEqual(env["GH_CONFIG_DIR"], self.config_dir)
                    self.assertNotIn(INHERITED_VALUE, env.values())
                    for inherited in INHERITED_NAMES:
                        if inherited != "GH_CONFIG_DIR":
                            self.assertNotIn(inherited, env)

    def test_each_call_verifies_afresh_and_leaves_no_cached_environment(self):
        for name, argv, _, make in self.cases():
            with self.subTest(reader=name):
                runner = FakeRunner(self.responses())
                # Another caller fills the helper's cache first.
                ai_github_exec.verified_ai_env(
                    base_env=self.base_env, home=self.home,
                    runner=self.bare_login_runner(),
                )
                call = make(runner)
                call()
                call()
                self.assertEqual(
                    runner.vectors,
                    [self.login_argv, argv, self.login_argv, argv],
                )
                self.assertIsNone(ai_github_exec._verified_env)

    def other_identity(self):
        """Return the base environment and home of a second AI configuration."""
        home = os.path.join(os.path.dirname(self.home), "other-user")
        os.makedirs(os.path.join(home, ".config", "gh-ai"))
        return dict(self.base_env, HOME=home), home

    def test_concurrent_calls_use_their_own_verified_environment(self):
        other_env, other_home = self.other_identity()
        first_runner = FakeRunner(self.responses())
        second_runner = FakeRunner(self.responses())
        first = self.user_reader(first_runner)
        second = project_observers.make_github_user_reader(
            self.project, base_env=other_env, home=other_home,
            runner=second_runner,
        )
        real = ai_github_exec.verified_ai_env
        first_waiting = threading.Event()
        second_cached = threading.Event()
        first_verified = threading.Event()

        def interleaved(base_env=None, home=None, runner=None):
            # Try to let the second call fill the cache after the first call
            # cleared it and before the first call reads it.
            if home == self.home:
                first_waiting.set()
                second_cached.wait(0.5)
                try:
                    return real(base_env=base_env, home=home, runner=runner)
                finally:
                    first_verified.set()
            env = real(base_env=base_env, home=home, runner=runner)
            second_cached.set()
            first_verified.wait(5)
            return env

        with mock.patch.object(ai_github_exec, "verified_ai_env", interleaved):
            with ThreadPoolExecutor(max_workers=2) as pool:
                first_call = pool.submit(first)
                self.assertTrue(first_waiting.wait(5))
                second_call = pool.submit(second)
                first_call.result(timeout=10)
                second_call.result(timeout=10)

        for runner, base_env, home in (
            (first_runner, self.base_env, self.home),
            (second_runner, other_env, other_home),
        ):
            expected = self.expected_env(base_env, home)
            self.assertEqual(
                runner.vectors, [self.login_argv, self.user_argv]
            )
            for _, kwargs in runner.calls:
                self.assertEqual(kwargs["env"], expected)
        self.assertIsNone(ai_github_exec._verified_env)

    def test_environment_cached_by_another_caller_is_refused(self):
        other_env, other_home = self.other_identity()
        real = ai_github_exec.verified_ai_env

        def preempted(**kwargs):
            real(base_env=other_env, home=other_home,
                 runner=self.bare_login_runner())
            return real(**kwargs)

        for name, _, error_type, make in self.cases():
            with self.subTest(reader=name):
                runner = FakeRunner({})
                with mock.patch.object(
                    ai_github_exec, "verified_ai_env", preempted
                ):
                    self.assert_refused(
                        error_type, "PROJECT_IDENTITY_UNVERIFIED", make(runner)
                    )
                self.assertEqual(runner.calls, [])
                self.assertIsNone(ai_github_exec._verified_env)

    def test_replaced_helper_result_is_not_used(self):
        other_env, other_home = self.other_identity()
        replacement = github_identity.ai_github_env(other_env, other_home)
        expected = self.expected_env(self.base_env, self.home)
        real = ai_github_exec.verified_ai_env

        def replaced(**kwargs):
            real(**kwargs)
            return dict(replacement)

        for name, argv, _, make in self.cases():
            with self.subTest(reader=name):
                runner = FakeRunner(self.responses())
                with mock.patch.object(
                    ai_github_exec, "verified_ai_env", replaced
                ):
                    make(runner)()
                self.assertEqual(runner.vectors, [self.login_argv, argv])
                self.assertEqual(runner.calls[1][1]["env"], expected)

    def test_missing_ai_config_refuses_without_any_process(self):
        os.rmdir(self.config_dir)
        for name, _, error_type, make in self.cases():
            with self.subTest(reader=name):
                runner = FakeRunner({})
                self.assert_refused(
                    error_type, "PROJECT_IDENTITY_UNVERIFIED", make(runner)
                )
                self.assertEqual(runner.calls, [])

    def test_failed_login_verification_stops_before_the_api_call(self):
        failures = (
            _ok(MARKER + "\n"),
            SimpleNamespace(returncode=1, stdout=MARKER.encode("ascii")),
            subprocess.TimeoutExpired([MARKER], 30, output=MARKER),
        )
        for name, _, error_type, make in self.cases():
            for failure in failures:
                with self.subTest(reader=name, failure=type(failure).__name__):
                    runner = FakeRunner({self.login_argv: failure})
                    self.assert_refused(
                        error_type, "PROJECT_IDENTITY_UNVERIFIED", make(runner)
                    )
                    self.assertEqual(runner.vectors, [self.login_argv])

    def test_api_timeout_non_zero_exit_and_malformed_output_are_refused(self):
        failures = (
            subprocess.TimeoutExpired([MARKER], 30, output=MARKER),
            OSError(MARKER),
            SimpleNamespace(returncode=1, stdout=MARKER.encode("ascii")),
            SimpleNamespace(returncode=0, stdout=b"\xff"),
            _ok(MARKER),
            _ok("[]"),
            _ok("{}"),
            _ok(json.dumps({"id": True, "login": MARKER, "full_name": MARKER})),
            _ok(json.dumps({"id": 0, "login": MARKER, "full_name": MARKER})),
            _ok(json.dumps({"id": 1, "login": None, "full_name": None})),
        )
        for name, argv, error_type, make in self.cases():
            for index, failure in enumerate(failures):
                with self.subTest(reader=name, failure=index):
                    responses = self.responses()
                    responses[argv] = failure
                    runner = FakeRunner(responses)
                    self.assert_refused(
                        error_type, "PROJECT_IDENTITY_UNVERIFIED", make(runner)
                    )
                    self.assertEqual(runner.vectors, [self.login_argv, argv])

    def test_malformed_slug_is_refused_without_a_process(self):
        runner = FakeRunner({})
        reader = self.repository_reader(runner)
        for slug in (None, "", "owner", "owner/..", "owner/.",
                     "owner/name/extra", "owner/name?query", SLUG + "\n"):
            with self.subTest(slug=slug):
                self.assert_refused(
                    TrustError, "PROJECT_IDENTITY_UNVERIFIED",
                    lambda: reader(slug),
                )
        self.assertEqual(runner.calls, [])


class GhResolutionTests(_ReaderCase):
    """gh comes only from the trusted list (CWE-426), never the caller PATH."""

    def set_gh_path(self, value):
        self.project["tools"]["gh_path"] = value

    def run_both(self, gh):
        """Run both readers over a runner that answers for ``gh``."""
        runner = FakeRunner({
            _login_argv(gh): _ok(github_identity.ai_login() + "\n"),
            _repository_argv(gh): self.responses()[self.repository_argv],
            _user_argv(gh): self.responses()[self.user_argv],
        })
        self.repository_reader(runner)(SLUG)
        self.user_reader(runner)()
        return runner

    def test_set_gh_path_wins_over_the_fallback_and_the_caller_path(self):
        with mock.patch.object(
            project_observers.task_completion, "_GH_PATH", self.fallback_dir
        ):
            runner = self.run_both(self.trusted_gh)
        self.assertEqual(len(runner.calls), 4)
        for argv, kwargs in runner.calls:
            self.assertEqual(argv[0], self.trusted_gh)
            self.assertEqual(kwargs["env"]["PATH"], self.trusted_dir)

    def test_first_directory_of_the_list_that_has_gh_is_used(self):
        empty_dir = os.path.join(os.path.dirname(self.trusted_dir), "empty")
        os.makedirs(empty_dir)
        search = empty_dir + ":" + self.trusted_dir
        self.set_gh_path(search)
        runner = self.run_both(self.trusted_gh)
        for argv, kwargs in runner.calls:
            self.assertEqual(argv[0], self.trusted_gh)
            self.assertEqual(kwargs["env"]["PATH"], search)

    def test_null_gh_path_uses_the_package_fixed_trusted_path(self):
        self.set_gh_path(None)
        with mock.patch.object(
            project_observers.task_completion, "_GH_PATH", self.fallback_dir
        ):
            runner = self.run_both(self.fallback_gh)
        self.assertEqual(len(runner.calls), 4)
        for argv, kwargs in runner.calls:
            self.assertEqual(argv[0], self.fallback_gh)
            self.assertEqual(kwargs["env"]["PATH"], self.fallback_dir)
            self.assertEqual(
                kwargs["env"],
                self.expected_env(self.base_env, self.home, self.fallback_dir),
            )

    def test_fixed_trusted_path_is_the_package_constant_not_a_copy(self):
        self.set_gh_path(None)
        seen = []
        real_which = project_observers.shutil.which

        def which(name, path=None, **kwargs):
            seen.append(path)
            return real_which(name, path=self.fallback_dir, **kwargs)

        runner = FakeRunner(self.responses())
        with mock.patch.object(project_observers.shutil, "which", which):
            with self.assertRaises(TrustError):
                # The fallback gh is not the one the responses name.
                self.repository_reader(runner)(SLUG)
        self.assertEqual(
            seen, [project_observers.task_completion._GH_PATH]
        )

    def test_a_fake_gh_on_the_caller_path_is_never_used(self):
        self.assertIn(self.caller_dir, self.base_env["PATH"])
        runner = self.run_both(self.trusted_gh)
        for argv, kwargs in runner.calls:
            self.assertNotEqual(argv[0], self.caller_gh)
            self.assertNotEqual(argv[0], "gh")
            self.assertNotIn(self.caller_dir, kwargs["env"]["PATH"])

    def test_caller_path_alone_never_supplies_gh(self):
        os.remove(self.trusted_gh)
        for name, _, error_type, make in GitHubReaderTests.cases(self):
            with self.subTest(reader=name):
                runner = FakeRunner({})
                self.assert_refused(
                    error_type, "PROJECT_IDENTITY_UNVERIFIED", make(runner)
                )
                self.assertEqual(runner.calls, [])

    def test_missing_gh_in_the_fallback_path_refuses_without_a_process(self):
        self.set_gh_path(None)
        os.remove(self.fallback_gh)
        with mock.patch.object(
            project_observers.task_completion, "_GH_PATH", self.fallback_dir
        ):
            for name, _, error_type, make in GitHubReaderTests.cases(self):
                with self.subTest(reader=name):
                    runner = FakeRunner({})
                    self.assert_refused(
                        error_type, "PROJECT_IDENTITY_UNVERIFIED", make(runner)
                    )
                    self.assertEqual(runner.calls, [])

    def test_unsafe_gh_path_values_refuse_without_a_process(self):
        for value in ("", "relative/bin", self.trusted_dir + ":", 7,
                      ":".join([self.trusted_dir] * 7)):
            self.set_gh_path(value)
            for name, _, error_type, make in GitHubReaderTests.cases(self):
                with self.subTest(reader=name, value=value):
                    runner = FakeRunner({})
                    self.assert_refused(
                        error_type, "PROJECT_IDENTITY_UNVERIFIED", make(runner)
                    )
                    self.assertEqual(runner.calls, [])

    def test_malformed_tools_entry_refuses_without_a_process(self):
        for tools in (None, {}, "gh"):
            self.project["tools"] = tools
            for name, _, error_type, make in GitHubReaderTests.cases(self):
                with self.subTest(reader=name, tools=tools):
                    runner = FakeRunner({})
                    self.assert_refused(
                        error_type, "PROJECT_IDENTITY_UNVERIFIED", make(runner)
                    )
                    self.assertEqual(runner.calls, [])

    def test_module_docstring_states_the_read_only_boundary(self):
        text = " ".join(project_observers.__doc__.split())
        self.assertIn("read-only GET requests to the GitHub API", text)
        self.assertIn("AI identity environment", text)
        self.assertIn("allowlisted read-only git queries", text)
        self.assertIn("no writes", text)
        self.assertIn("no cache", text)


class PreflightEndToEndTests(_ReaderCase):
    def test_preflight_passes_with_these_readers_over_the_fake_runner(self):
        runner = FakeRunner(self.responses())
        self.assertIs(verify_project_mutation_preflight(
            self.project,
            git_reader=project_observers.make_git_reader(
                self.project, runner=runner
            ),
            origin_urls_reader=project_observers.make_origin_urls_reader(
                self.project, runner=runner
            ),
            repository_reader=self.repository_reader(runner),
            github_user_reader=self.user_reader(runner),
        ), True)
        self.assertEqual(runner.vectors, [
            _git_argv(self.root, TOP_LEVEL),
            _git_argv(self.root, COMMON_DIR),
            _git_argv(self.root, GIT_DIR),
            _git_argv(self.root, FETCH_URLS),
            _git_argv(self.root, PUSH_URLS),
            self.login_argv,
            self.repository_argv,
            self.login_argv,
            self.user_argv,
        ])


if __name__ == "__main__":
    unittest.main()
