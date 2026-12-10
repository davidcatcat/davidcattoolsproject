"""The ``treeguard`` command: one JSON object per call (issue #2787 R0).

The lease token is read from ``TREEGUARD_LEASE_TOKEN`` so it does not appear
in the process list.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, NoReturn, Sequence

from treeguard import worktree_list
from treeguard.cli_output import OutcomeKind, render
from treeguard.engine import REFUSALS, LocalPolicy, TreeGuard

TOKEN_VARIABLE = "TREEGUARD_LEASE_TOKEN"


class _UsageError(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise _UsageError(message)


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="treeguard", description="Guarded Git worktrees.")
    parser.add_argument("--repo", default=".", help="any path inside the repository")
    commands = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)

    def command(name: str, text: str, *, named: bool = True) -> argparse.ArgumentParser:
        sub = commands.add_parser(name, help=text, description=text)
        if named:
            sub.add_argument("name")
        return sub

    def leased(sub: argparse.ArgumentParser, *, required: bool) -> None:
        sub.add_argument("--generation", type=int, required=required,
                         help="lease generation; the token comes from " + TOKEN_VARIABLE)

    create = command("create", "create, record and lock a worktree on a new branch")
    create.add_argument("--path", required=True)
    create.add_argument("--branch", required=True)
    create.add_argument("--base", required=True, help="full 40-character commit id")
    command("list", "list every record", named=False)
    command("status", "show one record and its lease")
    command("verify", "compare one record with its worktree")
    acquire = command("lease-acquire", "become the single writer")
    acquire.add_argument("--holder", required=True)
    acquire.add_argument("--ttl", type=float, required=True, help="seconds")
    renew = command("lease-renew", "extend the lease")
    leased(renew, required=True)
    renew.add_argument("--ttl", type=float, required=True, help="seconds")
    leased(command("lease-release", "give the lease back"), required=True)
    recover = command("lease-recover", "release an expired lease whose token is lost")
    recover.add_argument("--holder", required=True, help="the holder being released")
    leased(recover, required=True)
    leased(command("record-result", "record the worktree's HEAD as its result"), required=True)
    backup = command("backup", "back the worktree up and verify the backup")
    backup.add_argument("--to", required=True, help="new backup directory")
    backup.add_argument("--exclude", action="append", default=[], help="credential-looking path to leave out")
    for name in ("retire-plan", "retire-execute"):
        retire = command(name, "say why the worktree may not be removed" if name == "retire-plan"
                         else "back up and remove the worktree, keeping its branch")
        leased(retire, required=False)
        retire.add_argument("--integrated-into", action="append", default=[], metavar="REF",
                            help="full ref that must contain the worktree's HEAD")
    retire.add_argument("--digest", required=True, help="digest printed by retire-plan")
    retire.add_argument("--backup-to", required=True,
                        help="new backup directory; written unless the policy proves the commits published")
    command("rebind", "accept a new device id after a reboot")
    command("reconcile", "report every disagreement; changes nothing", named=False)
    command("repair", "finish one interrupted create or retire")
    return parser


def _as_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=True)


def _run(args: argparse.Namespace, engine: dict) -> tuple[str, str, dict]:
    """Run one command; return its outcome kind, code and extra fields."""
    recover = (args.holder, args.generation) if args.command == "lease-recover" else None
    policy = LocalPolicy(getattr(args, "integrated_into", ()), recover)
    guard = TreeGuard(args.repo, policy, **engine)
    policy.guard = guard
    ok = OutcomeKind.OK
    token = os.environ.get(TOKEN_VARIABLE) or None
    command = args.command

    if command == "create":
        record = guard.create(args.name, args.path, args.branch, args.base)
        return ok, "CREATED", {"name": record["name"], "worktree_path": record["worktree_path"]}
    if command == "list":
        view = guard.list()
        return ok, "LISTED", {"count": view["count"], "unreadable": view["unreadable"],
                              "records": [_as_json(item) for item in view["records"]]}
    if command == "status":
        return ok, "STATUS", guard.status(args.name)
    if command == "verify":
        reasons = guard.verify(args.name)
        if reasons:
            return OutcomeKind.REFUSED, "IDENTITY_MISMATCH", {"reasons": reasons}
        return ok, "VERIFIED", {}
    if command in ("lease-acquire", "lease-renew"):
        held = (guard.lease_acquire(args.name, args.holder, args.ttl) if command == "lease-acquire"
                else guard.lease_renew(args.name, token, args.generation, args.ttl))
        return ok, "LEASED", {"token": held.owner, "generation": held.generation,
                              "expires_at": int(held.expires_at)}
    if command == "lease-release":
        guard.lease_release(args.name, token, args.generation)
        return ok, "LEASE_RELEASED", {}
    if command == "lease-recover":
        guard.lease_recover(args.name)
        return ok, "LEASE_RECOVERED", {}
    if command == "record-result":
        record = guard.record_result(args.name, token, args.generation)
        return ok, "RESULT_RECORDED", {"head": record["head"]}
    if command == "backup":
        result = guard.backup(args.name, os.path.abspath(args.to), args.exclude)
        return ok, "BACKED_UP", {"backup_dir": str(result.backup_dir), "report": result.report}
    if command == "retire-plan":
        plan = guard.retire_plan(args.name, token, args.generation)
        if plan.reasons:
            return OutcomeKind.REFUSED, "RETIRE_REFUSED", {"reasons": plan.reasons, "digest": plan.digest}
        return ok, "RETIRE_ALLOWED", {"digest": plan.digest}
    if command == "retire-execute":
        record = guard.retire_execute(args.name, args.digest, os.path.abspath(args.backup_to),
                                      token, args.generation)
        return ok, "RETIRED", {"branch": record["branch"], "head": record["head"]}
    if command == "rebind":
        guard.rebind(args.name)
        return ok, "REBOUND", {}
    if command == "reconcile":
        found = guard.reconcile()
        return ok, "CONSISTENT" if not found else "DISAGREEMENTS_FOUND", {
            "findings": [_as_json({"item": item, "reasons": reasons}) for item, reasons in found]}
    record = guard.repair(args.name)
    return ok, "REPAIRED", {"state": record["state"]}


def main(argv: Sequence[str] | None = None, **engine: Any) -> int:
    """Run one command, print its JSON line and return the exit status."""
    try:
        args = _parser().parse_args(argv)
        kind, code, extra = _run(args, engine)
    except _UsageError as exc:
        kind, code, extra = OutcomeKind.INVALID_INPUT, "USAGE", {"detail": str(exc)}
    except REFUSALS as exc:
        kind, code, extra = OutcomeKind.REFUSED, exc.reason, {}
        if getattr(exc, "reasons", None):
            extra["reasons"] = list(exc.reasons)
        if getattr(exc, "detail", None):
            extra["detail"] = str(exc.detail)
    except worktree_list.MalformedPorcelain as exc:
        kind, code, extra = OutcomeKind.UNKNOWN, exc.reason, {}
    except OSError as exc:
        kind, code, extra = OutcomeKind.INTERNAL_ERROR, "IO_ERROR", {"errno": exc.errno or 0}
    line, status = render(kind, code, extra)
    print(line)
    return status


if __name__ == "__main__":
    sys.exit(main())
