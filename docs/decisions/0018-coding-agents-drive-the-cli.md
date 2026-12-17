# 0018: Coding agents drive the CLI

- Status: proposed; the command names are changed by [ADR 0019](0019-backend-in-lab-yaml.md) (`cloud run`, `cloud status`, `cloud finish` became `run` on the `agentcore` backend, `status`, `finish`)
- Date: 2026-12-16
- Issues: #36, #37, #38, #39, #40, #41, #42, #43, #44

## Context

Test authors rarely write `lab.yaml` files and type CLI commands by hand. Most ask the
coding agent on their machine, with the bundled skill (#4), to do it for them. Driven
that way, the CLI got stuck in several places:

- The agent's shell has no terminal. A local `run` refused to start without `--yes`, and the
  skill told the agent not to pass `--yes`. Local runs could not start at all.
- Without a terminal, every `require_approval` request in a local run was denied without
  the user ever seeing it.
- `cloud run` waited in the client for the run, the Judge, and the Janitor (up to the run
  budget plus 15 minutes). When the agent's session or background job ended, judging and
  cleanup did not happen.
- Results were printed as text for people. Runs could be listed only from a clone
  (`make runs`).
- The skill's main rule is to keep insider knowledge away from the Customer Agent, but
  nothing showed what the Customer Agent would receive.
- The skill linked to the user guide on GitHub `main`, which can differ from the installed
  CLI. The example product was not installed with the CLI. A copied skill did not change
  when the CLI was upgraded.

## Decision

The CLI supports a coding agent as its main caller. A person stays in the loop for every
decision that has a cost or a risk. The agent asks, and the person answers.

### Target confirmation (#36)
- `run <dir> --check` prints the target identity and the run plan (models, region,
  repeat, limits, fixtures, approval actions) and exits without running.
- `run <dir> --confirm-account <id>` runs only when the target identity is in that
  account. The agent shows the user the account from `--check`, and the user confirms it.
  This replaces `--yes` for agents: a confirmation that names the account can't send a run
  to the wrong one by mistake.
- `--yes` stays for people and scripts.

### Local approvals in advance (#37)
- `run --approve "<statement>"` gives the same standing approval as `cloud run --approve`
  (ADR 0008). Every request is approved and recorded with the statement. The statement comes
  from the user, and the skill tells the agent never to write one.
- Without `--approve`, and without a terminal, requests are still denied, and the run's
  output now says so.

### Detached cloud runs (#38)
- `cloud run --detach` uploads the inputs, starts the run, writes the client's options
  (judge, cleanup, Janitor target, masking) to `runs/<run_id>/client.json` in the
  platform bucket, prints the run id, and exits.
- `cloud status <run_id>` reads the run's objects in S3: `running`, `failed`, `ran`,
  `judge_failed`, or `judged`, plus whether the local copy has been cleaned up.
- `cloud finish <run_id>` does the rest of `cloud run`: it waits for the run, judges it
  unless a report exists, downloads it, and runs the Janitor. It can be repeated.
- Orchestration stays in the client. The scheduled-run state machine (ADR 0014) would make
  detached runs independent of the client, but it needs a platform deploy and a change to
  its input. That can come later. With `finish`, an interrupted run can be completed
  later, and the TTL sweep remains the backstop for cleanup.

### Machine-readable output (#39)
- `runs [--json]` lists local runs (test, outcome, judged goal, findings by severity,
  cleanup) without a clone. `make runs` uses it.
- `validate`, `show`, `run`, and `cloud run` take `--json`. Logs stay on stderr. Exit
  codes: 0 success, 1 failure.

### What the Customer Agent sees (#40)
- `show <dir> --as customer-agent` prints only the Customer Agent's inputs: the charter
  fields it gets, the guide sources, the working method, the workspace files, the
  allowed domains, and fixture names. It does not print the rubric, references, faults,
  or fixture templates (D3, ADR 0009, ADR 0011). The skill reviews this with the user
  before the first run.

### The skill carries its references (#41, #42)
- The wheel copies `docs/user-guide.md` and `products/example/` into the skill's
  `references/` directory at build time. The repository keeps one source for each. In a
  source checkout, the CLI reads them from the repository.
- `skill --install <dir>` copies the whole skill directory. `skill` (print) prints
  `SKILL.md` and then where the references are installed.
- An installed copy records the CLI version. `skill --check <dir>` and `validate` warn
  when an installed copy under `.claude/skills` is older than the CLI.
- No separate `docs` command: an agent that loads the skill finds the references next to
  it.

### Skill and docs (#43, #44)
- The skill gets an intake checklist, a time and cost statement before each run,
  background runs and `--detach`, `fixtures` and `cleanup --sweep`, and troubleshooting.
- The README and the user guide start with the coding-agent path.

## Consequences

- An agent can take a test from writing to report. It needs the user's answer four
  times: the target account, approvals, the cost of the run, and schedules.
- `client.json` adds an object per cloud run. It carries the Janitor target (the test
  account ID) in the platform bucket. The bucket already holds the run's inputs, which
  include the role ARN.
- The installed skill grows from one file to a directory. Older copies (one `SKILL.md`)
  get the version warning.
