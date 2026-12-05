"""CLI handlers for ``project list`` and ``project register``.

For ``list``, the registry and each project's trust bytes come only from
``project_files_read``; the rows come only from
``project_listing.list_projects``.  This module formats those rows and
performs no parsing, schema check, write, prompt or network access.

``project register`` has a read-only plan form, ``--plan --config <file>``,
and an apply form, ``--apply --config <file> --plan-digest <hex>``.  The plan
form delegates to ``project_register_plan`` and prints the plan.  The apply
form builds the plan again from the current inputs, commits it through
``project_register_commit`` with the given digest as the confirmed digest,
and reports the registration result.  Neither form prompts or needs a
terminal.
"""

from __future__ import annotations

import json
import os
import sys

from llmtool import project_files_read, project_listing
from llmtool.project_github_user import ProjectGitHubUserError
from llmtool.project_key import ProjectKeyError
from llmtool.project_root_stat import ProjectRootStatError
from llmtool.trust import TrustError

PROJECT_REGISTRY_MISSING = "PROJECT_REGISTRY_MISSING"
PROJECT_OPERATION_UNSUPPORTED = "PROJECT_OPERATION_UNSUPPORTED"
PROJECT_INPUT_REQUIRED = "PROJECT_INPUT_REQUIRED"

# A malformed or oversized trust file is refused by the reader before its
# bytes are returned.  These synthetic byte strings let the listing report
# the same fixed code in that key's row without reading the file again.
_MALFORMED_SENTINEL = b"\xff"
_TOO_LARGE_SENTINEL = b"\x00" * (project_files_read.MAX_FILE_BYTES + 1)


def add_project_parser(subparsers):
    """Add the ``project`` group with its ``list`` and ``register`` actions."""
    parser = subparsers.add_parser(
        "project", help="Inspect registered projects offline")
    actions = parser.add_subparsers(dest="action", required=True)
    listing = actions.add_parser(
        "list", help="List registered projects offline and read-only")
    listing.add_argument(
        "--json", action="store_true", help="output version-1 JSON")
    register = actions.add_parser(
        "register", help="Plan or apply a project registration")
    register.add_argument("key", nargs="?", help="project key")
    mode = register.add_mutually_exclusive_group()
    mode.add_argument(
        "--plan", action="store_true", help="print the plan; write nothing")
    mode.add_argument(
        "--apply", action="store_true",
        help="build the plan from current inputs and register it; "
             "needs --config and --plan-digest")
    register.add_argument("--config", help="explicit trust values file")
    register.add_argument(
        "--plan-digest",
        help="digest of the plan this apply confirms (64 lowercase hex)")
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


def _refusal(error):
    """Print one refusal line: the fixed code and, if any, the fixed probe."""
    line = "llmtool: " + error.code
    probe = getattr(error, "probe", None)
    if probe:
        line += " probe=" + probe
    print(line, file=sys.stderr)
    return 1


def _usage_error():
    """Print the fixed usage message and return exit code 2."""
    print("llmtool: invalid command or options; use --help",
          file=sys.stderr)
    return 2


def run_project_register(args, *, home=None, **seams):
    """Run ``project register`` in its plan or apply form.

    ``--plan --config <file>`` builds and prints the plan and writes nothing.
    ``--apply --config <file> --plan-digest <hex>`` builds the plan from the
    current inputs and commits it with the given digest as the confirmed
    digest.  Neither form prompts.  ``home`` and ``seams`` are keyword
    arguments for tests; they are passed to the module steps.
    """
    if not args.apply and not args.plan:
        if args.config is not None or args.plan_digest is not None:
            return _usage_error()
        # The interactive form is not built; it never prompts (contract 3.4).
        return _refusal(TrustError(PROJECT_INPUT_REQUIRED))
    if args.apply:
        if args.config is None or args.plan_digest is None:
            return _usage_error()
    elif args.config is None or args.plan_digest is not None:
        return _usage_error()

    # Imported here so that ``project list`` does not load the observers.
    from . import project_register_plan

    # ``lock_timeout`` belongs to the commit step, not the plan.
    commit_seams = dict(seams)
    lock_timeout = commit_seams.pop("lock_timeout", None)
    if home is None:
        home = os.path.expanduser("~")
    try:
        plan = project_register_plan.build_register_plan(
            args.key, args.config, home=home, **commit_seams)
        if not args.apply:
            print(plan.text)
            return 0
        from . import project_register_commit
        if lock_timeout is None:
            commit = project_register_commit.commit_register_plan(
                plan, args.plan_digest, args.config, home=home,
                **commit_seams)
        else:
            commit = project_register_commit.commit_register_plan(
                plan, args.plan_digest, args.config, home=home,
                lock_timeout=lock_timeout, **commit_seams)
    except (TrustError, ProjectKeyError, ProjectRootStatError,
            ProjectGitHubUserError) as error:
        return _refusal(error)
    if commit.durability == project_register_commit.DURABILITY_UNKNOWN:
        print("project " + commit.project_id +
              " registered; durability could not be confirmed")
    else:
        print("project " + commit.project_id + " registered")
    return 0


__all__ = ["PROJECT_INPUT_REQUIRED", "PROJECT_OPERATION_UNSUPPORTED",
           "PROJECT_REGISTRY_MISSING", "add_project_parser",
           "run_project_list", "run_project_register"]
