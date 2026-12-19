"""Resolve the per-user llmtool config directory from explicit inputs.

Packaging design section 3: an installed llmtool keeps user files outside
any repository, so the config location must come from the user's
environment and home path. :func:`user_config_dir` is a pure function of
an explicit environment mapping and a home path string: it reads no
process environment, performs no I/O and touches no filesystem.
"""

from pathlib import PurePosixPath
from posixpath import join

__all__ = (
    'CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE',
    'UserConfigDirError',
    'user_config_dir',
)

#: Environment variable name that may override the config home.
XDG_CONFIG_HOME_ENV = 'XDG_CONFIG_HOME'

#: Fixed code raised when a set XDG config home value is relative or empty.
CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE = 'xdg-config-home-not-absolute'

#: Fallback directory used under the home path when the variable is unset.
_DEFAULT_RELATIVE = '.config/llmtool'

#: Application subdirectory used under an absolute XDG config home.
_APPLICATION_DIR = 'llmtool'


class UserConfigDirError(ValueError):
    """A set XDG config home value cannot be used as a config directory.

    The fixed ``code`` attribute carries
    ``CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE``.
    """

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _is_absolute(value):
    """Return True when ``value`` is an absolute POSIX path string."""
    return PurePosixPath(value).is_absolute()


def user_config_dir(env, home):
    """Return the per-user llmtool config directory as a string.

    ``env`` is a mapping from environment variable names to string values
    and ``home`` is the home path string. When ``env`` carries an absolute
    ``XDG_CONFIG_HOME`` value, its ``llmtool`` subdirectory is returned.
    When the value is relative or empty, ``UserConfigDirError`` is raised
    with the fixed code ``CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE``. When the
    variable is not set at all, the directory is ``.config/llmtool`` under
    ``home``. The inputs are used exactly as given; no I/O is performed.
    """
    raw = env.get(XDG_CONFIG_HOME_ENV)
    if raw is None:
        return join(home, _DEFAULT_RELATIVE)
    if _is_absolute(raw):
        return join(raw, _APPLICATION_DIR)
    raise UserConfigDirError(CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE)
