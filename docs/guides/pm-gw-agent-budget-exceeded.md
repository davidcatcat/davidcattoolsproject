# A home LLM run ended with a budget reason

## The situation

A run of a Task on the gw-agent route, the home LLM, ends because one of the
gateway's per-Task budgets ran out. The Task shows the Developer state
`DEVELOPER_UNAVAILABLE` with an error code such as
`DEVELOPER_GW_AGENT_BUDGET_EXCEEDED_TURN_BUDGET_EXCEEDED`, and nothing from
the run is accepted.

## The turn cap

llmtool gives the gateway a per-Task turn cap. It is the smaller of the
route's `max_turns` and the policy cap returned by the function
`gw_agent_max_turns` in `repair_policy`; that cap defaults to
`GW_AGENT_MAX_TURNS = 64`, chosen in Issue #2537 from 299 run records, where
successful runs used at most 37 turns. The run setup for gw-agent in
`task_submission_cli` passes the cap to the run.

So a run that loops ends with a definite result instead of running to the
wall timeout.

## The budget reasons

The gateway says which budget the run hit. The reasons that `task_store`
accepts are:

- `TURN_BUDGET_EXCEEDED`
- `INPUT_TOKEN_BUDGET_EXCEEDED`
- `OUTPUT_TOKEN_BUDGET_EXCEEDED`
- `OUTPUT_TRUNCATED`
- `WALL_TIME_EXCEEDED`

The reason appears in the Task's error code, as in
`DEVELOPER_GW_AGENT_BUDGET_EXCEEDED_TURN_BUDGET_EXCEEDED`.

## What the PM does

The PM does not run the same package again on gw-agent, because the same
size usually ends the same way. The PM has three choices:

1. Ask the Advisor for a smaller package. On 2026-12-19 a package of size
   tier 6, about 18 KB, ended this way; tier 4 or below is the working
   size.
2. Move the work to another Developer route.
3. Abandon the Task if other merged work already covers it.

The PM does not change the turn cap; it is a policy value.
