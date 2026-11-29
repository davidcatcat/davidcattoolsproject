"""File layout for the A13.1 registration trust registry.

Implements the design's layout block (registration-trust design,
section 2.2) in one place: given a home directory and a project key it
returns the four registry paths under
``<home>/.config/llmtool/``. The key is checked first with the existing
project key validation of ``project_key.py`` (reused, not copied); an
invalid key is refused with that check's own code before any path is
built. No filesystem access is made: both arguments are treated as data.
"""

from __future__ import annotations

from pathlib import PurePosixPath

from llmtool.project_key import check_key

_REGISTRY_ROOT = ".config/llmtool"
_REGISTRY_TRUST = "trust.json"
_REGISTRY_FILE = "registry.json"
_REGISTRY_LOCK = "registry.lock"
_REGISTRY_PROJECTS = "projects"
_PROJECT_TRUST = "trust.json"

__all__ = ["registry_paths"]


def registry_paths(home_dir, key):
    """Return the four registry paths for a project key.

    ``home_dir`` is treated as raw data: it is never resolved, expanded
    or touched. ``key`` is checked with :func:`llmtool.project_key
    .check_key` first and refused with its own code before any path is
    built. Returns a four-item tuple of :class:`pathlib.PurePosixPath`
    in fixed order: the legacy trust file
    (``<home>/.config/llmtool/trust.json``), the registry
    (``registry.json``), the registry lock (``registry.lock``) and the
    per-project trust file (``projects/<key>/trust.json``).
    """
    key = check_key(key)
    root = PurePosixPath(home_dir) / _REGISTRY_ROOT
    return (
        root / _REGISTRY_TRUST,
        root / _REGISTRY_FILE,
        root / _REGISTRY_LOCK,
        root / _REGISTRY_PROJECTS / key / _PROJECT_TRUST,
    )
