# A home LLM delegate is refused with WORKER_GW_AGENT_HOLD_UNRECORDED

## The situation

The command `llmtool task delegate` for the gw-agent route, the home LLM,
answers `WORKER_GW_AGENT_HOLD_UNRECORDED` and says that no Task or worktree
write was made. On 2026-12-21 a dispatch was refused this way, although a
probe had passed 48 minutes earlier.

## The cause

The refusal comes from the check `gw_agent_refusal` in
`worker_availability_gwprobe`. It fires when an earlier home LLM run in the
Task store ended with a failure of the infrastructure kind - for example an
error code that names a network timeout or a connection failure - and nothing
has cleared it since.

Such a stored failure stops counting in one of two ways:

- a later home LLM run ended as responded with no error code, or
- a passing probe was observed after the failed run and is still fresh.

A probe result is fresh for 30 minutes (the constant `FRESH_FOR` in the
module `worker_availability`); after that the stored pass reads as unknown
and the dispatch is refused again, even though no new failure happened. A
failed run older than 30 days no longer counts.

## What the PM does

1. Run `llmtool task gw-agent-probe` once.
2. If it passes, run the same delegate again within 30 minutes of the probe.
   Once that run ends as responded with no error code, the hold is over and
   no further probe is needed.
3. If the probe does not pass, do not probe in a loop: try once more at a
   later sweep or when the Owner says the home LLM machine is back.

The refusal made no write, so there is nothing to clean up, and it is not a
reason to move the package to another route unless the probe keeps failing.
