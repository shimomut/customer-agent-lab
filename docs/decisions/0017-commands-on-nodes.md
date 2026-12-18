# 0017: Commands on nodes through Session Manager

- Status: accepted
- Date: 2026-12-16 (revised the same day: standard sessions in a pseudo-terminal, many
  nodes per call, instead of an `InteractiveCommands` document per product)
- Issue: #23
- Update (#52): the policy follows the shell's quoting. Metacharacters inside quoted
  arguments are allowed; `$`, backquotes, backslashes, and `!` are still rejected inside
  double quotes, and control characters everywhere.
- Update (#51): one time limit per call, below the AgentCore client's read timeout, and
  every call recorded; see [0022](0022-run-on-nodes-time-limits.md).
- Update (#68, #73): sessions that stay open between calls (`srun --pty`, REPLs, port
  forwards) use the shell tools of [0028](0028-interactive-shells.md).

## Context

Some guides have the customer open a shell on an instance or a cluster node and run
checks there, often on every node of a cluster. One example is
`aws ssm start-session --target sagemaker-cluster:<cluster-id>_<group>-<instance-id>`
for a HyperPod node, followed by `nvidia-smi` or `sinfo`. `run_cli` runs one
non-interactive command per call (ADR 0010). An interactive session would wait for a
terminal until the timeout.

Facts:

- The HyperPod documentation shows only `start-session` for node access (checked
  2026-12-16).
- `InteractiveCommands` Session documents run one parameterized command per session. The
  product would have to create one in every test account, and customers do not use them.
- The tool `hyperpod_run_on_multi_nodes` (github.com/shimomut/sagemaker-solutions)
  already does this the way customers do. It opens a standard `start-session` in a
  pseudo-terminal per node, waits for the prompt, sends one line, and reads until a
  sentinel that the shell prints. It runs nodes in parallel. Operating it established
  several details:
  - prompt patterns for Amazon Linux 2, AL2023, and Ubuntu
  - a sentinel assembled at run time, so the echo of the input line cannot match it
  - PTY carriage returns collapsed, and doubled input echoes skipped
  - lines kept below the kernel's 4096-byte line buffer (MAX_CANON)
- In the AgentCore Code Interpreter sandbox (checked 2026-12-16, Amazon Linux 2023
  arm64, AWS CLI 2.38):
  - Python can open pseudo-terminals.
  - `ar` and `tar` are present, and `dpkg-deb` is not.
  - The official `ubuntu_arm64` plugin `.deb`, unpacked with `ar` and `tar`, runs
    (`session-manager-plugin --version` reports 1.2.896.0).

Two options were considered first (#23): one command per session, or a stateful session
tool that sends lines and reads until a prompt.

## Decision

A tool `run_on_nodes(nodes, command, purpose, script_file="")`, generalized from
`hyperpod_run_on_multi_nodes` and not limited to HyperPod. The product enables it with
`target.node_commands` (`allowed_commands`, `denied_options`, `timeout_seconds`,
`allow_scripts`, optional `plugin`).

Each call works like this:

- **Nodes.** `nodes` is one of:
  - instance or managed node IDs (comma-separated)
  - one HyperPod node
  - all running nodes of a HyperPod cluster or instance group, found with
    `DescribeCluster` and `ListClusterNodes`
  - running EC2 instances by tag, found with `DescribeInstances`

  There are at most 64 nodes per call, 8 at a time. Other kinds of node can be added as
  selectors later.
- **Transport.** A standard-library helper (`tools/node_shell.py`) runs where the
  agent's CLI runs, with the customer's credentials. On AgentCore it is written into the
  sandbox; locally it runs as a subprocess. For each node it opens
  `aws ssm start-session --target <node>` in a pseudo-terminal and waits for the prompt.
  It then sends `S=..; T=..; <command>; echo "$S$T:$?"` and reads until the sentinel,
  which carries the command's exit code. Then it exits the session, still reading while
  the session ends. Nothing listens and nothing is forwarded (ADR 0007).
- **State.** Each call opens new sessions, so nothing carries over: no working
  directory, no variables, no `sudo su - <user>`. Checking one line therefore describes
  what runs.
- **Policy, checked before any session starts.**
  - One plain command. Pipes, `;`, `&`, redirection, `$`, backquotes, parentheses,
    braces, backslashes, and newlines are rejected.
  - The program must be in `allowed_commands`, as a bare name. Shells, `su`, `sudo`,
    `env`, `printenv`, `eval`, `ssh`, `nc`, and similar are never allowed, even if
    listed.
  - Commands that mention the instance metadata service or process environments
    (`environ`) are rejected.
- **Scripts.** With `allow_scripts`, the agent can pass a bash script it wrote in its
  working directory instead (at most 2500 bytes, sent as one base64 line to
  `bash -s`). Like `target.allow_scripts` (ADR 0007), scripts are not checked line by
  line. They are recorded in full.
- **Output.** Results are masked like every other command. Nodes with the same status,
  exit code, and output are grouped for the model. The evidence keeps every node.
- **Plugin.** On AgentCore, the official Linux arm64 Session Manager plugin is
  installed at a pinned version and checked with SHA-256, like a CLI tool (ADR 0010).
  The installer gained `.deb` archives for this. `run_cli` does not offer the plugin.
  Locally, the operator's installed plugin is used.
- `run_cli` rejects `aws ssm start-session` and `aws ecs execute-command`, and points
  the agent at `run_on_nodes`.

## Why not a stateful session tool

- State would carry between lines, so checking each line would no longer describe what
  runs. The policy would become as broad as `allow_scripts`.
- A prompt shown after any line is a weak end marker. The sentinel with `$?` is exact and
  also gives the exit code.
- Code Interpreter runs one command per `executeCommand` call. Keeping a process alive
  between tool calls is not documented.

## Verified (2026-12-16)

On a HyperPod Slurm cluster (controller and login nodes):

- **Locally:** the helper ran `sinfo` on both nodes, found through `hyperpod:<cluster>`.
- **In the AgentCore sandbox:** `CodeInterpreterRunner` installed the pinned plugin from
  the `.deb` and wrote the helper. The helper opened sessions to both nodes in parallel,
  each in about 2 seconds, and returned the outputs of `hostname`, `uptime`, and `sinfo`.
  It also returned exit code 1 for an invalid option.
- **A full local run with the agent:** the shared account's protection of that cluster
  (ADR 0008) denied `ssm:StartSession`. The plugin's AccessDenied came back per node, and
  the agent stopped without working around it.
- **A full cloud run with the agent:** a HyperPod Slurm product test ran on AgentCore for
  about 2 hours in a dedicated test account. The agent used `run_on_nodes` 48 times for
  62 node sessions, all completed, on controller, login, and compute nodes. It selected
  nodes by ID (34 calls) and by `hyperpod:<cluster>/<group>` (14 calls), ran on several
  nodes at once (14 calls), and ran its own polling scripts (6 calls, up to about
  150 seconds, during a controller failover). Sessions usually took about 2 seconds. The
  policy rejected 4 commands, and the agent rewrote them instead of working around the
  policy. Follow-ups: a call that fails or times out in the backend leaves no evidence
  (#51), and metacharacters inside quoted arguments are rejected (#52).

## Open questions

- Which other node kinds products need (for example ECS Exec), as further selectors.

## Consequences

- Node access is an allowlist in the product configuration, not open shell access. It
  needs no resources in the test account beyond what the customer has: SSM access to the
  nodes and the read calls that find them.
- Commands often run as root on the node (HyperPod sessions start as root). Products keep
  `allowed_commands` to what the guide needs.
- The same helper can later serve the harness itself, for example a fault that stops a
  process on a node (ADR 0011). It is not used that way yet.
