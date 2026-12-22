# A13.4 Packaging Resources Design

Status: proposed design note for the A13.4 packaging resources. Docs only. Parts of this note are implemented on main; see the final section, State on main, 2026-12-23. No wheel, npm package, install, scan, or publication was run.
Source inspection basis: Task source SHA `a2b8b865cca408dbb8285713ff686acf6cdb8724`; tracking #2793.
Scope: the data files and script files that llmtool reads from the source tree today, and the proposed portable rules for reading them from an installed wheel or npm artifact. Code references name file and function only, without line anchors. This note sets no byte limit.
Related: [A13.1 platform assumptions](a13-platform-assumptions.md), [A13.1 registration and packaging crosswalk](a13-osr-registration-packaging-crosswalk.md), [A13.1 privacy and distribution crosswalk](a13-osr-privacy-packaging-crosswalk.md), and the [llmtool ROADMAP](../../tools/llmtool/ROADMAP.md) A13.4 row. Those notes and the ROADMAP are linked, not restated here.

## 1. Problem

The Python core is kept for the npm distribution, so the installed product still runs the same modules. Several modules locate data or helper scripts relative to the source checkout:

- `worker_dispatch.py` reads the Owner worker dispatch policy from `worker-dispatch.json`.
- `developer_routes/__init__.py` reads the route and roles configuration from `developer-routes.json`.
- `review_dispatch.py` launches two helper scripts from `scripts/`.
- `high_debug.py` launches one helper script from `scripts/`.
- `source_freshness.py` treats a Git checkout and a Git fetch as its evidence source.

A source checkout can satisfy those lookups. A wheel or npm-installed tree generally cannot unless the files are declared as package data, data files, or generated per-user configuration. The A13.4 outcome needs the same validation and fail-closed behaviour without an original repository, an Owner-specific path, or a source checkout.

## 2. Resource inventory

“Included today” means only what the current `pyproject.toml` build configuration declares; it is not a claim that a wheel was built or inspected.

| Resource | Read by (file · function) | Current lookup | Included today | Proposed portable rule | Status |
| --- | --- | --- | --- | --- | --- |
| Worker dispatch policy data file `worker-dispatch.json` | `worker_dispatch.py` · `_policy_path()`, `_policy_candidates()`, `_read_policy_file()`, `_parse_policy()`, `evaluate()` | Source or package sibling, else `sysconfig` data path | Declared under `[tool.setuptools.data-files]` | Ship a read-only default or template with the artifact; read a per-user policy with a documented precedence; keep strict parsing and conflict refusal | Proposed |
| Developer routes data file `developer-routes.json` | `developer_routes/__init__.py` · `load_route_config()`, `role_timeout()`, `remote_test_timeout()` | `Path(__file__).resolve().parents[2] / 'developer-routes.json'` | Not declared | Declare an installed location and resolve it without assuming a source layout; keep the same strict schema and refusal codes | Proposed |
| D6 worktree lifecycle script | `review_dispatch.py` · `_create_d6()`, `_bind_d6()`; `high_debug.py` · `_create_d6()` | `Path(__file__).resolve().parents[1] / 'scripts' / 'd6_worktree_lifecycle.py'` | Not declared; outside the `llmtool*` package tree | Ship it as package data or replace the lookup with an installed entry point; keep the existing bounded timeouts and fixed refusal names | Proposed |
| Claude background dispatch script | `review_dispatch.py` · `_dispatch()` | `Path(__file__).resolve().parents[1] / 'scripts' / 'claude_bg_dispatch.py'` | Not declared; outside the `llmtool*` package tree | Ship it as package data or replace the lookup with an installed entry point; keep the receipt parsing and refusal rules | Proposed |
| Source freshness checkout evidence | `source_freshness.py` · `code_tree()`, `source_freshness()`, `require_fresh_source()` | Git commands in the checkout containing `llmtool.__file__` | Not a packaged file | Add an explicit installed-artifact mode that does not require Git, without weakening the source-checkout check | Proposed |
| Approved install pin | `source_freshness.py` · `pin_path()`, `read_pin()` | Per-user state under `~/.local/state/llmtool/approved-install.json` | Per-user state, not a package resource | Keep it per-user; define whether it applies in installed-artifact mode | Open |

`source_freshness.py` does not look up a helper script. It locates the checkout from `llmtool.__file__` and runs Git directly. Its packaging issue is therefore the missing Git checkout, treated in section 7, not a missing script file.

## 3. Worker dispatch policy data file

`worker_dispatch.py` currently chooses one policy file per detected layout:

- `_policy_path()` looks for the source sibling `worker-dispatch.json`, then the package sibling, then `Path(sysconfig.get_path('data')) / 'llmtool' / 'worker-dispatch.json'`.
- `evaluate()` rereads the file on every call and never caches a decision.
- When the chosen path is the default path, `evaluate()` compares every other candidate and returns `WORKER_POLICY_AMBIGUOUS` if two existing copies differ.
- `_read_policy_file()` refuses a symlink, a non-regular file, multiple hard links, an oversize file, and a file that changes during the read.
- `_parse_policy()` requires the exact worker key set, one dispatch state per key, a decision date, a reason, evidence bound to the trusted repository configuration, optional owner assignments, and the special `gw-agent` rules.

The `pyproject.toml` data-file declaration matches the `sysconfig` candidate, so an isolated wheel install can use the installed copy. Editable and source executions can also see the source copy, and the ambiguity check keeps conflicting copies from silently winning.

Proposed behaviour:

- Treat the shipped `worker-dispatch.json` as a read-only default or template, not as an Owner’s live policy.
- Add a documented per-user policy location with precedence over the shipped default, while preserving the ambiguity refusal when two active copies disagree.
- Keep `_read_policy_file()` and `_parse_policy()` unchanged in strictness. Packaging must not relax the symlink, hard-link, size, shape, evidence, or assignment checks.
- Keep the current source-checkout lookup for self-development, so the existing gate is not weakened.

Open questions:

- Open: should the per-user policy be the first candidate, or should an explicit environment or project setting select it?
- Open: should the shipped default be a complete all-paused policy or a template that onboarding must materialize first?

## 4. Developer routes data file

`developer_routes/__init__.py` · `load_route_config()` resolves the default path as `Path(__file__).resolve().parents[2] / 'developer-routes.json'`. In the source layout that is `tools/llmtool/developer-routes.json`. In an installed wheel that expression points at the install parent directory, not at a file the current `pyproject.toml` declares.

The same configuration is read by `role_timeout()` and `remote_test_timeout()`, and it supplies the route entries, the roles registry, and the remote-test timeout. `load_route_config()` validates the schema, route keys, timeouts, model formats, role families, and budgets, and it raises `ROUTE_CONFIG_INVALID` or `ROUTE_CONFIG_UNAVAILABLE` rather than falling back.

Proposed behaviour:

- Declare the developer routes data file in the build configuration, or generate it per user during onboarding, and resolve it from a documented installed location.
- Do not embed an Owner-specific account path, model, or repository value in the distributed artifact.
- Keep the strict schema and the existing refusal codes. A missing installed file must still fail closed through `ROUTE_CONFIG_UNAVAILABLE` or `ROUTE_CONFIG_INVALID`; packaging must not introduce a silent default.

Open question:

- Open: is `developer-routes.json` a shipped default that the user overrides, or always a per-user generated file? The answer affects both precedence and upgrade behaviour.

## 5. Script lookups in review dispatch and High Debug

`review_dispatch.py` and `high_debug.py` locate helper scripts relative to their module file:

- `review_dispatch.py` · `_create_d6()` and `_bind_d6()` use `Path(__file__).resolve().parents[1] / 'scripts' / 'd6_worktree_lifecycle.py'`.
- `review_dispatch.py` · `_dispatch()` uses `Path(__file__).resolve().parents[1] / 'scripts' / 'claude_bg_dispatch.py'`.
- `high_debug.py` · `_create_d6()` uses the module-level `_LIFECYCLE` path to the same `d6_worktree_lifecycle.py`.

The current build configuration includes only `llmtool*` packages and the `worker-dispatch.json` data file, so the sibling `scripts/` directory is not part of the installed package. A wheel or npm artifact that omits it would fail the Reviewer D6 create, the Reviewer session bind, the Claude Reviewer dispatch, or the Debug D6 create, depending on the path.

Proposed behaviour:

- Include the helper scripts in the installed artifact as package data, or replace the file-path lookup with an installed entry point that has the same arguments and receipt contract.
- Keep the existing invocation rules: explicit interpreter, bounded timeout, no inherited stdin, output reduced to fixed refusal names, and no raw script output persisted.
- Keep the source-tree lookup for self-development if it remains, but make the installed lookup independent of the source layout.
- Do not make the scripts optional or make a missing script look like a provider failure. A missing installed helper should refuse with the existing D6 or dispatch failure code.

Open question:

- Open: are package-data scripts acceptable for the npm artifact, or should the launcher expose entry points that the Python modules call directly? The choice affects upgrades and path validation.

## 6. Per-user all-paused policy template

Proposed, not implemented: onboarding should start from an all-paused worker dispatch policy so that a new installation cannot dispatch any worker before the user records an explicit decision.

The template should:

- name every worker key in `WORKERS | DEBUG_WORKERS` from `worker_dispatch.py`, including the Developer, Reviewer, and Debug routes;
- set every entry to `PAUSED`;
- carry no real task identifiers, no Owner-specific GitHub account, and no copied Owner assignment references;
- be materialized per user during onboarding and then editable by that user;
- preserve `_parse_policy()` as the authority. Packaging must not add a less strict parser for the template.

A design constraint follows from `_parse_policy()`: an entry needs `decided_by`, `decided_at`, `reason`, and an `evidence` reference bound to the trusted repository configuration, and `gw-agent` has additional exact paused or Owner-authorized evidence rules. A generic template cannot satisfy those rules before the user’s repository configuration exists. The proposed onboarding order is therefore:

1. Configure the user’s repository identity and trusted references.
2. Generate or materialize the all-paused policy with valid local provenance.
3. Require the user to change selected entries to `ALLOWED` or `OWNER_ASSIGNMENT_ONLY` explicitly.

Open questions:

- Open: should the template be a static file with placeholders, or generated from `repository_config()` during onboarding?
- Open: what evidence reference should a new independent user record for their own paused decisions, and does the current evidence pattern support it without an Owner-specific issue?
- Open: should `worker_dispatch.py` gain a per-user candidate in `_policy_path()`, or should the installer write the materialized policy to the existing installed-data location? The latter is not per-user and is not proposed as the final answer.

## 7. Source freshness without a Git checkout

`source_freshness.py` currently assumes a checkout:

- `code_tree()` runs `git ls-tree HEAD tools/llmtool/` from the repository inferred from `llmtool.__file__`.
- `source_freshness()` runs `git rev-parse --show-toplevel`, optionally `git fetch`, `git status --porcelain`, `git rev-parse --verify HEAD`, and `git merge-base --is-ancestor`.
- `pin_path()` and `read_pin()` read the optional per-user approved-install pin.
- `require_fresh_source()` refuses with `LLMTOOL_SOURCE_STALE`, `LLMTOOL_SOURCE_UNAPPROVED`, `LLMTOOL_SOURCE_DIRTY`, or `LLMTOOL_SOURCE_UNKNOWN`, unless the explicit stale-source override is set.

An installed npm artifact is not expected to contain a Git checkout or a remote named `origin`. Without a new mode, `source_freshness()` would return `UNKNOWN` and `require_fresh_source()` would refuse, which is fail-closed but not a usable installed product.

Proposed behaviour:

- Add an explicit installed-artifact mode, selected by the installation metadata rather than by the absence of `.git` alone, so a source checkout with a broken `.git` still fails as today.
- In that mode, verify the artifact’s own identity and integrity, for example the installed package version plus a recorded artifact digest or provenance record.
- Keep the existing Git-based source-checkout checks unchanged. Do not treat “no checkout” as “fresh”.
- Preserve a distinguishable failure when the artifact identity is missing, unreadable, or does not match the recorded installation. Do not collapse that failure into a generic success.
- Keep the per-user pin optional in source mode. Decide separately whether an installed-artifact mode uses the pin, the artifact record, or both.

Open questions:

- Open: what status vocabulary should installed-artifact mode use? Reusing `STALE` for a version mismatch may be misleading; `UNAPPROVED` may fit better, but this is not decided.
- Open: should `code_tree()` remain Git-only and return `None` in installed mode, or should it return an artifact-tree digest over the installed package files?
- Open: which npm integrity or provenance field is authoritative, and does it need a new per-user record before any provider call?
- Open: is the explicit stale-source override retained for installed mode, and under what name?

## 8. Acceptance boundaries and non-claims

- Public npm publication is not authorized by this note. Publishing, dist-tags, package-name availability, provenance upload, and any release approval need explicit Owner authorization; package-name availability must be verified separately.
- This note proposes behaviour only. No module was changed, no resource was moved, no build configuration was edited, and no wheel or npm artifact was produced or inspected.
- The strict production checks described above remain required. Nothing here disables, bypasses, or weakens a source freshness, dispatch policy, route configuration, D6, or Review refusal.
- Existing A13.1 project registration, trust, and authorization notes remain the authority for project identity and scope. This note only covers which packaged resources those flows read and how they find them.
- Resource size limits already enforced by the code are unchanged. This note deliberately sets no overall byte limit.

## 9. Gates

- Exact-head documentation check.
- Formal review by a Reviewer of another model family.

## 10. State on main, 2026-12-23

Read on main 3ed4b6fb. These points come from reading the code and one packed tree, not from a run on a clean machine. Where this section differs from the text above, it applies.

1. Dispatch policy: `worker_dispatch.py` looks first for the user's own file and then for the other places; `policy_template.py` builds a policy with every Worker paused, and setup writes it when the user has none; the npm package does not hold the policy file of this repository.
2. Developer routes: `load_route_config` uses the user's own file when no path is given; the npm package holds no routes file, and without a file `llmtool roles` shows a refusal for the roles that need one.
3. Helper scripts: `build_tree.py` packs `d6_worktree_lifecycle.py` and `claude_bg_dispatch.py`, and `resource_locator.py` finds them in the source layout first and in the package second.
4. Freshness: an installed copy is recognised by its install metadata in `install_mode.py`, its files are checked against the manifest, and writing commands in a damaged copy are refused through `installed_write_gate.py`; a source checkout keeps its Git checks.
5. Not solved: the role cards that a Developer, a Reviewer or Debug gets are not in the package and are read from llmtool's own checkout, and some steps need llmtool's own trust file, which only a checkout has; this is in work under issue 2793.
