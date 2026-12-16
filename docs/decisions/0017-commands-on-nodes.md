# 0017: Commands on nodes through Session Manager

- Status: proposed
- Date: 2026-12-16
- Issue: #23

## Context

Some guides have the customer open a shell on an instance or a cluster node, for example
`aws ssm start-session --target sagemaker-cluster:<cluster-id>_<group>-<instance-id>`
for a HyperPod node, and then run checks such as `nvidia-smi` or `sinfo`. `run_cli` runs
one non-interactive command per call (ADR 0010). An interactive session would wait for a
terminal until the timeout.

Facts from the Session Manager documentation (checked 2026-12-16):

- A Session document with `sessionType: InteractiveCommands` defines the command a
  session runs, with parameters the caller passes in `--parameters`. Such documents work
  only from the AWS CLI, which needs the Session Manager plugin.
- IAM can limit a user to specific Session documents (`ssm:StartSession` on the document
  ARN).
- The HyperPod documentation shows only `start-session` for node access.

Two options were considered (#23):

1. A wrapper that runs one command per session and returns its output.
2. A session tool: open a session, send a line, read until a prompt or a timeout, close.

## Decision

Option 1, as a new tool `run_on_node(target, command, purpose)`. The product enables it
with `target.node_commands`:

- `document`: an `InteractiveCommands` Session document in the test account with one
  String parameter `command`. The product creates it, for example with a fixture. The
  user guide has the content.
- `allowed_commands`: the programs the agent may run (the first word).
- `denied_options`, `timeout_seconds` (default 120, at most 900).
- `plugin`: url, sha256, and archive member of the Session Manager plugin for the
  AgentCore sandbox. It is installed like a CLI tool (ADR 0010), but `run_cli` does not
  offer it. Locally, the operator's installed plugin is used.

Each call runs `aws ssm start-session --target <node> --document-name <document>
--parameters {"command": [...]}` through the existing command runner, with the
customer's credentials. Nothing listens and nothing is forwarded (ADR 0007).

The node's shell interprets the command, so the harness checks it before the session
starts:

- One plain command. Pipes, `;`, `&`, redirection, `$`, backquotes, parentheses, braces,
  backslashes, and newlines are rejected.
- The program must be in `allowed_commands`, as a bare name. Shells, `su`, `sudo`,
  `env`, `printenv`, `eval`, `ssh`, `nc`, and similar are never allowed, even if listed.
- Commands that mention the instance metadata service or process environments
  (`environ`) are rejected, because that is where the node's credentials are.
- The target must be an instance ID, a managed node ID, or a HyperPod node name.

Output is masked like every other command, and the plugin's session lines (which include
the caller's session name) are dropped. Evidence records the target, document, command,
and output.

`run_cli` now rejects `aws ssm start-session` and `aws ecs execute-command` and points
the agent at `run_on_node`.

## Why not a session tool

- State such as the working directory, variables, and `sudo su - <user>` would carry
  between lines. Checking each line alone would no longer describe what runs, so the
  policy would become as broad as `allow_scripts`.
- Detecting a prompt across shells and nodes is fragile. Timeouts turn into wrong
  observations, and a wrong observation looks like a product finding.
- Code Interpreter runs one command per `executeCommand` call. Keeping a process alive
  between tool calls is not documented, so the tool would rely on undocumented behavior.

A customer who runs one check after another in a shell is covered by one call per check.
Steps that need state (switch user, then run) belong in the product's document. For
example, a document can run the command as a fixed user. They can also become a
dedicated command in `allowed_commands`.

## Open questions (verify before acceptance)

- Whether the plugin runs without a TTY in the Code Interpreter sandbox, and returns the
  command's output on stdout. Try with a local run first, then a cloud run.
- How the plugin is distributed for Linux arm64. If it is only a `.deb` or `.rpm`, the
  installer needs another archive type.
- Whether the exit code of `start-session` reflects the command's exit code. The tool
  reports it as `session_exit_code` until this is known.
- Which OS user an `InteractiveCommands` session runs as on HyperPod nodes, and whether
  `runAsElevated` or Run As settings change it.

## Consequences

- Node access is a product configuration with an allowlist, not open shell access.
- Commands that need pipes or scripts on the node are out of scope. A product that needs
  them can give the node a script and allow that script's name.
- The product owns the document and the customer role's `ssm:StartSession` permission.
  The Janitor does not delete Session documents that the product created ahead of time.
  A fixture that creates one tags it with `run_id` like any other resource (D12).
