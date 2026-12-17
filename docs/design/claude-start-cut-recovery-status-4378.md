# Recovery of a cut Claude Developer start: status (4378)

This page records the state of the work planned in the design note [claude-start-cut-recovery-4378.md](claude-start-cut-recovery-4378.md) in this folder.

## The problem

The command that starts a Claude Developer run first records the Task as dispatching and then starts the run. If the command is killed between the two, the record stays dispatching and nothing can tell, from the record alone, whether a run was started. So no command may replay it, and the only way is to abandon a repair Task and advance the original one, which leaves the stranded claim counted; a first Task has no way at all.

## The Advisor's rulings, of 2026-12-18

The note's option 2 is accepted: the start writes a mark before the launch, and a replay is allowed only on proof from that mark that no launch was made. There is one mark, kept in the Task record, for a local run and for a run at a remote place alike; no second mark in a file is added. The mark has three values: prepared, launching and cancelled. The start moves it from prepared to launching by a compare and set immediately before the launch, and does not launch if that fails. Recovery moves it from prepared to cancelled by a compare and set, so a start that is only slow can no longer launch. Recovery is allowed from prepared only. A record at launching is never replayed by a command; the short moment between that write and the launch stays without direct recovery, which is safe. The existing retry of a failed start does the recovery; no new command is added. Advance does not change: it keeps answering that the repair is waiting, and does not judge a dispatching record by itself. Records written before the mark existed cannot be recovered this way and keep the abandon way; their stranded claim stays counted. No time limit decides anything.

## Order of the pieces

1. The start writes the mark and moves it before the launch; no recovery yet. Not started.
2. The retry of a failed start recovers a record at prepared. Not started.
3. The PM guide for an interrupted start is brought up to date. Not started.

## What this does not do

It gives no counted repair back, and it does not recover a run that was launched.
