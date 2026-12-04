# A13.0 ProjectContext Consumer Handoff

Single public note. Records the explicit deferral of unwired
ProjectContext consumers that the A13.0 exit checklist requires,
placed outside the wiring subset. Not a
design note, not a rollout runbook. No new policy, no new consumer
interface, no implementation.

- Pinned to the spec base of this Task:
  `bc9dc7b42931b04642a03bcc785843c1810ccb57`, the base the change was
  created from and the review base.
- Authority: issue #2793, comment 7210501920; Roadmap A13.0 exit.
- Linked exit evidence:
  [a13-exit-evidence.md](./a13-exit-evidence.md) — the A13.0 exit
  evidence matrix, present at the spec base. Its "Real profile wiring
  and non-default regression" row lists "explicit deferral of unwired
  ProjectContext consumers" as still outstanding and states that it is
  placed outside the wiring subset in the linked note; the matrix does
  not name or link this file. The matrix's own "Pinned main"
  `4ffd749a95b313591c383b13e1148d80c9704cca` is cited here solely as
  the source snapshot that matrix's supplied facts were verified
  against; it is not this Task's spec base.

## Facts at the pin (supplied, recorded as supplied)

Facts are tied to the spec base
`bc9dc7b42931b04642a03bcc785843c1810ccb57`.

- The pure ProjectContext value exists in
  `tools/llmtool/llmtool/project_context.py`: `ProjectContext`
  (validated, immutable; every rejection is the fixed code
  `PROJECT_CONTEXT_INVALID` with no input value) and the
  `from_trust` factory (`ProjectContext.from_trust`, with the
  module-level alias `from_trust`). Validation never reads files,
  uses the network or starts processes.
- The Python source search at the spec base found no production
  consumer outside the defining module: no production import or call
  site of `ProjectContext` or `from_trust` was found outside
  `tools/llmtool/llmtool/project_context.py`. That statement is
  limited to production code. Test files reference the value and the
  factory (for example, `tools/llmtool/tests/test_project_context.py`
  and `tools/llmtool/tests/test_a13_contracts.py`), and tests are not
  production consumers.

## Pending phase handoffs

The following are the supplied, existing phase handoffs, recorded as
pending. Nothing here builds, wires, validates or claims that any
consumer exists, runs or has been verified in an external repository
or at runtime.

| Phase | Pending handoff |
|---|---|
| A13.1 | Project registration and trust selection. |
| A13.2 | Task and worktree, plus GitHub and test or CI consumers. |
| A13.3 | Project isolation. |

No new policy, no new consumer interface: the interface handed off is
the existing `ProjectContext` value and `from_trust` factory in
`tools/llmtool/llmtool/project_context.py`, unchanged.

## Follow-up (2026-12-04), pinned to main 8077b12f3e250c0b4aa81562d807ef21da2bf764

This dated follow-up records the present state of main at the pin named
above. The "Facts at the pin" section above is left untouched: its facts
are supplied facts tied to the spec base
`bc9dc7b42931b04642a03bcc785843c1810ccb57`, and that base predates the
state recorded here. Nothing in this entry changes the deferral recorded
in this note, and nothing here wires, runs or verifies any consumer.

### The three read modules under `tools/llmtool/llmtool`

Each of the three read modules below imports from
`tools/llmtool/llmtool/project_context.py`. What each imports and uses it
for is described here from its source at the pin:

- [d6_origin_binding.py](../../tools/llmtool/llmtool/d6_origin_binding.py)
  imports `ProjectContext`. It uses the import in
  `verify_origin_binding` as a runtime type check on the selected project:
  a missing selection, or a selection that is not a `ProjectContext`, is
  refused with `D6OriginBindingError` carrying
  `D6_ORIGIN_BINDING_INVALID`. When the selection passes the check, the
  selected context's `allowed_origins` is what the Git-reported fetch and
  push URLs are checked against via `verify_origin_urls`.
- [project_bootstrap_gate.py](../../tools/llmtool/llmtool/project_bootstrap_gate.py)
  imports `ProjectContext` (relatively, as `.project_context`). It uses
  the import to type the `project_context` parameter of
  `project_bootstrap_allowed` and to branch on it in the fail-closed gate
  decision: any selected `ProjectContext` is refused with
  `ENV_BOOTSTRAP_EXTERNAL_UNSUPPORTED`, with or without the legacy flag,
  and a selection that is neither `ProjectContext` nor `None` is refused
  with `D6_PROJECT_CONTEXT_INVALID`. Until the legacy project identity
  question is decided, the gate refuses every `ProjectContext`.
- [project_context_adapter.py](../../tools/llmtool/llmtool/project_context_adapter.py)
  imports `PROJECT_CONTEXT_INVALID`, `ProjectContext` and
  `ProjectContextError`. It uses the import to construct:
  `project_context_from_trust_document` copies the trust fields
  (`canonical_root`, `workspace_root`, `tasks_root`, `repository`) from a
  shape-valid project trust document into a fresh mapping and passes them,
  with the document's `project_id`, to `ProjectContext.from_trust` for the
  real validation; a missing field or any refusal by the construction
  surfaces as `ProjectContextError` with the fixed code
  `PROJECT_CONTEXT_INVALID`.

### Source search at the pin (supplied by the Advisor, recorded as supplied)

A source search of main at `8077b12f3e250c0b4aa81562d807ef21da2bf764`
found five production importers of
`tools/llmtool/llmtool/project_context.py`: the three read modules named
above, plus `tools/llmtool/llmtool/d6_tooling_override.py` and
`tools/llmtool/llmtool/d6_project_context.py`. The last two are described
below from their source at the pin. No module under
`tools/llmtool/llmtool`, `tools/llmtool/scripts` or `scripts` imports any
of the five.

### The two other importers under `tools/llmtool/llmtool`

Each of the two importers named in the source search above is described
here from its source at the pin — what it imports from
`tools/llmtool/llmtool/project_context.py` and what it uses it for:

- [d6_tooling_override.py](../../tools/llmtool/llmtool/d6_tooling_override.py)
  imports `ProjectContext` (relatively, as `.project_context`). It uses
  the import to type the `project_context` parameter of
  `d6_tooling_override_allowed` and to branch on it in the fail-closed
  gate decision: a selection that is not `None` but is not a
  `ProjectContext` is refused with `D6ToolingOverrideError` carrying
  `D6_PROJECT_CONTEXT_INVALID`; a selected `ProjectContext` is refused
  with `D6ToolingOverrideError` carrying `ENV_BOOTSTRAP_SOURCE_UNTRUSTED`
  when either `approved_tooling_override` or `task_object_store_script`
  is not boolean `False`, and allowed only when both are `False`; and a
  `None` selection is refused with `D6_PROJECT_CONTEXT_INVALID` unless
  `legacy_entry` is `True`, in which case both flags must be booleans or
  the refusal is `ENV_BOOTSTRAP_SOURCE_UNTRUSTED`.
- [d6_project_context.py](../../tools/llmtool/llmtool/d6_project_context.py)
  imports `ProjectContext` (absolutely, as `llmtool.project_context`). It
  uses the import in `require_d6_project_context` to type-check the
  `projects` argument, which must be a non-empty `Mapping` of non-empty
  string keys to `ProjectContext` instances whose `project_id` equals
  their key. It also uses the selected project's `canonical_root` and
  `workspace_root`: the `path` argument must be a resolved, normalized
  absolute path inside or equal to one of the two, and must not be
  inside or equal to the `canonical_root`, `workspace_root` or
  `tasks_root` of any other project in the mapping. Every refusal raises
  `D6ProjectContextError` with `D6_PROJECT_CONTEXT_INVALID` and no
  offending value.

### Consequence

Importers now exist, but nothing calls them yet: because no module under
`tools/llmtool/llmtool`, `tools/llmtool/scripts` or `scripts` imports any
of the five importers, there is still no wired ProjectContext consumer in
production code. The deferral of wired consumers recorded in the linked
exit evidence and in the phase handoffs above therefore stays open. This
entry claims no wiring, no test run and no runtime result.

## Gates

- Exact-head hosted docs check: this file is verified against the exact
  result HEAD it accompanies; the supplied facts are tied to the spec
  base `bc9dc7b42931b04642a03bcc785843c1810ccb57`, and
  `4ffd749a95b313591c383b13e1148d80c9704cca` is cited solely as the
  matrix's declared source snapshot.
- Formal review by codex-reviewer.

Docs only: no code, CI, Task-state or external repository mutations.
No runtime claim is made for unstated checks.
