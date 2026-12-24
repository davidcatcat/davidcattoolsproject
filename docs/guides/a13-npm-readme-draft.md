> **Frame — not part of the README text.** This is a draft. Nothing is
> published and there is no published npm package. In the release step the text
> below the line is copied into the package as `README.md`; this frame is not
> copied.

---

# llmtool

llmtool is a command-line tool that helps you run software Tasks with AI
programs on your own machine. Every AI Worker starts paused until you allow it,
and external writes such as pushing a branch need your separate consent. For a
registered project it runs your configured checks, keeps Task records, and can
open a pull request on your GitHub repository. The package name is
`<PACKAGE_NAME>` and the version is a placeholder until the release decision;
nothing is published, so the install command cannot be used literally yet.

## What you need

- Python 3.9 or newer on `PATH` (`python3` or `python`), or `LLMTOOL_PYTHON`
  set to its absolute path.
- Node.js 20 or newer and npm (the package file requires Node `>=20`; npm
  version is `UNKNOWN` in the read files). npm is the only install step.
- Design targets: macOS (Intel and ARM) and Linux x86_64 and ARM64; Windows is
  not in version 1. Real runs cover Linux ARM64 and macOS on Intel.
- At least one of `claude`, `codex`, `agy`, `opencode` on `PATH`; without one,
  `setup` cannot apply and `doctor` reports required `agent_clis` failed.
- For registration: a GitHub identity and a repository you may register.

## Install and first look

```sh
python3 --version
npm install --global --prefix <home>/<prefix> '<PACKAGE_NAME>'
export PATH="<home>/<prefix>/bin:$PATH"
llmtool doctor
llmtool setup
```

Replace `<PACKAGE_NAME>` with the published name and `<home>/<prefix>` with a
folder in your home; no administrator rights are needed. If Python is not on
`PATH`, run `export LLMTOOL_PYTHON=/absolute/path/to/python3` first.

`llmtool doctor` changes nothing; it runs offline checks and prints `overall`
as `ready` or `not-ready`, which proves neither sign-in nor that a model
answers.

`llmtool setup` is guided, needs a terminal, shows its plan, and writes only on
`yes`; non-interactive, use `llmtool setup --plan --user-config <file>` then
`llmtool setup --apply --plan-digest <digest> --user-config <file>`.

An AI session can also act as the PM for your registered project so that you
only talk in chat: see [AI as PM for your project](./ai-pm-for-your-project.md)
(an installed copy prints it with `llmtool guide ai-pm-for-your-project`). No
run by chat alone is recorded yet.

## Workers start paused, and sign-in stays yours

Every AI Worker of a new user starts `PAUSED` in `worker-dispatch.json`; naming
a route or role starts no AI and allows no Worker. You allow each one by an
explicit policy change.

llmtool uses the sign-in each AI program already has: you sign in yourself on
each machine, and llmtool never asks for, copies, or moves it. A setting may
name the sign-in folder, never its content (never a password, token, or key);
never put credentials in `developer-routes.json` or `config.yaml`. `doctor`
does not check local AI sign-ins. See [AI program sign-in](./ai-program-sign-in.md).

Claude as Developer needs its own private account folder, named in
`config.yaml`, and one sign-in by you for that folder. `setup` can write the
name of the folder, but makes no folder and signs in nowhere. On your own
machine Claude as Developer runs on macOS only, where llmtool has its write
protection for it; on Linux the start is refused with
`BLOCKED_WRITE_ISOLATION`. The [AI program sign-in](./ai-program-sign-in.md)
page has the steps.

## What data goes to AI programs you allow

As far as the read files show, text or files given to a command that calls a
provider, and Task material and prompts sent when you let an AI Worker run, go
to the configured AI program or provider. A project declares `data_class`
(`PUBLIC`, `INTERNAL`, `RESTRICTED`, `LOCAL_ONLY`) and `allowed_providers`
(`claude`, `codex`, `opencode`, `agy`, `gw-agent`). `gw-agent` has
`allowed_data_classes` (example: `SYNTHETIC`; optional `data_class_map` keys
`SYNTHETIC`, `PUBLIC_REPO`); the home LLM is not offered to others in version
1 and stays paused. Other data each program receives is `UNKNOWN` in the read
files.

## What llmtool does not promise

- Its checks are no security boundary against a program of the same user.
- Ready `doctor` is not proof of sign-in or model answers; `validate context`
  checks structural support, not factual truth.
- Registration, a trust file, or a `permissions` flag never authorizes an
  external write; consent is per project and operation and lapses when project
  settings change.
- A project with `"checks": []` may publish a pull request without a check and
  is never auto-merged; no checks does not mean it passed.
- Version 1 has no remote Developer host for a user's project; no native
  Windows, no bundled Python, no installer, nothing published.
- What an interrupted npm install or update leaves, and whether npm uninstall
  clears its cache, are `UNKNOWN` in the read files.

## Where its files lie

- Package tree and link: on POSIX the package is in
  `<home>/<prefix>/lib/node_modules/` and the command link is
  `<home>/<prefix>/bin/llmtool`. It holds the launcher, the Python core,
  TreeGuard, vendored PyYAML at `python/_vendor/yaml/`, the artifact manifest,
  and install metadata.
- Per-user configuration: `<home>/.config/llmtool`, or
  `$XDG_CONFIG_HOME/llmtool` when absolute, holding files such as
  `developer-routes.json`, `worker-dispatch.json`, `config.yaml` (optional;
  `setup` can create it when it is absent and never changes one that is
  there), `owner-anchors.json`, `registry.json`, and `lifecycle-backups`;
  `llmtool uninstall-report` lists project, consent, acceptance, and Task data
  folders.
- Task and runtime state: `<home>/.local/state/llmtool` (chat history:
  `<home>/.local/state/llmtool/chat/history.json`).

## Taking it away

Run `llmtool uninstall-report` first for a read-only record of what stays (do
not share private home paths), then:

```sh
npm uninstall '<PACKAGE_NAME>'
```

`npm uninstall` removes only the package tree and its command link; the
current package has no lifecycle scripts. Every per-user configuration and
state file stays, including `<home>/.config/llmtool`, project settings, Task
records, and backups. The read files show no purge command, so removing those
files is manual; reinstalling keeps them. npm's cache may retain package
content; whether uninstall clears it is `UNKNOWN`.

## Licence

llmtool is licensed under MIT (the chosen licence). The licence text and the
package `license` field are added in the release step, so the checked-in
package file has none yet. The vendored PyYAML licence is at
`python/_vendor/yaml/LICENSE`.

## What no real run has shown yet

The [capability matrix](../design/a13-7-capability-matrix.md) records real
runs, on Linux ARM64: install from a locally packed file for one user,
guided and non-interactive `setup`, `doctor`, and `llmtool uninstall-report`
(run 5). Run 6 (a reused Linux ARM64 host) covered install and setup without
`doctor` and skipped GitHub sign-in steps. Run R1 (2026-12-23, macOS on Intel)
covered a package packed locally, `setup`, registration of a project, Claude as
Developer on the same machine, a check on the same machine, a project without
checks, a change of the project's settings, and a merge by llmtool. Run R2
(2026-12-24, macOS on Intel, not a clean run) covered OpenCode alongside Claude
as Developer, Codex and Claude as formal Reviewer, several AIs, a private
repository, a GitHub check by a `push` run, two projects at once, a
cross-project refusal, and taking a project off the list with and without
unfinished Tasks.

**Not verified:** Linux x86_64; macOS on ARM; Windows (not in version 1);
public npm registry install; update, interrupted update, or going back; `npm
uninstall`; AGY, Codex, or home LLM as Developer; AGY as Reviewer; a remote
Developer host for a user's project (not in version 1); remote tests; a run by
chat alone.

**Tested only** (automatic tests, no real run): setup rerun of the guided form
or setup interruption; one AI only (in part). See the
[clean-machine check](./a13-4-clean-machine-check.md); the
[release build procedure](./a13-release-build-draft.md) has not been run
either.
