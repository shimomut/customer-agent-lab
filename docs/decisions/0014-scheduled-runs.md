# 0014: Scheduled cloud runs and a one-step platform deploy (M5)

- Status: proposed; `cloud schedule ...` is `schedule ...` since [ADR 0019](0019-backend-in-lab-yaml.md), and `cloud run` is `run` on the `agentcore` backend
- Date: 2026-12-16
- Issue: #20

## Context

A cloud run is driven by the operator's machine. `cloud run` uploads the test's inputs
bundle (ADR 0013), starts the Customer runtime, polls S3 for the manifest, calls the
Judge runtime and waits for it, downloads the run, and invokes the Janitor. Nothing runs
a test again unless someone types the command. M5 asks for scheduled runs that need no
operator at run time and no redeploy to add a schedule (D9).

The platform also needs `make bundle` before `cdk deploy`. The Makefile targets run it,
but `cdk deploy` on its own deploys whatever stale bundle is in `build/`.

## Decision

### Orchestration on the server: a Step Functions state machine
- A schedule starts one execution of a platform state machine (`ScheduledRun`). Its
  steps are those of `cloud run`, done by one orchestrator Lambda (standard library and
  boto3, ADR 0006) with an `action` per step:
  1. `start`: read the schedule's stored bundle, check the limits below, copy it to
     `runs/<run_id>/inputs/`, and start the Customer runtime (asynchronous, as today).
  2. `poll_run`: has `manifest.json` or `error.json` appeared? The state machine waits
     and polls, up to the run's time budget plus setup and a margin.
  3. `judge`: start the Judge runtime in a new asynchronous mode, then poll for
     `report.json` (or `judge_error.json`). The synchronous mode stays for `cloud run`.
  4. `cleanup`: invoke the Janitor Lambda with the run's target (#26, #28).
  5. `record`: write `schedules/<name>/runs/<run_id>.json` (outcome, goal, findings
     count), so `cloud schedule show` can list recent runs.
  A failed step still runs `cleanup` and `record`.
- Why a state machine: a run takes minutes to hours, and Lambda stops after 15 minutes.
  Waiting in Step Functions costs nothing while the run is in progress. Neither runtime
  needs permission to invoke the other, so the Customer and Judge stay separate (D3).

### Schedules are data, created by the operator
- `customer-agent-lab cloud schedule create <test_dir> --expression 'cron(...)'` bundles
  the test as `cloud run` does, uploads it to `schedules/<name>/inputs/` with
  `schedules/<name>/schedule.json` (model, standing approval, Janitor target), and
  creates an EventBridge Scheduler schedule in the platform's schedule group. Its target
  is the state machine, and its input is `{"schedule": "<name>"}`. No redeploy is needed.
- The bundle is a snapshot taken at `create` time. Editing the test does not change
  future runs until the operator runs `create --replace`. A scheduled run is
  reproducible from what was scheduled.
- `cloud schedule list | show <name> | delete <name>` manage them. `lab.yaml` can set
  `cloud.schedule` (expression, days, timezone) as defaults for `create`, like the other
  `cloud:` options. A standing approval is only taken from the command line, so it is
  always given on purpose.

### Cost and safety limits
- Frequency: at most 4 runs per day per schedule. A `rate()` expression must be 6 hours
  or longer. A `cron()` expression needs a single minute and at most 4 hours, with no `*`
  or `/` in either field. The CLI checks this.
- Lifetime: every schedule has an end date, 30 days by default and 90 at most. A
  forgotten schedule stops by itself.
- Count: at most 10 schedules per platform deployment (CLI check).
- Concurrency: the `start` step skips a run when 2 scheduled runs are already in
  progress. It records `skipped` instead. This is enforced on the server, so schedules
  made outside the CLI are limited too.
- Approvals: a scheduled run has no terminal. `require_approval` actions and high-impact
  faults are denied, unless the schedule stores a standing approval (`--approve`, as for
  `cloud run`). That approval is recorded in every run.
- The per-run limits (time, turns, tokens) and the test account's Budget apply as for
  every run. Runs carry `product` and `run_id` tags (D12). The Janitor sweep still covers
  anything a failed run leaves behind.
- Permissions: the schedule role can only start this state machine. The orchestrator can
  read `schedules/*`, write `runs/*` and `schedules/*/runs/*`, invoke the two runtimes and
  the Janitor, and list the state machine's executions.

### One-step deploy
- The CDK app builds the runtime and Lambda bundle itself when it is missing or out of
  date. A stamp in `build/` holds the sha256 of the sources, the lock file, and the build
  script. `cdk deploy` alone therefore deploys current code. `CAL_SKIP_BUNDLE=1` skips the
  check (for example in CI synth without network). The Makefile targets keep working.

## Consequences

- `cloud run` and scheduled runs share the runtimes and the Janitor, but they have two
  orchestrators: the CLI and the state machine. Moving `cloud run` onto the state machine
  later would leave one.
- Reports of scheduled runs stay in S3 (`runs/<run_id>/`) until someone fetches them
  (`cloud fetch`, `cloud schedule show`). Notifications (for example SNS on new high
  findings) are out of scope here.
- Aggregating repeated runs (confidence over runs) is M6 (#21). Scheduled runs feed it.

## To verify on the first deploy

- The Lambda Python 3.12 runtime's boto3 includes the `bedrock-agentcore` data-plane
  client (`invoke_agent_runtime`). If it does not, bundle a current boto3 with the Lambda
  code. That is still standard library and boto3 only (ADR 0006).
- One scheduled execution runs end to end, and a third concurrent one is skipped.
