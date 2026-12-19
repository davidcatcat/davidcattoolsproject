"""Compare a caller-supplied config file path's directory with user_config_dir.

Read-only helper for the A13.6 lifecycle questions note. It never imports or
loads the config module: the caller passes the path that
config.user_config_path returns for the same home. Paths are compared as
given, with no filesystem access, resolving or expansion.
"""

from posixpath import dirname

from .user_config_paths import UserConfigDirError, user_config_dir

__all__ = (
    'AGREE',
    'DIFFER',
    'XDG_INVALID',
    'config_dir_agreement',
)

#: Both resolvers name the same directory for the given environment and home.
AGREE = 'AGREE'

#: The two resolvers name different directories.
DIFFER = 'DIFFER'

#: user_config_dir refused the environment mapping.
XDG_INVALID = 'XDG_INVALID'


def config_dir_agreement(config_path, env, home):
    """Compare the config file's directory with user_config_dir(env, home).

    ``config_path`` is the configuration file path returned by
    config.user_config_path for ``home``, ``env`` is an environment mapping
    and ``home`` is that same home path string. Returns AGREE when the
    directory containing ``config_path`` equals user_config_paths.user_config_dir
    for ``env`` and ``home``, DIFFER when they differ, or XDG_INVALID when
    user_config_dir raises its refusal error. No I/O is performed.
    """
    config_dir = dirname(str(config_path))
    try:
        other_dir = user_config_dir(env, home)
    except UserConfigDirError:
        return XDG_INVALID
    return AGREE if config_dir == other_dir else DIFFER
