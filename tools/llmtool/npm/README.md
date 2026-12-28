# llmtool

llmtool is a command-line tool that helps you run software Tasks with AI
programs on your own machine. You talk in chat to an AI session that acts as the
project manager (PM) for your registered project; llmtool records the Task,
starts a Developer AI on your machine when you allow it, runs your project's
configured checks, keeps Task records, and can open a pull request on your
GitHub repository. The source lives at https://github.com/davidcatcat/llmtool.
The npm package is `@davidcatcat/llmtool`, and its first version is 0.1.0.

Every AI Worker starts paused until you allow it, and external writes such as
pushing a branch need your separate consent.

## What is new in 0.1.1

- **One automatic repair after a failed local check.** When a declared local
  check of your project fails at the first publish, nothing is pushed yet: the
  same Developer gets the failed check back once, and the checks run again on
  the repaired commit. The end of the check's output is kept privately on your
  machine, shown to you, and sent to the AI provider of that Developer. Output
  that looks sensitive is held back, but this screening does not find
  everything, so a check should print nothing private.
- **GitHub checks.** The newest `push` run decides, also when a `pull_request`
  run of the same name is newer; one workflow file can hold more than two
  checks; and a check name may have any printable character.
- **Remote checks.** An answer of a remote host is read only up to its size
  limit, and the connection ends when it is longer.
- **Clearer states.** The Task list of the chat screen shows a merged Task as
  done, and when the PM session is not found, llmtool says why that usually
  happens and what to do. When Claude's limit message names a clock time and a
  time zone, the Reviewer is held until that time.
- **The board starts at once** on machines where the lookup of their own host
  name is slow.

In 0.1.1 a local check runs with the full rights of your user account, on code
that an AI has just written. From the version after 0.1.1, local checks run
contained: your home folder is closed to them, apart from tool folders that you
name, while internet stays open unless you switch it off for a check, and some
servers on your own machine can still be reached. On Linux this needs
Bubblewrap (`bwrap`), which you install; a check that cannot be contained does
not run. The section "What local and remote checks run with" of
`llmtool guide install-guide` says what is closed, what stays open, and what
you can do about it.

## What you need

- Python 3.9 or newer on `PATH` (`python3` or `python`), or `LLMTOOL_PYTHON`
  set to its absolute path.
- Node.js 20 or newer and npm (the package requires Node `>=20`); npm is the
  only install step.
- `git` and the GitHub CLI `gh`.
- A target system: macOS (Intel or ARM) or Linux x86_64 or ARM64. Native
  Windows is not part of version 1.
- At least one of `claude`, `codex`, `agy`, `opencode` on `PATH`; without one,
  `setup` cannot apply and `doctor` reports the required `agent_clis` check as
  failed. The default review needs a second AI family, another one than the
  Developer's, for example `claude` and `codex`; with one AI only, turn on the
  single AI mode or set the formal review to not required, as
  `llmtool guide a13-first-project-task` shows.
- Two different GitHub accounts: one of your own and one for the AI. The file
  `owner-anchors.json` names both. With the same login for both, or with a file
  that is not right, `llmtool doctor --json` reports the part `github_identity`
  as failed; while the file or the AI account's sign-in folder is still missing,
  it reports that part as skipped.
- A GitHub repository you may register. The GitHub account of the AI needs write
  access to it, as an invited collaborator who has accepted the invitation.

The guides are in English. The chat screen and some short status texts are
partly in Traditional Chinese, and this version has no language setting.

## Install and first look

```sh
python3 --version
npm install --global --prefix <home>/<prefix> '@davidcatcat/llmtool'
export PATH="<home>/<prefix>/bin:$PATH"
llmtool doctor
llmtool setup
```

When npm answers that it does not find the package, check the name, which
begins with `@davidcatcat/`, and that npm uses the public registry
(`npm config get registry`).

Replace `<home>/<prefix>` with a folder in your home; no administrator rights
are needed. If Python is not on `PATH`, run
`export LLMTOOL_PYTHON=/absolute/path/to/python3` first.

`llmtool doctor` changes nothing; it runs offline checks and prints `overall`
as `ready` or `not-ready`, which proves neither sign-in nor that a model
answers. `overall` can stay `not-ready` on a good setup, because it comes from an
older provider setting; `llmtool doctor --json` shows each part, and no required
part may be failed there.

`llmtool setup` is guided, needs a terminal, shows its plan, and writes only on
`yes`; non-interactive, use `llmtool setup --plan --user-config <file>` then
`llmtool setup --apply --plan-digest <digest> --user-config <file>`. The full
install, registration, and setup steps are in the guide printed by
`llmtool guide install-guide`.

## Begin by talking to an AI that acts as the PM

After installation and setup, register your project, sign in to the AI program
and to GitHub, grant external-write consent for the project, and open an Issue
in the project's GitHub repository. Setup, registration, and consent stay with
you at a terminal. Then start an AI session in the project's checkout and ask
it to act as the PM for your project; you only talk in chat while it turns your
wish into a Task, runs the steps, and brings the change to a merged pull
request.

The PM guide is `llmtool guide ai-pm-for-your-project`; the full command
sequence is in `llmtool guide a13-first-project-task`, refusal codes are in
`llmtool guide a13-project-refusals`, and GitHub checks are explained in
`llmtool guide a13-github-checks`. Run `llmtool guide` to list the pages.
`llmtool board` shows your Tasks on a read-only page in the browser on your own
machine.

## Where to report a problem

Report a problem on the Issues page of the source repository,
https://github.com/davidcatcat/llmtool/issues. Give the refusal code and the command
that printed it, and leave out tokens, private paths and private data.

## Workers start paused, and sign-in stays yours

Every AI Worker of a new user starts `PAUSED` in `worker-dispatch.json`; naming
a route or role starts no AI and allows no Worker. You allow each one by an
explicit policy change.

llmtool uses the sign-in each AI program already has: you sign in yourself on
each machine, and llmtool never asks for, copies, or moves it. A setting may
name the sign-in folder, never its content (never a password, token, or key);
never put credentials in `developer-routes.json` or `config.yaml`. `doctor`
does not check local AI sign-ins. The sign-in steps for each program are in
`llmtool guide ai-program-sign-in`.

Claude as Developer needs its own private account folder, named in
`config.yaml`, and one sign-in by you for that folder. `setup` can write the
name of the folder, but makes no folder and signs in nowhere. On your own
machine Claude as Developer runs on macOS only, where llmtool has its write
protection for it; on Linux the start is refused with
`BLOCKED_WRITE_ISOLATION`. The `llmtool guide ai-program-sign-in` page has the
steps.

## What data goes to AI programs you allow

Text or files you give to a command that calls an AI provider, and Task
material and prompts sent when you allow an AI Worker to run, go to the
configured AI program or provider. A project declares `data_class` (`PUBLIC`,
`INTERNAL`, `RESTRICTED`, `LOCAL_ONLY`) and `allowed_providers` (`claude`,
`codex`, `opencode`, `agy`, `gw-agent`). `gw-agent` has
`allowed_data_classes` (example: `SYNTHETIC`; optional `data_class_map` keys
`SYNTHETIC`, `PUBLIC_REPO`); the home LLM is not offered to others in version
1 and stays paused. What else each AI program receives is not described here.

## What llmtool does not promise

- Its checks are no security boundary against a program of the same user.
- Ready `doctor` is not proof of sign-in or model answers;
  `llmtool validate context` checks structural support, not factual truth.
- Registration, a trust file, or a `permissions` flag never authorizes an
  external write; consent is per project and operation and lapses when project
  settings change.
- A project with `"checks": []` may publish a pull request without a check and
  is never merged automatically; no checks does not mean it passed.
- A new Developer cannot start at every time: when the one-minute load average
  of the machine is 50 or more, `llmtool task delegate` refuses with
  `DISPATCH_LOAD_HOLD` until the load is below 20, and this version has no
  setting for the two figures.
- Version 1 has no remote Developer host for a user's project, no native
  Windows, no bundled Python, and no installer.
- What an interrupted npm install or update leaves, and whether npm uninstall
  clears its cache, is not documented.

## Where its files lie

- Package tree and link: on POSIX the package is in
  `<home>/<prefix>/lib/node_modules/@davidcatcat/llmtool` and the command link
  is `<home>/<prefix>/bin/llmtool`. It holds the launcher, the Python core,
  TreeGuard, vendored PyYAML at `python/_vendor/yaml/`, the artifact manifest,
  install metadata, this README, and the licence text.
- Per-user configuration: `<home>/.config/llmtool`, or
  `$XDG_CONFIG_HOME/llmtool` when absolute, holding files such as
  `developer-routes.json`, `worker-dispatch.json`, `config.yaml` (optional;
  `setup` can create it when it is absent and never changes one that is
  there), `owner-anchors.json`, `registry.json`, and `lifecycle-backups`;
  `llmtool uninstall-report` lists project, consent, acceptance, and Task data
  folders. Optional settings files are described in
  `llmtool guide optional-user-settings`.
- Task and runtime state: `<home>/.local/state/llmtool` (chat history:
  `<home>/.local/state/llmtool/chat/history.json`).
- Diagnostics data (created by `llmtool setup` when absent):
  `<home>/Library/Application Support/llmtool` on macOS, and
  `<home>/.local/state/llmtool` (or `$XDG_STATE_HOME/llmtool` when absolute) on
  Linux (overridden by `$LLMTOOL_HOME` when set to a safe absolute path). Like
  the other per-user configuration and state folders, it stays after an
  `npm uninstall`.

## Updating and going back

To update, begin with a backup:

1. Run `llmtool lifecycle backup` and note the backup folder path it prints.
2. Install the wanted version with npm, using the same folder option as for
   install:

   ```sh
   npm install --global --prefix <home>/<prefix> '@davidcatcat/llmtool@<new-version>'
   ```

   npm changes only the package tree and its command link; it runs no package
   scripts and leaves per-user files untouched.
3. Run `llmtool doctor` and `llmtool lifecycle inventory` to check the state.

To go back to an earlier version, install the earlier version with npm using
the same folder option as for install, then check the backup with
`llmtool lifecycle check <backup_dir>` and restore it with
`llmtool lifecycle restore <backup_dir>`:

```sh
npm install --global --prefix <home>/<prefix> '@davidcatcat/llmtool@<earlier-version>'
```

The same folder as for install is needed: without `--global` and `--prefix`
npm works on another place and the installed package stays. Restore first backs
up the current per-user files and prints that backup folder's path; the current
list of projects is kept when it differs from the backup and names a project.

A backup holds per-user settings files, but not project settings, Task records,
a project's trust file, consent, acceptance, or other state files. If an
install or update is interrupted and the `llmtool` command is missing, run the
same install command again (`npm install --global --prefix <home>/<prefix>`
with the same prefix folder as before) to repair it. If the command can still
be started but the package is incomplete, the commands that write user files
refuse with an `LLMTOOL_ARTIFACT_*` code until the package is installed again
completely. In both cases, check the state afterwards with `llmtool doctor` and
`llmtool lifecycle inventory`. The same steps are in
`llmtool guide install-guide`.

## Taking it away

Run `llmtool uninstall-report` first for a read-only record of what stays (do
not share private home paths), then:

```sh
npm uninstall --global --prefix <home>/<prefix> '@davidcatcat/llmtool'
```

Use the same folder as for the install: without `--global` and `--prefix`, npm
works on another place and the installed package stays. `npm uninstall`
removes only the package tree and its command link; the current package has no
lifecycle scripts. Every per-user configuration and
state file stays, including `<home>/.config/llmtool`, project settings, Task
records, and backups. llmtool provides no purge command, so removing those
files is manual; reinstalling keeps them. npm's cache may retain package
content; whether uninstall clears it is not documented.

## Licence

llmtool is licensed under MIT; the licence text is in the file `LICENSE` at the
top of the package. The vendored PyYAML licence is at
`python/_vendor/yaml/LICENSE`.

## What real runs have shown

The linked records of these runs are in the development repository
`davidcatcat/davidcattoolsproject`.

Real runs to 2026-12-26 have shown:

- **Run 5 (2026-12-19, fresh Linux ARM64, Python 3.9):** install from a locally
  packed package for one user, guided and non-interactive `setup`, `doctor`,
  `llmtool roles`, and `llmtool uninstall-report`; no project was registered
  and no Issue was worked on. **Run 6, phase A (2026-12-22, reused Linux ARM64
  host):** install and both forms of setup on new empty homes, without
  `doctor`; steps needing GitHub sign-in were skipped.
- **Run R1 (2026-12-23, macOS 15.8 on Intel, clean separate account, locally
  packed package)**
  ([issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985)):
  install, setup, registration of a project, Claude as Developer on the same Mac (without a command tool, formal review set to not
  required), local checks, a project without checks, a change of project
  settings with consent given again, and a merge by llmtool. Limits: public
  practice repository; no formal review, GitHub check, private repository,
  remote host, or other AI as Developer.
- **Run R2 (2026-12-24, macOS on Intel, separate account, not a clean run: a
  review was restarted by hand and one project needed three Tasks)**
  ([issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649)):
  OpenCode alongside Claude as Developer, Codex and Claude as formal Reviewer,
  several AIs, a private repository, a GitHub check by a `push` run, two projects at
  once, a cross-project refusal, and taking a project off the list with and
  without unfinished Tasks. Limits: macOS on Intel only; no remote Developer
  host and no remote test host.
- **Run R3 (2026-12-24, macOS on Intel, separate account earlier runs had
  used, two locally packed packages `0.0.1` and `0.0.2`)**
  ([issue 2793, comment 8039142769](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8039142769)):
  one real Issue went to a merge by llmtool with Claude as Developer and Codex
  as formal Reviewer, and one declared remote check passed on an SSH host at
  exactly the merged head. Then a backup and the update, an incomplete package
  with its refusals, going back with a restore, and the uninstall with npm were
  done, and settings, consents, check records and one unfinished Task were
  unchanged at each of the four later points. Limits: four starts of the run
  script and not one uninterrupted run, not a clean account, one Mac on Intel,
  one remote host, one small check, and the incomplete package was made by
  renaming one file, not by an npm run that was really interrupted.
- **Chat-only run
  (https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8031729355):**
  the user only wrote in the chat; one Issue, one Task and one pull request to
  the merge, on one Mac, in Claude Code's auto permission mode, with no refusal
  or failed review. Limits: one Issue, one Task and one pull request to the
  merge, on one Mac.
- **Board (2026-12-25, macOS on Intel, separate account, package built from the
  public source)**
  ([issue 2793, comment 8070648459](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8070648459)):
  `llmtool board` showed the one finished Task in the browser on the same
  machine and ended with Ctrl+C. Limits: one Task, one Mac.
- **Public npm registry install (2026-12-25, Mac, empty home folder)**
  ([issue 2793, comment 8073462031](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8073462031)):
  the public version `0.1.0` was installed from the registry once;
  `llmtool --version` gave `0.1.0` and the guide list opened, and no Task was
  run with this installation.
- **Interrupted npm update (2026-12-25, macOS on Intel, empty home folders,
  `0.1.0`)**
  ([issue 2793, comment 8074714734](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8074714734)):
  `npm` was ended with a kill signal at eight different moments during an
  update of `0.1.0`, each in its own empty home folder. Four of the eight tries
  were really interrupted (two early and two while `npm` exchanged the folders),
  and `npm` had already finished in the other four. In the two ended early, the
  old package was untouched and worked; in the two ended during the exchange,
  the `llmtool` command was missing and the old package lay under a hidden name
  beside the new folder. Settings files were unchanged in all eight tries, and
  running the same install command again gave a complete package each time.
  Limits: the old and new versions were the same (`0.1.0`), one `npm` version
  was used, no Task was running, there was no loss of power, an interruption
  between two different versions stays open, and an interrupted uninstall was
  not tried.
- **One AI only (2026-12-26, macOS on Intel, separate account, the released
  package `0.1.0`)**
  ([issue 2793, comment 8089823171](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8089823171)):
  one Issue came to the merge with Claude as Developer and as formal Reviewer,
  in the single AI mode. Limits: a prepared script gave the llmtool commands,
  the Reviewer ran no tests, and there was no repair.

**Not shown by a real run yet:** an interrupted npm update between two
different versions; an interrupted uninstall; a Task with an installation from
the public npm registry;
Linux x86_64 and macOS on ARM;
AGY, Codex, or the home LLM as Developer; AGY as Reviewer; OpenCode or the home
LLM as Reviewer; a remote Developer host for a user's project (not in version
1); a loop from an Issue to a merge with Codex as the only AI. Windows, Android,
and iOS are not verified and are not part of version 1.

**Covered by automatic tests only, not by a real run:** setup interrupted and
run again, running the guided form of setup again to change settings, and the
single-AI mode in part.
