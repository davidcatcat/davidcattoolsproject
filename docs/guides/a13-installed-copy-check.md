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

## What to record

Record the commit, the command, the answer, and the exit code. Record no path of the home, no account, and no host. A check that was not made is written down as not made.

This check does not replace a run on a clean machine as the clean-machine check guide describes it.
