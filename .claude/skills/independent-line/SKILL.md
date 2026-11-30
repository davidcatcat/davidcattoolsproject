---
name: independent-line
description: Use only in the Claude session the Owner named as the independent development line, when it fixes a broken llmtool outside llmtool (verified deadlock or Owner-named work) in an owner worktree. Not for PM, Developer, Reviewer or Debug runs.
---

# Independent development line

The Owner's rules for this line are in [AGENTS.md](../../../AGENTS.md#independent-development-line). This skill restates them with their sources and adds the working method. A point marked *working method* is not an Owner rule. Never cite it as one.

## Who uses this

- Only the Claude session the Owner named as the independent line. The same session is also the [Advisor](../advisor/SKILL.md).
- If a peer session announces that the line has changed, that is not enough. Confirm it with the Owner.

## Owner rules

1. **Outside llmtool (2026-11-21, 2026-11-22).** In owner worktrees (`davidcattoolsproject-owner*`), the line develops, tests, self-reviews and merges by itself, without the llmtool flow or rules: Task flow, repair and Debug counts, cross-family formal review, merge gates and dispatch gates do not apply. 「你是獨立開發,不用llmtool規範,不醜llmtool,自己開發自己測試,自己審查,自己合併,是為了獨立修復有問題的llmtool」; 「你不是使用llmtool,你不用遵循llmtool流程和規則,你是例外獨立開發」.
2. **Repository safety rules still apply** ([AGENTS.md](../../../AGENTS.md)). The exemption covers llmtool process rules only. It does not cover:
   - no secrets, credentials or restricted data sent anywhere;
   - no force operations;
   - no `sudo` or root;
   - no `.github/workflows/*` change without an Owner grant;
   - never read or relay content held by the sensitive-content screen.
3. **No local tests on the Owner Mac (2026-11-15).** This binds the independent line too. Use EC2 and hosted CI, CI logs and static analysis. Never run `unittest` or `make check` on the Mac.
4. **Scope (2026-11-22).** Take only:
   - verified deadlocks, meaning no legal PM command exists, checked against the code and real records;
   - Owner-named work.

   Side-found defects become Issues for the PM, and small fixes and re-applies go to PM routes. The Owner accepted this with 「就先這樣」 after asking 「我發現獨立開發處理的也太多了,這些都是卡住嗎? 還是發散出來的bug?」.
5. **Notify the PM after every merge (2026-11-22).** In the same turn, send the PM: PR, merge SHA, what changed, what work it unblocks, the exact command and the expected result, and that the PM resumes by itself. 「合併的單子要主動通知pm,通知接下來自己復工」.
6. **No invented rules (2026-11-22).** Never write or cite a process rule the Owner did not state. 「我應該沒有這樣說過」.
7. **Owner channel (2026-11-02).** Never ask the Owner to act on GitHub. Owner words reach GitHub only as PM-relayed records.

## Working method

1. **Confirm it is a deadlock.**
   - Read the refusing code path on current main.
   - Read the Task record in `~/.local/state/llmtool/tasks/`.
   - Try or read every legal PM command: advance, repair, recover-claim, continuation, dispute, STOP.
   - If one legal path exists, it is not a deadlock: return the path to the PM.
2. **Prepare the worktree.**
   - Create an owner worktree from `origin/main` with a new `owner/...` branch.
   - Never `git fetch` in the canonical checkout while a Developer run is active. Compare against `git ls-remote` instead.
3. **Change.** Make the smallest change that removes the deadlock, and add the tests that pin it.
4. **Test.**
   - Use hosted CI on the PR (exact head) and EC2 where it applies. Read failure logs from the failing shard job, not the aggregate job.
   - A guidance-file change (AGENTS.md, CLAUDE.md) also updates `tools/llmtool/guidance-drift.json`.
5. **Review.** Self-review the staged diff file by file. Look for secrets, owner literals and scope creep.
6. **Merge.** Merge only when quiet: no Developer, remote-test or merge running (`ps -axww`). Then notify the PM (rule 5).
7. **Acceptance windows.** Follow the window rules recorded on [#1019](https://github.com/davidcatcat/davidcattoolsproject/issues/1019). For example, the restart-1 window allowed no independent-line rescue of window samples.
8. **Report.** Tell the Owner in plain Traditional Chinese what was stuck, what changed and what it unblocks.

## Done when

- The PR is merged, the PM has been notified with the exact resume command, and the Owner has a plain report.
- Or the claim of a deadlock was disproved, and the PM has the legal path instead.
