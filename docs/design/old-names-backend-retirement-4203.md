# Design note: retirement of the old backend names (#4203)

Status: design note only. It is an inventory and a proposal. It decides nothing, renames nothing, and changes no code or setting. [worker-dispatch.json](../../tools/llmtool/worker-dispatch.json) remains the sole source of dispatch authority.

Source commit: `5a47273cbdf6c7232388f2a17ec48adbdb5a43a4`.

## How to read this note

- **[Read]** marks a statement taken directly from a file this note was written from (list below).
- **[Given]** marks a fact stated in the Task goal that this note did not check against code.
- **[Reasoning]** marks the writer's analysis or a proposal.
- **UNKNOWN** marks a value the files read here cannot settle.
- Code references give the file and the function (or module constant). They have no line anchors.

Files read for this note:

- [old-settings-retirement-4203.md](old-settings-retirement-4203.md) and [old-settings-retirement-4203-status.md](old-settings-retirement-4203-status.md)
- [selfdev_test_backend.py](../../tools/llmtool/llmtool/selfdev_test_backend.py)
- [test_place_selection.py](../../tools/llmtool/llmtool/test_place_selection.py)
- [settings_migration.py](../../tools/llmtool/llmtool/settings_migration.py)
- [remote_test_part1.py](../../tools/llmtool/llmtool/remote_test_part1.py)
- [task_advance.py](../../tools/llmtool/llmtool/task_advance.py)
- [task_store.py](../../tools/llmtool/llmtool/task_store.py)
- [task_completion.py](../../tools/llmtool/llmtool/task_completion.py)
- [hosted_ci_repair.py](../../tools/llmtool/llmtool/hosted_ci_repair.py)
- [project_checks.py](../../tools/llmtool/llmtool/project_checks.py)
- [remote_test_receipt.py](../../tools/llmtool/scripts/remote_test_receipt.py)

No test file was in this Task's read scope. Every test list in this note is therefore **UNKNOWN** by exact file and test name. Where the earlier note [old-settings-retirement-4203.md](old-settings-retirement-4203.md) names a test file, this note cites it as that note's claim. A test list can be found with a repository search under `tools/llmtool/tests` for the name in question.

## 1. Background

- **[Given]** The Owner chose option B of [old-settings-retirement-4203.md](old-settings-retirement-4203.md). Under option B the four old user-level settings files go out of use, and so do the old names that carry a cloud, vendor or machine name. **[Read]** The status note [old-settings-retirement-4203-status.md](old-settings-retirement-4203-status.md) records the same decision. It still says the retirement is parked, which the next fact makes out of date.
- **[Given]** The old files are refused on `main` (pull requests 4560 and 4594). **[Read]** This matches the code: `selfdev_test_backend.read_unpaired_setting` raises `SelfdevTestBackendFileRetired` (`SELFDEV_TEST_BACKEND_FILE_RETIRED`) when `selfdev-test-backend.json` is present and the deployment setting gives no choice. `settings_migration.paired` raises `SettingsFilesRetired` when any of the files in `settings_migration.RETIRED` (`claude-route.json`, `opencode-route.json`, `remote-test.json`) is present without the new pair.
- **[Given]** The inventory uses neutral host ids (pull request 4625). **[Read]** `settings_migration._checked` maps each `ssh` place named `test-<n>` to an alias `ec2-<n>` in `View.aliases`.
- **[Given]** The `ec2-<n>` test-host names stay readable as aliases so that old receipts resolve, and no new receipt uses them. This note does not reopen that. **[Read]** The alias readers are `task_store.REMOTE_TEST_HOST_NAME`, `task_store.valid_remote_test_host`, `test_place_selection.Selection.canonical` and `test_place_selection.display`.

This note covers only the remaining backend names:

1. `BACKEND_EC2` and its value `'ec2'`.
2. `switch_to_ec2_instruction`.
3. The value `'github-hosted'`. The code uses it with two separate meanings, so this note treats them as 3a and 3b:
   - 3a: the self-development test backend value, `selfdev_test_backend.BACKEND_GITHUB_HOSTED`.
   - 3b: the project CI trust mode, `ci_trust['mode']`.

## 2. Name 1: `BACKEND_EC2` (value `'ec2'`)

### 2.1 Where it is defined and read

- **[Read]** Defined in `selfdev_test_backend` as the module constant `BACKEND_EC2 = 'ec2'`. The same module also uses it in:
  - `DEFAULT_BACKEND`, `KNOWN_BACKENDS` and `_ATTEMPT_NAMED_BACKENDS`, which are module constants;
  - `switch_to_ec2_instruction`, in the text that names the old file;
  - `attempt_backend`, where `'ec2'` is the fallback for any attempt without a hosted or local mark, so every attempt recorded before backends had names counts as EC2;
  - `read_unpaired_setting` and `read_legacy_setting`, through `DEFAULT_BACKEND` when no file is present;
  - `read_legacy_setting`, as an accepted `backend` value through `KNOWN_BACKENDS`.
- **[Read]** `test_place_selection.read` maps the place kind `'ssh'` of the first `tests.exact_head` place to `backend.BACKEND_EC2`. That makes `Selection.kind` equal `'ec2'` for every SSH test place.
- **[Read]** `remote_test_part1._select_host` raises `RemoteHostUnknown(REMOTE_HOST_NOT_EC2)` when `choice.kind != _backend.BACKEND_EC2`.
- **[Read]** `settings_migration._build` puts the SSH test ids in `tests.exact_head` when the old file's `backend` is `BACKEND_EC2`. `settings_migration._reverse` writes `{'backend': BACKEND_EC2}` for any `exact_head` that is neither `('local',)` nor `('suite',)`.
- **[Read]** `task_advance` reads it in these functions:
  - `_waiting_attempt_backend` returns it when no outcome matches.
  - `_unfinished_timeout_modules` only splits modules for an EC2 receipt.
  - `_remote_test_waiting_result` uses `BACKEND_EC2` as the default for `ran_on`. It also uses `DEFAULT_BACKEND` as the default for `selected`, and it gives the unreachable-host instruction only when `selected == BACKEND_EC2`.
  - In the `RUN_REMOTE_TEST` branch of `_advance_step`, `backend == BACKEND_EC2` chooses the unreachable-host instruction.
- **[Read]** `task_store._remote_test_receipt_stamp` gives an EC2 receipt without `recorded_at` no stamp. It identifies such a receipt with `attempt_backend(receipt) == BACKEND_EC2`.

### 2.2 Stored records, receipts, sidecars and user settings

- **Task record receipts.** **[Read]** No receipt carries `'ec2'`. In `task_store`, the receipt key sets (`_REMOTE_TEST_RECEIPT_FIELDS` and the shapes built from it into `_REMOTE_TEST_RECEIPT_SHAPES`) have no `backend` key. the store method `append_remote_test_receipt` in `task_store` refuses any other shape. The docstring of `selfdev_test_backend.attempt_backend` says the same: "a stored attempt never carries the key". The backend of a stored receipt is worked out each time from `actions`, `code` and `command_digest`, and `'ec2'` is the fallback. Changing the value therefore needs no alias for receipts.
- **Task record outcomes.** **[Read]** No outcome carries `'ec2'`. `task_store._REMOTE_TEST_OUTCOME_FIELDS` and `_REMOTE_TEST_OUTCOME_SHAPES` have no `backend` key. The only old name in a stored outcome is the host name `ec2-<n>`, which stays as an alias (see §1).
- **Sidecars.** **[Read]** `scripts/remote_test_receipt.py` contains no backend value. It only mentions EC2 in a docstring. Whether another sidecar file stores a backend value is **UNKNOWN**, because no other sidecar writer was in read scope.
- **Stored advance results.** **[Read]** Advance output can carry the value. `task_advance._remote_test_waiting_result` puts `ran_on` into `owner_notice['backend']` and `result['backend']` whenever `_names_attempt_backend` is true. That is the case when the selected or the attempt backend is hosted or local, so a hosted selection waiting on an older EC2 attempt can report `'backend': 'ec2'`. `_advance_step` passes that result to `consume`. Whether `consume`, or a caller of `task advance`, persists the result or the owner notice in a Task record or on GitHub is **UNKNOWN** (`consume` was not followed). If it does, readers of that stored text must keep accepting `'ec2'`.
- **User settings files.** **[Read]** The old `selfdev-test-backend.json` carries `{"backend": "ec2"}`. Only the converter reads it on `main`, through `selfdev_test_backend.read_legacy_setting`, which is called from `settings_migration._legacy` and `settings_migration.read_settings`. The new files do not carry `'ec2'`: `places.json` uses kind `ssh` and `deployment.json` uses place ids (`settings_migration._build`).
- **[Read] Finding.** `settings_migration.read_settings` still calls `backend.read_legacy_setting(root / BACKEND)` when the new pair is absent. `settings_migration.paired` refuses only the files in `RETIRED`, which leaves out `selfdev-test-backend.json`. So on a machine without the new pair, `read_settings` still reads that old file and accepts `"ec2"`, `"github-hosted"` or `"local"` from it. The callers of `read_settings` outside the converter are **UNKNOWN**. Piece N4 below covers this.

### 2.3 Proposed replacement

**[Reasoning]** Rename `BACKEND_EC2` to `BACKEND_SSH` and change its value to `'ssh'`, the same word as the place kind in `places.json`. With that change, `test_place_selection.read` maps `ssh` to `ssh` and no longer turns a neutral place kind back into a vendor name.

Alias need:
- No stored receipt or outcome needs an alias (§2.2).
- Two inputs may still need to accept `'ec2'`, both depending on answers this note cannot settle:
  - the explicit `backend` key read by `attempt_backend`. It is fed by in-memory results such as `task_advance._with_hosted_failure_backend`, and by stored advance results if any exist (**UNKNOWN**, §2.2);
  - `read_legacy_setting`, if the converter keeps importing old files (Owner question Q1).

The error code `REMOTE_HOST_NOT_EC2` (`remote_test_part1.REMOTE_HOST_NOT_EC2`, also raised by `task_store.read_remote_test_hosts`) and the completion source `'EC2_REMOTE_TEST'` (`task_store._COMPLETION_SOURCES`) also carry the cloud name. They are not in this note's scope. The completion source is a stored value, so retiring it would need its own alias, which is Owner question Q4.

### 2.4 Tests that pin it

**UNKNOWN** by exact name, because no test file was in read scope. The earlier note says `test_settings_migration.py` pins the `ec2-<n>`/`test-<n>` aliases and the backend values written by `_reverse`. The tests to find cover:
- `test_place_selection.read` kind mapping;
- `remote_test_part1._select_host` refusal;
- `attempt_backend` classification;
- `task_advance._remote_test_waiting_result` output keys;
- `read_unpaired_setting` default.

## 3. Name 2: `switch_to_ec2_instruction`

### 3.1 Where it is defined and read

- **[Read]** Defined in `selfdev_test_backend.switch_to_ec2_instruction` and listed in `selfdev_test_backend.__all__`. It has two branches:
  - When `_paired(config_path)` gives a choice, it returns the neutral text "Select an SSH place first in deployment.json tests.exact_head …".
  - Otherwise it returns text telling the user to write `{"backend": "ec2"}` into the old `selfdev-test-backend.json`.
- **[Read]** `task_advance` calls it in two places:
  - in `_remote_test_waiting_result`, for a hosted-unavailable wait with the hosted backend selected;
  - in the `RUN_REMOTE_TEST` branch of `_advance_step`, on the second hosted could-not-start or pending outcome.
- **[Read] Finding.** The old-file branch points at a file that `main` now refuses: `read_unpaired_setting` raises `SELFDEV_TEST_BACKEND_FILE_RETIRED` for it. Both `task_advance` call sites run only when the selected backend is hosted. An unpaired machine can only select `DEFAULT_BACKEND`, because `read_unpaired_setting` returns that or refuses. The [Reasoning] conclusion is that the old-file branch looks unreachable from `task_advance` on `main`, and only a direct call with a `config_path` and no new pair can reach it. Whether any other caller exists is **UNKNOWN**.

### 3.2 Stored records, receipts, sidecars and user settings

- **[Read]** The function name is not stored anywhere. Its text output can reach `result['instruction']` and the `next` field of the advance result (`_advance_step` sets `review_unknown_next` from it). Whether that text is persisted is **UNKNOWN**, for the same reason as in §2.2. Even if it is, no reader parses instruction text, as far as the files read show, so no alias is needed.
- **[Read]** No user settings file carries the function name. Its old-file branch names the retired `selfdev-test-backend.json`.

### 3.3 Proposed replacement

**[Reasoning]**
- Rename it to `switch_to_ssh_instruction`.
- Remove the old-file branch, so it always returns the deployment-setting text.
- Keep the `config_path` argument accepted and unread, as `switch_to_hosted_instruction` already does.
- No alias is needed under option B. If the PM wants a one-release grace period for callers outside read scope, keep `switch_to_ec2_instruction` as a plain alias and remove it in a follow-up. That is a PM choice, not an Owner question.

### 3.4 Tests that pin it

**UNKNOWN** by exact name. The tests to find are those calling `switch_to_ec2_instruction` directly or asserting on the `instruction` value in the hosted-unavailable and hosted-start paths of `task advance`.

## 4. Name 3a: `'github-hosted'` as the self-development test backend

### 4.1 Where it is defined and read

- **[Read]** Defined in `selfdev_test_backend` as `BACKEND_GITHUB_HOSTED = 'github-hosted'`. The same module uses it in:
  - `KNOWN_BACKENDS` and `_ATTEMPT_NAMED_BACKENDS`;
  - `is_hosted_backend`;
  - `attempt_backend`, which returns it for an `actions.run_id` or a `HOSTED_` outcome code.
- **[Read]** `test_place_selection.read` maps place kind `'ci'` to `backend.BACKEND_GITHUB_HOSTED`.
- **[Read]** `settings_migration._build` maps an old `backend` of `BACKEND_GITHUB_HOSTED` to the `ci` place `suite`. `settings_migration._reverse` maps `exact_head == ('suite',)` back to it.
- **[Read]** `task_advance._advance_step`, in the `WAITING_OWNER` branch, sets `ran_on = BACKEND_GITHUB_HOSTED` for hosted refusal and hosted-unavailable waits. The `task_advance` functions `_names_attempt_backend`, `_with_hosted_failure_backend` and `_remote_test_waiting_result` read it through `is_hosted_backend`. `remote_test_part1._execution_kind` also reads it through `is_hosted_backend`.

### 4.2 Stored records, receipts, sidecars and user settings

- **[Read]** Receipts and outcomes do not carry it, for the same reason as in §2.2: no `backend` key. A hosted receipt is identified by its `actions` block.
- **[Read]** Advance output carries it. `result['backend']` and `owner_notice['backend']` are set by `_remote_test_waiting_result`, the `RUN_REMOTE_TEST` branch of `_advance_step` and `_with_hosted_failure_backend`. Persistence is **UNKNOWN**, as in §2.2.
- **[Read]** The old user file `selfdev-test-backend.json` carries `{"backend": "github-hosted"}`. Only the converter and `settings_migration.read_settings` read it (§2.2 finding). The new files carry kind `ci` and id `suite` instead.

### 4.3 Proposed replacement

**[Reasoning]** Rename `BACKEND_GITHUB_HOSTED` to `BACKEND_CI` and change its value to `'ci'`, the same word as the place kind. The function name `is_hosted_backend` carries no vendor name and can stay. Alias needs are the same as in §2.3: none for receipts, but possibly for an explicit `backend` key in `attempt_backend` and for old files read by the converter (Q1). The user-facing texts in `switch_to_hosted_instruction` and in the `task_advance` message constants (for example the "GitHub-hosted test start is waiting" text in `_advance_step`) describe the real third-party service and are outside this note's list.

### 4.4 Tests that pin it

**UNKNOWN** by exact name. The earlier note says `test_settings_migration.py` pins `github-hosted`. Other tests to find:
- the hosted-unavailable, hosted-start and hosted-workflow paths of `task advance` that assert `result['backend']` or `owner_notice['backend']`;
- tests of `attempt_backend` and `test_place_selection.read`.

## 5. Name 3b: `'github-hosted'` as the CI trust mode

### 5.1 Where it is defined and read

- **[Read]** `hosted_ci_repair._job_matches` passes `mode='github-hosted'` to `task_completion._trusted_ci_runner`. `hosted_ci_repair.failure_for_task` refuses with `HOSTED_CI_REPAIR_WORKFLOW_UNTRUSTED` unless `trust['mode'] == 'github-hosted'`.
- **[Read]** `project_checks._covered_github_checks` accepts `ci_trust['mode']` only in `('github-hosted', 'self-hosted')`.
- **[Read]** `task_completion._trusted_ci_runner` checks that mode with exact runner labels, no `self-hosted` label, and `runner_group_name == _GITHUB_HOSTED_RUNNER_GROUP` (`'GitHub Actions'`). `task_completion._ci_trust` reads the value from `trust.load_trust()`.
- **UNKNOWN**: where the mode is first defined and validated (`trust.py`, and any project trust schema or identity module), and which other modules call `_trusted_ci_runner`. Neither was in read scope.

### 5.2 Stored records, receipts, sidecars and user settings

- **[Read]** The value is carried by the trust configuration that `trust.load_trust` reads. Whether that is a repository file, a user-level file or both is **UNKNOWN**. Either way it is a stored setting that a rename would break unless the reader accepts both values.
- **[Read]** No Task record, receipt or outcome shape in `task_store` carries the CI trust mode.

### 5.3 Proposed replacement

**[Reasoning]** Keep `'github-hosted'` as the CI trust mode. It is not this project's name for a machine. It is the CI provider's own term for its runner type, set against `'self-hosted'`, and the trust check compares it with the provider's job data (runner group `'GitHub Actions'`, the `self-hosted` label). A neutral word would add a translation step to a security check without removing the vendor from the data it checks. It also sits in the trust configuration, outside the four old user-level files that option B retires. Whether option B's "old names carrying a vendor name" covers this third-party term is Owner question Q2. If the Owner says yes, the rename is a trust-schema change in files outside this note's read scope.

### 5.4 Tests that pin it

**UNKNOWN** by exact name. The tests to find cover hosted CI repair, project checks, the CI trust of task completion and the trust loader, wherever they write `mode: github-hosted` fixtures.

## 6. Proposed code pieces

**[Reasoning]** Each piece is one change. Exact test files are **UNKNOWN** (§ "How to read this note"). A test list below names what each test must pin, and the PM fills in file names with a repository search before dispatch. Every piece follows the test data rule: no credential-shaped strings, with injected or monkeypatched screens.

| Order | Piece | Write list | Test list | Depends on |
|---|---|---|---|---|
| 1 | **N1: neutral SSH switch instruction.** Add `selfdev_test_backend.switch_to_ssh_instruction`, which always returns the deployment-setting text and takes `config_path` without reading it. Remove the old-file branch and `switch_to_ec2_instruction` (or keep a plain alias for one release, PM choice, §3.3). Change both `task_advance` call sites (`_remote_test_waiting_result`, `_advance_step`). | `tools/llmtool/llmtool/selfdev_test_backend.py`, `tools/llmtool/llmtool/task_advance.py`, and the test files found for §3.4 (**UNKNOWN**) | One test pins that the text names `deployment.json tests.exact_head` and never `selfdev-test-backend.json`, with and without the new pair. One test pins that the hosted-unavailable wait still returns that instruction. | None |
| 2 | **N2: constant names only.** Rename `BACKEND_EC2` to `BACKEND_SSH` and `BACKEND_GITHUB_HOSTED` to `BACKEND_CI`, values unchanged, and update `__all__`. Update every reader: `remote_test_part1._select_host`, the `settings_migration` functions `_build` and `_reverse`, `task_advance` (§2.1 and §4.1 functions), `task_store._remote_test_receipt_stamp` and `test_place_selection.read`. No behaviour change. | the six product files above (`selfdev_test_backend.py`, `remote_test_part1.py`, `settings_migration.py`, `task_advance.py`, `task_store.py`, `test_place_selection.py` under `tools/llmtool/llmtool/`), plus the test files that import the old constant names (**UNKNOWN**) | The existing tests, with the constant names updated, and no new test. One test pins that the old constant names are gone from `selfdev_test_backend.__all__`. | N1 (it shares `selfdev_test_backend.py` and `task_advance.py`, so it goes after N1 to avoid conflicts) |
| 3 | **N3: neutral values.** Change the values to `'ssh'` and `'ci'`, so `test_place_selection.read` maps place kind to backend one to one. In `attempt_backend`, accept an explicit `backend` of `'ec2'` or `'github-hosted'` as an input alias mapping to the new value, if §2.2's persistence question finds stored advance results. In `read_legacy_setting`, translate old file values for the converter only, if Q1 keeps the converter. Advance output then reports `'ssh'` or `'ci'`. | `tools/llmtool/llmtool/selfdev_test_backend.py`, `tools/llmtool/llmtool/settings_migration.py`, and the test files that assert `'ec2'` or `'github-hosted'` as a backend value (**UNKNOWN**) | One test pins that `test_place_selection.read` gives kind `'ssh'`/`'ci'`. One pins that `attempt_backend` gives `'ssh'` for an unmarked old receipt and `'ci'` for an `actions.run_id` receipt. One pins the input aliases if they are kept. One pins the advance `result['backend']` value. If Q1 keeps the converter, one more pins that converting an old file with `"ec2"`/`"github-hosted"` still gives the same `places.json`/`deployment.json`. | N2, and Owner questions Q1 and Q3 |
| 4 | **N4: the old test-backend file in `read_settings`.** Make `settings_migration.read_settings` stop reading `selfdev-test-backend.json` when the new pair is absent. Use `DEFAULT_BACKEND`, or refuse through `paired` by adding `BACKEND` to `RETIRED`, whichever matches option B as the PM records it. | `tools/llmtool/llmtool/settings_migration.py`, and the `settings_migration` test file (**UNKNOWN** exact name; the earlier note names `test_settings_migration.py`) | One test pins that an unpaired directory with only `selfdev-test-backend.json` no longer yields that file's backend. | None in code. It can go before or after N1–N3. The PM decides whether it belongs to the old-files retirement rather than the names. |
| — | **No piece for 3b** (CI trust mode `'github-hosted'`), unless the Owner answers Q2 with "rename". | — | — | Q2 |

## 7. Questions only the Owner can answer

- **Q1.** Under option B, does the settings converter (`python -m llmtool.settings_migration --write`) keep importing the old `selfdev-test-backend.json` with its `"ec2"` and `"github-hosted"` values, or is the converter itself retired? The answer decides whether `read_legacy_setting` must keep accepting the old values (N3).
- **Q2.** Does option B's retirement of names that carry a vendor name include the CI provider's own runner-type term `'github-hosted'` in the CI trust configuration (§5)? This note recommends keeping it.
- **Q3.** May the `backend` value in `task advance` output (`result['backend']`, `owner_notice['backend']`) change from `'ec2'`/`'github-hosted'` to `'ssh'`/`'ci'`? Any reader of that output outside the code read here, such as PM tooling or stored notices, would see the new value. Whether such readers exist is **UNKNOWN**.
- **Q4.** Are the error code `REMOTE_HOST_NOT_EC2` and the stored completion source `'EC2_REMOTE_TEST'` in scope for this retirement? They carry the cloud name but were not on the list given for this note. The completion source would need a read alias, because stored records carry it.

## 8. Values this note leaves UNKNOWN

- Exact test files and test names for every name (no test file was in read scope).
- Whether the `consume` callable that `task_advance._advance_step` hands its result to, or a caller, persists advance results or owner notices that carry `backend` or instruction text.
- Callers outside read scope of `switch_to_ec2_instruction`, `settings_migration.read_settings` and `task_completion._trusted_ci_runner`.
- Where the CI trust mode is defined and validated, and whether its file is repository-level or user-level.
- Whether any sidecar file other than `scripts/remote_test_receipt.py` stores a backend value.
