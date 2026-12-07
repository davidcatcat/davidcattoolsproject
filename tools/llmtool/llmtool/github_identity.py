"""Trusted GitHub account identities and the isolated AI gh config location.

The Owner and AI logins come only from the trusted repository configuration
(``github_logins`` in trust.json, read through the trust loader). Nothing here
names a login. A missing or invalid trusted value fails closed with the one
fixed ``GitHubIdentityError.code``, which never carries an input value.

This file must stay loadable as a standalone file by path (the local monitor
does that without importing the llmtool package), so it uses no package-relative
import: the sibling ``trust.py`` is loaded by path in that case.
"""

from dataclasses import dataclass
import importlib
import importlib.util
from pathlib import Path
import re
import sys


_GITHUB_LOGIN_PATTERN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?")
_STANDALONE_TRUST_NAME = "_llmtool_github_identity_trust"
_standalone_trust = None


class GitHubIdentityError(Exception):
    """A trusted GitHub identity is missing or invalid."""

    code = "GITHUB_IDENTITY_INVALID"


@dataclass(frozen=True)
class GitHubIdentity:
    owner_login: str
    ai_login: str
    ai_gh_config_dir: str


def _trust_module():
    """Return the trust module: the package one, or the sibling file by path."""
    global _standalone_trust
    if __package__:
        return importlib.import_module(__package__ + ".trust")
    if _standalone_trust is None:
        path = Path(__file__).resolve().with_name("trust.py")
        spec = importlib.util.spec_from_file_location(_STANDALONE_TRUST_NAME, path)
        if spec is None or spec.loader is None:
            raise ImportError("trust module unavailable")
        module = importlib.util.module_from_spec(spec)
        sys.modules[_STANDALONE_TRUST_NAME] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            sys.modules.pop(_STANDALONE_TRUST_NAME, None)
            raise
        _standalone_trust = module
    return _standalone_trust


def _trusted_logins():
    """Return the validated ``(owner, ai)`` pair from the trusted configuration."""
    try:
        logins = _trust_module().load_trust().github_logins
        owner, ai = logins["owner"], logins["ai"]
    except Exception:
        # Missing key, unreadable trust or any loader failure: one fixed code,
        # with no trust detail and no input value.
        raise GitHubIdentityError(GitHubIdentityError.code) from None
    if (type(owner) is not str or type(ai) is not str or owner == ai
            or _GITHUB_LOGIN_PATTERN.fullmatch(owner) is None
            or _GITHUB_LOGIN_PATTERN.fullmatch(ai) is None):
        raise GitHubIdentityError(GitHubIdentityError.code)
    return owner, ai


def owner_login():
    """Return the trusted owner GitHub login, or refuse."""
    return _trusted_logins()[0]


def ai_login():
    """Return the trusted AI GitHub login, or refuse."""
    return _trusted_logins()[1]


def ai_gh_config_dir(home):
    """Return the AI-only gh config directory below an absolute home path."""
    try:
        home_path = Path(home)
    except TypeError:
        raise ValueError("home must be an absolute path") from None
    if not home_path.is_absolute():
        raise ValueError("home must be an absolute path")
    return str(home_path / ".config" / "gh-ai")


def ai_github_env(base_env, home):
    """Return an environment isolated for AI GitHub and Git credentials."""
    env = dict(base_env)
    for name in tuple(env):
        if (name.startswith(("GH_", "GITHUB_", "GIT_CONFIG_KEY_",
                             "GIT_CONFIG_VALUE_", "SSH_", "GIT_TRACE"))
                or name in ("GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT",
                            "GIT_ASKPASS", "GIT_SSH_COMMAND", "GIT_SSH",
                            "GIT_SSH_VARIANT", "GIT_CONFIG_GLOBAL",
                            "GIT_CONFIG_SYSTEM", "GIT_CURL_VERBOSE")):
            # The SSH_ prefix also removes SSH_AUTH_SOCK, keeping default agent keys out.
            del env[name]

    env["GH_CONFIG_DIR"] = ai_gh_config_dir(home)
    env["GIT_CONFIG_COUNT"] = "3"
    env["GIT_CONFIG_KEY_0"] = "credential.helper"
    env["GIT_CONFIG_VALUE_0"] = ""
    env["GIT_CONFIG_KEY_1"] = "credential.helper"
    env["GIT_CONFIG_VALUE_1"] = "!gh auth git-credential"
    env["GIT_CONFIG_KEY_2"] = "url.https://github.com/.insteadOf"
    env["GIT_CONFIG_VALUE_2"] = "git@github.com:"
    return env


def github_identity(home):
    """Return the trusted identities and AI gh config path for ``home``."""
    owner, ai = _trusted_logins()
    return GitHubIdentity(
        owner_login=owner,
        ai_login=ai,
        ai_gh_config_dir=ai_gh_config_dir(home),
    )
