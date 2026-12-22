# Optional user settings files

The four files below are optional. llmtool works without any of them. They all belong in the `.config/llmtool` folder of your home folder. Each is a small JSON file, and each is read again whenever its setting is needed, so a change takes effect without a restart.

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

Without the file, or with any other content, the formal review is required. A security review that is needed stays needed with either value.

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

## How to undo a setting

Put the earlier value back, or remove the file. Because each file is read again whenever its setting is needed, the undo takes effect without a restart.
