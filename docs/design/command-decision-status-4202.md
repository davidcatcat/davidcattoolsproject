# Command decision status (4202)

This page records the state of the command decision work, built on the design note [command-decision-boundary-proof-4202.md](command-decision-boundary-proof-4202.md).

## Merged on main

- PR 4342 keeps the commands a home LLM run executed, bounded, on its Developer record.
- PR 4350 makes every home LLM run prove that reads of sign-in and settings directories are denied, beside writes and Git, and a run whose boundary cannot prove the three is refused before it starts.
- PR 4357 is the design note, whose local option A and remote option R1 the Advisor ruled in on 2026-12-16.
- PR 4360 lets a remote run name the boundary points that must be proved, and the host starts nothing when one is not.
- PR 4362 lets the shared runner ask for the command decision right after it checked the boundary proof, with a hook for the Claude and home LLM routes.
- PR 4364 makes the setting admit the Owner's acceptance of network use for Claude Developer commands at named remote places.
- PR 4369 lets the place selection name the points a remote run must prove and decide from the host's returned evidence.
- PR 4379 lets the place selection decide a local run's commands from that run's own boundary proof.
- PR 4405 wires remote Claude dispatch to the host proof. The host checks the required points before launch and the delegate records the decision from that attempt's evidence.
- PR 4417: the local home LLM delegate records the decision from the current run's checked proof before the gateway task file is written. Writes, reads and Git must be confined. The local boundary leaves the network open, so the setting must explicitly accept network use for this role and place. A failed proof or record write stops launch. With commands off or legacy settings, the delegate writes no decision record.
- PR 4433 gives the settings converter a check-only mode that reads the new pair of settings files as the runtime does and answers OK or the refusal, writing nothing and printing no setting value.
- PR 4436 is the written move procedure, the page docs/guides/settings-pair-move-procedure.md, with backup, convert, check and the way back.
- PR 4437 makes the setting admit the Owner's acceptance of network use for OpenCode Developer commands at named remote places.
- PR 4441 makes doctor, under the paired settings with Claude commands asked for, check each named remote host as before and say that commands are decided for each run from that host's proof; doctor proves nothing itself.
- PR 4443 gives the OpenCode Developer on a remote host the proof path the Claude Developer has: with commands asked for under the paired settings, the host proves the required points before it starts anything, the run has commands only when every point is proved, and a host that cannot prove one starts nothing.
- PR 4449 makes doctor print one line for each remote host named for the OpenCode Developer, saying whether the tool is present and its version, and that sign-in is not checked.

## In flight, not merged

Nothing.

## Advisor rulings

- Local Claude keeps its pre-launch refusal. Its boundary leaves the network open and the rule admits no local network acceptance for Claude. No local Claude wiring is planned.
- The home LLM no-shell rule stays in force. The rule text was changed in pull requests 4425 and 4426, and it now says that the home LLM has no shell unless the Owner's setting turns commands on for it at the local place; those pull requests change text only and turn nothing on.
- On 2026-12-18 the Advisor ruled that no machine is moved to the paired settings before five things are on main: the check-only mode, the written move procedure, the proof path for the OpenCode Developer on a remote host, and the doctor lines for the Claude and for the OpenCode hosts. All five are merged. The reasons stay: the converter writes no network acceptance, makes no backup, and cannot convert back after a hand edit. The move itself is the Owner's to decide.

## Still to cut, in this order

Nothing is left to cut on this page. The move to the paired settings and the home LLM commands decision are recorded on Issue 4202 (comment 7798325711).

Codex and AGY keep their command refusals.

## Owner decisions recorded on the Issue

- Network use is accepted for home LLM commands at the local place.
- On 2026-12-16, for Claude Developer commands at remote hosts named in the setting, with writes, reads and Git still proved on every run.
- On 2026-12-18, for OpenCode Developer commands at remote hosts named in the setting, on the same conditions as for the Claude Developer.

## Rules that hold throughout

- No boundary fact is ever taken as proved from a declaration or a default.
- When commands are configured and the proof fails, the run is refused, never run quietly without commands.
