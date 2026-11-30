"""Project-scoped cache of verified AI GitHub environments.

This module is pure: it performs no file, Git, ``gh`` or network access, and it
changes no caller. A cached environment is keyed on the project identity, the
configuration revision, the resolved AI ``gh`` configuration directory and the
expected AI login. A lookup is a hit only when all four inputs equal the stored
key; any difference is a miss that drops the entry, so a verified environment
is never returned for another project or configuration.

Refusals carry only a stable code. They never include the rejected value.
"""

from dataclasses import dataclass

INPUT_INVALID = "GITHUB_ENV_CACHE_INPUT_INVALID"


class GitHubEnvCacheError(Exception):
    """A cache key or cached environment was invalid."""

    code = INPUT_INVALID

    def __init__(self, code=INPUT_INVALID):
        super().__init__(code)
        self.code = str(code)


@dataclass(frozen=True)
class GitHubEnvCacheKey:
    """The four inputs that identify one verified AI GitHub environment."""

    project_identity: str
    config_revision: str
    ai_gh_config_dir: str
    expected_ai_login: str


def _require_text(value):
    if not isinstance(value, str) or not value:
        raise GitHubEnvCacheError(INPUT_INVALID) from None
    return value


def make_cache_key(
    project_identity,
    config_revision,
    ai_gh_config_dir,
    expected_ai_login,
):
    """Return a validated cache key, refusing invalid inputs by code only."""
    return GitHubEnvCacheKey(
        project_identity=_require_text(project_identity),
        config_revision=_require_text(config_revision),
        ai_gh_config_dir=_require_text(ai_gh_config_dir),
        expected_ai_login=_require_text(expected_ai_login),
    )


class GitHubEnvCache:
    """Hold at most one verified AI GitHub environment for one project key."""

    def __init__(self):
        self._key = None
        self._env = None

    @property
    def has_entry(self):
        """Whether an environment is currently cached."""
        return self._key is not None

    def get(
        self,
        project_identity,
        config_revision,
        ai_gh_config_dir,
        expected_ai_login,
    ):
        """Return a copy of the cached environment, or ``None`` on a miss.

        A miss drops the entry, so a later lookup must verify and store again.
        An invalid lookup also drops any entry before refusing, so a rejected
        key can never leave a stale environment behind.
        """
        try:
            key = make_cache_key(
                project_identity,
                config_revision,
                ai_gh_config_dir,
                expected_ai_login,
            )
        except GitHubEnvCacheError:
            self.clear()
            raise
        if self._key is not None and self._key == key:
            return dict(self._env)
        self.clear()
        return None

    def store(
        self,
        project_identity,
        config_revision,
        ai_gh_config_dir,
        expected_ai_login,
        env,
    ):
        """Cache a copy of ``env`` under a validated key."""
        key = make_cache_key(
            project_identity,
            config_revision,
            ai_gh_config_dir,
            expected_ai_login,
        )
        try:
            stored = dict(env)
        except (TypeError, ValueError):
            raise GitHubEnvCacheError(INPUT_INVALID) from None
        self._key = key
        self._env = stored

    def clear(self):
        """Drop any cached environment."""
        self._key = None
        self._env = None
