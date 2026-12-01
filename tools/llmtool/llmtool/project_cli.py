"""CLI handler for the offline, read-only ``project list`` command.

The registry and each project's trust bytes come only from
``project_files_read``; the rows come only from
``project_listing.list_projects``.  This module formats those rows and
performs no parsing, schema check, write, prompt or network access.
"""

from __future__ import annotations

import json
import os
import sys

from llmtool import project_files_read, project_listing
from llmtool.project_key import ProjectKeyError
from llmtool.trust import TrustError

PROJECT_REGISTRY_MISSING = "PROJECT_REGISTRY_MISSING"

# A malformed or oversized trust file is refused by the reader before its
# bytes are returned.  These synthetic byte strings let the listing report
# the same fixed code in that key's row without reading the file again.
_MALFORMED_SENTINEL = b"\xff"
_TOO_LARGE_SENTINEL = b"\x00" * (project_files_read.MAX_FILE_BYTES + 1)


def add_project_parser(subparsers):
    """Add the ``project`` group with its read-only ``list`` action."""
    parser = subparsers.add_parser(
        "project", help="Inspect registered projects offline")
    actions = parser.add_subparsers(dest="action", required=True)
    listing = actions.add_parser(
        "list", help="List registered projects offline and read-only")
    listing.add_argument(
        "--json", action="store_true", help="output version-1 JSON")
    return parser


def _trust_files(home, registry):
    """Map each registered key to its trust bytes, or a reader sentinel."""
    files = {}
    for key in registry["projects"]:
        try:
            result = project_files_read.read_project_trust(home, key)
        except TrustError as error:
            if error.code == project_listing.TRUST_MALFORMED:
                files[key] = _MALFORMED_SENTINEL
                continue
            if error.code == project_listing.TRUST_TOO_LARGE:
                files[key] = _TOO_LARGE_SENTINEL
                continue
            raise
        if result is not None:
            files[key] = result.raw
    return files


def _legacy_migrated_id(registry):
    legacy = registry.get("legacy_migration")
    if type(legacy) is dict:
        return legacy.get("project_id")
    return None


def run_project_list(args):
    """Print the registered projects and return the command's exit code."""
    home = os.path.expanduser("~")
    try:
        registry_read = project_files_read.read_registry(home)
        if registry_read is None:
            if project_files_read.projects_directory_has_entries(home):
                raise TrustError(PROJECT_REGISTRY_MISSING)
            rows = []
            legacy_id = None
        else:
            registry = registry_read.document
            rows = project_listing.list_projects(
                registry, _trust_files(home, registry))
            legacy_id = _legacy_migrated_id(registry)
    except (TrustError, ProjectKeyError) as error:
        print("llmtool: " + error.code, file=sys.stderr)
        return 1

    if args.json:
        output = {
            "schema_version": 1,
            "projects": [
                {
                    "project_id": row.key,
                    "repository": row.slug,
                    "target_branch": row.target_branch,
                    "status": row.status,
                    "legacy_migrated": row.key == legacy_id,
                }
                for row in rows
            ],
        }
        print(json.dumps(output, indent=2))
    else:
        for row in rows:
            line = str(row.key) + " " + row.status
            if row.key == legacy_id:
                line += " legacy-migrated"
            print(line)
    return 0


__all__ = ["PROJECT_REGISTRY_MISSING", "add_project_parser",
           "run_project_list"]
