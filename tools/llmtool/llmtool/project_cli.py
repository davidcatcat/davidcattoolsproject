"""CLI handlers for ``project list``, ``register``, ``update``, ``unregister``.

For ``list``, the registry and each project's trust bytes come only from
``project_files_read``; the rows come only from
``project_listing.list_projects``.  This module formats those rows and
performs no parsing, schema check, write, prompt or network access.  An OK
row also shows the project's declared data category and allowed providers,
or that it is undeclared (JSON: ``data_class`` ``null`` and an empty
``allowed_providers`` list); a refused row is shown without them.

``project register`` has two non-interactive forms.  ``--plan --config``
delegates to ``project_register_plan`` and writes nothing.  The apply form
``--apply --config <file> --plan-digest <hex>`` rebuilds the plan from the
current inputs and commits it through ``project_register_commit``, passing
the given digest as the explicit confirmation.  Neither form prompts or
needs a terminal.

``project update`` has the same two forms for a change of a registered
project's settings; both delegate to ``project_settings_update``.

``project unregister`` has them too, without ``--config``, to take a project
off the registry; both delegate to ``project_unregister``.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

from llmtool import folder_mode_hint, project_files_read, project_listing
from llmtool.project_github_user import ProjectGitHubUserError
from llmtool.project_key import ProjectKeyError, check_key
from llmtool.project_root_stat import ProjectRootStatError
from llmtool.resource_locator import (
    ResourceLocatorError, locate_resource, script_candidate_dirs)
from llmtool.trust import TrustError

PROJECT_REGISTRY_MISSING = "PROJECT_REGISTRY_MISSING"
PROJECT_OPERATION_UNSUPPORTED = "PROJECT_OPERATION_UNSUPPORTED"
PROJECT_INPUT_REQUIRED = "PROJECT_INPUT_REQUIRED"
PROJECT_WORKTREE_FAILED = "PROJECT_WORKTREE_FAILED"
PROJECT_WORKTREE_TIMEOUT = "PROJECT_WORKTREE_TIMEOUT"
PROJECT_WORKTREE_TIMEOUT_SECONDS = 180
_PROJECT_WORKTREE_REJECTED = re.compile(
    rb"D6 lifecycle rejected \(([A-Z0-9_]{1,64})\)")
_PROJECT_WORKTREE_BASE_HINT = (
    "the main branch of the project has to be fetched first")

_UPDATE_INCOMPLETE_HINT = (
    "llmtool: plan and confirm the same update again; every command refuses "
    "this project until then")

# A malformed or oversized trust file is refused by the reader before its
# bytes are returned.  These synthetic byte strings let the listing report
# the same fixed code in that key's row without reading the file again.
_MALFORMED_SENTINEL = b"\xff"
_TOO_LARGE_SENTINEL = b"\x00" * (project_files_read.MAX_FILE_BYTES + 1)


def _add_plan_and_apply_forms(parser, config_help=None):
    """Add the key and the shared options; ``--config`` only with its help."""
    parser.add_argument("key", nargs="?", help="project key")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--plan", action="store_true", help="print the plan; write nothing")
    mode.add_argument(
        "--apply", action="store_true",
        help="apply the plan confirmed by --plan-digest")
    if config_help is not None:
        parser.add_argument("--config", help=config_help)
    parser.add_argument(
        "--plan-digest",
        help="digest of the plan confirmed by --apply")


def add_project_parser(subparsers):
    """Add the ``project`` group and its actions."""
    parser = subparsers.add_parser(
        "project", help="List, register, update and unregister projects")
    actions = parser.add_subparsers(dest="action", required=True)
    listing = actions.add_parser(
        "list", help="List registered projects offline and read-only")
    listing.add_argument(
        "--json", action="store_true", help="output version-1 JSON")
    register = actions.add_parser(
        "register", help="Plan or apply a project registration")
    _add_plan_and_apply_forms(register, "explicit trust values file")
    update = actions.add_parser(
        "update", help="Plan or apply a change of a project's settings")
    _add_plan_and_apply_forms(update, "file with the new settings values")
    unregister = actions.add_parser(
        "unregister",
        help="Plan or apply taking a project off the registry")
    _add_plan_and_apply_forms(unregister)
    worktree = actions.add_parser(
        "worktree", help="Create a worktree of a registered project")
    worktree.add_argument("key", nargs="?", help="project key")
    worktree.add_argument("--project", dest="project_key", help="project key")
    worktree.add_argument(
        "--name", "--task-id", "--worktree-name", dest="name", required=True,
        help="worktree name")
    worktree.add_argument(
        "--route", "--agent-id", dest="route", required=True,
        help="Developer route")
    worktree.add_argument("--branch", required=True, help="branch name")
    worktree.add_argument(
        "--base-sha", "--base", dest="base_sha", required=True,
        help="base commit")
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


def declaration_values(row):
    """Return ``(data_class, allowed_providers)`` for an OK row.

    An undeclared project gives ``(None, [])``.  The values come only from
    the row; nothing else is read.  Refused rows carry no declaration and
    are never passed here.
    """
    providers = row.allowed_providers
    return row.data_class, ([] if providers is None else list(providers))


def _json_row(row, legacy_id):
    item = {
        "project_id": row.key,
        "repository": row.slug,
        "target_branch": row.target_branch,
        "status": row.status,
        "legacy_migrated": row.key == legacy_id,
    }
    if row.status == project_listing.OK:
        data_class, providers = declaration_values(row)
        item["data_class"] = data_class
        item["allowed_providers"] = providers
    return item


def _text_row(row, legacy_id):
    line = str(row.key) + " " + row.status
    if row.key == legacy_id:
        line += " legacy-migrated"
    if row.status == project_listing.OK:
        data_class, providers = declaration_values(row)
        if data_class is None:
            line += " undeclared"
        else:
            line += (" data_class=" + data_class +
                     " providers=" + ",".join(providers))
    return line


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
            "projects": [_json_row(row, legacy_id) for row in rows],
        }
        print(json.dumps(output, indent=2))
    else:
        if not rows:
            print("llmtool: no project is registered", file=sys.stderr)
        for row in rows:
            print(_text_row(row, legacy_id))
    return 0


def _refusal(error):
    """Print one refusal line: the fixed code and, if any, its fixed detail.

    The detail is the probe, or the number of unfinished Tasks.
    """
    line = "llmtool: " + error.code
    probe = getattr(error, "probe", None)
    if probe:
        line += " probe=" + probe
    unfinished = getattr(error, "unfinished_tasks", None)
    if unfinished is not None:
        line += " unfinished_tasks=" + str(unfinished)
    print(line, file=sys.stderr)
    return 1


def _missing_gh_hint(config_path):
    """Return the missing-gh line for the config's ``tools.gh_path``, or None."""
    try:
        from . import project_observers, project_register_plan
        config = project_register_plan._parse_config(
            project_register_plan._read_config_bytes(config_path))
        return project_observers.missing_gh_line(
            {"tools": config.get("tools")})
    except Exception:
        return None


def _missing_fields_hint(config_path):
    """Return the missing-fields line for a readable config, or None.

    Required fields come from the plan's config and declaration lists and the
    draft rule: every base field must be supplied and non-null, except that
    ``ci_trust`` may be null.  Only field names are returned, never values.
    """
    try:
        from . import project_register_plan
        config = project_register_plan._parse_config(
            project_register_plan._read_config_bytes(config_path))
        required = (project_register_plan.CONFIG_FIELDS -
                    project_register_plan.DECLARATION_FIELDS)
        missing = sorted(
            name for name in required
            if name not in config or
            (config[name] is None and name != "ci_trust"))
        if not missing:
            return None
        return ("llmtool: the config file is missing required fields: " +
                ", ".join(missing))
    except Exception:
        return None


def _register_refusal(error, home, config_path, *,
                      include_missing_fields=True):
    """Print the refusal and, when the cause is one, one more hint line."""
    status = _refusal(error)
    reason = getattr(error, "reason", None)
    has_reason = type(reason) is str and bool(reason)
    if has_reason:
        folder_mode_hint.write_line("llmtool: " + reason, sys.stderr)
    if error.code == "TRUST_ANCESTOR_INVALID":
        folder_mode_hint.write_line(
            folder_mode_hint.registry_line(home), sys.stderr)
    elif error.code == "PROJECT_IDENTITY_UNVERIFIED" and not has_reason:
        folder_mode_hint.write_line(
            _missing_gh_hint(config_path), sys.stderr)
    elif error.code == PROJECT_INPUT_REQUIRED and include_missing_fields:
        try:
            line = _missing_fields_hint(config_path)
        except Exception:
            line = None
        folder_mode_hint.write_line(line, sys.stderr)
    return status


def _usage_error():
    print("llmtool: invalid command or options; use --help", file=sys.stderr)
    return 2


def run_project_register(args, *, home=None, **seams):
    """Run ``project register``; the plan and apply forms never prompt.

    ``home`` and ``seams`` are keyword arguments for tests; they are the
    inputs both the plan and the commit step receive.  ``--plan --config``
    builds and prints the plan.  ``--apply --config --plan-digest`` builds
    the plan from the current inputs and commits it through
    ``project_register_commit.commit_register_plan``, passing the supplied
    digest as the confirmed digest.

    The apply form has exactly three results: a refusal before the registry
    is replaced (exit 1, one fixed code), registered with its directory sync
    confirmed (exit 0), and registered with durability UNKNOWN (exit 0, no
    retry, rollback or deletion).
    """
    if args.plan:
        if args.config is None or args.plan_digest is not None:
            return _usage_error()
        # Imported here so that ``project list`` does not load the observers.
        from . import project_register_plan

        if home is None:
            home = os.path.expanduser("~")
        try:
            plan = project_register_plan.build_register_plan(
                args.key, args.config, home=home, **seams)
        except (TrustError, ProjectKeyError, ProjectRootStatError,
                ProjectGitHubUserError) as error:
            return _register_refusal(error, home, args.config)
        print(plan.text)
        return 0

    if args.apply:
        if args.config is None or args.plan_digest is None:
            return _usage_error()
        from . import project_register_commit, project_register_plan

        if home is None:
            home = os.path.expanduser("~")
        try:
            plan = project_register_plan.build_register_plan(
                args.key, args.config, home=home, **seams)
        except (TrustError, ProjectKeyError, ProjectRootStatError,
                ProjectGitHubUserError) as error:
            return _register_refusal(error, home, args.config)
        try:
            commit = project_register_commit.commit_register_plan(
                plan, args.plan_digest, args.config, home=home, **seams)
        except (TrustError, ProjectKeyError, ProjectRootStatError,
                ProjectGitHubUserError) as error:
            return _register_refusal(
                error, home, args.config, include_missing_fields=False)
        if commit.durability == project_register_commit.DURABILITY_CONFIRMED:
            print("project " + commit.project_id + " registered")
        else:
            print("project " + commit.project_id +
                  " registered; durability could not be confirmed")
        return 0

    if args.config is not None or args.plan_digest is not None:
        # Any combination other than the two forms above (contract 3.5).
        return _usage_error()
    # The interactive form is not built; it never prompts (contract 3.4).
    return _refusal(TrustError(PROJECT_INPUT_REQUIRED))


def run_project_update(args, *, home=None):
    """Run ``project update``; the plan and apply forms never prompt.

    ``--plan --config`` prints the plan and writes nothing.  ``--apply
    --config --plan-digest`` builds the plan from the current inputs and
    commits it with the supplied digest as the confirmed one.  Results and
    exit codes are those of ``run_project_register``; the refusal for an
    incomplete update has a second fixed line that says how to complete it.
    ``home`` is a keyword argument for tests.
    """
    if args.plan:
        if args.config is None or args.plan_digest is not None:
            return _usage_error()
    elif args.apply:
        if args.config is None or args.plan_digest is None:
            return _usage_error()
    elif args.config is not None or args.plan_digest is not None:
        return _usage_error()
    else:
        return _refusal(TrustError(PROJECT_INPUT_REQUIRED))

    # Imported here so that ``project list`` does not load the library.
    from . import project_settings_update

    if home is None:
        home = os.path.expanduser("~")
    try:
        plan = project_settings_update.build_settings_update_plan(
            args.key, args.config, home=home)
        if args.plan:
            print(plan.text)
            return 0
        result = project_settings_update.commit_settings_update_plan(
            plan, args.plan_digest, args.config, home=home)
    except project_settings_update.SettingsUpdateError as error:
        status = _refusal(error)
        if (error.code ==
                project_settings_update.PROJECT_SETTINGS_UPDATE_INCOMPLETE):
            print(_UPDATE_INCOMPLETE_HINT, file=sys.stderr)
        return status
    line = "project " + result.project_id + " updated"
    if result.durability != project_settings_update.DURABILITY_CONFIRMED:
        line += "; durability could not be confirmed"
    print(line)
    return 0


def _unregister_scan(key):
    """Return the ``scan_records`` function ``project_unregister`` needs.

    It answers as ``TaskStore.scan_records`` of the default Task folder, with
    the records that name ``key`` and every record that cannot be read or
    whose project cannot be told.  No project is selected for the reading,
    whatever the environment says, and nothing is written.
    """
    from . import task_store

    class ProjectRecords(task_store.TaskStore):
        @staticmethod
        def _selected_trust():
            # The project's settings may be missing or edited by hand.
            return None

        def _validated_read_cache(self):
            # Off: a scan would write it into the Task folder.
            return None

        def _matches_project(self, record):
            """False only when the record surely is not a Task of ``key``.

            A record that stays in is validated by the scan, so one with a
            malformed or damaged binding is reported with its error.
            """
            if "project_id" in record:
                try:
                    return check_key(record["project_id"]) == key
                except ProjectKeyError:
                    return True
            # It names no project.  That is believed only when the record is
            # as the store wrote it: its own digest matches, and no other
            # part of a project binding is left in it.
            return (bool(task_store.PROJECT_BINDING_FIELDS & set(record)) or
                    record.get("record_sha256") != task_store._digest(record))

    return lambda: ProjectRecords().scan_records()


def run_project_unregister(args):
    """Run ``project unregister``; the plan and apply forms never prompt.

    ``--plan`` prints the plan and writes nothing.  ``--apply --plan-digest``
    builds the plan again and commits it with the supplied digest as the
    confirmed one.  Results and exit codes are those of
    ``run_project_update``; the refusal for unfinished Tasks also gives their
    number.
    """
    if args.plan:
        if args.plan_digest is not None:
            return _usage_error()
    elif args.apply:
        if args.plan_digest is None:
            return _usage_error()
    elif args.plan_digest is not None:
        return _usage_error()
    else:
        return _refusal(TrustError(PROJECT_INPUT_REQUIRED))

    # Imported here so that ``project list`` does not load the library.
    from . import project_unregister

    home = os.path.expanduser("~")
    scan_records = _unregister_scan(args.key)
    try:
        plan = project_unregister.build_unregister_plan(
            args.key, home=home, scan_records=scan_records)
        if args.plan:
            print(plan.text)
            return 0
        result = project_unregister.commit_unregister_plan(
            plan, args.plan_digest, home=home, scan_records=scan_records)
    except project_unregister.UnregisterError as error:
        return _refusal(error)
    line = "project " + result.project_id + " unregistered"
    if result.durability != project_unregister.DURABILITY_CONFIRMED:
        line += "; durability could not be confirmed"
    print(line)
    return 0


def _project_worktree_script():
    """Locate the D6 lifecycle script of the running llmtool."""
    return locate_resource(
        "d6_worktree_lifecycle.py",
        script_candidate_dirs(Path(__file__).resolve()),
        PROJECT_WORKTREE_FAILED)


def _worktree_failure(code):
    print("llmtool: " + code, file=sys.stderr)
    return 1


def _ready_line(stdout, key, name):
    """Return the script's ready line for this worktree, or ``None``."""
    try:
        text = (stdout or b"").decode("utf-8")
    except UnicodeError:
        return None
    for line in text.splitlines():
        if not line.startswith("D6_PROJECT_WORKTREE_READY "):
            continue
        fields = {}
        for token in line.split()[1:]:
            field, separator, value = token.partition("=")
            if separator:
                fields[field] = value
        if (os.path.isabs(fields.get("root", "")) and
                fields.get("task_id", name) == name and
                fields.get("project", key) == key):
            return line
    return None


def run_project_worktree(args, *, run=None):
    """Create a worktree of a registered project through the D6 script.

    The script is found through ``resource_locator`` like the one High Debug
    uses, starts with the same Python and never through a shell.  The project
    registration supplies the repository folder, so no repository option is
    accepted.  Session and lease references are the worktree name.
    """
    key = getattr(args, "project_key", None)
    positional = getattr(args, "key", None)
    if key is not None and positional is not None and key != positional:
        return _usage_error()
    key = key if key is not None else positional
    if not key:
        return _usage_error()
    try:
        script = _project_worktree_script()
    except ResourceLocatorError as error:
        return _worktree_failure(error.code)
    argv = [
        sys.executable, "-B", str(script),
        "--project", key,
        "--task-id", args.name,
        "--agent-id", args.route,
        "--session-ref", args.name,
        "--lease-ref", args.name,
        "--branch", args.branch,
        "--base-sha", args.base_sha,
    ]
    runner = subprocess.run if run is None else run
    try:
        result = runner(
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, check=False, shell=False,
            timeout=PROJECT_WORKTREE_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        return _worktree_failure(PROJECT_WORKTREE_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return _worktree_failure(PROJECT_WORKTREE_FAILED)
    if result.returncode != 0:
        stderr = result.stderr or b""
        match = (
            _PROJECT_WORKTREE_REJECTED.search(stderr)
            if (type(result.returncode) is int and result.returncode > 0 and
                b"Traceback (most recent call last)" not in stderr)
            else None)
        if match is not None:
            code = match.group(1).decode("ascii")
            status = _worktree_failure(code)
            if code == "D6_BASE_UNAVAILABLE":
                print("llmtool: " + _PROJECT_WORKTREE_BASE_HINT,
                      file=sys.stderr)
            return status
        return _worktree_failure(PROJECT_WORKTREE_FAILED)
    line = _ready_line(result.stdout, key, args.name)
    if line is None:
        return _worktree_failure(PROJECT_WORKTREE_FAILED)
    print(line)
    return 0


__all__ = ["PROJECT_INPUT_REQUIRED", "PROJECT_OPERATION_UNSUPPORTED",
           "PROJECT_REGISTRY_MISSING", "PROJECT_WORKTREE_FAILED",
           "PROJECT_WORKTREE_TIMEOUT", "add_project_parser",
           "run_project_list", "run_project_register",
           "run_project_unregister", "run_project_update",
           "run_project_worktree"]
