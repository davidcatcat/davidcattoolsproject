# Command settings: move effects (4202)

This page records how llmtool decides, in plain words. It describes how the
decision is made. It never says which settings any machine has.

## Under the old settings files

- A Claude Developer run and an OpenCode Developer run on a remote host get
  commands when the old route setting's switch for remote commands is on.
- That is a declaration: no point is required of the host, and none is
  compared.
- The decision record is honest about it: it shows every boundary fact as not
  proved.
- Runs at the local place never get commands, on any route.

## Under the new pair of settings files

Commands are considered only where the deployment setting names the place for
the role.

### Claude Developer, on a remote host

- The host must prove, before the run starts, that writes, reads and Git are
  confined, and also the network — unless the setting accepts network use for
  that role at that place.
- Hosts report the network as not confined. So without that acceptance the run
  is refused; with it and a complete proof, the run gets commands.
- Each run is decided and recorded from its own proof.

### OpenCode Developer, on a remote host

- Since PR 4443 it is decided as the Claude Developer is: the host must prove,
  before the run starts, that writes, reads and Git are confined, and also the
  network unless the setting accepts network use for that role at that place;
  a host that cannot prove a point starts nothing, and the run is never made
  quietly without commands.
- If the setting does not ask for commands, the run is made without commands.
- The converter carries the old request for remote commands over into the pair
  and writes no network acceptance, so right after a conversion an OpenCode run
  on a remote host with commands asked for is refused until the acceptance list
  is added by hand; and under the pair OpenCode goes to the local place only
  when the hosts are full, never because a host cannot be reached.

### Claude Developer, at the local place

- Never: the local boundary does not confine the network, and the rule admits
  no acceptance there.

### Home LLM, at the local place

- Commands only on a complete proof of the run plus the setting and its network
  acceptance; with no such setting, never.

### AGY and Codex Developer

- No decision is made for them.
- The Codex Developer's own sandbox, which already lets it run its shell, is
  outside this decision.

### Network acceptance

- The rule admits the network acceptance only for the Home LLM at local places
  and for the Claude Developer and the OpenCode Developer at remote hosts; the
  Owner accepted it for the OpenCode Developer on 2026-12-18.

## What the converter does and does not do

- It writes the pair from the old files and leaves the old files where they
  are; it makes no backup.
- It writes no network acceptance, so right after a conversion a Claude
  Developer run or an OpenCode Developer run on a remote host with commands
  asked for is refused, until the acceptance list is added by hand.
- Any hand edit makes the pair disagree with the old files, so the old files
  must be taken away before the first hand edit.
- After a hand edit the converter cannot convert the pair back to old files;
  only a copy of the old files kept beforehand can restore them.
- Its preview prints private setting values and is for the machine's user only;
  it is never pasted into an Issue or a pull request.
- A mistake in a hand edit refuses every Developer dispatch and every exact-head
  test read and can stop the PM runtime from opening.

## About the move itself

- The old files may stay beside the pair as long as the two say the same; the
  pair is refused only when it disagrees with old files that are still present;
  an incomplete pair is always refused.
- A machine is moved only on the Owner's word.
- The rule text that says the Home LLM has no shell is changed in its own pull
  request, before any setting that turns home LLM commands on is written.
- The Advisor ruled on 2026-12-18 that no machine is moved before its
  preparations are on main; they are merged, and the written procedure is
  settings-pair-move-procedure.md in docs/guides. The move itself is the
  Owner's to decide.
