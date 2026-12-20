# Recovery of a cut Claude Developer start: status (4378)

This page records the state of the work planned in the design note [claude-start-cut-recovery-4378.md](claude-start-cut-recovery-4378.md) in this folder.

## The problem

The command that starts a Claude Developer run first records the Task as dispatching and then starts the run. If the command is killed between the two, the record stays dispatching and nothing can tell, from the record alone, whether a run was started. So no command may replay it, and the only way is to abandon a repair Task and advance the original one, which leaves the stranded claim counted; a first Task has no way at all.

## The Advisor's rulings, of 2026-12-18

The note's option 2 is accepted: the start writes a mark before the launch, and a replay is allowed only on proof from that mark that no launch was made. The mark is not new: it is the dispatch boundary that the OpenCode and AGY routes already write into the developer record and that the Task store already enforces. No new value and no new store step is added; the Claude route joins the existing boundary. There is one mark, kept in the Task record, for a local run and for a run at a remote place alike. The start records the boundary as prepared with the dispatching write, and moves it to starting by a compare and set immediately before the launch; it does not launch if that fails. Recovery returns a record that is still at prepared to pending in one compare and set, so a start that is only slow can no longer launch. Recovery is allowed from prepared only. A record at starting is never replayed by a command; the short moment between that write and the launch stays without direct recovery, which is safe. The Claude route does not become a route that a direct reassignment may hand work to. The existing retry of a failed start does the recovery; no new command is added. Advance does not change: it keeps answering that the repair is waiting, and does not judge a dispatching record by itself. Records written before the mark existed cannot be recovered this way and keep the abandon way; their stranded claim stays counted. No time limit decides anything.

## Order of the pieces

1. The Claude route writes the existing boundary and moves it before the launch; no recovery yet. Merged, in pull request 4473.
2. The retry of a failed start recovers a record at prepared. Merged, in pull request 4490: task retry-start now recovers a Claude record that is dispatching with the boundary still at prepared and no execution, as one ordinary start retry; a record at starting, or with no boundary, is refused as before.
3. The PM guide for an interrupted start is brought up to date. Merged, in pull request 4497.

All three pieces are merged and the work of issue 4378 is complete. The PM guide for it is the page [pm-recover-interrupted-claude-repair-start.md](../guides/pm-recover-interrupted-claude-repair-start.md) in the folder docs/guides.

A related fault was found while this was traced and is fixed, in pull request 4481 (issue 4475): the retry of a failed start admitted an AGY run stopped by quota, but the Task store refused the retry's write because the record carried the boundary at starting. The store now accepts that one write, for the AGY route and the quota code only, when the dispatch gate attests it as a start retry.

## What this does not do

It gives no counted repair back, and it does not recover a run that was launched. Recovering a run that was interrupted after launch is traced in the note [claude-launched-interruption-4597.md](claude-launched-interruption-4597.md) in this folder.
