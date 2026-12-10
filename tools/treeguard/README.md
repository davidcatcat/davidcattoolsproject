# TreeGuard

Guarded Git worktrees for several writers on one machine: each worktree has one
recorded identity, one writer at a time, and is removed only when nothing would
be lost. Python 3.9 or later and local Git only; macOS and Linux, local disks.
The specification is issue #2787.

## Use

```sh
export PYTHONPATH=tools/treeguard
python3 -m treeguard create task1 --path /work/task1 --branch feat/task1 --base <full commit id>
python3 -m treeguard lease-acquire task1 --holder me --ttl 3600   # prints token and generation

export TREEGUARD_LEASE_TOKEN=<token>
python3 -m treeguard record-result task1 --generation 1           # after committing
python3 -m treeguard lease-release task1 --generation 1

python3 -m treeguard retire-plan task1 --integrated-into refs/heads/main    # prints a digest
python3 -m treeguard retire-execute task1 --integrated-into refs/heads/main \
  --digest <digest> --backup-to /backups/task1
```

`retire-execute` writes a full backup of the branch history before it removes
the worktree, unless the policy proves the worktree's commits are already
published; in that case it removes the worktree without writing a backup. A
`backup` call you make yourself always writes the whole history.

`list`, `status`, `verify` and `reconcile` only read. `backup`, `repair` (finish an
interrupted create or retire), `rebind` (after a reboot) and `lease-recover` (an
expired lease whose token is lost) cover the rest. Each call prints one JSON
object; the exit status is 0 ok, 1 refused, 2 unknown, 3 bad input, 4 error.

From Python, use `treeguard.engine.TreeGuard(repository, policy)`. The policy
supplies the publication evidence and approvals; without one everything is denied.

## What it does not do

- The lease is cooperative: it cannot stop a writer that does not use TreeGuard.
- It never forces, cleans, resets or discards. A worktree with uncommitted or
  ignored files is not removed; remove them yourself first.
- A squash-merged branch is not contained in `main`, so `--integrated-into`
  refuses it; supplying other evidence needs a policy in Python.
- Repositories with configured Git filters, partial clones, submodules, config
  includes or external diff programs are refused, so that no hook or filter runs.
  A `filter=` attribute alone, with no configured driver, runs nothing and is
  not refused.
