"""Real readers for ``project_mutation_preflight`` (design section 3.2).

Boundary: the readers make read-only GET requests to the GitHub API with the
AI identity environment, plus allowlisted read-only git queries; they make no
writes, keep no cache and put no values in errors.

Each ``make_*`` function returns one reader that can be passed to
``verify_project_mutation_preflight`` under the matching keyword.

Contract:

``make_git_reader(project)`` -> ``git_reader(*args)``
    Accepts only these argument vectors, matched exactly:

    - ``rev-parse --show-toplevel``
    - ``rev-parse --path-format=absolute --git-common-dir``
    - ``rev-parse --absolute-git-dir``

    Runs ``git -c core.hooksPath=/dev/null -C <canonical_root> <args>`` and
    returns the standard output text, unstripped. Any other vector is refused
    before a process starts. Failure code: ``TrustError``
    ``TRUST_REPOSITORY_INVALID``.

``make_origin_urls_reader(project)`` -> ``origin_urls_reader()``
    Runs ``remote get-url --all origin`` and then
    ``remote get-url --push --all origin`` in the same way and returns
    ``(fetch_urls, push_urls)``, two lists with one unmodified string per
    output line. Empty output gives an empty list, which the check refuses.
    Failure code: ``TrustError`` ``TRUST_REPOSITORY_INVALID``.

``make_repository_reader(project)`` -> ``repository_reader(slug)``
    Makes one GitHub API ``GET repos/<slug>`` call and returns a mapping with
    exactly ``host`` (always ``github.com``, the host the call is pinned to),
    ``repository_id`` and ``slug``. A malformed slug is refused before a
    process starts. Failure code: ``TrustError``
    ``PROJECT_IDENTITY_UNVERIFIED``.

``make_github_user_reader(project)`` -> ``github_user_reader()``
    Makes one GitHub API ``GET user`` call and returns a mapping with exactly
    ``login`` and ``user_id``. Failure code: ``ProjectGitHubUserError``
    ``PROJECT_IDENTITY_UNVERIFIED``.

``project`` is the selected project's validated trust mapping. The Git readers
use ``project["canonical_root"]`` and ``project["tools"]["git"]``; when that
entry is ``None`` they use ``/usr/bin/git``, as ``trust.verify_repository``
does, with the same isolated Git environment.

The GitHub readers find ``gh`` only in a trusted directory list: the project's
``tools["gh_path"]`` (a colon-separated list that ``trust.py`` validates) when
it is set, otherwise the package's fixed ``task_completion._GH_PATH``, read at
call time and not copied. They run ``gh`` by its absolute path with the child
``PATH`` set to that same list; the caller ``PATH`` and any project-controlled
lookup are never used, for the login check as well as for the API call. When
no ``gh`` is found there, the reader refuses before any process starts.

The GitHub readers take their environment from
``ai_github_exec.verified_ai_env``, which isolates the AI GitHub configuration,
drops inherited GitHub variables and verifies the AI login; only ``PATH`` is
then replaced by the trusted list. When the helper refuses, the reader
refuses: there is no fallback to any other credential. ``base_env`` and
``home`` are passed to that helper unchanged.

Concurrent reader calls verify one at a time, and each API call uses only the
environment that its own login check ran with. If a caller outside this module
fills the helper's cache during a verification, so that the reader's own check
does not run, the reader refuses.

Every process is started without a shell, with standard input from the null
device and a bounded timeout; standard error is not kept by these readers.
``runner`` replaces ``subprocess.run``. Nothing is cached: each reader call
reads its inputs and runs its commands again, and the helper's verified
environment cache is cleared before and after each use. Nothing is printed or
persisted, and errors carry only the fixed code.
"""

from __future__ import annotations

from collections.abc import Mapping
import json
import os
import shutil
import subprocess
import threading

from . import ai_github_exec, task_completion, trust
from .project_github_user import ProjectGitHubUserError
from .trust import TrustError

_REPOSITORY_INVALID = "TRUST_REPOSITORY_INVALID"
_IDENTITY_UNVERIFIED = "PROJECT_IDENTITY_UNVERIFIED"

_DEFAULT_GIT = "/usr/bin/git"
_GIT_TIMEOUT = 10
_GH_TIMEOUT = 30
_GITHUB_HOST = "github.com"

_GIT_QUERIES = frozenset({
    ("rev-parse", "--show-toplevel"),
    ("rev-parse", "--path-format=absolute", "--git-common-dir"),
    ("rev-parse", "--absolute-git-dir"),
})
_FETCH_URLS_QUERY = ("remote", "get-url", "--all", "origin")
_PUSH_URLS_QUERY = ("remote", "get-url", "--push", "--all", "origin")

# Serializes these readers' use of the helper's process-wide cache.
_VERIFY_LOCK = threading.Lock()


def _run_text(runner, argv, env, timeout):
    """Return one command's UTF-8 standard output, or ``None`` on any failure."""
    if runner is None:
        runner = subprocess.run
    try:
        result = runner(
            argv,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            shell=False,
            check=False,
        )
        if result.returncode != 0:
            return None
        return result.stdout.decode("utf-8")
    except Exception:
        return None


def _git_env():
    """Return the isolated Git environment of ``trust.verify_repository``."""
    return {"PATH": "/usr/bin:/bin", "HOME": os.devnull, "LC_ALL": "C",
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0",
            "GIT_PAGER": "cat", "PAGER": "cat"}


def _absolute_path(value):
    return type(value) is str and os.path.isabs(value)


def _git_output(project, query, runner):
    """Run one fixed Git query on the project's canonical root."""
    try:
        root = project["canonical_root"]
        tools = project["tools"]
        configured = tools["git"] if isinstance(tools, Mapping) else False
    except Exception:
        raise TrustError(_REPOSITORY_INVALID) from None
    executable = _DEFAULT_GIT if configured is None else configured
    if not _absolute_path(root) or not _absolute_path(executable):
        raise TrustError(_REPOSITORY_INVALID)
    output = _run_text(
        runner,
        [executable, "-c", "core.hooksPath=/dev/null", "-C", root, *query],
        _git_env(),
        _GIT_TIMEOUT,
    )
    if output is None:
        raise TrustError(_REPOSITORY_INVALID)
    return output


def make_git_reader(project, *, runner=None):
    """Return ``git_reader(*args)`` limited to the fixed read-only queries."""

    def git_reader(*args):
        if (any(type(item) is not str for item in args)
                or args not in _GIT_QUERIES):
            raise TrustError(_REPOSITORY_INVALID)
        return _git_output(project, args, runner)

    return git_reader


def _lines(text):
    if text.endswith("\n"):
        text = text[:-1]
    return text.split("\n") if text else []


def make_origin_urls_reader(project, *, runner=None):
    """Return ``origin_urls_reader()`` for origin's fetch and push URLs."""

    def origin_urls_reader():
        fetch = _git_output(project, _FETCH_URLS_QUERY, runner)
        push = _git_output(project, _PUSH_URLS_QUERY, runner)
        return _lines(fetch), _lines(push)

    return origin_urls_reader


def _gh_search_path(project):
    """Return the validated folder list searched for ``gh``, or ``None``."""
    try:
        tools = project["tools"]
        configured = tools["gh_path"] if isinstance(tools, Mapping) else False
    except Exception:
        return None
    if configured is None:
        configured = task_completion._GH_PATH
    if type(configured) is not str:
        return None
    parts = configured.split(":")
    if not 1 <= len(parts) <= 6 or not all(_absolute_path(p) for p in parts):
        return None
    return configured


def _trusted_gh(project):
    """Return ``(absolute gh path, trusted PATH list)``, or ``None``."""
    configured = _gh_search_path(project)
    if configured is None:
        return None
    gh = shutil.which("gh", path=configured)
    if not _absolute_path(gh):
        return None
    return gh, configured


def missing_gh_line(project):
    """Return the hint line when no ``gh`` is in the searched folders.

    The searched folders come from the same rule as ``_trusted_gh``: the
    project's ``tools["gh_path"]`` list, or the package's fixed
    ``task_completion._GH_PATH`` when that value is ``None``.  There is no
    line for an unsafe value, when ``gh`` is found, or on any error.
    """
    try:
        configured = _gh_search_path(project)
        if configured is None:
            return None
        if _absolute_path(shutil.which("gh", path=configured)):
            return None
        return ("llmtool: gh was not found in the searched folders: " +
                configured + "; set gh_path under tools in the project's "
                "config file to a colon-separated list of folders that "
                "contain gh")
    except Exception:
        return None


def _own_verified_env(base_env, home, run, gh, search_path):
    """Return the environment verified by this call, or ``None``.

    The helper keeps one process-wide result. The lock stops these readers from
    sharing it. A caller outside this module does not take the lock, so the
    helper's return value is not used: the result is the environment that this
    call's own login check ran with. If that check did not run, because another
    result was already cached, the call fails. The helper starts ``gh`` by
    name with the caller ``PATH``; the wrapper runs the trusted absolute
    ``gh`` with the trusted ``PATH`` instead.
    """
    checked = []

    def login_runner(argv, **kwargs):
        env = dict(kwargs["env"], PATH=search_path)
        checked.append(dict(env))
        return run([gh, *argv[1:]], **dict(kwargs, env=env))

    with _VERIFY_LOCK:
        # Verify afresh and leave nothing behind.
        ai_github_exec.clear_verified_ai_env_cache()
        try:
            ai_github_exec.verified_ai_env(
                base_env=base_env, home=home, runner=login_runner
            )
        except Exception:
            return None
        finally:
            ai_github_exec.clear_verified_ai_env_cache()
    return checked[0] if len(checked) == 1 else None


def _github_object(project, path, jq, *, base_env, home, runner):
    """Return one GitHub API result object, or ``None`` on any failure."""
    run = subprocess.run if runner is None else runner
    trusted = _trusted_gh(project)
    if trusted is None:
        return None
    gh, search_path = trusted
    env = _own_verified_env(base_env, home, run, gh, search_path)
    if env is None:
        return None
    output = _run_text(
        run,
        [gh, "api", "--hostname", _GITHUB_HOST, "--method", "GET", path,
         "--jq", jq],
        env,
        _GH_TIMEOUT,
    )
    if output is None:
        return None
    try:
        value = json.loads(output)
    except (ValueError, RecursionError):
        return None
    return value if type(value) is dict else None


def _valid_slug(slug):
    return (type(slug) is str and trust._SLUG.fullmatch(slug) is not None
            and slug.split("/", 1)[1] not in (".", ".."))


def _positive_int(value):
    return type(value) is int and value > 0


def make_repository_reader(project, *, base_env=None, home=None, runner=None):
    """Return ``repository_reader(slug)`` for a fresh repository observation."""

    def repository_reader(slug):
        if not _valid_slug(slug):
            raise TrustError(_IDENTITY_UNVERIFIED)
        value = _github_object(
            project,
            "repos/" + slug,
            "{id: .id, full_name: .full_name}",
            base_env=base_env,
            home=home,
            runner=runner,
        )
        if (value is None or not _positive_int(value.get("id"))
                or type(value.get("full_name")) is not str):
            raise TrustError(_IDENTITY_UNVERIFIED)
        return {
            "host": _GITHUB_HOST,
            "repository_id": value["id"],
            "slug": value["full_name"],
        }

    return repository_reader


def make_github_user_reader(project, *, base_env=None, home=None, runner=None):
    """Return ``github_user_reader()`` for a fresh authenticated user probe."""

    def github_user_reader():
        value = _github_object(
            project,
            "user",
            "{login: .login, id: .id}",
            base_env=base_env,
            home=home,
            runner=runner,
        )
        if (value is None or not _positive_int(value.get("id"))
                or type(value.get("login")) is not str):
            raise ProjectGitHubUserError(_IDENTITY_UNVERIFIED)
        return {"login": value["login"], "user_id": value["id"]}

    return github_user_reader


__all__ = [
    "make_git_reader",
    "make_github_user_reader",
    "make_origin_urls_reader",
    "make_repository_reader",
    "missing_gh_line",
]
