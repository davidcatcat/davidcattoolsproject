# Status of the old settings retirement

Status: the retirement is parked, and no retirement piece is on main.

The design note is [old-settings-retirement-4203.md](old-settings-retirement-4203.md) in this folder, where the options and the pieces are described.

## Decision

The Owner chose option B of that note: a hard refusal of the four old user-level settings files, and removal of the old names. The machine checks of section 5 of the note must come before the retirement change merges.

## Why it is parked

- While a machine has any of the four old user-level settings files, `llmtool` can still fall back to or check against the old settings mode when the new pair is absent or incomplete.
- Once the two new files exist and are verified, the old mode is no longer needed, and the deployment setting decides commands from each run's boundary proof and recorded network acceptance.
- The move to the new files and the home LLM commands decision are recorded on Issue 4202 (comment 7798325711), so the retirement is no longer waiting on that move decision; it remains parked only until the section 5 checks of [old-settings-retirement-4203.md](old-settings-retirement-4203.md) confirm that active machines are clean before retiring the old files under option B.

## Order

1. **Merged:** The deployment setting path proves the boundary at the point of decision and turns commands on for the local home LLM place (PR 4417) and for the remote Claude (PR 4405) and OpenCode (PR 4443) places.
2. **Decided:** The move to the new files and the home LLM commands decision are decided by the Owner and recorded on Issue 4202 (comment 7798325711).
3. **Merged:** The prerequisites of the retirement named in [session-runs-in-one-run-mechanism-4203.md](session-runs-in-one-run-mechanism-4203.md) are merged (pull requests 4310 and 4329).
4. **Next:** Run the section 5 checks of [old-settings-retirement-4203.md](old-settings-retirement-4203.md), followed by the retirement under option B.

## A machine with no settings files

On a machine with no settings files at all, a Developer run is on the Mac and the test place is EC2, as the code's defaults say. That is not an old setting.
