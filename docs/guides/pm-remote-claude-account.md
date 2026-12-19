# PM: How a remote Claude place gets a sign-in for an account

A remote Claude place is a remote host where llmtool starts the Claude CLI. The CLI on that host has to be signed in for the account the work runs under, and the places file is what tells llmtool which directory on the host holds that sign-in. This guide is for the PM who has to set that up or look at it.

## What binds a place to an account

The user places file (`places.json`, in the user's llmtool settings folder) names each place's Claude route. For a remote place, that route's `routes.claude.signin` entry is either:

- one remote directory, or
- a map from account name to remote directory.

The check for which of the two is allowed lives in `tools/llmtool/llmtool/place_catalogue.py`. Either way, the directory that ends up used on the host is the one bound to the account that the claude-developer role resolves to: the role's account comes from `resolve_role` in `tools/llmtool/llmtool/role_config.py`, and the place-selection code in `tools/llmtool/llmtool/developer_place_selection.py` uses it both for runs and for the doctor's remote probe. So the account name and the directory are the two halves of one binding.

## Who signs in, and where it lands

Only the Owner signs in on the host. The sign-in is made on the host itself, usually with the plain `claude auth login` command, which stores the sign-in in the CLI's default directory for that host user (with `CLAUDE_CONFIG_DIR` unset). A sign-in in any other directory is possible only when `CLAUDE_CONFIG_DIR` is set to that directory during the sign-in.

Never assume where a sign-in landed. Before binding a directory to the account name in the places file, check the directory on the host:

1. On the host, with `CLAUDE_CONFIG_DIR` set to the directory in question, run `claude auth status`. It must exit 0 and report `loggedIn` true.
2. Confirm that the account it reports is the one the Owner named.
3. Show only a masked value when you write it down (for example, first and last characters with the middle hidden). Never write the account's address or any full value where others can read it; that includes a GitHub issue or comment.

One directory holds one sign-in. If two account names in the places file are bound to the same directory, they are the same sign-in.

Changing the role's account or the places file is a user-level settings change. Make it only on the Owner's word.

## What the doctor shows

The doctor's `remote_claude_cli` line in `tools/llmtool/llmtool/doctor.py` (built by `remote_claude_line` through its remote probe) reports on the host using the same binding:

- Code `REMOTE_ACCOUNT_MISSING` when the place has no directory bound to the account the role resolves to. Fix the places file on the Owner's word; do not guess a directory.
- Code `REMOTE_CLI_PRESENT` with `signed_in` yes or no, but only when the host's `claude auth status`, run with `CLAUDE_CONFIG_DIR` set to the bound directory, exits 0 and states its login state: yes for `loggedIn` true, no for `loggedIn` false. Any other exit gives `signed_in` unknown, which means there is no valid sign-in in that directory. Have the Owner sign in on the host and repeat the masked check from above before touching the places file.

## After a sign-in refusal

If a run on the place ends in a sign-in refusal, llmtool records the refusal under the `WORKER_AUTH_UNAVAILABLE` code and holds the claude-developer worker (the hold is recorded in `tools/llmtool/llmtool/start_failure.py`); it stays held until the recovery is recorded with an Owner relay:

```
llmtool worker-quota-recovered claude-developer --owner-relay OWNER_RELAY_COMMENT_URL
```

`OWNER_RELAY_COMMENT_URL` is a placeholder for the Owner's relay comment URL; the command is defined in `tools/llmtool/llmtool/cli.py` and the record itself is written by `record_owner_recovery` in `tools/llmtool/llmtool/worker_availability_quota.py`. Do not work around the hold; record the refusal and the recovery as real events.
