# The hosted test start is waiting: its run is not listed.

## What advance answers

After llmtool asked GitHub to start the hosted test run for a head, GitHub may accept the request and yet list no run for it for a while. Advance then answers with the code `HOSTED_RUN_NOT_LISTED` and a message that begins: The GitHub-hosted test start is waiting: its run is not listed yet.

This is recorded once and is not counted toward the stop that asks the Owner about the hosted place.

Since pull request 4429 there is no clock on this wait: llmtool does not give the start up by age and sends no second request by itself, so the same request stays the only one for that head.

## What ends the wait by itself

A run for this request appears in the listing, and advance reads it as usual.

The pull request gets a new head, and the new head gets a start of its own.

The test workflow is found disabled, and advance answers with the disabled workflow stop.

## What you do

First wait and advance again later; most runs appear within minutes.

If it keeps waiting, look at the Actions page of the repository for a run whose title holds this request's name. If one is queued or running, keep waiting; it will be read.

If there is none and none will come, give the start up: run the remote test command for the same Task, worktree, head and ref with the option `--abandon-start` added. The option sends no request to GitHub and only marks the waiting start as given up; the next advance then sends one new request. The option is valid only for the GitHub-hosted test place.

Do not give a start up while its run is queued or running: a second request would start a second run for the same head.

## Not this case

A listing that cannot be read, and a start request that GitHub did not accept, have other codes and are counted as before; this page does not cover them.

Related: Issue 3662.