# Optional user settings files

The first five files below (`reviewers.json`, `formal-review.json`, `single-ai-mode.json`, `validated-read-cache.json`, and `remote-checks.json`) are optional; llmtool works without any of them. The sixth file, `worker-dispatch.json`, is required to allow any Worker to run: without it, every Worker is refused. They all belong in the `.config/llmtool` folder of your home folder (`worker-dispatch.json` also follows `XDG_CONFIG_HOME` when set to an absolute path). Each is a small JSON file, and each is read again whenever its setting is needed, so a change takes effect without a restart.

None of the files holds sign-in data.

## reviewers.json: which AI reviews

This file chooses which AI reviews. It has the field `schema_version` with the value 1, and one or both of the lists `security` and `formal`. The first name in a list is the first choice. The possible names are `claude-reviewer`, `codex-reviewer` and `agy-reviewer`.

Example:

```json
{
  "schema_version": 1,
  "security": ["claude-reviewer", "codex-reviewer"],
  "formal": ["agy-reviewer"]
}
```

Without the file, or for a kind that is not in it, llmtool uses its own order. A file with another form is refused with `REVIEWER_SETTING_INVALID`; it is never guessed. This setting only chooses: a Reviewer that the dispatch policy does not allow is not used.

## formal-review.json: whether a pull request needs a formal review

This file says whether each pull request needs a formal review. It has the one key `formal_review` with the value `required` or `not_required`.

Example:

```json
{
  "formal_review": "not_required"
}
```

Without the file, or with any other content, the formal review is required. A security review that is needed stays needed with either value. Setup can write this file when the user answers its question on the formal review in the guided form, or gives `formal_review` in the input for the user settings.

## single-ai-mode.json: a Reviewer of the same AI family as the author

This file has the one key `single_ai_mode`. The value `true` turns the mode on; `false`, no file or any other content leaves the answer to llmtool's own policy file, where the mode is off as shipped. When the mode is on, a Reviewer of the same AI family as the author may review, for a user who has only one AI; setup can write this file.

Example:

```json
{
  "single_ai_mode": true
}
```

## validated-read-cache.json: faster Task lists

This file has the one key `validated_read_cache` with the value `on`. Then llmtool remembers which Task records it has already checked and lists Tasks faster.

Example:

```json
{
  "validated_read_cache": "on"
}
```

Without the file, or with any other content, the cache is off.

## remote-checks.json: which SSH host runs a project's remote checks

This file names the SSH host on which a project's remote checks run. It is a JSON object keyed by project key. Each entry has exactly two keys: `place_id`, the id of an `ssh` place in `places.json`, and `repo_path`, the absolute path of the project's repository on that host. No other keys are allowed, and the repository path recorded on the place itself is never used for the project.

Example:

```json
{
  "example-project": {
    "place_id": "build-one",
    "repo_path": "/srv/example-project"
  }
}
```

The reader `read_remote_check_setting` in `remote_check_setting.py` reads the file afresh on each call. It asks for a regular file owned by you with mode `0600`, refuses a symbolic link, refuses a file that changes between opening and reading, and limits its size. A mistake in any entry refuses the whole file with a fixed code. Without the file, or with no entry for the named project, the setting is not set: there is no default host or path, and it is not permission to run the check elsewhere. Local checks run before the push, as before. `llmtool setup` can write this file from the optional `remote_checks` section of its input document (`user_config_plan.py` `_check_document`, `user_config_places_plan.py` `plan_extra_files`, `remote_check_setting.py` `check_planned_remote_checks`), or you write it by hand. `llmtool doctor --json` and its readiness result report one optional component `remote_checks` after `github_identity`: without the file it is `SKIPPED` with `REMOTE_CHECK_SETTING_NOT_SET`; when the file and every entry pass the setting's own checks against `places.json` it is `PASS` and its details list only the keys of the projects that have an entry; any mistake is `FAIL` with the setting's own refusal code and a short remedy, and an unexpected error is `FAIL` with `REMOTE_CHECKS_CHECK_FAILED` (`doctor.py` `_check_remote_checks`, `remote_check_setting.py` `check_remote_check_setting_readonly`). It never shows a host, user, place id or path, starts no program, contacts no host and writes nothing, including no record of place ids. The step `llmtool task advance` with the Task's id runs the remote checks a project declares in the merge step: after the pull request has the recorded commit, and before a review and the merge. Before that it makes sure the pull request is open and is at exactly the recorded commit. When the setting is not set, the host cannot be reached, or a check fails or runs out of time, the step stops with a fixed code and the name of the check, and nothing is merged. After a refusal the next `task advance` may try again; a failed check stays failed for that commit. The host does not shield itself from a check: the check runs with everything the login user may read and write there. Automatic tests show this. [Run R3](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8039142769) had one declared remote check that passed on one SSH host, at exactly the merged head; its limits here are one remote host and one small check. No real run of a refused or failed remote check is named in the README of the package.

When the file has another mode, for example after it was copied or restored, llmtool does not use it and answers `REMOTE_CHECK_SETTING_MODE_INVALID`. There are two ways to put it right. By hand: run `chmod 600` on the file. With setup: run `llmtool setup --plan --user-config <file>`, which shows a digest, and then `llmtool setup --apply --plan-digest <digest> --user-config <file>` with that digest, where `<file>` is the input file that has the section `remote_checks`; the plan shows the file as an update also when its content is the same already, and the apply writes it with mode `0600`. See [Step 5 of the install guide](./install-guide.md#step-5-run-llmtool-setup-or-use-the-separate-steps) for both commands and example input documents. When content and mode are both right, setup keeps the file as it is. Setup does the same for `places.json` and `deployment.json` when their sections are in the input file. Setup does not touch a file whose section is not in the input file. Automatic tests show this; no real run on a user's machine is recorded.

## worker-dispatch.json: which Workers may run

This file controls which Workers may be dispatched. It lives at `<home>/.config/llmtool/worker-dispatch.json` (or `$XDG_CONFIG_HOME/llmtool/worker-dispatch.json` when `XDG_CONFIG_HOME` is set to an absolute path). When the file is absent, `llmtool setup` creates it with every Worker paused (including `gw-agent`); when it already exists, `setup` keeps it unchanged. You edit this file by hand.

The file has `schema_version` (`1`) and a `workers` object mapping each Worker name to its row. For a decision you make on this machine in an installed copy of `llmtool`, a Worker's row has five required fields:

- `dispatch` — `"ALLOWED"` or `"PAUSED"`. Such a row can pause or allow the Worker and nothing else (`OWNER_ASSIGNMENT_ONLY` is never accepted as a local decision).
- `decided_by` — `"User"`.
- `decided_at` — the decision date in ISO `YYYY-MM-DD` format (required).
- `reason` — a non-empty string of up to 512 characters (required).
- `evidence` — `"local-setting"`.

`decided_by` (`"User"`) and `evidence` (`"local-setting"`) belong together, and no other mix is accepted: `"User"` with a GitHub link, `"Owner"` or `"PM"` with `"local-setting"`, or `"local-setting"` with extra whitespace is refused.

To allow one Worker (for example `claude-developer`), replace only that Worker's paused row in `workers` with a row like this synthetic example, while all the other rows in `workers` stay as they are:

```json
"claude-developer": {
  "dispatch": "ALLOWED",
  "decided_by": "User",
  "decided_at": "2026-12-23",
  "reason": "Allow claude-developer on this machine",
  "evidence": "local-setting"
}
```

What goes wrong:

- One invalid row refuses every Worker of the file (`WORKER_POLICY_INVALID`).
- A missing file (`WORKER_POLICY_MISSING`) or an unreadable, non-regular, or symlinked file (`WORKER_POLICY_INVALID`) refuses every Worker too.
- In an installed copy, the home LLM (`gw-agent`) can only be `PAUSED`; an `ALLOWED` row for `gw-agent` is refused.
- When `llmtool` runs from a source checkout (or when the install layout cannot be determined), a local-setting row (`"decided_by": "User"`, `"evidence": "local-setting"`) is refused and refuses every Worker of the file.

Allowing a Worker here is only the permission: it signs in to no AI, names no route or model, and starts nothing, and all other checks still apply.

To pause the Worker again, edit that Worker's row back to `"dispatch": "PAUSED"` (keeping `"decided_by": "User"`, `"evidence": "local-setting"`, a valid `decided_at` date, and a non-empty `reason`).

## How to undo a setting

For the five optional files, put the earlier value back, or remove the file. Do not remove `worker-dispatch.json`: without it, every Worker is refused. Instead, edit the Worker's row back to `"dispatch": "PAUSED"`. Because each file is read again whenever its setting is needed, the undo takes effect without a restart.
