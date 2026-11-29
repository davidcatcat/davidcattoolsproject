"""Build and verify an isolated Owner GitHub environment without caching."""

import os
from pathlib import Path

from llmtool.github_identity import ai_gh_config_dir, ai_login, owner_login


class OwnerIdentityError(Exception):
    """An Owner GitHub identity precondition was not met."""

    code = "OWNER_IDENTITY_ERROR"

    def __init__(self, code):
        super().__init__(code)
        self.code = str(code)


def _validate_owner_config_dir(owner_gh_config_dir, base_env, ai_config_dir=None):
    """Validate that ``owner_gh_config_dir`` is an existing directory and not AI config."""
    if not owner_gh_config_dir:
        raise OwnerIdentityError("OWNER_GH_CONFIG_MISSING")

    try:
        raw_path = os.fspath(owner_gh_config_dir)
    except TypeError:
        raise OwnerIdentityError("OWNER_GH_CONFIG_MISSING") from None

    if not isinstance(raw_path, str) or not raw_path:
        raise OwnerIdentityError("OWNER_GH_CONFIG_MISSING")

    config_path = Path(raw_path)
    if not config_path.is_absolute() or not config_path.is_dir():
        raise OwnerIdentityError("OWNER_GH_CONFIG_MISSING")

    resolved_owner = os.path.realpath(config_path)
    forbidden_ai_dirs = []

    if ai_config_dir is not None:
        try:
            ai_raw = os.fspath(ai_config_dir)
        except TypeError:
            ai_raw = None
        if isinstance(ai_raw, str) and ai_raw:
            forbidden_ai_dirs.append(os.path.realpath(ai_raw))

    home = base_env.get("HOME") or str(Path.home())
    try:
        forbidden_ai_dirs.append(os.path.realpath(ai_gh_config_dir(home)))
    except ValueError:
        pass

    if resolved_owner in forbidden_ai_dirs:
        raise OwnerIdentityError("OWNER_GH_CONFIG_MISSING")

    return str(config_path)


def owner_github_env(owner_gh_config_dir, base_env=None, ai_config_dir=None):
    """Return an environment configured for Owner ``gh`` operations."""
    source_env = os.environ if base_env is None else base_env
    validated_dir = _validate_owner_config_dir(
        owner_gh_config_dir,
        source_env,
        ai_config_dir=ai_config_dir,
    )

    env = dict(source_env)
    for name in tuple(env):
        if name.startswith(("GH_", "GITHUB_")):
            del env[name]
    env["GH_CONFIG_DIR"] = validated_dir
    return env


def verified_owner_env(
    owner_gh_config_dir,
    login_probe,
    expected_owner_login=None,
    expected_ai_login=None,
    base_env=None,
    ai_config_dir=None,
):
    """Build and freshly verify an Owner ``gh`` environment via ``login_probe``."""
    env = owner_github_env(
        owner_gh_config_dir,
        base_env=base_env,
        ai_config_dir=ai_config_dir,
    )

    if not callable(login_probe):
        raise OwnerIdentityError("OWNER_GH_LOGIN_MISMATCH")

    try:
        raw_login = login_probe(dict(env))
    except Exception:
        raise OwnerIdentityError("OWNER_GH_LOGIN_MISMATCH") from None

    if isinstance(raw_login, bytes):
        try:
            login = raw_login.decode("utf-8").rstrip("\r\n")
        except UnicodeDecodeError:
            raise OwnerIdentityError("OWNER_GH_LOGIN_MISMATCH") from None
    elif isinstance(raw_login, str):
        login = raw_login.rstrip("\r\n")
    else:
        raise OwnerIdentityError("OWNER_GH_LOGIN_MISMATCH")

    target_owner = owner_login() if expected_owner_login is None else expected_owner_login
    target_ai = ai_login() if expected_ai_login is None else expected_ai_login

    if (
        not login
        or not isinstance(target_owner, str)
        or not target_owner
        or login == target_ai
        or login != target_owner
    ):
        raise OwnerIdentityError("OWNER_GH_LOGIN_MISMATCH")

    return dict(env)
