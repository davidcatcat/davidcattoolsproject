"""TreeGuard operations: the pure TreeGuard decisions joined to Git and disk.

One :class:`TreeGuard` serves one repository.  Its registry lives in
``<Git common dir>/treeguard``, apart from any other tool's registry.  Every
operation that changes something holds the registry lock, reads the facts
afresh under it, and lets the existing pure modules decide.  Nothing here
forces, resets, cleans or deletes a branch; the only removal is a plain
``git worktree remove`` inside :meth:`TreeGuard.retire_execute`.

A refusal is a :class:`TreeGuardError`, or the error of the module that
refused (:data:`REFUSALS` lists them all); each carries a stable ``reason``.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import json
import os
import platform
import re
import stat
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Iterator, Mapping

from treeguard import (
    backup_create, backup_manifest, backup_scan, backup_scope, config_list, create_plan,
    filesystem, holders, ignored_guard, lease, platform_support, rebind,
    reconcile, record_result, registry_io, repo_support, retire_execute_gate,
    retire_plan, status_view, verify, worktree_list,
)
from treeguard.git_run import GitError, run_git
from treeguard.policy import (
    Decision, DefaultDenyPolicy, EvidenceContext, Policy, evaluate_policy,
)

SCHEMA_VERSION = 1
CREATING, ACTIVE, RETIRING, RETIRED = "CREATING", "ACTIVE", "RETIRING", "RETIRED"

ACTION_PUBLISHED = "retire:published"
ACTION_INTEGRATED = "retire:integrated"
ACTION_LEASE_RECOVER = "lease-recover"

DETACHED = "(detached)"
LOCK_WAIT_SECONDS = 30.0
# A backup bundles the branch's whole history, which takes a large repository
# on a busy machine far longer than backup_create's own limit.
BACKUP_GIT_SECONDS = 600.0

_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_RECORD_SUFFIX = ".json"
_FIELDS = {
    "name": str, "state": str, "repository": str, "worktree_path": str,
    "branch": str, "base": str, "head": str, "device": int, "inode": int,
    "owner_uid": int, "mode": int, "created_at": int, "audit": list,
    "digest": str,
}
# Repository settings that make Git run a program while TreeGuard reads a
# worktree, or that can read differently in another worktree.  repo_support
# covers filters and partial clones; these are the remaining ones.
_RUNS_PROGRAM_RE = re.compile(r"diff\.external|diff\..+\.(textconv|command)|include\.path|includeif\..+")
_HEAD_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def _backup_git(argv, env, _limit):
    return backup_create._default_git_runner(argv, env, BACKUP_GIT_SECONDS)


class TreeGuardError(Exception):
    """A refusal with a stable upper-case ``reason`` and optional ``reasons``."""

    def __init__(self, reason: str, reasons: Iterable[str] = ()) -> None:
        self.reason = reason
        self.reasons = list(reasons)
        super().__init__(reason + (": " + ", ".join(self.reasons) if self.reasons else ""))


#: Every exception type that means "refused", each with a ``reason``.
REFUSALS = (
    TreeGuardError, GitError, lease.LeaseError, registry_io.RegistryIOError,
    backup_create.BackupError, backup_manifest.ManifestError,
    verify.VerifyError,
)


@dataclass(frozen=True)
class RetirePlan:
    """The read-only retire answer: no reasons means it may be executed."""

    reasons: list
    digest: str
    # The worktree's HEAD and the number of named ignored files, as seen by
    # this plan.
    head: str = ""
    ignored_removed: int = 0


@dataclass(frozen=True)
class ApprovedLeftovers:
    """Exact exceptions for an embedding caller with its own approval gates.

    The caller checks its registry, liveness and evidence again under our
    lock, then restores/unlinks only the approved changes. Ignored files
    stay for Git. The ordinary CLI never supplies these exceptions.
    """

    path: str
    tracked: tuple[str, ...]
    untracked: tuple[str, ...]
    ignored: tuple[str, ...]
    recheck: Callable[[], None]
    discard: Callable[[], None]


def _file_state(root: str, paths: Iterable[str]) -> list:
    """Bind edits and replacements at the same filenames into the plan."""
    state = []
    for name in sorted(paths):
        try:
            info = os.lstat(os.path.join(root, name))
        except FileNotFoundError:
            state.append((name, None))
        else:
            state.append((name, info.st_dev, info.st_ino, info.st_mode,
                          info.st_size, info.st_mtime_ns, info.st_ctime_ns))
    return state


def normalize_regenerable(paths: Iterable[object] | None) -> tuple:
    """Check the ignored paths a caller names as rebuildable; return them sorted.

    A path ending in ``/`` covers what is below it; any other path is one exact
    file.  A path that is not a string, is absolute, or has an empty, ``.``,
    ``..`` or ``.git`` part is refused with ``REGENERABLE_INVALID``.
    """
    found = set()
    for path in paths or ():
        if type(path) is not str or not path or "\0" in path or path[0] in "/\\":
            raise TreeGuardError("REGENERABLE_INVALID")
        body = path[:-1] if path.endswith("/") else path
        for part in body.replace("\\", "/").split("/"):
            if part in ("", ".", "..", ".git"):
                raise TreeGuardError("REGENERABLE_INVALID")
        found.add(path)
    return tuple(sorted(found))


def check_expected_head(head: object) -> str | None:
    """Return the approved HEAD, or None when none was named; refuse a malformed one."""
    if head is None:
        return None
    if type(head) is not str or _HEAD_RE.fullmatch(head) is None:
        raise TreeGuardError("EXPECTED_HEAD_INVALID")
    return head


def check_remove_seconds(seconds: object) -> int | None:
    """Return the stated wait for the removal, or None; it is a whole number of at least 1."""
    if seconds is None:
        return None
    if type(seconds) is not int or seconds < 1:
        raise TreeGuardError("REMOVE_SECONDS_INVALID")
    return seconds


def _covered(path: str, regenerable: Iterable[str]) -> bool:
    # The backup uses the same rule, so plan and backup treat a name alike.
    return backup_create.covered_by_regenerable(path, regenerable)


def _split_z(text: str) -> list:
    return [item for item in text.split("\0") if item]


def _record_digest(record: Mapping[str, Any]) -> str:
    body = {key: value for key, value in record.items() if key != "digest"}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode("utf-8")).hexdigest()


class TreeGuard:
    """Operations on the worktrees of one repository."""

    def __init__(
        self,
        repository: str | os.PathLike[str],
        policy: Policy | Callable[[EvidenceContext], object] | None = None,
        *,
        find_holders: Callable[[str], holders.HolderAnswer] = holders.find_worktree_holders,
        filesystem_type: Callable[[str], str] = filesystem.filesystem_type,
    ) -> None:
        self._policy = policy if policy is not None else DefaultDenyPolicy()
        self._find_holders = find_holders
        self._filesystem_type = filesystem_type
        self._root = os.path.realpath(os.fspath(repository))
        if not os.path.isdir(self._root):
            raise TreeGuardError("REPOSITORY_NOT_FOUND")
        _, text = run_git(self._root, ["rev-parse", "--path-format=absolute", "--git-common-dir"])
        self.repository = os.path.realpath(text.rstrip("\n"))
        self.registry_dir = os.path.join(self.repository, "treeguard")
        self._lease_dir = os.path.join(self.registry_dir, "leases")

    # -- registry ----------------------------------------------------------

    @contextlib.contextmanager
    def _registry_lock(self) -> Iterator[None]:
        registry_io.prepare_registry_dir(self.registry_dir)
        registry_io.prepare_registry_dir(self._lease_dir)
        fd = os.open(os.path.join(self.registry_dir, ".lock"),
                     os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            deadline = time.monotonic() + LOCK_WAIT_SECONDS
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError as exc:
                    if exc.errno not in (errno.EAGAIN, errno.EACCES):
                        raise
                    if time.monotonic() >= deadline:
                        raise TreeGuardError("REGISTRY_BUSY") from exc
                    time.sleep(0.05)
            yield
        finally:
            os.close(fd)

    @staticmethod
    def _check_name(name: object) -> str:
        if type(name) is not str or _NAME_RE.fullmatch(name) is None:
            raise TreeGuardError("INVALID_NAME")
        return name

    def _load(self, name: str) -> dict[str, Any]:
        self._check_name(name)
        try:
            record = registry_io.read_record(
                self.registry_dir, name + _RECORD_SUFFIX,
                expected_schema_version=SCHEMA_VERSION, allowed_fields=_FIELDS)
        except registry_io.RegistryIOError as exc:
            if exc.reason in ("REGISTRY_DIR_NOT_FOUND", "REGISTRY_RECORD_NOT_FOUND"):
                raise TreeGuardError("RECORD_NOT_FOUND") from exc
            raise
        if any(type(record.get(field)) is not kind for field, kind in _FIELDS.items()):
            raise TreeGuardError("RECORD_INVALID")
        if record["name"] != name or record["repository"] != self.repository:
            raise TreeGuardError("RECORD_INVALID")
        return record

    def _save(self, record: dict[str, Any], **changes: Any) -> dict[str, Any]:
        record = {**record, **changes}
        record["digest"] = _record_digest(record)
        registry_io.write_record(self.registry_dir, record["name"] + _RECORD_SUFFIX, record)
        return record

    def _load_all(self) -> tuple[list, list]:
        """Return the readable records and the names of the unreadable ones."""
        try:
            files = sorted(os.listdir(self.registry_dir))
        except FileNotFoundError:
            return [], []
        records, unreadable = [], []
        for file in files:
            if file.startswith(".") or not file.endswith(_RECORD_SUFFIX):
                continue
            name = file[:-len(_RECORD_SUFFIX)]
            try:
                records.append(self._load(name))
            except REFUSALS:
                unreadable.append(name)
        return records, unreadable

    # -- facts -------------------------------------------------------------

    def _worktrees(self) -> list:
        _, text = run_git(self._root, ["worktree", "list", "--porcelain", "-z"])
        return worktree_list.parse_worktree_list(text)

    def _entry(self, path: str) -> Any:
        return next((entry for entry in self._worktrees() if entry.path == path), None)

    @staticmethod
    def _branch_of(entry: Any) -> str:
        branch = entry.branch or DETACHED
        prefix = "refs/heads/"
        return branch[len(prefix):] if branch.startswith(prefix) else branch

    def _require_platform(self, location: str) -> None:
        reasons = platform_support.check_support(
            platform.system(), self._filesystem_type(self.repository),
            self._filesystem_type(location))
        if reasons:
            raise TreeGuardError("UNSUPPORTED_PLATFORM_OR_FILESYSTEM", reasons)

    def _require_supported(self, cwd: str, base: str | None = None) -> None:
        """Refuse a repository in which a TreeGuard Git call could run a program."""
        _, text = run_git(cwd, ["config", "--list", "-z"])
        config = config_list.parse_config_list(text)
        submodules = False
        if base is not None:
            _, tree = run_git(cwd, ["ls-tree", "-r", "-z", base])
            for item in tree.split("\0"):
                facts, _, path = item.partition("\t")
                submodules = submodules or facts.startswith("160000 ") or path == ".gitmodules"
        # A filter attribute runs nothing without a configured driver, and
        # every configured driver is refused, so no attributes are supplied.
        reasons = repo_support.evaluate(config, [], submodules)
        if any(_RUNS_PROGRAM_RE.fullmatch(key) for key, _ in config or ()):
            reasons.append("program-config")
        if reasons:
            raise TreeGuardError("UNSUPPORTED_REPOSITORY", reasons)

    def _observe(self, record: Mapping[str, Any]) -> dict[str, Any]:
        path = record["worktree_path"]
        try:
            info = os.lstat(path)
        except FileNotFoundError as exc:
            raise TreeGuardError("WORKTREE_GONE") from exc
        if not stat.S_ISDIR(info.st_mode) or os.path.realpath(path) != path:
            raise TreeGuardError("WORKTREE_NOT_A_DIRECTORY")
        entry = self._entry(path)
        if entry is None:
            raise TreeGuardError("WORKTREE_NOT_LISTED")
        return {
            "real_path": path, "device": info.st_dev, "inode": info.st_ino,
            "owner_uid": info.st_uid, "mode": info.st_mode,
            "branch": self._branch_of(entry), "HEAD": entry.head,
            "locked": entry.locked,
        }

    def _mismatches(self, record: Mapping[str, Any], *,
                    locked: bool = True) -> tuple[dict[str, Any], list]:
        """Return the observed facts and every identity mismatch reason."""
        seen = self._observe(record)
        recorded = verify.WorktreeIdentityFacts(
            real_path=record["worktree_path"], device_id=record["device"],
            inode=record["inode"], owner_uid=record["owner_uid"],
            mode=record["mode"], branch_name=record["branch"],
            head_commit=record["head"], lock_present=locked,
            record_digest=record["digest"])
        observed = verify.WorktreeIdentityFacts(
            real_path=seen["real_path"], device_id=seen["device"],
            inode=seen["inode"], owner_uid=seen["owner_uid"],
            mode=seen["mode"], branch_name=seen["branch"],
            head_commit=seen["HEAD"], lock_present=seen["locked"],
            record_digest=_record_digest(record))
        result = verify.verify_worktree_identity(recorded, observed)
        return seen, [mismatch.reason for mismatch in result.mismatches]

    def _active(self, name: str, *, head_may_differ: bool = False) -> tuple[dict, dict]:
        """Load an ACTIVE record whose worktree is still the recorded one."""
        record = self._load(name)
        if record["state"] != ACTIVE:
            raise TreeGuardError("STATE_" + record["state"])
        seen, reasons = self._mismatches(record)
        if head_may_differ:
            reasons = [reason for reason in reasons if reason != "HEAD_MISMATCH"]
        if reasons:
            raise TreeGuardError("IDENTITY_MISMATCH", reasons)
        return record, seen

    def is_ancestor(self, ancestor: str, descendant: str) -> bool | None:
        """Whether ``descendant`` contains ``ancestor``; None when unknown."""
        try:
            status, _ = run_git(self._root, ["merge-base", "--is-ancestor", ancestor, descendant],
                                ok_statuses=(0, 1))
        except GitError:
            return None
        return status == 0

    def _lease(self, name: str) -> lease.Lease | None:
        try:
            return lease.status(self._lease_dir, name)
        except lease.LeaseError as exc:
            if exc.reason == lease.LEASE_NOT_HELD:
                return None
            raise

    # -- create ------------------------------------------------------------

    def create(self, name: str, path: str, branch: str, base: str) -> dict[str, Any]:
        """Create, record and lock a new worktree on a new branch (R2)."""
        self._check_name(name)
        with self._registry_lock():
            if os.path.lexists(os.path.join(self.registry_dir, name + _RECORD_SUFFIX)):
                raise TreeGuardError("NAME_IN_USE")
            entries = self._worktrees()
            records, unreadable = self._load_all()
            if unreadable:
                raise TreeGuardError("RECORD_UNREADABLE", unreadable)
            live = [r["worktree_path"] for r in records if r["state"] != RETIRED]
            plan = create_plan.plan_worktree_creation(
                path, branch, base, [entry.path for entry in entries],
                [branch] if self._branch_exists(branch) else [], live)
            if plan["reasons"]:
                raise TreeGuardError("CREATE_REFUSED", plan["reasons"])
            parent, leaf = os.path.split(path)
            parent = os.path.realpath(parent)
            path = os.path.join(parent, leaf)
            if os.path.lexists(path):
                raise TreeGuardError("PATH_EXISTS")
            if not os.path.isdir(parent):
                raise TreeGuardError("PARENT_NOT_FOUND")
            outer = [entry.path for entry in entries if not entry.bare] + [self.repository]
            if any(holders.is_inside_worktree(path, root) for root in outer):
                raise TreeGuardError("PATH_INSIDE_WORKTREE")
            self._require_platform(parent)
            status, found = run_git(
                self._root, ["rev-parse", "--verify", "--quiet", base + "^{commit}"],
                ok_statuses=(0, 1))
            if status != 0 or found.strip() != base:
                raise TreeGuardError("BASE_NOT_FOUND")
            self._require_supported(self._root, base)

            run_git(self._root, ["worktree", "add", "-b", branch, path, base])
            record = {
                "schema_version": SCHEMA_VERSION, "name": name, "state": CREATING,
                "repository": self.repository, "worktree_path": path,
                "branch": branch, "base": base, "head": base,
                "created_at": int(time.time()), "audit": [],
            }
            seen = self._observe(record)
            if seen["HEAD"] != base or seen["branch"] != branch:
                raise TreeGuardError("CREATED_WORKTREE_DIFFERS")
            record = self._save(record, **{
                key: seen[key] for key in ("device", "inode", "owner_uid", "mode")})
            return self._finish_create(record)

    def _branch_exists(self, branch: object) -> bool:
        if type(branch) is not str or not branch or "\0" in branch:
            return False  # the plan refuses it
        status, _ = run_git(self._root, ["rev-parse", "--verify", "--quiet", "refs/heads/" + branch],
                            ok_statuses=(0, 1))
        return status == 0

    def _lock_worktree(self, record: Mapping[str, Any]) -> None:
        run_git(self._root, ["worktree", "lock", "--reason", "treeguard:" + record["name"],
                             record["worktree_path"]])

    def _finish_create(self, record: dict[str, Any]) -> dict[str, Any]:
        if not self._entry(record["worktree_path"]).locked:
            self._lock_worktree(record)
        return self._save(record, state=ACTIVE)

    # -- read-only ---------------------------------------------------------

    def verify(self, name: str) -> list:
        """Every identity mismatch between the record and the worktree (R3)."""
        return self._mismatches(self._load(name))[1]

    def list(self) -> dict[str, Any]:
        """All records with their lease state (R5)."""
        records, unreadable = self._load_all()
        view = status_view.build_list_view([self._with_lease(record) for record in records])
        details = {record["worktree_path"]: record for record in records}
        for item in view["records"]:
            record = details.get(item["worktree_path"])
            if record is not None:
                item.update(name=record["name"], state=record["state"])
        return {**view, "unreadable": unreadable}

    def status(self, name: str) -> dict[str, Any]:
        """One record, its lease and whether the lease has expired (R5)."""
        record = self._load(name)
        held = self._lease(name)
        view = {key: value for key, value in record.items() if key not in ("audit", "digest")}
        view["lease_state"] = self._lease_word(held)
        if held is not None:
            # The owner token is the caller's secret and is never shown.
            view.update(lease_holder=held.holder, lease_generation=held.generation,
                        lease_expires_at=int(held.expires_at))
        return view

    @staticmethod
    def _lease_word(held: lease.Lease | None) -> str:
        if held is None:
            return "none"
        return "expired" if held.expired else "held"

    def _with_lease(self, record: Mapping[str, Any]) -> dict[str, Any]:
        try:
            word = self._lease_word(self._lease(record["name"]))
        except lease.LeaseError as exc:
            word = exc.reason
        return {**record, "lease_state": word}

    # -- lease -------------------------------------------------------------

    def lease_acquire(self, name: str, holder: str, ttl_seconds: float) -> lease.Lease:
        """Become the single writer; the returned owner token proves it (L1)."""
        with self._registry_lock():
            self._active(name, head_may_differ=True)
            return lease.acquire(self._lease_dir, name, holder, ttl_seconds)

    def lease_renew(self, name: str, token: str, generation: int, ttl_seconds: float) -> lease.Lease:
        with self._registry_lock():
            self._active(name, head_may_differ=True)
            return lease.renew(self._lease_dir, name, token, generation, ttl_seconds)

    def lease_release(self, name: str, token: str, generation: int) -> None:
        with self._registry_lock():
            self._load(name)
            lease.release(self._lease_dir, name, token, generation)

    def lease_recover(self, name: str) -> None:
        """Release an expired lease whose token is lost.

        Refuses unless the lease has expired, no process holds the worktree,
        and the policy approves this one holder and generation.
        """
        with self._registry_lock():
            record = self._load(name)
            held = self._lease(name)
            if held is None:
                raise TreeGuardError("LEASE_NOT_HELD")
            if not held.expired:
                raise TreeGuardError("LEASE_NOT_EXPIRED")
            self._require_no_holders(record["worktree_path"])
            decision = self._ask(record, record["head"],
                                 f"{ACTION_LEASE_RECOVER}:{held.holder}:{held.generation}")
            if not decision.allowed:
                raise TreeGuardError("LEASE_RECOVER_NOT_APPROVED", [decision.reason])
            lease.release(self._lease_dir, name, held.owner, held.generation)

    def _require_no_holders(self, path: str) -> None:
        answer = self._find_holders(path)
        if answer.state == holders.STATE_HOLDERS:
            raise TreeGuardError("PROCESS_HOLDERS_PRESENT", [str(pid) for pid in answer.pids])
        if answer.state != holders.STATE_NONE:
            raise TreeGuardError("PROCESS_HOLDERS_UNKNOWN", [answer.reason or "UNKNOWN"])

    def _ask(self, record: Mapping[str, Any], head: str, action: str) -> Decision:
        return evaluate_policy(self._policy, EvidenceContext(
            repository=self.repository, worktree=record["worktree_path"],
            head=head, action=action))

    # -- record result -----------------------------------------------------

    def record_result(self, name: str, token: str, generation: int) -> dict[str, Any]:
        """Record the worktree's current HEAD as its result (R4)."""
        with self._registry_lock():
            record, seen = self._active(name, head_may_differ=True)
            held = self._lease(name)
            if held is not None and held.expired:
                raise TreeGuardError("LEASE_EXPIRED")
            decision = record_result.decide_record_result({
                "base_sha": record["base"], "new_head_sha": seen["HEAD"],
                "descends_from_base": self.is_ancestor(record["base"], seen["HEAD"]),
                "lease_holder_token": held.owner if held else None,
                "lease_generation": held.generation if held else None,
                "caller_token": token, "caller_generation": generation,
            })
            if not decision.allowed:
                raise TreeGuardError("RECORD_RESULT_REFUSED", decision.reasons)
            return self._save(record, head=seen["HEAD"])

    # -- backup ------------------------------------------------------------

    def backup(self, name: str, backup_dir: str, exclusions: Iterable[str] = ()) -> backup_create.BackupResult:
        """Back the worktree up and verify every artefact's checksum (B1)."""
        with self._registry_lock():
            record, _ = self._active(name, head_may_differ=True)
            return self._backup(record, backup_dir, exclusions)

    def _backup(self, record: Mapping[str, Any], backup_dir: str,
                exclusions: Iterable[str], regenerable: tuple = ()) -> backup_create.BackupResult:
        path = record["worktree_path"]
        self._require_supported(path)
        result = backup_create.create_backup(
            path, backup_dir, list(exclusions), runner=_backup_git,
            regenerable=regenerable)
        if not backup_manifest.verify_manifest(result.backup_dir, result.manifest).verified:
            raise TreeGuardError("BACKUP_NOT_VERIFIED")
        return result

    def _retire_backup_scope(self, record: Mapping[str, Any]) -> backup_scope.BackupScope:
        """How much history the retirement backup must hold.

        A policy answer that proves the worktree's commit published makes
        the history safe elsewhere, so no backup history is needed.  Every
        other answer -- denied, malformed, or raised -- needs the whole
        history, because the module treats anything but a proved ``True``
        as uncertain.
        """
        seen, _ = self._mismatches(record)
        return self._scope_for(record, seen["HEAD"])

    def _scope_for(self, record: Mapping[str, Any], head: str) -> backup_scope.BackupScope:
        published = self._ask(record, head, ACTION_PUBLISHED).allowed
        return backup_scope.backup_scope({"commit_published": published})

    @staticmethod
    def _credential_refusals(path: str, ignored: list, regenerable: tuple) -> list:
        """The credential-name refusals the retirement backup would make."""
        _, untracked = run_git(path, ["ls-files", "--others", "--exclude-standard", "-z"])
        _, index = run_git(path, ["ls-files", "-z"])
        _, tree = run_git(path, ["ls-tree", "-r", "--name-only", "-z", "HEAD"])
        return list(backup_create.credential_path_refusals(
            _split_z(untracked), ignored, _split_z(index) + _split_z(tree), regenerable))

    # -- retire ------------------------------------------------------------

    def retire_plan(self, name: str, token: str | None = None, generation: int | None = None,
                    regenerable: Iterable[str] = (), expected_head: str | None = None,
                    *, approval: ApprovedLeftovers | None = None) -> RetirePlan:
        """Every reason this worktree may not be retired; changes nothing (R6).

        ``regenerable`` names ignored paths that can be rebuilt; ``expected_head``
        is the HEAD the caller approved.  Both are bound into the digest.
        """
        regenerable = normalize_regenerable(regenerable)
        expected_head = check_expected_head(expected_head)
        return self._plan(self._load(name), token, generation, regenerable, expected_head, approval)

    def _plan(self, record: Mapping[str, Any], token: str | None, generation: int | None,
              regenerable: tuple = (), expected_head: str | None = None,
              approval: ApprovedLeftovers | None = None, *, locked: bool = True) -> RetirePlan:
        path, extra = record["worktree_path"], []
        if approval is not None and (path != approval.path or expected_head is None):
            raise TreeGuardError("RETIRE_REFUSED", ["STALE_PLAN"])
        if record["state"] != ACTIVE:
            extra.append("STATE_" + record["state"])
        seen, mismatches = self._mismatches(record, locked=locked)
        extra.extend(reason for reason in mismatches if reason != "HEAD_MISMATCH")
        head_matches = "HEAD_MISMATCH" not in mismatches
        if expected_head is not None:
            if seen["HEAD"] != expected_head:
                head_matches = False
            elif not head_matches:
                head_matches = self.is_ancestor(record["head"], seen["HEAD"]) is True
        self._require_supported(path)
        clean, ignored = self._cleanliness(path, approval)
        # Only an ignored file is ever taken out of the list; tracked and
        # unignored files were judged by _cleanliness and are not affected.
        unnamed = [item for item in ignored if not _covered(item, regenerable)]
        if approval is not None:
            if tuple(sorted(unnamed)) != approval.ignored:
                extra.append("STALE_PLAN")
            else:
                unnamed = []
        if not ignored_guard.evaluate(unnamed, ignored_guard.OPERATION_RETIRE)["decision"].allowed:
            extra.append("IGNORED_FILES_WOULD_BE_LOST")
        # The execute backs up before removal unless the commits are proved
        # published; refuse here what that backup would refuse, so the plan
        # and the execute decide alike.
        published = self._ask(record, seen["HEAD"], ACTION_PUBLISHED).allowed
        scope = backup_scope.backup_scope({"commit_published": published})
        if ((approval is not None or scope.kind != "none") and
                self._credential_refusals(path, ignored, regenerable)):
            extra.append(backup_scan.REASON_CREDENTIAL_PATH)
        held = self._lease(record["name"])
        is_self = held is not None and held.owner == token and held.generation == generation
        answer = self._find_holders(path)
        pids = ([str(pid) for pid in answer.pids]
                if answer.state in (holders.STATE_HOLDERS, holders.STATE_NONE)
                else retire_plan.UNKNOWN)
        facts = {
            "identity_match": not [r for r in mismatches if r != "HEAD_MISMATCH"],
            "head_matches_record": head_matches,
            "lease_state": "none" if held is None else "held",
            "lease_holder_is_self": is_self,
            "worktree_clean": clean,
            "commits_published": published,
            "commits_integrated": self._ask(record, seen["HEAD"], ACTION_INTEGRATED).allowed,
            "process_holder_result": pids,
            # Further facts are bound into the digest the caller approves.
            "name": record["name"], "record": record["digest"],
            "head": seen["HEAD"], "other_reasons": list(extra),
        }
        # Added only when used, so a plan without them has the digest it always had.
        if regenerable:
            facts["regenerable"] = list(regenerable)
        if expected_head is not None:
            facts["expected_head"] = expected_head
        if approval is not None:
            _, index = run_git(path, ["ls-files", "--stage", "-z"])
            facts["approved"] = (approval.path, approval.tracked, approval.untracked, approval.ignored)
            facts["index"] = hashlib.sha256(index.encode("utf-8", "surrogateescape")).hexdigest()
            if clean:
                facts["files"] = _file_state(path, (*approval.tracked, *approval.untracked, *ignored))
        plan = retire_plan.evaluate_retire_plan(facts)
        return RetirePlan(list(plan.refusal_reasons) + extra, plan.digest,
                          seen["HEAD"], len(ignored) - len(unnamed))

    @staticmethod
    def _cleanliness(path: str, approval: ApprovedLeftovers | None = None) -> tuple[bool, list]:
        """Whether nothing is uncommitted, and the ignored files."""
        if approval is None:
            _, changed = run_git(path, ["diff", "--name-only", "-z", "--no-ext-diff", "--no-textconv", "HEAD"])
        _, untracked = run_git(path, ["ls-files", "--others", "--exclude-standard", "-z"])
        _, ignored = run_git(path, ["ls-files", "--others", "--ignored", "--exclude-standard", "-z"])
        # A file flagged assume-unchanged or skip-worktree hides its changes.
        _, flags = run_git(path, ["ls-files", "-v", "-z"])
        hidden = any(item[0] == "S" or item[0].islower() for item in flags.split("\0") if item)
        if approval is not None:
            tracked = set()
            for options in ([], ["--cached"]):
                _, names = run_git(path, ["diff", "--name-only", "-z", "--no-renames",
                                          "--no-ext-diff", "--no-textconv", *options, "HEAD", "--"])
                tracked.update(_split_z(names))
            clean = (not hidden and tuple(sorted(tracked)) == approval.tracked and
                     tuple(sorted(_split_z(untracked))) == approval.untracked)
            return clean, _split_z(ignored)
        return not (changed or untracked or hidden), [p for p in ignored.split("\0") if p]

    def retire_execute(self, name: str, digest: str, backup_dir: str,
                       token: str | None = None, generation: int | None = None,
                       regenerable: Iterable[str] = (), expected_head: str | None = None,
                       remove_seconds: int | None = None, *,
                       approval: ApprovedLeftovers | None = None) -> dict[str, Any]:
        """Back up, then remove the worktree the approved plan describes (R6).

        The branch is kept.  A backup is written with the branch's whole
        history unless the policy proves the commits are published; then
        the history is already safe and no backup is written.  Git itself
        refuses to remove a worktree with modified or untracked files that
        appeared after the last check; it does not refuse over a new ignored
        file.

        ``regenerable`` and ``expected_head`` must be the ones the approved plan
        was made with, else the digest differs.  The ignored files they name go
        with the one removal; their number is returned as ``ignored_removed``.
        ``remove_seconds`` is the wait for ``git worktree remove`` alone; every
        other Git call keeps its own wait.
        """
        regenerable = normalize_regenerable(regenerable)
        expected_head = check_expected_head(expected_head)
        remove_seconds = check_remove_seconds(remove_seconds)
        with self._registry_lock():
            record = self._load(name)
            self._gate(record, digest, token, generation, regenerable, expected_head, approval)
            if approval is not None or self._retire_backup_scope(record).kind != "none":
                # What the named paths cover is removed as rebuildable; the
                # backup neither keeps nor judges it, as the plan did not.
                backup = self._backup(record, backup_dir, (), regenerable)
            # The backup takes time; the facts must still be the approved ones.
            fresh = self._gate(record, digest, token, generation, regenerable, expected_head, approval)
            path = record["worktree_path"]
            original = record
            # The approved HEAD is saved with RETIRING, so that a later repair
            # does not refuse with the same mismatch.
            record = self._save(record, state=RETIRING, head=fresh.head)
            limit = {} if remove_seconds is None else {"timeout": float(remove_seconds)}
            try:
                run_git(self._root, ["worktree", "unlock", path])
                if approval is not None:
                    approval.recheck()
                    if (backup.head_sha != fresh.head or backup.branch != record["branch"] or
                            tuple(sorted(backup.archivable_files)) != approval.untracked or
                            not stat.S_ISREG(backup.manifest_path.lstat().st_mode) or
                            backup.manifest_path.read_bytes() !=
                            backup_manifest.manifest_to_json(backup.manifest).encode("utf-8") or
                            not backup_manifest.verify_manifest(backup.backup_dir, backup.manifest).verified):
                        raise TreeGuardError("BACKUP_NOT_VERIFIED")
                    # Compare with the original ACTIVE record. Only our own
                    # unlock and RETIRING transition are expected to differ.
                    if self._load(name) != record:
                        raise TreeGuardError("RETIRE_REFUSED", ["STALE_PLAN"])
                    self._gate(original, digest, token, generation, regenerable,
                               expected_head, approval, locked=False)
                    approval.discard()
                run_git(self._root, ["worktree", "remove", path], **limit)
            except Exception as exc:
                # Only approved leftovers need rollback for non-Git failures
                # in the final checks. Keep clean interruptions for repair().
                if approval is None and not isinstance(exc, GitError):
                    raise
                # Put it back only if it is still there; otherwise reconcile
                # reports RETIRE_INCOMPLETE and repair() settles it.
                entry = self._entry(path)
                if entry is not None and os.path.isdir(path):
                    if approval is None:
                        self._finish_create(record)
                    else:
                        if not entry.locked:
                            self._lock_worktree(original)
                        if self._load(name) == record:
                            self._save(original)
                raise
            record = self._save(record, state=RETIRED)
            if token is not None and generation is not None and self._lease(name) is not None:
                lease.release(self._lease_dir, name, token, generation)
            return {**record, "ignored_removed": fresh.ignored_removed}

    def _gate(self, record: Mapping[str, Any], digest: str, token: str | None,
              generation: int | None, regenerable: tuple = (),
              expected_head: str | None = None, approval: ApprovedLeftovers | None = None,
              *, locked: bool = True) -> RetirePlan:
        fresh = self._plan(record, token, generation, regenerable, expected_head, approval, locked=locked)
        gate = retire_execute_gate.decide_execute_gate(digest, fresh.digest, fresh.reasons)
        if not gate.allowed:
            raise TreeGuardError("RETIRE_REFUSED", list(gate.reasons) + fresh.reasons)
        return fresh

    # -- recovery ----------------------------------------------------------

    def rebind(self, name: str, *, moved: bool = False) -> dict[str, Any]:
        """Accept a new device id after a reboot, if nothing else changed (R7).

        ``moved`` also accepts a new inode, for a worktree copied to another
        computer; the device must still be a new one.
        """
        with self._registry_lock():
            record = self._load(name)
            if record["state"] != ACTIVE:
                raise TreeGuardError("STATE_" + record["state"])
            seen, reasons = self._mismatches(record)
            accepted = ("DEVICE_CHANGED", "INODE_CHANGED") if moved is True else ("DEVICE_CHANGED",)
            others = [reason for reason in reasons if reason not in accepted]
            head = record["head"]
            if "HEAD_MISMATCH" in others and self.is_ancestor(head, seen["HEAD"]) is True:
                # Work committed before the reboot and not yet recorded.  The
                # record keeps its HEAD; record-result moves it as usual.
                others.remove("HEAD_MISMATCH")
                head = seen["HEAD"]
            if others:
                raise TreeGuardError("REBIND_REFUSED", others)
            recorded = {
                "real_path": record["worktree_path"], "HEAD": head,
                **{key: record[key] for key in ("device", "inode", "owner_uid", "mode", "branch")},
            }
            decision = rebind.decide_rebind(recorded, seen, moved=moved)
            if not decision.allowed:
                raise TreeGuardError("REBIND_REFUSED", decision.reasons)
            note = f"{int(time.time())} rebind device {record['device']} -> {seen['device']}"
            if moved is True:
                note += f" inode {record['inode']} -> {seen['inode']} (moved computer)"
            return self._save(record, device=seen["device"], inode=seen["inode"],
                              audit=record["audit"] + [note])

    def reconcile(self) -> list:
        """Every disagreement as ``(item, reasons)``; changes nothing (R9)."""
        records, unreadable = self._load_all()
        live = [record for record in records if record["state"] != RETIRED]
        entries = [
            {"path": entry.path, "branch": self._branch_of(entry),
             "head": entry.head, "locked": entry.locked}
            for entry in self._worktrees()[1:]  # the first is the main worktree
        ]
        report = reconcile.reconcile(
            [{"path": r["worktree_path"], "branch": r["branch"], "head": r["head"]} for r in live],
            entries)
        found = {finding.item: list(finding.reasons) for finding in report.findings}
        for record in live:
            if record["state"] != ACTIVE:
                word = "CREATE_INCOMPLETE" if record["state"] == CREATING else "RETIRE_INCOMPLETE"
                found.setdefault(record["worktree_path"], []).append(word)
            # Git keeps listing a locked worktree whose directory was deleted.
            if (any(entry["path"] == record["worktree_path"] for entry in entries)
                    and not os.path.isdir(record["worktree_path"])):
                found.setdefault(record["worktree_path"], []).append("WORKTREE_GONE")
        for name in unreadable:
            found[name] = ["RECORD_UNREADABLE"]
        return sorted(found.items())

    def repair(self, name: str) -> dict[str, Any]:
        """Finish one interrupted create or retire; never deletes (R9)."""
        with self._registry_lock():
            record = self._load(name)
            if record["state"] not in (CREATING, RETIRING):
                raise TreeGuardError("NOTHING_TO_REPAIR")
            path = record["worktree_path"]
            if (record["state"] == RETIRING and not os.path.lexists(path)
                    and self._entry(path) is None):
                return self._save(record, state=RETIRED)
            _, reasons = self._mismatches(record)
            reasons = [reason for reason in reasons if reason != "LOCK_MISSING"]
            if reasons:
                raise TreeGuardError("REPAIR_REFUSED", reasons)
            return self._finish_create(record)


class LocalPolicy(Policy):
    """The command line's approvals, each proved by this repository itself.

    ``integrated_into`` lists refs; a worktree counts as integrated when its
    HEAD is contained in one of them and that ref is not its own branch.
    ``recover`` is the holder and generation a person named for one lost
    lease.  Everything else is denied.
    """

    def __init__(self, integrated_into: Iterable[str] = (),
                 recover: tuple[str, int] | None = None) -> None:
        self._refs = list(integrated_into)
        self._recover = recover
        self.guard: TreeGuard | None = None

    def evaluate(self, context: EvidenceContext) -> Decision:
        if context.action == ACTION_INTEGRATED and self.guard is not None:
            entry = self.guard._entry(context.worktree)
            for ref in self._refs:
                if not ref.startswith(("refs/heads/", "refs/remotes/")):
                    continue
                if entry is None or ref == entry.branch:
                    continue
                if self.guard.is_ancestor(context.head, ref):
                    return Decision(allowed=True, reason="INTEGRATED_LOCALLY")
        if self._recover is not None:
            holder, generation = self._recover
            if context.action == f"{ACTION_LEASE_RECOVER}:{holder}:{generation}":
                return Decision(allowed=True, reason="NAMED_BY_OPERATOR")
        return Decision(allowed=False, reason="NOT_PROVED_LOCALLY")
