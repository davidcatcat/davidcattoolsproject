# Single-AI mode status

Status of the single-AI mode described in the design note [single-ai-mode-3830.md](single-ai-mode-3830.md).

## On main

- The mode's setting and its reader (T1).
- The mode can be turned on in `tools/llmtool/policy.json` with `"single_ai_mode": true`, or on the machine that runs llmtool by a user-level settings file beside the formal review settings file (`formal_review_setting.setting_path`): `~/.config/llmtool/single-ai-mode.json` (`single_ai_mode.setting_path`), holding exactly `{"single_ai_mode": true}`. `single_ai_mode.enabled` reads both sources at every call and never caches them; a bad or absent settings file never turns the mode on.
- A same-family formal verdict counts only with the mode on and a label naming the shared family as author and reviewer (T2).
- The merge check accepts such a labelled formal PASS (T3).
- A same-family arbiter's ruling counts only with the mode on and the label (T4).
- A Task may be reassigned to the same route under the mode (T5a, PR 4318).
- The formal review prompt asks a same-family Reviewer for the label, and the step that records a ruling checks the label before the dispute is ruled (T5b, PR 4334).
- With the mode off, every piece leaves behaviour as it was before the mode existed.
- The label is never taken as proof of a family; the families come from the records of the reviewed head.
- The review dispatcher (T6, PR 4340) takes a same-family formal Reviewer, or a same-family arbiter of a formal dispute, only when the mode is on and no Reviewer of another family is allowed by the dispatch file; a Reviewer of another family that is allowed but out of quota is waited for and not replaced.
- A same-family formal verdict is stored and posted only with the label; without it the review ends not posted with the failure reason REVIEW_SAME_FAMILY_LABEL_MISSING.
- With T6 the mode can be used from start to end for formal reviews, and every piece of the design is on main.

## Real run in a user's project

The first real run in a user's project is recorded on 2026-12-26 ([issue 2793, comment 8089823171](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8089823171)): the released npm package `0.1.0`, on macOS on Intel in a separate user account, took Issue 19 to pull request 20 of the public practice repository `llmtool-dryrun-game` and merged it by llmtool (head `594d8bde8da74acc9a9723aeac38c96af2acfc17`). Single-AI mode was on, formal review was required, and only `claude-developer` and `claude-reviewer` were allowed (the check for `codex-reviewer` answered `OWNER_PAUSED`); llmtool chose the Reviewer itself, and Claude gave the formal PASS at the exact head with the label naming `claude` as author and as reviewer. Limits: a prepared script gave the llmtool commands (it was not a run by chat); the Reviewer ran no tests; the project has one local check without which llmtool refuses the merge, and the run's log does not show the output of that check; there was no repair; the one AI was Claude, and a loop with Codex only is not shown; macOS on Intel only.

## Where the design note is out of date

The design note is out of date in two places:

1. It says a security review follows the formal rule. Main never accepts a same-family security verdict, mode on or off, so a change that needs a security review needs a Reviewer of another family.
2. It says the dispute commands pass the mode to the arbiter choice. The choice reads the mode itself since T4, and those commands needed no change.
