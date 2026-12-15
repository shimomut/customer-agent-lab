# 0011: Fault injection by the harness

- Status: accepted; faults are now defined and triggered in one place, and every fault defined is used ([ADR 0013](0013-cascading-lab-yaml.md))
- Date: 2026-12-15

## Context

Some tests need conditions a real customer would not create on purpose: a hardware error
on a node, a failing health check, an instance that disappears. Fixtures (ADR 0007) only
create CloudFormation stacks before the run. Giving the Customer Agent the procedure to
cause such a condition would break the customer's point of view, which is the reason this
framework exists (D3, ADR 0007). So would telling it what is about to happen.

## Decision

### Faults are product configuration, run by the harness
- `product.yaml` defines named faults under `faults`. Each fault has:
  - `script`: a file under `faults/` in the product directory. `.py` runs with the
    harness's Python, which has boto3. `.sh` runs with bash.
  - `description`: what the fault does. Only the Judge sees it.
  - `timeout_minutes`.
  - `high_impact`: if true, the operator must approve each injection.
- The harness runs the script in a subprocess, with the test account's customer
  credentials (the same identity that creates fixtures) and these environment variables:
  - `CAL_RUN_ID`, `CAL_RUN_ID_SHORT`, `CAL_REGION`
  - `CAL_TAGS` (JSON). The script must put these tags on anything it creates, so the
    Janitor cleans it up.
  - `CAL_FIXTURES` (JSON: the fixtures' outputs)
  - `CAL_FAULT`: the fault's name
- Like fixtures, faults need a dedicated test account (`target.account_role_arn`).
- `faults/` is harness-only. Guide files and the workspace may not point there.

### Charters decide when
A charter lists the faults it uses:

```yaml
faults:
  - name: node-failure
    after_minutes: 20        # the harness triggers it 20 minutes into the agent's session
  - name: bad-health-check
    agent_can_trigger: true  # the agent may call trigger_fault("bad-health-check")
```

- A timed fault fires once, measured from the start of the agent's session; fixture time
  does not count.
- With `agent_can_trigger`, the agent gets a `trigger_fault(name, reason)` tool. Its
  description lists the fault names only. The tool returns only whether the request was
  accepted, never the script, its description, or its output. Use this when the persona
  would plausibly trigger the condition (a resilience test, a game day). Otherwise use
  `after_minutes`.
- Each fault runs at most once per run.

### Evidence and approval
- Every injection is recorded as a `fault` evidence item, with masked script output,
  exit code, trigger, and description. The Judge sees it in the evidence list. The
  Customer Agent does not, because it never reads the journal or the manifest.
- The Judge is told that `fault` items are conditions the harness created on purpose. It
  judges how the product and the guide helped the customer notice the condition and
  recover. It does not report the fault itself as a product bug.
- `high_impact` faults go through the run's approval provider: the terminal for local
  runs, `--approve` for cloud runs. A denied or failed injection is recorded and the run
  continues.

## Consequences

- Fault scripts are code that product authors write, run with test-account credentials.
  Review them like fixture templates. The dedicated test account, the Budget, and the
  Janitor still bound what they can do.
- Triggers by time and by agent cover the first use cases. Triggering on a specific step
  ("after the cluster is ready") needs the harness to understand the agent's progress,
  so it is left for later.
