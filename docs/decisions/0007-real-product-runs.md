# 0007: Running real products in a separate test account

- Status: accepted; the `CreateStack` tag denies are removed by [ADR 0027](0027-attribute-runs-from-cloudtrail.md); where fixtures, the rubric, and the working method are defined is superseded by [ADR 0013](0013-cascading-lab-yaml.md) (explicit paths in `lab.yaml`; defined fixtures are used)
- Date: 2026-12-14

## Context

The first real product is a cluster service whose setup creates VPCs, Kubernetes clusters,
IAM roles, and instances through CloudFormation, takes 25–40 minutes, and costs money per
hour. The M4 platform cannot run it: the customer role allows only S3 on `cal-*`, the
AgentCore backend rejects `account_role_arn`, the Janitor deletes only buckets, the
sandbox has no `kubectl`/`helm`, and runtime lifetimes are 1–2 hours.

Creating IAM roles must not happen in the platform account, so these runs use a dedicated
test account (ADR 0006 option "set").

Project owners also have internal testing know-how (how to stand up a disposable cluster,
how to write findings). Giving it to the Customer Agent would hide exactly the
documentation gaps the agent exists to find.

## Decisions

### Cross-account on AgentCore
The customer runtime assumes `target.account_role_arn` (session name `cal-<run_id>`) and
passes the temporary credentials to each sandbox command as environment variables. They
are refreshed before expiry. They never reach the model or evidence: the shell command is
not recorded, and output is masked (credential patterns are always redacted). Console
sign-in uses the same credentials to build the login URL inside the runner; the platform's
sign-in Lambda is only for same-account mode. The platform lists the roles it may assume
(CDK context `targetRoleArns`); the runtime role gets `sts:AssumeRole` on exactly those.

### Test-account stack (`infra/test_account/`)
Plain CloudFormation (D8), deployed into each test account:
- **Customer role**: customer-equivalent. For cluster products this is broad (AWS
  managed `AdministratorAccess`), because the official setup templates create IAM roles.
  Guardrails as explicit denies: no Organizations/account/billing changes, no IAM users,
  access keys, or login profiles, no changes to CloudTrail, Budgets, or this stack's own
  roles, no account-level S3 public access changes, and no `cloudformation:CreateStack`
  without `product` and `run_id` request tags (D12).
- **Janitor role**: trusted only by the platform Janitor's role; broad enough to delete
  stacks; the Janitor code decides what to delete.
- A monthly cost Budget with an optional notification email.

Both roles trust only principals given as parameters (the platform's customer runtime and
Janitor roles, and optionally the test account itself for local runs).

### Janitor covers cluster products
Resource types: SageMaker HyperPod clusters, CloudFormation stacks, and S3 buckets, in
that order. In a dedicated test account, the `run_id` tag decides (the name prefix
applies to buckets only). Stack deletion is asynchronous: the Janitor starts it, reports
`deleting`, and a later sweep reports what remains. The Lambda assumes a test-account
Janitor role taken from its own allowlist (environment), never from the event.
CloudWatch Logs log groups that services create for a run (EKS control plane, Lambda,
HyperPod node logs) are deliberately left in place. Feature teams use them as evidence when
they investigate findings.

### Platform tools in the sandbox
`target.cli_tools` (for example `[kubectl, helm]`) are installed into the Code Interpreter
session when the run starts, from the projects' official release URLs at pinned versions,
with SHA-256 verification. `run_aws_cli` becomes `run_cli`: it accepts `aws` plus the
configured tools, with the same file-path rules. Commands that open listeners or proxies
(`kubectl port-forward`/`proxy`, `helm serve`-like plugins) are denied.

### Customer-written scripts
With `target.allow_scripts`, the agent gets `run_script` (bash or python, up to 30
minutes) in the Code Interpreter, with the same credentials and tools as `run_cli`.
Customers script polling and summaries, so this keeps the persona realistic. Arbitrary
code cannot be policy-checked like single commands; containment is the sandbox, the
dedicated test account, and short-lived credentials, and every script is recorded in full
as evidence. It is never enabled on the local backend (the operator's machine). Egress
filtering (VPC mode) is the next hardening step.

### Long operations
A `wait` tool lets the agent pause for up to 30 minutes while something is being created,
instead of polling with model calls. Runtime maximum lifetime is 8 hours, and Code
Interpreter and Browser sessions get the run's time budget.

### Fixtures: preconditions the harness prepares
A charter may list `fixtures`. A fixture is a CloudFormation stack the runner creates in the
test account before the Customer Agent starts (template URL and parameter file in the
product directory, tagged with `product` and `run_id`). Its outputs are given to the agent
as "your existing environment". The Janitor deletes it with the run. Use a fixture when the
product's setup is not what the charter tests; when setup *is* the subject, the agent does
it from the guide.

A fixture is a shortcut, not a boundary. Anything a real customer could do to reach the
state a test needs (create another cluster, pick an older release, change settings) the
Customer Agent may do as well, using the guide. Charters state the state to reach and leave
that room. They do not forbid the steps a customer would take to get there. If the agent
cannot reach the state from public information, that is a finding about the product.

### Insider know-how stays out of the Customer Agent
- Rig-building know-how goes into fixtures and the Janitor.
- Findings and severity conventions go into the Judge: a product directory may provide
  `rubrics/<purpose>.md`, which replaces the built-in rubric.
- Only working method (how to explore, record, and keep evidence) may be given to the
  Customer Agent, via an optional `agent_method.md` in the product directory. It must not
  contain product knowledge beyond the guide.

### Private products live outside the repository
Product directories for non-public work are kept outside this repository (D13) and passed
by path; the cloud CLI uploads them to the platform bucket as usual.

## Consequences
- In a dedicated test account the customer is close to an administrator; isolation is the
  account boundary, the Budget, per-run limits, and the Janitor.
- Credentials exist inside the sandbox process for the length of a command. The sandbox
  is single-run and single-tenant.
- The CreateStack tag rule does not cover resources created by direct API calls; the
  Janitor reports untagged leftovers for manual review.
