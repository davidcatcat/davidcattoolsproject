# Status of the Task store scan work on Issue 4380

Status: the merged pieces (pull requests 4447, 4666, 4665, 4688, 4674, and 4614 with 4619) are on main; the Owner accepted option 1 of the revalidation note on 2026-12-21; pieces 4a, 4b and the measurement 4c are done, and the cache is on on the Owner's Mac; the cause of the slow idle-note scan is found, the scan is at 45 s after the PM ended the old Tasks, and one code piece is in work.

The design notes in this folder are [task-store-scan-cost-4380.md](task-store-scan-cost-4380.md) (pull request 4611, where the whole-store scans happen) and [store-scan-revalidation-4380.md](store-scan-revalidation-4380.md) (pull request 4701, the cost of re-validating every record and the four options).

## Decision

On 2026-12-21 the Owner accepted option 1 of [store-scan-revalidation-4380.md](store-scan-revalidation-4380.md): a persistent cache of validated records, which treats programs running under the Owner's own Mac account as outside the Task store's threat model. The record is the PM-relayed comment [https://github.com/davidcatcat/davidcattoolsproject/issues/4380#issuecomment-7900409135](https://github.com/davidcatcat/davidcattoolsproject/issues/4380#issuecomment-7900409135) (a relayed record, not an Owner-authored event).

## Merged on main

Every merged piece keeps every answer the same:

- Pull request 4447: the lookup of the Tasks completed on one worktree reads each record once and not twice.
- Pull request 4666 (piece 1): the sensitive-text screen that every record read runs gives the same answers with less work.
- Pull request 4665 (piece 2): the per-character text checks give the same answers with an exact fast path.
- Pull request 4688 (piece 3a): an exact literal pre-check for ASCII text before the keyword search.
- Pull request 4674 (piece 3b): the duplicate-key check builds each JSON object in one step.
- Pull requests 4614 and 4619: an idle note that is refused because the store could not be read also prints why, with a short PM guide.
- Pull request 4723 (piece 4a): a new module gives one validator digest over the package's Python sources, the caller's rule values, the Python version, the Unicode data version and a format number, and gives no digest (cache off) when the source cannot be read; it changes no answer and nothing uses it yet.
- Pull request 4730 (piece 4b, part 1): a stand-alone module with the on/off user setting, the key of one cached verdict and the cache document format; it does not touch the Task store.
- Pull request 4741 (piece 4b, part 2): with the setting on, the Task store looks a record read up in the stored cache before validating it, adds only records that passed, and writes new entries at the end of a full scan; any doubt about the cache file or about the place history file means the record is validated in full, and no cache failure makes a read fail.
- Pull request 4768: a new PM guide page [pm-slow-idle-note-old-worktrees.md](../guides/pm-slow-idle-note-old-worktrees.md) that says how to keep the old unfinished Tasks from building up again and slowing the scan.

## Measured

Measured by the Advisor, read-only, one full scan of the Mac store of about 8,360 records: 231 s before piece 1, 166 s with pieces 1 and 2, and 80 to 125 s (depending on machine load) with pieces 1, 2, 3a and 3b, of which about 85 percent is still record validation.

On 2026-12-21 the Advisor repeated the measurement on main 42a51a7d, read-only, with one whole-store read by the validated full scan in fresh processes of one run: the store listed 8,428 records, of which 1,547 are refused at read. The first read, with an empty cache, took 55.6 s and wrote the cache document of about 461 KB with about 6,880 entries, one per record that passes. The next two reads took 21.6 s and 22.9 s. The cache does not shorten the validation of the 1,547 refused records, because a refusal is never cached, so they are validated again at every scan, and it does not remove the reading and parsing of every record file.

The Advisor measured the scan of the idle note on the Owner's Mac on 2026-12-21 and 2026-12-22, read-only. Of one scan of 146 s, 111 s was 13 runs of the search for the test modules that pin what a change touched. The scan works out the next step of every unfinished Task, and for a Task whose worktree still exists with a result head that includes this search, it costs 5 to 12 s each time. Nearly all of the 13 runs were for six old worktrees whose pull requests had been closed as replaced while their Tasks were never ended. Reading the roughly 8,400 records took only about a fifth of the scan's time. The PM ended the 45 such Tasks with its normal command, after checking for each one that the work had merged elsewhere. The scan then took 45 s, of which 21 s was three searches, two of them for work in flight. The 126 old Tasks of October that have no worktree left were in the store in both measurements and cost nothing measurable.

## Not merged yet

- In work, not merged: pull request 4767, which makes one scan run the search for the test modules that pin what a change touched once for one same worktree, base and head; in the 146 s scan the same worktree was searched up to four times, about 38 s of repeats. It keeps an answer only inside one scan and changes no answer.
- Not cut: keeping the result of that search between processes. A stored list of the tests to run is a safety matter, because a wrong stored list would shorten a test run, so it needs a design note and the Owner's acceptance first.

The Advisor reads the cache as off unless the user of the machine turns it on with a user-level settings file, and with it off everything is exactly as before piece 4b was merged. The reason is that many existing tests pin that a read of the Task store leaves no new file in the store folder, and the switch is also the way to turn the cache off at once. The key of a cached verdict also carries the repository token of the read and the content of the place history file that the remote test host check reads, which the revalidation note did not list.

Until the setting is turned on on a machine, every llmtool call there still validates every record it reads.

On 2026-12-21 the cache was turned on on the Owner's Mac on the Owner's word with the user-level settings file, and removing that file turns it off again.
