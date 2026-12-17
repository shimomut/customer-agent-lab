# 0022: Time limits of run_on_nodes

- Status: proposed (not yet verified in a cloud run); extended to `run_cli` and `run_script`, with retries off, by #58 (see the status note below)
- Date: 2026-12-16
- Issue: #51
- Refines: [0017](0017-commands-on-nodes.md)

## Context

In a cloud run, the agent ran a polling script of about 6 minutes with `run_on_nodes`
(`timeout_seconds: 600`). The call took about 15 minutes, never appeared in the journal
or the evidence, and the agent saw a tool error. The Judge's exploration log says the
polling run "hit the run_on_nodes time limit".

The limits as they stood, from the code (checked 2026-12-16):

- **Per node:** `timeout_seconds` (default 120, at most 900), counted from sending the
  line, plus up to 30 seconds to reach the prompt.
- **Per call:** the command runner's timeout was 8 rounds of nodes (64 nodes, 8 at a
  time) times the per-node limit plus prompt, plus 300 seconds: 1500 seconds with the
  default, 5340 seconds with `timeout_seconds: 600`. In the sandbox it is the `timeout`
  that wraps the command.
- **AgentCore client:** `CodeInterpreterRunner` calls `InvokeCodeInterpreter`
  (`executeCommand`) through the `bedrock-agentcore` SDK. Its data-plane client
  (version 1.30) sets `read_timeout=300` and no retry settings, so botocore's standard
  retry mode applies: 3 attempts, and a read timeout counts as a transient error that is
  retried. Each attempt sends the command again, so it runs again.
- **Inference, not documented:** the response arrives when the command ends, so a command
  that runs longer than 300 seconds fails the call with a read timeout, three times. This
  matches the observed 15 minutes (3 × 300 seconds) for a 6-minute script, and calls of up
  to about 150 seconds worked in the run recorded in ADR 0017.
- **Service:** we did not find a documented limit for one `executeCommand` call. The
  session timeout (up to 8 hours) is separate. Whether the service would end a longer
  command on its own is not known.
- **Recording:** the call was recorded only after the backend returned. A call that
  raised left no evidence.

So the real limit on AgentCore was about 300 seconds per call, not `timeout_seconds`, and
a longer command was run up to three times.

## Decision

- **One deadline per call.** The helper gets `deadline_seconds`. A command still running
  then is reported as `timed_out` with the output so far, and a node not started yet as
  `not_run`. Finding the nodes is bounded by the same deadline. The helper therefore
  prints its result, with partial output, before the backend gives up.
- **Below the backend's limit.** A command runner can report `max_call_seconds`, how long
  one command may run before the backend gives up on it. `CodeInterpreterRunner` reports
  the SDK client's read timeout (300 seconds). `run_on_nodes` keeps the runner's timeout
  15 seconds below it and the helper's deadline another 30 seconds below that, for
  closing the sessions. With the SDK as it is, a call ends after about 255 seconds and a
  command is stopped after about 245 seconds, whatever `timeout_seconds` says. Locally
  there is no backend limit, and `timeout_seconds` applies to every round of nodes.
- **The agent is told.** The tool description states both limits as they apply to the
  run, and suggests splitting longer polling into several calls.
- **Every call is recorded,** also one whose backend call raises or times out, with the
  duration, the error, and what the helper printed (`partial`), masked like all output.

## Options not taken

- **A longer read timeout without retries** (a data-plane client of our own) would allow
  longer calls. It depends on a service limit that is not documented, and it replaces the
  SDK's client. Revisit after checking the service documentation or measuring it.
- **Streaming progress to a file in the sandbox** and reading it back after a failure.
  With the deadline, the helper ends before the backend's limit, so this would only help
  when the helper itself hangs.

## Consequences

- Polling scripts on nodes run for at most about 4 minutes per call on AgentCore; the
  agent runs them again for longer observations. Each call still leaves evidence.
- `run_cli` (timeout 300 seconds) and `run_script` (up to 30 minutes) run through the same
  client on AgentCore and are exposed to the same read timeout and retries. They are not
  changed here; this needs its own issue.

## Status note (2026-12-16, #58)

A later cloud run confirmed the inference above for `run_script`: two polling scripts
recorded about 425 seconds each, and their output started exactly 300 seconds after the
call started. The first attempt hit the read timeout, botocore sent the command again, and
only the second attempt's output was recorded. Calls of up to about 240 seconds in the
same run were not retried. The consequence listed above is resolved by #58:

- **`run_cli` and `run_script` use the same cap.** On AgentCore a command is stopped
  `BACKEND_MARGIN_SECONDS` (15 seconds) below `max_call_seconds`: 285 seconds with the SDK
  as it is. `run_script` clamps a longer `timeout_minutes` instead of rejecting it, and the
  result has a `note` saying so; its default becomes 4 minutes there. Both tool
  descriptions state the limit and suggest splitting long polling into several calls.
  Locally nothing changes.
- **No retries for commands.** `CodeInterpreterRunner` sends the agent's commands
  (`executeCommand` in `run()`, which `run_cli`, `run_script`, and `run_on_nodes` use)
  through a second data-plane client: from the same boto3 session, region, endpoint, and
  user agent as the SDK's, with `read_timeout=300` and one attempt per call. botocore's
  `max_attempts` counts retries, not attempts, so the setting is `total_max_attempts: 1`.
  The request is the one the SDK's `invoke` builds (`invoke_code_interpreter` with the
  session's interpreter and session ID). The SDK's own client, with its retries, still
  serves everything else: session start and stop, `writeFiles`, and the installs at
  start. A read timeout or other failed backend call becomes the tool result's error; it
  says the command was not retried and may have run in part.
- **Every call is recorded,** also a failed one, with the error and the effective
  `timeout_seconds`. A command stopped by the cap is `timed_out` with the output so far.
