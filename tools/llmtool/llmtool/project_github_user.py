"""Compare a probed authenticated GitHub user against a project's recorded identity."""

from collections.abc import Mapping
from dataclasses import dataclass
import re


PROJECT_GITHUB_IDENTITY_MISMATCH = "PROJECT_GITHUB_IDENTITY_MISMATCH"
PROJECT_IDENTITY_UNVERIFIED = "PROJECT_IDENTITY_UNVERIFIED"

_GITHUB_LOGIN_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")


class ProjectGitHubUserError(Exception):
    """Raised when the probed GitHub user is unverified or mismatches."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class ProjectGitHubUser:
    """A GitHub user identity with login and positive integer user_id."""

    login: str
    user_id: int


def _is_valid_login(login):
    return isinstance(login, str) and _GITHUB_LOGIN_PATTERN.fullmatch(login) is not None


def _is_valid_user_id(user_id):
    return isinstance(user_id, int) and not isinstance(user_id, bool) and user_id > 0


def _parse_github_user(value):
    if isinstance(value, ProjectGitHubUser):
        login = value.login
        user_id = value.user_id
    elif isinstance(value, Mapping):
        if "login" not in value or "user_id" not in value:
            raise ProjectGitHubUserError(PROJECT_IDENTITY_UNVERIFIED)
        login = value["login"]
        user_id = value["user_id"]
    else:
        raise ProjectGitHubUserError(PROJECT_IDENTITY_UNVERIFIED)

    if not _is_valid_login(login) or not _is_valid_user_id(user_id):
        raise ProjectGitHubUserError(PROJECT_IDENTITY_UNVERIFIED)

    return ProjectGitHubUser(login=login, user_id=user_id)


def verify_project_github_user(probe, recorded):
    """Verify ``probe`` matches ``recorded`` (login ignoring ASCII case, exact user_id)."""
    recorded_user = _parse_github_user(recorded)
    probed_user = _parse_github_user(probe)

    if (probed_user.login.lower() != recorded_user.login.lower()
            or probed_user.user_id != recorded_user.user_id):
        raise ProjectGitHubUserError(PROJECT_GITHUB_IDENTITY_MISMATCH)

    return probed_user
