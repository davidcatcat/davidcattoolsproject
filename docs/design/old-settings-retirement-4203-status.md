# Status of the old settings retirement

Status: the retirement is parked, and no retirement piece is on main.

The design note is [old-settings-retirement-4203.md](old-settings-retirement-4203.md) in this folder, where the options and the pieces are described.

## Decision

The Owner chose option B of that note: a hard refusal of the four old user-level settings files, and removal of the old names. The machine checks of section 5 of the note must come before the retirement change merges.

## Why it is parked

- While a machine has neither of the two new settings files, `llmtool` runs in the old settings mode.
- In that mode, a Claude Developer run at a remote place can have commands on.
- Once the two new files exist, the old mode no longer applies, and the deployment setting decides commands.
- That decision asks for a proved boundary. Since PR 4405 a remote Claude run is asked to prove the required points on its host before it starts, and since PR 4417 a local home LLM run proves them before it starts; for the OpenCode Developer at a remote place the same proof is in work.
- The proof alone does not turn commands on: the network point must also be accepted in the deployment setting for that role and place, and the settings converter writes no such acceptance.
- So on a machine in the old mode, writing the new files would still switch commands off for remote Claude runs until the acceptance is added by hand, and retiring the old files must not come before that.

## Order

1. The deployment setting path must be able to prove the boundary at the point of decision and turn commands on, for the local home LLM place (planned under #4202) and for the remote Claude place. This is on main for both places (PR 4405 and PR 4417).
2. The new files are written on the machine. That changes user-level settings, and it needs the Owner's word. The Advisor ruled that this step is not put to the Owner before its preparations are on main; they are listed on the command decision status page, command-decision-status-4202.md in this folder, and include the converter's check-only mode (PR 4433) and the written move procedure (PR 4436).
3. The section 5 checks.
4. The retirement.

Turning the home LLM commands on also needs the new files, so it waits for the same step as step 2.

## A machine with no settings files

On a machine with no settings files at all, a Developer run is on the Mac and the test place is EC2, as the code's defaults say. That is not an old setting.
