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

Both retire commands take three optional options. Without them, behaviour is as before.

- `--regenerable PATH` (repeatable) names an ignored path that can be rebuilt.
  A path ending in `/` covers what is below it; any other path is one exact
  file. The named paths are part of the plan, so the digest covers them, and
  `retire-execute` must name the same ones. Nothing is deleted first: the one
  `git worktree remove` takes them, and the `RETIRED` answer carries
  `ignored_removed`, the number of ignored files that went with it. An ignored
  file that was not named still refuses the retire, and a tracked or unignored
  file is judged as before whatever is named. An absolute path, or one with an
  empty, `.`, `..` or `.git` part, is bad input (exit status 3).
- `--expected-head SHA` names the HEAD the caller approved. A worktree whose
  HEAD moved since it was recorded is refused with `HEAD_MISMATCH`; with this
  option it goes on only if its HEAD is that commit and descends from the
  recorded one. It is part of the digest, and `retire-execute` must name the
  same one.
- `--remove-seconds N` (`retire-execute` only; a whole number of at least 1)
  sets the wait for the `git worktree remove` call and for no other Git call.
  Without it every Git call keeps its fixed 120 seconds.

`list`, `status`, `verify` and `reconcile` only read. `backup`, `repair` (finish an
interrupted create or retire), `rebind` (after a reboot; with `--moved-computer`
also after the worktree was copied to another computer) and `lease-recover` (an
expired lease whose token is lost) cover the rest. Each call prints one JSON
object; the exit status is 0 ok, 1 refused, 2 unknown, 3 bad input, 4 error.

From Python, use `treeguard.engine.TreeGuard(repository, policy)`. The policy
supplies the publication evidence and approvals; without one everything is denied.

For D6 retirement, llmtool can pass `ApprovedLeftovers` through the Python API.
TreeGuard compares the exact tracked, untracked and ignored paths with the
approval and verifies a private backup before llmtool discards changes.
Accepted ignored files remain excluded from the backup. They disappear with
the worktree when Git removes it.

## What it does not do

- The lease is cooperative: it cannot stop a writer that does not use TreeGuard.
- The standalone CLI never forces, cleans, resets or discards. A worktree with uncommitted or
  unnamed ignored files is not removed; remove them yourself first, or name
  the ones that can be rebuilt with `--regenerable`.
- A squash-merged branch is not contained in `main`, so `--integrated-into`
  refuses it; supplying other evidence needs a policy in Python.
- Repositories with configured Git filters, partial clones, submodules, config
  includes or external diff programs are refused, so that no hook or filter runs.
  A `filter=` attribute alone, with no configured driver, runs nothing and is
  not refused.
