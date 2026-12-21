# Status of the Task store scan work on Issue 4380

Status: the merged pieces (pull requests 4447, 4666, 4665, 4688, 4674, and 4614 with 4619) are on main; the Owner accepted option 1 of the revalidation note on 2026-12-21; pieces 4a and 4b (both parts) are merged, and only the measurement 4c remains.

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

## Measured

Measured by the Advisor, read-only, one full scan of the Mac store of about 8,360 records: 231 s before piece 1, 166 s with pieces 1 and 2, and 80 to 125 s (depending on machine load) with pieces 1, 2, 3a and 3b, of which about 85 percent is still record validation.

## Not merged yet

- Piece 4c: a repeat of the measurement, cold and warm; it is the only piece left; it is done by the Advisor after the setting is turned on on the Owner's Mac, and it is not a code change.

The Advisor reads the cache as off unless the user of the machine turns it on with a user-level settings file, and with it off everything is exactly as before piece 4b was merged. The reason is that many existing tests pin that a read of the Task store leaves no new file in the store folder, and the switch is also the way to turn the cache off at once. The key of a cached verdict also carries the repository token of the read and the content of the place history file that the remote test host check reads, which the revalidation note did not list.

Until the setting is turned on on a machine, every llmtool call there still validates every record it reads.
