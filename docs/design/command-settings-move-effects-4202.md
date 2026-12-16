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

- There is no proof path for it. If the setting asks for commands, the run is
  refused; if it does not, the run is made without commands.
- A move therefore ends OpenCode's remote commands.

### Claude Developer, at the local place

- Never: the local boundary does not confine the network, and the rule admits
  no acceptance there.

### Home LLM, at the local place

- With the piece in flight as pull request 4417, commands only on a complete
  proof of the run plus the setting and its network acceptance.
- Before that piece is merged, never.

### AGY and Codex Developer

- No decision is made for them.
- The Codex Developer's own sandbox, which already lets it run its shell, is
  outside this decision.

### Network acceptance

- The rule admits the network acceptance only for the Home LLM at local places
  and for the Claude Developer at remote hosts.

## About the move itself

- An incomplete pair of settings files is refused, and so is a pair beside old
  files that are still present.
- A machine is moved only on the Owner's word.
- The rule text that says the Home LLM has no shell is changed in its own pull
  request, before any setting that turns home LLM commands on is written.
