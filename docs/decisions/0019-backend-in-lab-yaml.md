# 0019: One set of commands: the backend comes from `lab.yaml`

- Status: proposed
- Date: 2026-12-16
- Issues: #45, #54
- Changes the command names of [ADR 0014](0014-scheduled-runs.md) and
  [ADR 0018](0018-coding-agents-drive-the-cli.md). Extends the CLI defaults of
  [ADR 0013](0013-cascading-lab-yaml.md).

## Context

Every command for the deployed platform needed the `cloud` prefix: `cloud run`,
`cloud status`, `cloud finish`, `cloud tail`, `cloud fetch`, `cloud cleanup`,
`cloud sweep`, `cloud schedule ...`. A team that always runs on AgentCore typed it on
every call. `run` and `cleanup` existed twice, with different options, and the two
`cleanup`s even took different arguments (a test directory, or a run id and `--lab`).
Where a test runs is a property of the campaign more than of each call, and the cascading
`lab.yaml` (ADR 0013) already holds such defaults.

## Decision

### Where a run executes comes from `lab.yaml`
- A new key `backend: local | agentcore`. It cascades like the other settings, so a
  parent `lab.yaml` can send every test below it to AgentCore. The default is `local`, so
  `run` behaves as before.
- `--local` / `--agentcore` override it for one call.
- `backend` is a CLI default like `run:` and `cloud:`. It is not part of the test, and it
  is not copied into the inputs bundle.
- `show` prints which file set `backend`, or that it is the default.

### One set of commands, no `cloud` group

| Before | Now | Notes |
|---|---|---|
| `run` / `cloud run` | `run` | dispatched by `backend` |
| `cleanup` / `cloud cleanup` | `cleanup [<test_dir>] --run-id <id>` | dispatched by `backend`; on AgentCore the test directory, if given, names the test account and region (former `--lab`) |
| `cleanup --sweep` / `cloud sweep` | `cleanup [<test_dir>] --sweep` | dispatched by `backend` |
| `cloud status` | `status <run_id>` | AgentCore |
| `cloud finish` | `finish <run_id>` | AgentCore |
| `cloud tail` | `tail <run_id>` | also local runs |
| `cloud fetch` | `fetch <run_id>` | AgentCore |
| `cloud schedule ...` | `schedule ...` | AgentCore |

- Commands that exist only for AgentCore do not depend on `backend`.
- `tail` needs no backend either: a run id names one run. It reads
  `<runs_dir>/<run_id>/journal.jsonl` when that exists (a local run, or a downloaded one),
  and the copy in S3 otherwise. `--local` / `--agentcore` choose explicitly.
- `--profile`, `--region`, and `--stack` are options of each command that calls the
  platform, after the command name. Their defaults still come from `cloud:`.
- Options that only one backend takes are rejected on the other one, with an error that
  names the options and where the backend came from (`--agentcore`, the `lab.yaml` that
  set it, or the default). Silently ignoring `--headed` on AgentCore, or `--detach`
  locally, would hide a mistake. `run:` and `cloud:` defaults in `lab.yaml` are not
  rejected: a campaign keeps both when it switches backends.
- The `cloud` group is removed outright, without deprecated aliases: the repository has no
  outside users yet. The `make cloud-*` targets keep their names and call the new
  commands.

### The target account on AgentCore (#54)
- With one `run` for both backends, `--check` and `--confirm-account` (ADR 0018) work on
  both. On AgentCore, `--check` prints the account the run acts in, with its role: the
  account of `target.account_role_arn` (ADR 0007), or the platform account and its
  customer role when it is not set (ADR 0006). It also prints the platform account.
- `--confirm-account <id>` starts the run only if that target account is `<id>`. The skill
  asks the user to confirm the target account before every run, on both backends.
- The client does not try to assume the target role before starting. The platform's
  Customer runtime assumes it. The role trusts that runtime (and, for local runs, the
  test account itself), not the operator's platform credentials, so a check with those
  would fail for correct setups. A wrong role still
  fails at the start of the run, in `error.json`.

## Consequences

- A campaign that runs on AgentCore sets `backend: agentcore` once. Its commands are the
  same as for local runs.
- One help page per command lists both backends' options, marked `[local]` or
  `[agentcore]`.
- Scripts and notes that use `cloud ...` must be updated. The skill, the user guide, the
  README, and the Makefile are updated with this change.
- A follow-up can let `runs` list cloud runs and show which are still running.
