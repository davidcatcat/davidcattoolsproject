"""Read-only, non-secret GitHub identity readiness (A13.4 Option 3 first piece).

``github_identity_readiness(home, environ)`` returns a small fixed record:

* ``owner_anchors``: ``"OK"`` when ``owner_anchors.preflight`` accepts the
  Owner anchors for ``home``, else its own error code. Never a message text
  and never a login.
* ``ai_gh_config_dir_state`` / ``ai_gh_config_dir_code``: whether the AI gh
  configuration directory (``github_identity.ai_gh_config_dir``) is present
  as a real directory owned by the current user, missing, or refused.

It never opens, lists or reads anything inside the gh configuration
directory (one ``lstat`` of the directory itself), never reads or returns a
login, token or sign-in content, never falls back to any built-in login,
and writes nothing. ``environ`` is accepted for the ``doctor.readiness``
call shape and is deliberately not consulted, so no environment variable
can redirect the check to another directory.
"""

from dataclasses import dataclass
import os
import stat

from . import owner_anchors
from .github_identity import ai_gh_config_dir


OWNER_ANCHORS_OK = "OK"

AI_GH_CONFIG_PRESENT = "PRESENT"
AI_GH_CONFIG_MISSING_STATE = "MISSING"
AI_GH_CONFIG_REFUSED = "REFUSED"

AI_GH_CONFIG_OK = "OK"
AI_GH_CONFIG_MISSING = "AI_GH_CONFIG_MISSING"
AI_GH_CONFIG_SYMLINK = "AI_GH_CONFIG_SYMLINK"
AI_GH_CONFIG_NOT_DIRECTORY = "AI_GH_CONFIG_NOT_DIRECTORY"
AI_GH_CONFIG_NOT_OWNED = "AI_GH_CONFIG_NOT_OWNED"
AI_GH_CONFIG_UNREADABLE = "AI_GH_CONFIG_UNREADABLE"


@dataclass(frozen=True)
class GitHubIdentityReadiness:
    owner_anchors: str
    ai_gh_config_dir_state: str
    ai_gh_config_dir_code: str
    ready: bool


def _effective_uid():
    return os.geteuid()


def _owner_anchors_code(home):
    _exit_code, status = owner_anchors.preflight(home=home)
    return status


def _ai_gh_config_dir_status(home):
    path = ai_gh_config_dir(home)
    try:
        info = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return AI_GH_CONFIG_MISSING_STATE, AI_GH_CONFIG_MISSING
    except OSError:
        return AI_GH_CONFIG_REFUSED, AI_GH_CONFIG_UNREADABLE
    if stat.S_ISLNK(info.st_mode):
        return AI_GH_CONFIG_REFUSED, AI_GH_CONFIG_SYMLINK
    if not stat.S_ISDIR(info.st_mode):
        return AI_GH_CONFIG_REFUSED, AI_GH_CONFIG_NOT_DIRECTORY
    if info.st_uid != _effective_uid():
        return AI_GH_CONFIG_REFUSED, AI_GH_CONFIG_NOT_OWNED
    return AI_GH_CONFIG_PRESENT, AI_GH_CONFIG_OK


def github_identity_readiness(home, environ=None):
    """Return the fixed GitHub identity readiness record for an absolute ``home``.

    ``environ`` is not consulted (see the module docstring).
    """
    if type(home) is not str or not os.path.isabs(home):
        raise ValueError("home must be an absolute path")
    anchors = _owner_anchors_code(home)
    state, code = _ai_gh_config_dir_status(home)
    return GitHubIdentityReadiness(
        owner_anchors=anchors,
        ai_gh_config_dir_state=state,
        ai_gh_config_dir_code=code,
        ready=anchors == OWNER_ANCHORS_OK and code == AI_GH_CONFIG_OK,
    )
