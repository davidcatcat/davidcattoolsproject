# A13.5 review-family options for a single-provider user

Status: design options note for A13.5 (user-owned providers). Docs only. No option is selected, and this note proposes no code change. Tracking: [#2793](https://github.com/davidcatcat/davidcattoolsproject/issues/2793).

Read-only sources inspected for this note: `AGENTS.md`, `docs/design/a13-5-provider-inventory.md`, `tools/llmtool/developer-routes.json`, `tools/llmtool/llmtool/review_dispatch.py`, and `tools/llmtool/llmtool/task_completion.py`. Facts below come only from those files; anything not established there is marked `UNKNOWN`. Code references name file and function, without line anchors.

Question: if a new user configures only one provider family, how is independent cross-family formal review configured?

## 1. The rule as the read files state it

`AGENTS.md`, section "Formal Reviewer", states that a formal Reviewer must be from a different model family than the actual authoring/execution model family. The PM may choose any formal Reviewer from a different family; `task complete` accepts `claude-reviewer`, `codex-reviewer` or `agy-reviewer`, subject to dispatch authorization and independence. `agy-reviewer` runs the AGY CLI with a Claude-family model, so it is never a formal Reviewer for a Claude-authored Task. Same-family review and self-review are advisory only. If no qualified, authorized cross-family Reviewer is available, the PM asks the Owner and only the dependent action waits; a same-family or self review verdict is never substituted. `AGENTS.md`, section "Merge gates", also treats independent review and exact-head CI as separate merge gates.

`docs/design/a13-5-provider-inventory.md` records the same split in configuration: `tools/llmtool/developer-routes.json` defines the Reviewer roles `codex-reviewer`, `claude-reviewer` and `agy-reviewer`, and `role_config.py` (`resolve_role`, `validate_role_config`) resolves their models and accounts. The inventory marks live `worker-dispatch.json` state and some adapter behaviour `UNKNOWN`.

## 2. Enforcement points and refusal codes

### Reviewer selection in `review_dispatch.py`

`_select_reviewer(task, requested=None)` in `tools/llmtool/llmtool/review_dispatch.py` is the dispatch-time gate. It:

- resolves the author family with `task_completion._reviewer_author_family(developer)`;
- refuses with `REVIEWER_FAMILY_UNSUPPORTED` when that family cannot be determined;
- when no Reviewer is requested and `repair_policy.formal_reviewer_order()` returns an order, takes the first key in that order that is a different family and whose `worker_dispatch.evaluate` policy is allowed; if none qualifies it refuses with `REVIEWER_NOT_ALLOWED`;
- when no order is present, defaults to `codex-reviewer` for a Claude-family author and `claude-reviewer` otherwise;
- refuses an unknown key with `REVIEWER_INVALID`, a requested key in the author's family with `REVIEWER_SAME_FAMILY`, and a dispatch-policy disallowed key with `REVIEWER_NOT_ALLOWED`.

`_preflight` calls `_select_reviewer` before task binding, Reviewer D6 and PR-head checks. `_REVIEWER_FAMILIES` maps `claude-reviewer` to `claude`, `codex-reviewer` to `codex`, and `agy-reviewer` to `claude`.

Model admission is separate: `_review_model` calls `_admit_review_model`, which uses `role_config.check_registry_model`; a model that is not admitted refuses with `ROLE_MODEL_NOT_ALLOWED`, and an unavailable route configuration refuses with `ROUTE_CONFIG_UNAVAILABLE`. The automatic order itself comes from `repair_policy.formal_reviewer_order()`; the order's contents are `UNKNOWN` in the read files.

### Reviewer-versus-author family check in `task_completion.py`

`_reviewer_author_family(developer)` in `tools/llmtool/llmtool/task_completion.py` derives the author family from the recorded run model (`_recorded_run_family`, `_recorded_model_family`) or, for a legacy record with no model, from the route profile. A model family that cannot be determined fails closed on the Claude, Codex and AGY routes; `opencode`, `company-gw` and `gw-agent` records of unknown family are treated as `other`.

`_review_family_compatible(developer, reviewer_identity)` returns false when either family is unknown or when the Reviewer family equals the author family. Its Reviewer map treats `agy-reviewer` as Claude family.

`collect_github_evidence` uses that check at completion time. A standard PASS from a Reviewer whose family does not differ from the recorded author family adds the gate `REVIEW_DEVELOPER_FAMILY_UNSUPPORTED`; a missing review adds `FORMAL_REVIEW_MISSING`; other non-accepting evidence adds `FORMAL_REVIEW_NOT_ACCEPTED` or `FORMAL_REVIEW_BINDING_MISMATCH`. It also adds independence gates for Reviewer D6 identity, Session, native Session, actor binding and HEAD, and `REQUIRED_CI_*` gates for checks. The module docstring names `FORMAL_REVIEW_MISSING` and `FORMAL_REVIEW_NOT_ACCEPTED` as formal completion refusal codes. The returned `formal_review_state` is `ACCEPTED` only when `reviewer_bound` is true and no Reviewer gate is present; otherwise it is `UNVERIFIED`.

So, in the read files, a user with only one provider family has no automatically configured cross-family Reviewer when the Developer is in that same family. Dispatch can refuse because the author family is unknown (`REVIEWER_FAMILY_UNSUPPORTED`), because a same-family Reviewer was requested (`REVIEWER_SAME_FAMILY`), because no allowed cross-family Reviewer qualifies or the policy disallows it (`REVIEWER_NOT_ALLOWED`), or at model admission (`ROLE_MODEL_NOT_ALLOWED`, `ROUTE_CONFIG_UNAVAILABLE`). If a review is nevertheless attempted, completion cannot accept a same-family or unknown-family PASS and reports `REVIEW_DEVELOPER_FAMILY_UNSUPPORTED`; with no review it reports `FORMAL_REVIEW_MISSING`. A Developer whose recorded family is `other` (for example an `opencode`, `company-gw` or `gw-agent` record of another family) can be reviewed by a configured Claude- or Codex-family Reviewer, because that Reviewer family differs from `other`.

## 3. Options

Each option below is an option only. None is chosen. Each states the security effect, the user effort, and the existing gate that would have to change.

### Option A: Require a second provider family at setup

- **Security effect:** Keeps an actual cross-family model Reviewer available, so the dispatch-time and completion-time family checks in `review_dispatch.py` and `task_completion.py` can continue to require a different family. It does not remove the shared-login limitation recorded in `AGENTS.md`, and it does not create a security boundary.
- **User effort:** The user must install and authenticate a second provider CLI and bind an existing Reviewer role to it. The read files establish this setup for the Claude- and Codex-family Reviewers: the provider inventory states that `claude-reviewer` needs the `claude` CLI and a `claude` account (`accounts.<name>` with `kind: "claude"` and a private `config_dir` in `~/.config/llmtool/config.yaml`), and `codex-reviewer` needs the Codex CLI and a `codex` account (`kind: "codex"`); each also needs an optional model override and a `worker-dispatch.json` entry. The Reviewer roles are already defined in `developer-routes.json` `roles`, so no new role entry there is required. For `agy-reviewer`, the read files establish only that its model is Claude-family; the provider inventory marks how `agy-reviewer` authenticates or isolates accounts `UNKNOWN`, and `role_config.py` `validate_role_config` accepts only `claude` and `codex` account kinds. The AGY account setup is therefore `UNKNOWN`, and the read files do not show a confirmed way to bind it to an account.
- **Existing gate that would change:** Setup/configuration validation described in `docs/design/a13-5-provider-inventory.md` (`role_config.py` `validate_role_config` / `resolve_role`), and/or a new preflight refusal in `review_dispatch.py` `_select_reviewer`. The runtime family gates in `_select_reviewer` and `_review_family_compatible` would stay in place. The exact validation point is `UNKNOWN` because `role_config.py` is outside this note's read set.

### Option B: User-attested human review recorded per HEAD, like manual acceptance

- **Security effect:** Replaces model-family separation with a recorded human attestation. It is only process discipline unless the human is genuinely independent, and the same-user limitation in `AGENTS.md` still applies. It does not prove independence from a model family at all.
- **User effort:** A human must review each exact HEAD and record the attestation (who reviewed, what was reviewed, and the HEAD). This repeats per HEAD and must be integrated with the existing verdict/completion evidence.
- **Existing gate that would change:** `task_completion.py` `collect_github_evidence` and `_review_family_compatible`, plus the Reviewer D6/actor/Session gates, would need to accept a non-model review source for a bound HEAD. The manual-acceptance implementation is `UNKNOWN` in the read files, so whether it could be reused is `UNKNOWN`.

### Option C: Block completion/merge and show a clear doctor status

- **Security effect:** Keeps the current fail-closed behaviour. A single-family user cannot merge until a cross-family Reviewer is configured. No production check is bypassed or weakened.
- **User effort:** Low behavioural change for the user, but the user must eventually add a cross-family Reviewer to proceed. A clear diagnostic needs a doctor/status surface.
- **Existing gate that would change:** `review_dispatch.py` `_select_reviewer` and `task_completion.py` `collect_github_evidence` would keep refusing; only a diagnostic status would be added. Whether an llmtool doctor command or status currently exists, and what it reports, is `UNKNOWN` in the read files.

### Option D: Add another formal Reviewer route with its own family

- **Security effect:** Preserves cross-family separation for existing author families if the new Reviewer's recorded model family is genuinely different. It expands the set of trusted Reviewer adapters and accounts; provider and adapter independence is `UNKNOWN` until inspected.
- **User effort:** High: a new route adapter, role/model configuration, dispatch authorization, a family mapping, and completion compatibility would all be needed.
- **Existing gate that would change:** `review_dispatch.py` `_select_reviewer` (`_FORMAL_REVIEWERS` and `_REVIEWER_FAMILIES`), `task_completion.py` `_review_family_compatible` and `_reviewer_author_family`, and the Reviewer entries in `developer-routes.json` / `worker-dispatch.json`.

### Option E: Record an Owner/PM waiver accepting same-family review per HEAD

- **Security effect:** Weakens or removes independent cross-family review for the waived HEAD. Today `AGENTS.md` says same-family and self review are advisory only, and `review_dispatch.py` refuses `REVIEWER_SAME_FAMILY`; a waiver would turn advisory output into an acceptance path.
- **User effort:** An Owner or PM decision and a recorded, HEAD-bound waiver for each affected HEAD. The authority and record format are `UNKNOWN` in the read files.
- **Existing gate that would change:** `review_dispatch.py` `_select_reviewer` (the `REVIEWER_SAME_FAMILY` path) and `task_completion.py` `collect_github_evidence` / `_review_family_compatible`. The waiver would need a new explicit, bound input; no such input is present in the read files.

## 4. Open points and unknowns

- `repair_policy.formal_reviewer_order()` is used by `_select_reviewer`, but `repair_policy.py` is not in the read set, so the actual order and whether it omits a family are `UNKNOWN`.
- Live `worker-dispatch.json` state for each Reviewer is `UNKNOWN` in the read files, so which Reviewer routes a given user currently has authorized is `UNKNOWN`.
- A doctor command or status surface, and any existing manual-acceptance mechanism, are `UNKNOWN` in the read files.
- Adapter-level account, credential and model-family behaviour in `developer_routes/base.py`, `agy.py`, `claude.py`, `opencode_direct_developer.py` and `review_dispatch.py` beyond the functions read here is `UNKNOWN`.
- Whether a human attestation or a waiver can be bound to an exact HEAD without changing the completion evidence schema is `UNKNOWN`.
