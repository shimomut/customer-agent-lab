# Architecture

This page describes the architecture as built. See [design.md](design.md) for purpose and
principles and [ADR 0000](decisions/0000-founding-decisions.md) for the founding decisions.

![Overview: users, the platform account, and the test account](slides/architecture-0-overview.svg)

In more detail: the resources in each account and the interface each user works with.

![Accounts, agents, and users](slides/architecture-1-accounts.svg)

## Components

| Component | Kind | Role |
|---|---|---|
| Customer Agent | Strands agent on AgentCore Runtime | Pursues the charter's goal through APIs and the browser; saves evidence |
| Judge | Strands agent on AgentCore Runtime | Reads only the charter, guide, and evidence manifest; writes findings |
| Janitor | Lambda | Attributes what a run created from CloudTrail and tags it (ADR 0027), then deletes resources by `run_id` tag and TTL |
| Sign-in URL | Lambda | Builds a console federation URL; never exposed to the model |

## Status

- M0 (schemas, samples, lint/test): done
- M1 (local prototype): done — see [ADR 0002](decisions/0002-local-prototype-tools.md)
- M2 (Judge and report): done — see [ADR 0003](decisions/0003-judge-and-report.md)
- M3 (AgentCore): done — see [ADR 0004](decisions/0004-agentcore-open-questions.md), [ADR 0005](decisions/0005-agentcore-deployment.md)
- M4 (account model, console sign-in, tag enforcement, Janitor): done, same-account mode — see [ADR 0006](decisions/0006-test-account-isolation.md)
- Real-product runs (separate test account, fixtures, CLI tools, scripts, wait): implemented — see [ADR 0007](decisions/0007-real-product-runs.md)
- Console test sessions (parallel fixtures, long runs, shared accounts): implemented — see [ADR 0008](decisions/0008-console-test-sessions.md)
- Cascading `lab.yaml` settings and run inputs bundles: implemented — see [ADR 0013](decisions/0013-cascading-lab-yaml.md)
- M5 (scheduled runs): implemented, not yet deployed — #20, [ADR 0014](decisions/0014-scheduled-runs.md) (proposed)
- M6 (aggregating repeated runs): implemented — #21, [ADR 0015](decisions/0015-aggregate-runs.md) (proposed); `aggregate.py`
- M7 (more use cases): doc-review, reproduce, workshop, permission implemented — #22, [ADR 0016](decisions/0016-more-use-cases.md) (proposed); demo recording not started
- Coding agents drive the CLI (account confirmation, approvals in advance, detached cloud runs, JSON output, Customer Agent preview, skill references): implemented — #36–#44, [ADR 0018](decisions/0018-coding-agents-drive-the-cli.md) (proposed); `preview.py`, `runlist.py`, `skill.py`
- One set of commands, backend in `lab.yaml` (no `cloud` prefix): implemented — #45, [ADR 0019](decisions/0019-backend-in-lab-yaml.md) (proposed); `cli.py`, `tail.py`
- Test-setup, agent, and harness findings apart from product findings, `blocked` goal, suggested fixes: implemented — #47, [ADR 0024](decisions/0024-test-setup-findings.md) (proposed); `categories.py`

## Customer Agent tools (M1)

| Tool | Module | Local backend | AgentCore backend (M3) |
|---|---|---|---|
| `search_guide`, `read_guide_section`, `list_guide_sections`, `open_guide_link` | `tools/guide.py` | httpx + BeautifulSoup | same |
| `run_cli` (aws; kubectl/helm if configured) | `tools/api_exec.py` | policy-checked subprocess | Code Interpreter (tools, and the AWS CLI if `target.aws_cli` pins one, installed at start; ADR 0021); a command stops below the client's read timeout, no retries (ADR 0022) |
| `use_browser` | `tools/browser.py` | Playwright + inner operator loop | AgentCore Browser; a lost connection is replaced by a new session on the next call, and the agent is told to sign in again (#64) |
| `sign_in_to_console` | `tools/console.py` | URL from the target credentials | sign-in Lambda (same account) or the assumed test-account credentials |
| `open_presigned_url` (ADR 0026) | `tools/presigned.py` | runs an allowlisted command like `run_cli`, opens the URL from its JSON output in the browser; the URL never reaches the model or evidence | same, with Code Interpreter and AgentCore Browser |
| `run_on_nodes` (if `node_commands`; ADR 0017) | `tools/node_command.py`, `tools/node_shell.py` | helper opens `aws ssm start-session` shells in a pseudo-terminal, one per node | same helper in Code Interpreter, plugin installed at start; one deadline per call below the client's read timeout (ADR 0022) |
| `open_shell`, `shell_send`, `close_shell` (ADR 0028) | `tools/shells.py`, `tools/shell_host.py` | helper runs the program in a pseudo-terminal as a detached subprocess; off unless `target.shells.local` | same helper as an asynchronous Code Interpreter command; each call is a short command below the read timeout |
| `build_image`, `get_image_build` (if `image_builds`; ADR 0029) | `tools/image_build.py` | zips the context, uploads it, and runs the test account's CodeBuild project (docker build and push) | same, the zip made in Code Interpreter |
| `sign_in_as_identity_center_user` (if `identity_center`; ADR 0030) | `tools/idc_signin.py` | reads the test user from Secrets Manager at start, fills the IdC sign-in pages (user name, password, TOTP) in Playwright | same, in AgentCore Browser |
| `run_script` (if `allow_scripts`) | `tools/scripts.py` | disabled | bash/python in Code Interpreter, below the client's read timeout like `run_cli` (ADR 0022) |
| `wait` | `tools/journal.py` | sleep within the time budget | same |
| `record_note`, `request_approval`, `finish` | `tools/journal.py` | terminal prompt | TBD |

## Settings and run inputs (ADR 0013)

![Test definitions: cascading lab.yaml](slides/architecture-2-lab-yaml.svg)

`lab.py` merges the `lab.yaml` files from a test directory's parents down to it (child
wins), resolves paths against the file that sets them, and checks the result
(`schemas/lab.schema.json`). Before a run, it copies the merged settings and every file
they name into one self-contained **inputs bundle**:

```
runs/<run_id>/inputs/
  lab.yaml        merged settings, paths relative to this folder (root: true)
  sources.json    the lab.yaml files merged and where each copied file came from (sha256)
  guide/ method.md workspace/<name>/     what the Customer Agent may use
  rubric.md references/ faults/          Judge or harness only
  fixtures/                              fixture parameter files
```

The runner, the Judge, and cloud runs read only the bundle. Agent and Judge views
(`lab.product_view`, `lab.charter_view`) are derived from it, so what each agent sees is
decided by key, not by folder.

## Run output

`runs/<run_id>/manifest.json` (schema: `schemas/manifest.schema.json`) lists every
evidence item and records the test (name, product tag, sha256 of `inputs/lab.yaml`),
guide versions (sha256), models, region, client versions (`conditions.clients`: `aws --version`,
and boto3/botocore in the sandbox; ADR 0021), outcome, token usage, and `context`: how often
the Customer Agent's conversation was summarized and after which turns (counts only).
`agent_transcript.jsonl` holds the Customer Agent's whole conversation for debugging: a
Strands `MessageAddedEvent` hook (`agents/customer_agent/transcript.py`) appends each
message as it is added, and the conversation manager appends a `summarized` (or
`truncated`) line when it reduces the context. It is never given to the Judge (D3). On
AgentCore the progress loop copies it to S3 when it grows.

The Customer Agent uses Strands' `SummarizingConversationManager`: nothing changes until
the model reports a context window overflow; then the oldest 40% of the messages, except
the task (pinned) and the last 20, are replaced by a summary that the same model writes
([ADR 0023](decisions/0023-customer-agent-conversation-manager.md)).

## Judge (M2)

Inputs: `manifest.json`, the charter from `inputs/lab.yaml` (its sha256 must match the
manifest), `inputs/rubric.md` and `inputs/references/` if present, guide snapshots,
evidence files.
Tools (`agents/judge/tools.py`, read-only): `list_evidence`, `read_evidence`,
`view_screenshot`, `search_guide`, `read_guide_section`. Output: `report.json`
(`schemas/report.schema.json`, findings per `schemas/finding.schema.json`) and
`report.md` rendered by `report.py` ([design.md](design.md#report-structure) structure).
`categories.py` splits findings into product findings and run findings (`test-setup`,
`agent`, `harness`); `report.py`, `runlist.py`, and `aggregate.py` count and list them
apart, and read a legacy `agent-failure` as `agent`
([ADR 0024](decisions/0024-test-setup-findings.md)).
`judge --rubric/--references/--inputs-from` re-judges with other files: they are copied to
`judge-inputs/<time>/`, the earlier `report.json` is kept as `report.<judged_at>.json`,
and `inputs/` and `evidence/` are never changed. Findings are problems only; promised values and other confirmations (`value_assessment`,
`confirmations`) are rendered apart and not counted by severity
([ADR 0020](decisions/0020-judge-output-and-human-review.md)).
A person's decisions on the findings go to `review.yaml` (`schemas/review.schema.json`,
`review.py`); `report.py`, `runlist.py`, and `aggregate.py` apply it on top of
`report.json`, which stays the Judge's output.

## Cloud (M3)

```
CLI (run, agentcore) ──upload inputs bundle──▶ s3://<bucket>/runs/<run_id>/inputs/
      │
      ├──InvokeAgentRuntime──▶ Customer Agent runtime ──▶ Code Interpreter (customer role)
      │                                     │                  └──▶ Browser (CDP)
      │                                     └──▶ s3://<bucket>/runs/<run_id>/
      └──InvokeAgentRuntime──▶ Judge runtime ──▶ reads runs/<run_id>/, writes report.*

The customer runtime downloads the inputs bundle and runs from it; there is no product
copy in the bucket.
```

The client drives the run (`cloud/client.py`). `start_run` uploads the inputs, writes
`runs/<run_id>/client.json` (judge, cleanup, Janitor target, masking), and starts the
Customer runtime. `finish_run` waits for `manifest.json`, invokes the Judge unless
`report.json` exists, downloads the run, and invokes the Janitor unless `janitor.json`
exists. It also writes `janitor.json` to S3, so `finish_run` can be repeated.
`run` on the `agentcore` backend calls both. `run --detach` calls only `start_run`, and
`finish` calls `finish_run` later. `status` reads the run's objects in S3
([ADR 0018](decisions/0018-coding-agents-drive-the-cli.md)).

`cli.py` resolves the backend for `run` and `cleanup` from `backend` in the merged
`lab.yaml` (default `local`), or `--local` / `--agentcore`, and rejects options of the
other backend. `status`, `finish`, `fetch`, and `schedule` always call the platform;
`tail` reads a local run's journal when there is one (`tail.py`), else the copy in S3
([ADR 0019](decisions/0019-backend-in-lab-yaml.md)).

Stack: `infra/platform` (`CustomerAgentLabPlatform`). Bundle: built by the CDK app when
the sources changed (`make bundle` forces it).

## Scheduled runs (M5, ADR 0014)

```
EventBridge Scheduler (group customer-agent-lab) ──StartExecution──▶ ScheduledRun state machine
  start: copy schedules/<name>/inputs/ to runs/<run_id>/inputs/, start the Customer runtime
  poll_run (every 2 min) ─▶ judge (Judge runtime, async) ─▶ poll_judge (every 1 min)
  cleanup (Janitor Lambda) ─▶ record (schedules/<name>/runs/<run_id>.json)
```

One orchestrator Lambda (`lambdas/scheduled_run.py`) runs every step. A failed step goes
to `cleanup` and `record`. `start` skips the run when 2 scheduled runs are in progress.
`schedule create` uploads the snapshot and `schedule.json` (model, approval,
Janitor target, timeout), then creates the schedule with an end date.

## Account model and cleanup (M4)

- `target.account_role_arn` omitted: the platform's `CustomerRole` is the customer (same
  account). Set: the local runner and the AgentCore Customer runtime both assume it (see
  [Test accounts](#test-accounts-adr-0007)).
- `CustomerRole` denies `s3:CreateBucket` without `product` and `run_id` request tags (D12).
- Sign-in Lambda (`lambdas/signin_url.py`): assumes `CustomerRole` (session `cal-<run_id>`)
  and returns a console login URL to the `sign_in_to_console` tool only.
- Janitor (`lambdas/janitor.py`): after each run (`janitor.json` in the run directory) and
  every 6 h (TTL sweep, 24 h). Deletes only `<prefix>-*` buckets of the run, or old ones with
  a `run_id` tag; untagged ones are reported. Also HyperPod clusters and CloudFormation
  stacks by `run_id` tag, in test accounts listed in `infra/platform/targets.json`.

## Test accounts (ADR 0007)

```
platform account                                  test account (infra/test_account)
  Customer runtime ──AssumeRole──▶ customer-agent-lab-customer ──creds per command──▶ sandbox
  Janitor Lambda  ──AssumeRole──▶ customer-agent-lab-janitor
```

Fixtures (`fixtures` in the merged settings; every one defined is created) are
CloudFormation stacks the runner creates in the test account before the agent starts;
their outputs go into the prompt. A test may name a `rubric` (Judge) and a
`working_method` (working method only, no product knowledge).
