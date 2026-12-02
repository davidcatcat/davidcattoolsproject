"""Build and verify the AI gh environment for one project's AI config directory.

The only filesystem check made here is whether the given config path is a
directory. The login probe is supplied by the caller, and nothing is cached:
every call checks the directory and probes the login again.
"""

import os

from llmtool.ai_github_exec import AiIdentityError
from llmtool.github_identity import _GITHUB_LOGIN_PATTERN, ai_github_env


def project_ai_env(base_env, ai_gh_config_dir, expected_ai_login, login_probe):
    """Return an isolated AI environment after verifying its GitHub login.

    ``ai_gh_config_dir`` must be an absolute ``str`` path to a directory, else
    ``AI_GH_CONFIG_MISSING`` is raised. ``login_probe`` is called with a copy of
    the isolated environment and must return the login as a ``str``. Only an
    exact match to a well-formed ``expected_ai_login`` passes; anything else,
    including a probe exception, raises ``AI_GH_LOGIN_MISMATCH``. Refusals carry
    the code only.
    """
    # A relative path could name a different directory for the probe or command.
    if (type(ai_gh_config_dir) is not str
            or not os.path.isabs(ai_gh_config_dir)
            or not os.path.isdir(ai_gh_config_dir)):
        raise AiIdentityError("AI_GH_CONFIG_MISSING")

    if (type(expected_ai_login) is not str
            or _GITHUB_LOGIN_PATTERN.fullmatch(expected_ai_login) is None):
        raise AiIdentityError("AI_GH_LOGIN_MISMATCH")

    # Reuse the shared isolation rules, then select the project's directory in
    # place of the home-derived one.
    env = ai_github_env(base_env, ai_gh_config_dir)
    env["GH_CONFIG_DIR"] = ai_gh_config_dir

    try:
        login = login_probe(dict(env))
    except Exception:
        login = None

    # Raised outside the handler so no probe detail is chained to the refusal.
    if type(login) is not str or login != expected_ai_login:
        raise AiIdentityError("AI_GH_LOGIN_MISMATCH")

    return env
