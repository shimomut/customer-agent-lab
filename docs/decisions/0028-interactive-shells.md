# 0028: Interactive shells and port forwards

- Status: accepted
- Date: 2026-12-18
- Issues: #68, #73

## Context

`run_cli` runs one non-interactive command per call (ADR 0010), and `run_on_nodes` sends
one line to each node and closes the session (ADR 0017). Guides also have the customer
keep a terminal open: `srun --pty bash` or `salloc` on a Slurm login node, `kubectl exec
-it`, a Python REPL, or `aws ssm start-session` with a port-forwarding document to reach a
web UI (TensorBoard, Grafana, Jupyter) on a node. The agent could not follow those steps
and could only stop.

What a shell can do is bounded by the credentials it runs with: the customer role, or the
node's own role once on a node. A customer with the same role can do the same, so checking
every typed line the way `run_cli` does adds little and blocks normal use.

Facts about AgentCore (official docs, checked 2026-12-18):

- Code Interpreter has asynchronous commands: `startCommandExecution` returns a task id,
  `getTask` reads its state, `stopTask` stops it; a task may run for up to 8 hours. There
  is no pseudo-terminal or inbound connection, but files written in the session persist
  between calls for the session's lifetime (hard limit 8 hours).
- AgentCore Browser runs apart from the Code Interpreter and cannot reach its
  `localhost`. It supports VPC mode and HTTP proxies; whether either can reach a port
  forward in the sandbox is untested.

## Decision

- Three tools: `open_shell(command)`, `shell_send(shell_id, text, key, wait_for)`, and
  `close_shell(shell_id)`. A shell keeps its state between calls; each call returns the
  output since the last one, masked and recorded in the action log.
- The harness checks only the program that starts the shell: `bash`, `sh`, `aws`, or a
  product CLI tool (`cli_tools`). Options that switch credentials (`--profile`) and
  commands that print credentials stay denied, as in `run_cli`. What is typed in the shell
  is not policy-checked.
- A small standard-library helper (`tools/shell_host.py`) runs the program in a
  pseudo-terminal and exchanges input and output through files in the working directory.
  On AgentCore it is started as an asynchronous Code Interpreter command; locally as a
  detached subprocess. Each call is a short normal command, so no call waits longer than
  the client's read timeout (ADR 0022).
- Limits: at most 4 shells at a time, each at most 55 minutes (about the lifetime of the
  run's credentials). All shells are closed when the run ends.
- On the local backend the shell runs on the operator's machine, so shells are off unless
  the test sets `target.shells.local: true`. On AgentCore they are always available.
- Port forwards: locally, the browser may open `http://localhost:<port>` when the test
  lists `localhost` (or `127.0.0.1`) in `allowed_domains`; plain http is allowed only
  there. On AgentCore the browser cannot reach the sandbox, so the agent checks the port
  with `curl` in a shell or records the step with `record_not_tested` (#76).
  Reaching it from the browser waits for a spike with VPC mode or a proxy.

## Consequences

- Guides with interactive steps can be followed end to end, except opening a forwarded
  web UI in the cloud browser.
- Whether the asynchronous-command approach behaves well with `start-session` on a real
  HyperPod cluster needs a cloud run after the platform is redeployed.
- `run_on_nodes` stays for running one command on many nodes at once.
- Observed in the first cloud run (2026-12-19): shell state and a REPL carried over
  between calls, and port 8080 was already in use in the Code Interpreter sandbox, so
  `open_shell` tells the agent to use another port there.
