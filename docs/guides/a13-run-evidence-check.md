# A13.7 Run Evidence Check Guide

**Procedure only — nothing in this guide has been run.** This guide tells the
person making a run for [the A13.7 acceptance plan](../design/a13-7-acceptance-plan-draft.md)
(runs R1, R2, and R3) how to keep private values out of recorded evidence from
the first command to the published issue record. This guide allows no run and
no publication by itself.

## 1. What may be recorded and what may not

This table covers every evidence list in
[the A13.7 acceptance plan](../design/a13-7-acceptance-plan-draft.md) for R1,
R2, and R3, and states the placeholder that stands in place of each private
value.

| Evidence item (R1, R2, R3) | May be recorded | Must not be recorded | Placeholder |
| --- | --- | --- | --- |
| Platform (R1, R3) | Operating system and CPU architecture (for example, `macOS arm64` or `Linux x86_64`) | Machine name, serial number, or local host name | `<host>` |
| `main` commit at start, merge commits (R1, R2, R3) | Public commit IDs of the repository | Unrelated private repository commits | `<commit>` (if private) |
| Package versions and digests (R1, R3) | Old and new package versions and artifact digests | Local build directory path or staging path | `<tree>`, `<home>` |
| Project keys (R1, R2) | Synthetic or registered project key for the run | Full local path to `projects/<key>/` | `<project-key>` |
| Task numbers, pull request numbers (R1, R2) | Task number, pull request number, start and end times | Private repository slug or URL | `<private-repo>` |
| Named refusals and outcomes (R1, R2, R3) | Exit statuses and named codes (such as `NOT_TESTED_AUTO_MERGE_FORBIDDEN`, `PROJECT_CHECK_FAILED`, `PROJECT_CONTEXT_MISMATCH`, `LLMTOOL_ARTIFACT_*`) | Real account names, host names, or paths inside error lines | `<account>`, `<host>`, `<home>` |
| Non-secret command transcripts (R1) | Chosen commands, exit statuses, and chosen non-secret output lines | Whole logs, environment listings, or `config_dir` paths | `<home>`, `<prefix>` |
| Remote host/place outcome (R2) | Whether the remote host/place step succeeded or refused, and the named code | Real remote host name, IP address, user name, or remote path | `<remote-host>`, `<account>`, `<home>` |
| Backup folder path, preserved per-user file inventory (R3) | File names, presence/state, `lifecycle check`/`restore` and `uninstall-report` non-secret lines | Real home path, user name, or file contents | `<home>`, `<backup-dir>` |
| Accounts, addresses, private repositories (R1, R2, R3) | Confirmation that a required sign-in or account check passed or refused | OS user name, GitHub account name, AI account name, email address, private repo name/URL | `<account>`, `<github-account>`, `<email>`, `<private-repo>` |
| Sign-in and access values (all runs) | Nothing | Any password, API key, token, secret, session cookie, or sign-in file content | Omit the value completely |

---

## 2. How to write the record

Write the record so that private values do not enter it at all:

1. **Write the record by hand** in a private folder on your machine (not inside
   a public repository checkout or a shared folder).
2. **Copy only chosen lines** from what you saw: the command you ran (with
   private values already replaced by placeholders), its exit status, and the
   specific non-secret output or refusal lines needed by the plan.
3. **Never attach whole logs, settings files, environment listings** (`env` or
   `printenv`), **or screen pictures** (screenshots).
4. **Never open or copy any file from a sign-in folder** (such as `~/.ssh`,
   `~/.gnupg`, `~/.config/gh`, or any AI CLI sign-in folder) when preparing
   or checking the record.

---

## 3. Check before publishing

Run this check on a **copy** of the finished record inside your private folder
before anything is posted to a public issue.

### Step 3a. Read the record once in full

Read every line of the copy from top to bottom. Look by eye for anything
private, especially **values that give access to an account** (tokens, keys,
passwords, or sign-in secrets). These can appear in three common places:

- **In an address with a sign-in part** (for example, a repository or service
  web address that includes a user name or sign-in secret before `@`).
- **In a printed setting** (for example, a configuration dump or header line
  that prints a key, sign-in value, or authorization header).
- **In an error text of another program** (for example, `git`, `gh`, `npm`,
  or an AI CLI repeating a failing address, header, or environment value in an
  error message).

### Step 3b. Search for your home path, account names, host names, and email

Use commands that work on both **macOS** and **Linux**, print **only a count
or a line number** (never the matched value), and avoid putting your private
values into shell history or into the record.

1. Make a private copy of your record and an empty pattern file with private
   permissions:

   ```sh
   RECORD_COPY=$(mktemp)
   PATTERNS=$(mktemp)
   chmod 600 "$RECORD_COPY" "$PATTERNS"
   cp /path/to/your/private-record.md "$RECORD_COPY"
   ```

2. Add your current home path, user name, and host name from environment/system
   commands without typing them on the command line:

   ```sh
   printf '%s\n' "$HOME" "$(id -un)" "$(uname -n)" > "$PATTERNS"
   ```

3. Add any other account names (GitHub, AI providers), other host names,
   private repository names, and your email address by typing them into
   standard input (one per line, no blank lines, then press `Ctrl-D`), so they
   do not enter shell history as command arguments:

   ```sh
   cat >> "$PATTERNS"
   ```

4. Search the copy and print **only the count** of matching lines (never the
   lines themselves):

   ```sh
   grep -c -i -F -f "$PATTERNS" "$RECORD_COPY"
   ```

5. If the count is greater than `0`, print **only the line numbers** (never the
   matched text):

   ```sh
   grep -n -i -F -f "$PATTERNS" "$RECORD_COPY" | cut -d: -f1
   ```

6. Remove the temporary pattern file and temporary copy as soon as you finish:

   ```sh
   rm -f "$PATTERNS" "$RECORD_COPY"
   ```

### Step 3c. Repository programs and limits of this check

- **No present program in the repository** can be started by a user on a
  finished text file to check it for private values (`developer_diff_screen.py`
  runs only inside the internal Developer diff gate; `doctor.py`,
  `lifecycle_cli.py`, and `uninstall_report.py` inspect configuration, backup
  sets, and install state, not an evidence file). The check is therefore done
  by hand using Steps 3a and 3b.
- **Limits:** A manual check and fixed-string search **can miss something**
  (for example, a shortened host name, an encoded string, or an unfamiliar
  access value). **A clean result is no proof** that nothing private remains.

---

## 4. What to do when something is found

- **Before publishing:** Remove the line (or replace the private value with its
  placeholder from Section 1), save the record, and **run the check in Section 3
  again from the start** (full read and search).
- **After publishing:**
  1. **End the validity of a published access value at its provider first**
     (revoke, rotate, or delete the key, token, or password at GitHub, the AI
     provider, or the host), **because removing the text does not make it safe
     again**.
  2. **Remove or edit out the text** from the published issue or comment.
  3. **Note on the issue that it happened, without repeating the value** (for
     example, state that a line with a private value was removed and the access
     value was rotated).

### Allowed exceptions (only when the plan needs them)

- Public `main` commit IDs and merge commit IDs.
- Package versions and artifact/archive digests.
- Pull request numbers and Task numbers.
- Synthetic placeholder values (such as `example-org/example-repo`) and named
  refusal or result codes.

---

## 5. Form for the record of one run (filled with made-up values)

```text
Run: R1 (synthetic example)
Platform: Linux x86_64
Main commit at start: 0000000000000000000000000000000000000000
Package version and digest: 0.0.0-placeholder (sha256:0000000000000000)
Project key: example-project
Task number: 101
Pull request: #12
Merge commit: 1111111111111111111111111111111111111111
Start time: 2026-12-23T09:00:00Z
End time: 2026-12-23T09:45:00Z

Steps and chosen non-secret lines:
- Step 1: npm install --global --prefix <home>/<prefix> ./llmtool-placeholder-0.0.0-placeholder.tgz (exit 0)
  llmtool --help (exit 0)
- Step 2: llmtool setup --plan --user-config user-config.json (exit 0; appliable=yes)
  llmtool setup --apply --plan-digest <digest> --user-config user-config.json (exit 0; step=user_config result=applied)
  llmtool doctor (exit 0; overall=ready)
- Step 3: llmtool setup --plan --user-config missing-file.json (exit 1; SETUP_CLI_INPUT_INVALID)
- Step 4: llmtool project register example-project --apply --config project-config.json --plan-digest <digest> (exit 0)
- Step 5: NOT_TESTED PR #11 published; auto-merge refused with NOT_TESTED_AUTO_MERGE_FORBIDDEN
- Step 6: project update applied; consent show reported lapsed; consent grant re-granted
- Step 7: failing check refused with PROJECT_CHECK_FAILED; passing check merged PR #12 (PROJECT_MERGE_DONE)

Pre-publish check:
- Full read done: yes
- Search count on private copy: 0
- Private values found: none
```
