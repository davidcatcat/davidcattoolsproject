# Moving a machine to the paired settings files: procedure

## Before anything

- A machine is moved only on the Owner's word for that machine, each time. This page gives no permission.
- The old files are `claude-route.json`, `opencode-route.json`, `remote-test.json` and `selfdev-test-backend.json`. The new pair is `places.json` and `deployment.json`. All live in the user's llmtool settings folder.
- The converter is run as `python -m llmtool.settings_migration` with exactly one of `--dry-run`, `--write`, `--to-legacy` or `--check`.
- Choose a quiet moment with no Developer run, no test and no advance in flight, because every llmtool call reads the settings afresh.
- This page never says which settings a machine has. Nobody pastes settings values or the preview into an Issue or a pull request.
- The steps on this page were written from the code and have not been carried out on any machine yet; the first move is also the first trial of the procedure.

## Steps

1. Back up. Copy the four old files that exist to a folder outside the settings folder. The converter makes no backup, and after a hand edit this copy is the only way back.
2. Preview. `--dry-run` prints the pair it would write and writes nothing. The output holds private values and is for the machine's user only.
3. Write. `--write` writes `places.json` and then `deployment.json` and leaves the old files where they are. It refuses with `SETTINGS_FILE_EXISTS` when either new file is already there. If it stops after the first file, every read refuses with `SETTINGS_PAIR_INCOMPLETE`. Remove the lone new file and repeat the step.
4. Check. `--check` reads the pair as llmtool itself does, writes nothing and prints no setting value. It answers OK, followed for each role with commands by the number of places with commands and the number where network use is accepted, or it answers one refusal code and ends with a failing status. With no new file it answers `SETTINGS_PAIR_ABSENT`.
5. Know what is refused now. The converter writes no network acceptance, so a Claude Developer run on a remote host with commands asked for is refused until step 7. An old OpenCode request for remote commands is carried over, and its run on a remote host is refused by the host's proof until step 8, because the network point is not accepted yet; it is never made quietly without commands.
6. Take the four old files out of the settings folder. They are in the backup. This must come before the first hand edit: a pair that disagrees with old files still present is refused with `SETTINGS_LEGACY_CONFLICT` on every Developer dispatch and every exact-head test read.
7. Claude Developer. In `deployment.json`, in the role `claude-developer`, add the list `command_network_accepted` naming the remote places whose commands are on. This is the Owner's decision of 2026-12-16 recorded on Issue 4202. A place in the list must be a remote place and must have commands on.
8. OpenCode Developer. Since PR 4443 an OpenCode run on a remote host with commands asked for proves the required points on that host before it starts, and since PR 4437 the setting admits the acceptance of network use for this role. In `deployment.json`, in the role `opencode-developer`, add the list `command_network_accepted` naming the remote places whose commands are on. This is the Owner's decision of 2026-12-18 recorded on Issue 4202. A place in the list must be a remote place and must have commands on. This proof has not yet been seen on a real host: if the small real Task of step 10 is refused by the proof on this route, take the `commands` entry out of the role `opencode-developer`, so that its runs are made without commands, run the check again, and tell the Advisor the refusal code.
9. Run `--check` after every hand edit and go on only on OK. A mistake in a hand edit refuses every Developer dispatch and can stop the PM runtime from opening.
10. Run doctor first: its text report prints one line for each remote host named for the Claude Developer and one for each named for the OpenCode Developer, and under the pair it says that commands are decided for each run from that host's proof; the OpenCode line says that sign-in is not checked. Confirm with one small real Task on each Developer route.

## Home LLM commands

These are a separate step and need the Owner's word of their own: the local place gets a route entry for `gw-agent`, and the role `gw-agent` gets commands on at the local place with that place in `command_network_accepted`. Run `--check` afterwards.

## The way back

Remove both new files and put the four old files back from the backup of step 1. `--to-legacy` cannot convert a pair that was edited by hand. The first runtime read after a move binds place names to hosts for good. If a later conversion refuses with `PLACE_CATALOGUE_ENDPOINT_CHANGED`, stop and ask the Advisor.

## What else changes

- Under the pair, OpenCode goes to the local place only when the hosts are full, never because a host cannot be reached.
- Test hosts get new names, and the old names keep working as other names for them.
- The formal review setting file and the worker dispatch file are not touched by a move.
