"""The Codex kind of a remote runner request (#4200).

A remote runner is built for exactly one kind of CLI state: a Claude
configuration directory, the OpenCode inputs, the AGY data directory or, here,
the account's Codex home on the host. This module holds only the builder-side
check of a Codex request; the sandbox bind, the host environment and every
host-side refusal stay in the host script of the remote run process module.

The Codex home is named by path only. Nothing here (or in the host script)
opens, reads, copies or logs anything in it: the host binds the directory into
the sandbox and the CLI alone uses it.
"""

from __future__ import annotations

from typing import Any

from .developer_routes.base import RouteError

REMOTE_RUN_INVALID = 'REMOTE_RUN_INVALID'


def check_codex_request(
    *,
    codex_home: str | None,
    config_dir: str | None,
    opencode_data_dir: str | None,
    opencode_settings: Any,
    agy_data_dir: str | None,
    prompt: Any,
) -> bool:
    """Return True when the request is a Codex run; refuse a mixed one.

    ``codex_home`` is the already validated host path (or None). A Codex run
    names no other kind's state (no Claude configuration directory, no
    OpenCode sign-in directory or settings, no AGY directory) and must carry
    its prompt, which the host gives the CLI on standard input. Any other
    combination raises ``RouteError(REMOTE_RUN_INVALID)`` before a connection.
    """
    if codex_home is None:
        return False
    if (config_dir is not None or opencode_data_dir is not None or
            opencode_settings is not None or agy_data_dir is not None):
        raise RouteError(REMOTE_RUN_INVALID)
    if prompt is None:
        raise RouteError(REMOTE_RUN_INVALID)
    return True
