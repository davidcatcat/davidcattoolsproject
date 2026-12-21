# Stored result for the pinned-test search (#4380)

Status: design note, no code change. Source revision read: `d493942e4f1f67995a7dbf6afebcd6d9d2924801`.

Scope: the search in `tools/llmtool/llmtool/pinned_tests.py` that
`tools/llmtool/llmtool/task_advance.py` and
`tools/llmtool/llmtool/remote_test_part5.py` ask for, and that the idle scan
reaches. This note covers what the answer depends on, who asks for it, the
meaning of an incomplete answer, three options for keeping an answer between
processes, a recommendation, and the points this read could not settle. Related
design notes are [store-scan-4380-status.md](store-scan-4380-status.md) and
[store-scan-revalidation-4380.md](store-scan-revalidation-4380.md).

This note states only what the read code shows and what the Task goal gives.
Points that the read could not settle are marked UNKNOWN.

## 1. What the search reads and what its answer depends on

`pinned_tests.pinned_test_modules` compares production definitions at a base
revision and a result head, then returns the sorted test modules at the result
head that reference a changed definition and name the changed module or a
module that hands its name on. The answer is either a complete sorted tuple
with no error code, or no tuple with `PINNED_TESTS_INCOMPLETE`.

The callers enter through
`task_advance._pinned_test_modules_for_repo`, which supplies the local Git
reader, the live test profile and the deadline. The answer therefore depends on
the following inputs.

- **The two revisions.** `task_advance._pinned_test_modules` takes `base_sha`
  and `result_head` from the Task's D6 snapshot. In
  `remote_test_part5._pinned_module_names`, the base is `source_sha` and the
  head is `result_sha` from the D6 registration read for the Task's
  `common_dir` and `executor_task_id`. Both paths treat an invalid revision
  pair, an absent base, or equal base and head as a complete empty answer, and
  treat a named revision whose commit is unavailable as incomplete. The
  registered pair can change as the Task moves to a new result head or updates
  its branch. It does not change for one fixed Task snapshot.
- **The repository root and D6 registration.** `task_advance` uses the D6
  `root`; `remote_test_part5` derives `root`, `source_sha` and `result_sha`
  from `read_d6_registration` for the executor and `common_dir`. It returns a
  complete empty answer when the Task names no D6 location or the location is
  not an existing directory, and returns failure-closed no answer when the
  executor, registration or required revision is missing or unreadable. A
  different root, registration or location can give a different answer while
  the same revision strings are passed.
- **The changed paths.** `task_advance._pinned_test_modules_for_repo` passes
  the result of a local `git diff --name-only --no-renames` between the
  effective base and the head. When `changed_paths` is omitted, the search
  instead compares the path lists at both revisions; the callers read here
  always pass the changed paths. For fixed effective revisions and a fixed
  repository, the diff cannot change. It can change when the effective base
  changes, as described below, or when the repository at the root changes.
- **The files at both revisions.** The search lists the repository paths at
  the head and reads the source of changed Python production files at the base
  and head, head production files while looking for carriers of changed names,
  and admitted head test modules. `task_advance` reads these from local Git
  objects with `git ls-tree`, a batched `git cat-file --batch` for head Python
  files, and `git show` with a presence check when a path is not in the batch.
  For the same commit objects in the same intact repository, the trees and file
  bytes fixed by a revision cannot change with the base and head. What the
  local repository at a given root returns can still change if the root or its
  object store changes, and object loss makes the search incomplete. Whether a
  changed local Git configuration or replacement mechanism can alter a read at
  the same revision is UNKNOWN from these files.
- **The test profile.** `_admission_test_profile` resolves the live provider
  `test_profile.default_profile`, unless a profile is injected, and
  `remote_test_part5` uses the same validated live profile. The profile decides
  which paths are test paths rather than production files and which test files
  are admitted as unittest modules; the admission helper then requires the
  lowercase `test_...` stem. A profile without a usable value makes the search
  incomplete in this path. The provider is read live at each call, so a changed
  profile can change the answer while base and head stay the same. The source
  and configuration behind `test_profile.default_profile` are not in the read
  paths, so what can change that profile is UNKNOWN.
- **The code of the search itself.** The answer is computed by
  `pinned_tests.py` together with the wrapper, test-profile admission, Git
  invocation and deadline handling in `task_advance.py` and
  `remote_test_part5.py`. A software change to any of these can change the
  answer while the repository's base and head stay the same. The Python
  interpreter also matters to the code read: the search uses `ast`, `re` and
  `sys.stdlib_module_names`, and the profile uses compiled patterns; an
  interpreter change can therefore change parsing, references or admission
  without a repository change.
- **Local main references and the effective base.** Before comparing,
  `_pinned_test_modules_for_repo` looks for the first merge from main in the
  first-parent history between the registered base and head. If the merged
  main commit is an ancestor of the local `refs/remotes/origin/main` or
  `refs/heads/main`, that merge parent replaces the registered base. The local
  main refs can move while the registered base and head stay the same, and then
  the effective base and all changed paths change. An exception while finding
  the merged main leaves the registered base in use.
- **The deadline and outside state.** `task_advance` gives the search a
  monotonic deadline (`PINNED_SEARCH_MAX_SECONDS`) and, in its helper Git
  calls, also bounds commands with a read-scope timeout. Reaching the deadline
  makes the answer incomplete, even when the revisions have not changed;
  machine load or a hung Git call can therefore change a complete answer into
  an incomplete one. The value and behavior of the read-scope timeout constant
  are outside the read paths. The D6 registration reader and the local Git
  executable are also outside the read paths; their other inputs and failure
  modes are UNKNOWN.

## 2. Who asks for the search and what a wrong answer causes

- **`task_advance._advance_step`.** Before a test run or review, when this is
  not a plan step and the step is not publish or developer attention, it calls
  `_pinned_test_modules` for the D6. It stops with `PINNED_TESTS_INCOMPLETE` if
  no complete answer comes back. It also adds the pinned modules to the
  exact-head test modules. A complete answer that leaves out a pinning test
  shortens the exact-head test run and lets later review rely on incomplete
  test coverage; extra modules only add work, but a missing module is a safety
  failure.
- **`remote_test_part5.remote_required_modules`.** When pinned modules are not
  supplied, it obtains them from `_pinned_module_names`, then requires them for
  a remote test receipt. A wrong answer that omits a module can let a remote
  run or a PASS receipt cover fewer modules than the change requires; an
  incomplete answer returns `None`, which fails closed. In `task_advance`, this
  required set is read by `_declared_test_modules` for the CI failure-overlap
  check, by `_remote_test_status` for pre-review and remote-test status, and by
  `_remote_test_receipt_summary` when accepting a PASS receipt summary. In each
  place a short pinned set can accept a receipt or classify overlap that the
  full set would refuse. Other direct callers of `remote_required_modules`
  outside the read paths are UNKNOWN.
- **The idle note and inbox reminder scan.** In
  `tools/llmtool/llmtool/idle_route_reminder.py`, a scan pass visits unfinished
  Tasks and calls `task_step`, which reaches
  `task_advance.decide`; when `decide` reaches `_pre_review_action`, the latter
  calls `_remote_test_status`, which calls `remote_required_modules` and thus
  the pinned search. A wrong answer there can change the next step and so make
  the idle note or inbox reminder wrongly say a Task needs the PM, or wrongly
  omit one that does. The scan has an in-process memo of Task summaries keyed
  by record content, and no answer is kept after the process. The goal gives
  the measured behavior: one scan of work in flight searches one same worktree,
  base and head once and keeps nothing after the scan; after old Tasks were
  ended, one scan took 45 s, of which 21 s was three searches, two of them for
  work in flight. One search for one worktree, base and head was measured at 5
  to 12 s. How many times other Task steps search for the same pair is
  UNKNOWN.

## 3. What an incomplete answer is and why it is never kept

The search contract is complete or explicitly incomplete. It returns a list of
modules only with no error code, and returns no list with
`PINNED_TESTS_INCOMPLETE` otherwise; it never presents a partial list as
complete.

From the read code, an answer is incomplete when the deadline is reached; a
reader or file list fails, returns no list, or cannot decode a source; a
changed Python production file at the base cannot be parsed; the result head
breaks a production module whose base parsed (or was absent) and no module stem
can be formed; an admitted test module cannot be read; a test module that holds
a changed name cannot be parsed; a revision commit cannot be proved present;
the profile cannot be resolved; or a Git read needed by the comparison fails.
A production file read while finding carriers, or a changed path with no usable
module stem, can instead fall back to name-only matching, which is wider, not
shorter, and is not by itself an incomplete result.

An incomplete answer must never be stored as a kept answer. It is not an
answer about the pinned set: it means the search could not prove the set. If it
were kept and later read as a complete empty or shortened set, a later test
run, review gate or receipt check could omit required test modules, which is
exactly the shortened-run safety failure. Today the callers fail closed when
they receive it. A stored-result design must keep only a complete answer and
must leave every refusal, timeout and error uncached so the next call searches
again and fails closed again if still incomplete.

## 4. Options

### Option 1: no change beyond the piece in work

**What.** Keep the existing in-process behavior only. The piece in work already
makes one scan search one same worktree, base and head once and keeps nothing
after the scan.

**What is saved.** Nothing beyond that piece. Every later scan or later step
of the same Task at the same head pays for the search again, measured at 5 to
12 s per worktree, base and head. In the measured 45 s scan, 21 s was three
searches.

**What could go wrong.** No new safety exposure from a kept answer. The cost
remains, and the measured figures do not separate the cost of the three
searches or state a future hit rate.

**Doubt fallback.** Every call is a full search; there is no kept answer to
doubt.

**Tests that would pin it.** A scan helper test that counts searches shows one
search for the same worktree, base and head in one scan, and a fresh scan or
process searches again instead of reusing an earlier answer; no file is written
for a pinned answer under the user state folder.

**Size in pieces.** Zero new pieces beyond the piece in work.

### Option 2: keep an answer in the user's llmtool state folder for every caller

**What.** Store a complete answer in one file under the user's llmtool state
folder, not in the Task store or the D6 worktree. Look it up in
`_pinned_test_modules_for_repo` before searching. The key covers everything in
part one: repository root and D6 location/registration identity, registered
base and head, the effective base after the local-main check, changed paths
(or their tree/content identity), the files at both revisions through their
Git identities, the test profile value, the runtime facts that affect parsing,
and a digest of the search's own code. The code digest follows
`validated_read_digest.py`: a length-prefixed, field-tagged digest over the
package's Python sources (excluding compiled caches), rule values, the Python
version, the Unicode data version and a format version, returning no digest
when a source cannot be read. No digest means cache off. A valid hit returns
the stored complete answer; a miss or any doubt runs the full search. Only a
complete non-incomplete answer is written, and a write failure changes no
answer.

**What is saved.** A hit avoids one search measured at 5 to 12 s for one
worktree, base and head. It can serve the idle scan and also a later Task step
at the same key. In the measured 45 s scan, three searches took 21 s and two
were for work in flight; a repeat scan or step could avoid some of those
searches, but the goal gives no hit rate or per-search split, so the actual
saved time is UNKNOWN.

**What could go wrong.** A wrong or stale entry used by a caller that decides a
test run can shorten the exact-head test run or let a short remote receipt
count. Any input missed from the key, a changed local ref or profile, or an
incomplete answer stored by mistake could cause that. The file sits under an
owner-writable state folder, so another process running as the same user, or a
bug, could corrupt it or forge an entry that names too few modules. A code
change that adds a new answer input without changing the digest's scope could
also make old entries look current.

**Doubt fallback.** Any missing, unreadable, malformed, wrong-version, wrong
shape, wrong-owner/permission, extra-link, invalid-key or failed-digest file is
treated as a miss: ignore it and run the full search. An unavailable code
digest disables the cache. A failed search, incomplete result or failed write
never changes the caller's answer and is never stored; the current caller
still fails closed on an incomplete search. A bad cache never makes a caller
fail by itself.

**Tests that would pin it.** With the search injected or counted: a cold call
searches and writes only a complete answer; a warm call with the same key
returns the same modules without searching; changing each key input in turn
(root/registration, registered or effective base, head, changed paths, test
profile, code digest, interpreter/rule facts) forces a new search; an
incomplete or failed search writes nothing and the next call searches and
fails closed again; corrupt, missing, wrong-version, wrong-key or unreadable
cache files and an unwritable cache path fall back to a full search without
changing the result; the key digest changes on a source change and is absent
when a source cannot be read.

**Size in pieces.** About three pieces: the key and code-digest builder; the
state-folder cache file reader, validator and best-effort writer; and the wiring
in `_pinned_test_modules_for_repo` with its tests.

### Option 3: keep the same answer only for the idle note and inbox reminder scan

**What.** Use the same state-folder file, key, digest and fallback as option 2,
but only the idle scan path opts in to reading and writing it. Every caller
that decides a test run, required test modules for a receipt, receipt coverage
or `_advance_step`'s pinned set keeps the default no-cache path and always runs
the full search. The stored answer is used only by the idle note and inbox
reminder scan.

**What is saved.** A hit in the idle scan avoids one search measured at 5 to
12 s; repeated scans of work in flight can reuse it. In the measured 45 s scan,
21 s was three searches and two were for work in flight, so those repeated
scans are the target, but the actual saved time is UNKNOWN without a measured
hit rate. Callers that decide a test run save nothing under this option.

**What could go wrong.** The test-run path is isolated from the stored answer,
so a stale or forged entry cannot shorten an exact-head test run or accept a
short receipt. The remaining exposure is the reminder itself: a wrong entry or
a key that misses an input can make the idle note or inbox reminder wrongly
name or omit a Task that needs the PM. The same owner-writable file and key
drift concerns as option 2 remain, but their consequence is limited to the
scan view.

**Doubt fallback.** All the doubt handling of option 2 applies on the idle scan
path: any doubt ignores the file and runs the full search; an unavailable digest
turns cache use off; failed or incomplete searches are never stored; a write
failure is ignored. Test-run callers never consult the file, so they have no
stored answer to doubt and always search.

**Tests that would pin it.** The option 2 key, fallback, incomplete-not-stored
and corruption tests run through the idle scan path; a test with a valid stored
entry proves that a test-run path (`_advance_step` and
`remote_required_modules` when deciding required modules or receipt coverage)
never reads, writes or uses the cache and still counts a full search; a fresh
idle scan hits only for the same key and a changed key searches again.

**Size in pieces.** About three pieces standing alone, sharing the key and
storage pieces with option 2 (or about one additional piece after option 2,
restricting use to the idle scan and adding the test-run bypass test).

## 5. Recommendation and what the Owner is asked to accept

Recommend **option 3** first. It keeps the safety-critical exact-head test-run
decision and receipt coverage on a fresh full search, while taking the repeated
search cost out of the idle note and inbox reminder scans where the measured
scan spent 21 s of 45 s on three searches and two were for work in flight. It
also builds the key and fallback machinery that option 2 could reuse only if
the Owner later accepts the broader exposure. Option 1 is safe but leaves the
repeated scan cost; option 2 exposes test coverage to a kept answer before that
exposure is needed.

The Owner is asked to accept, in one sentence per option:

- Option 1: Accept that repeated scans and later steps keep paying 5 to 12 s
  per search and no answer is kept after a scan.
- Option 2: Accept that a kept answer may be used by every caller, so a wrong,
  stale or tampered entry can shorten an exact-head test run or let a short test
  receipt count, with the key and full-search fallback as safeguards.
- Option 3: Accept that the idle note and inbox reminder alone may use a kept
  answer, so a wrong entry can misroute a reminder while every caller that
  decides a test run always searches again.

## 6. UNKNOWN points

- UNKNOWN: The source, configuration and change conditions behind
  `test_profile.default_profile`, because the profile module is outside the
  read paths; only its live resolution and validation are visible here.
- UNKNOWN: The implementation and trust inputs of `read_d6_registration`, and
  whether a D6 registration, its root or its `common_dir` can change while the
  registered base and head strings stay the same.
- UNKNOWN: The complete set of callers of `_pinned_test_modules_for_repo`,
  `_pinned_test_modules`, `remote_required_modules` and `_pinned_module_names`
  outside the files read, and whether any of them decide tests without the
  fail-closed behavior seen here.
- UNKNOWN: The full transitive module and data-file set the pinned search and
  its callers reach, and therefore the exact code scope a code digest must
  cover beyond the files read.
- UNKNOWN: Whether a local Git configuration, replacement mechanism, Git
  version or object-store change can alter file reads or path lists for the
  same revision pair, and how the local Git executable behaves on those
  inputs.
- UNKNOWN: The value and failure behavior of the read-scope timeout constant
  named by `task_advance`, and the full effects of machine load and Git hangs
  on reaching the search deadline.
- UNKNOWN: The existing conventions for the user's llmtool state folder,
  including where it is, how its files are protected and locked, and whether a
  same-user writer changing a stored answer is inside the threat model; this is
  also an Owner decision.
- UNKNOWN: The actual hit rate and saved time of either caching option, the
  per-search cost of the two work-in-flight searches in the measured 45 s scan,
  and the cost of computing the key and code digest relative to a search.
- UNKNOWN: Whether purely formatting or comment changes to the search code
  should invalidate the kept answer, beyond the chosen code digest changing on
  any source-byte change.
