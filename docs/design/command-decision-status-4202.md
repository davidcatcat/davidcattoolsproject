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

None of these turns commands on for anyone: no caller uses the new steps yet.

## In flight, not merged

- The Claude delegate, for a remote place that needs proof, asks the host to prove the boundary points before a run with commands starts and takes and records the command decision from that host's evidence of that run; with commands not configured, and with the old settings files, nothing changes.

## Still to cut, in this order

1. The local delegates decide from the run's own proof and record its facts.
2. Last, the home LLM gets commands at the local place, in the same change that updates the rule text that says it has no shell.

## Owner decisions recorded on the Issue

- Network use is accepted for home LLM commands at the local place.
- On 2026-12-16, for Claude Developer commands at remote hosts named in the setting, with writes, reads and Git still proved on every run.

## Rules that hold throughout

- No boundary fact is ever taken as proved from a declaration or a default.
- When commands are configured and the proof fails, the run is refused, never run quietly without commands.

## Waiting on this work

Moving a machine from the old settings files to the new pair, which is done only on the Owner's word and only after the remote Claude piece is on main.
