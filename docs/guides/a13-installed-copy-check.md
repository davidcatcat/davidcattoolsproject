# A13 Installed-Copy Check

Status: docs only. This page tells the PM, the Advisor, and a Developer how to check that a feature for users of an installed llmtool works in an installed copy, and what to record from that check.

Why this check exists: pull request 4857 let a user allow an own Worker in the local settings, and its tests put a stand-in for llmtool's own repository identity. In an installed copy that identity comes from llmtool's own trust file, which a user does not have, so every Worker stayed refused. A feature can pass every test and still have no effect for users of an installed copy; this check is how that is found before the feature is called done.

## When

An installed copy must be checked before a feature for users of an installed llmtool is called done. It must also be checked whenever a test for the feature puts a stand-in for a settings file, a trust file, or a repository identity, because the stand-in in the test is not the file a user has.

## Where

The check runs in a user account that has no llmtool files, on a clean machine or a test host.

A temporary HOME in an account that already uses llmtool is not enough. The modules that read llmtool's own trust file and the script that makes the worktrees take the home folder from the account and not from HOME, so they read the real files of that account. On 2026-12-23 the same question gave `WORKER_REPOSITORY_CONFIG_INVALID` with a really empty home and `WORKER_POLICY_INVALID` with only HOME changed; the two different answers show that the run with only HOME changed answered from the real files of the account, not from the stand-in.

## How

1. Build the package tree and install it as the [release build page](a13-release-build-draft.md) says. Never run the feature from a checkout.
2. Make the settings with `llmtool setup` as a user would.
3. Change only what the feature's guide tells the user to change.
4. Run the command that shows the effect. For a Worker this is `llmtool dispatch-check` with the name of the Worker. It starts no AI; it prints one line with the answer (such as `allowed`) and a reason, and it ends with exit code 3 when the Worker is refused.

## Walk a whole project Task

The check above looks at one feature. To see where a whole project Task stops in an installed copy, run the walk from a checkout, after a change to a step of a project Task and before a release:

```sh
python3 tools/llmtool/scripts/installed_copy_walk.py
```

Run it on a test host, in an account without any llmtool file and not as root; it refuses otherwise. It builds the package tree, uses only that copy, and takes away at the end what it made, also after Ctrl-C. Only a hard kill or a power loss leaves files: a folder `llmtool-walk-` with random letters in the home, `.config/llmtool`, `.config/gh-ai` and `.local/state/llmtool`.

It needs Python 3.9 or newer and Git. To put PyYAML into the copy as a release build does, add `--pyyaml-archive` and `--pyyaml-sha256`; without them the copy uses the PyYAML of the Python that runs the script, and `setup` refuses when there is none.

Each step gives one line: its name, `done`, `refused`, `not reached` or `not possible here`, the exit code, and the fixed code. A code that starts with `WALK_` comes from the script and not from llmtool. Exit code 0 means only that the walk came to its end.

What the answers do not show:

- `done` shows only that llmtool did not refuse the step. The AI programs, the GitHub program and GitHub are stand-ins, and the logins and the session of the PM are made up.
- `not reached` says nothing about the step itself. A stop hides every stop behind it, so run the walk again after each repair.
- `refused` can also come from a stand-in: llmtool looks for the GitHub program in fixed system folders for some reads, and no stand-in is there. Read the code before you call it a fault.
- The advance to the pull request is always `not possible here`, because llmtool pushes only to the real GitHub. The start of a Reviewer and the merge come after it, so the walk never reaches them.

## Walk on to the local commit

With the option `--until-push` the walk also runs `llmtool task advance` once, up to the place where a push would begin:

```sh
python3 tools/llmtool/scripts/installed_copy_walk.py --until-push
```

The option works with both values of `--route`. The walk then registers its project with the permission `branch_push` false and grants no consent for that operation. With this setting `task advance` is meant to commit the change, record the result, and then refuse with `PROJECT_PERMISSION_DENIED`.

The step is named `advance-until-push` and comes after `delivery-record`. It runs when the Developer was started, also when `delivery-record` is refused. Here `done` means that this refusal was the answer, that the worktree has exactly one new commit with the line of the stand-in, and that llmtool's record of the worktree names that commit. Every other outcome is `refused` with the code of llmtool. So `refused` with `PROJECT_PERMISSION_DENIED` means that the commit or its record is missing.

The step shows no push, no pull request, and no local check of the project; none of them is run. The three steps after it stay as they are without the option.

## The walk with Claude as Developer

Without an option the walk uses OpenCode as the Developer. With the option `--route claude` it uses Claude:

```sh
python3 tools/llmtool/scripts/installed_copy_walk.py --route claude
```

The two options can be given together:

```sh
python3 tools/llmtool/scripts/installed_copy_walk.py --route claude --until-push
```

The program `claude` is a stand-in then too. The walk makes an empty private account folder and the entry for it in config.yaml, as a user does by hand, and takes both away at the end. It makes up no sign-in and reads none, so the walk says nothing about the sign-in of the real program.

On Linux the step `developer-start` is refused with `BLOCKED_WRITE_ISOLATION`, because llmtool has its write protection for a Claude Developer on the own machine for macOS only. So a walk with Claude shows the start and the steps after it only on macOS. It is run there in an account without any llmtool file, before llmtool is installed or set up in that account, because the script refuses an account that has llmtool files. That makes it a useful first step in the account that is made for a first real run, and it does not replace that run.

No walk with Claude on macOS is recorded on this page.

## An empty account on a Linux host

Where the program bubblewrap (bwrap) is there and works without root, the walk can run in a sandbox with an empty home: nothing of the real account is in sight, there is no network, and all is gone at the end.

In the command, `<checkout>` stands for the folder of the checkout.

```sh
bwrap --dir /home \
  --ro-bind /usr /usr \
  --ro-bind /etc /etc \
  --symlink usr/bin /bin \
  --symlink usr/sbin /sbin \
  --symlink usr/lib /lib \
  --symlink usr/lib64 /lib64 \
  --dev /dev \
  --proc /proc \
  --tmpfs /tmp \
  --tmpfs "$HOME" \
  --ro-bind <checkout> <checkout> \
  --unshare-net \
  --die-with-parent \
  --chdir / \
  python3 <checkout>/tools/llmtool/scripts/installed_copy_walk.py
```

The links for `bin`, `sbin`, `lib` and `lib64` are for a system where these folders are links into `usr`. The whole root folder is not bound into the sandbox: then the folder `/` has an owner that llmtool does not trust, and it gives refusals that a real account does not have. For the same reason a refusal that names a system program under `/usr` can come from the sandbox alone. Nothing is installed for this, and no root rights are used.

## What the first walks found

On 2026-12-23 the first walk, in an account in use, stopped at `setup` and at the registration, because the folder `.config` could be written to by the group. The second walk, in the sandbox, from `main` at `aba3d375`, went through `build`, `install`, `setup`, `allow-worker`, `git-project`, `register-project`, `consent` and `record-task`, and stopped at `worktree` with `TRUST_MISSING`; the steps after it were not reached.

## What to record

Record the commit, the command, the answer, and the exit code. Record no path of the home, no account, and no host. A check that was not made is written down as not made.

This check does not replace a run on a clean machine as the clean-machine check guide describes it.
