# 0006: Test account model, console sign-in, tag enforcement, cleanup (M4)

- Status: accepted; the AgentCore backend's rejection of `account_role_arn` is superseded by [ADR 0007](0007-real-product-runs.md) (cross-account on AgentCore)
- Date: 2026-12-09

## Context

The design (former HANDOFF.md §4) separates the **platform account** (runtimes, Bedrock calls, evidence bucket)
from the **test account** (the customer-equivalent role and whatever the Customer Agent
creates while using the product). The product itself is an AWS service and belongs to
neither. Separation keeps agent mistakes away from the platform and lets the test account
carry its own SCPs and Budgets.

The project owner wants separation to be **configurable**, with **same-account operation
allowed**, and the project currently runs in a single account.

## Decisions

### Account model is a product setting
- `target.account_role_arn` omitted: the customer role is the platform's own
  `CustomerRole` (same account). This is the current mode.
- `target.account_role_arn` set: the run assumes that role (same or another account).
  The local backend supports this now (AssumeRole from `--target-profile`). The AgentCore
  backend rejects it with a clear error until cross-account execution is implemented:
  Code Interpreter commands run with the interpreter's execution role, so a cross-account
  role needs either an interpreter whose role chains into the target, or credentials
  passed into the sandbox. That choice is deferred.

Even in same-account mode, the customer role is separate from every platform role.

### Same-account safety rules
- Customer permissions are scoped to resources named `<resource_name_prefix>-*`
  (`cal-*` for the example) and can never make S3 data public.
- Tag enforcement (D12) is done with IAM: `s3:CreateBucket` is denied unless the request
  carries `product` and `run_id` tags (`aws:RequestTag`). AgentCore Policy cannot do this
  here because it only governs tool calls through a Gateway (ADR 0004).
- The Janitor deletes only resources that match the prefix **and** belong to the run
  (tag `run_id`, or the run id in the name). The TTL sweep deletes only prefixed resources
  that carry a `run_id` tag and are older than the TTL; untagged prefixed resources are
  reported, never deleted.
- Account-wide controls (SCPs, Budgets) cannot be used as per-test limits in this mode;
  per-run time/turn/token limits are the primary brake.
- The customer can list every bucket name in the account (`s3:ListAllMyBuckets`, needed by
  the console), so names of unrelated buckets can appear in evidence. Another reason to use
  a dedicated account.
- Verified 2026-12-11: `CreateBucket` without both tags is denied; with both tags in
  `CreateBucketConfiguration` it succeeds (AWS CLI 2.33 in the Code Interpreter).

### Console sign-in (D11)
A sign-in Lambda assumes the customer role and exchanges the temporary credentials for a
console sign-in token (federation endpoint, POST). Because the Lambda's own credentials are
role credentials, this is role chaining: the console session lasts at most one hour and
`SessionDuration` is not sent. The login URL is valid for 15 minutes and is a bearer
secret: it is returned only to the `sign_in_to_console` tool, which opens it in the browser,
registers it with the evidence masker, and never returns it to the model or writes it to
evidence. The Lambda accepts only a run id and an `https://*.console.aws.amazon.com`
destination; the role it can assume is fixed by its environment and IAM policy, so callers
cannot choose a role. Only the Customer Agent runtime may invoke it.

Whether console sign-in works inside AgentCore Browser was undocumented (ADR 0004).
Verified 2026-12-11: the federation login lands on Console Home, and the S3 console lists
buckets as the customer role. The console shows the account ID as `1234-5678-9012`, so the
masker also masks that form.

### Janitor (D5)
Deterministic code, deployed as a Lambda and also usable from the CLI. Invoked per run
after judging (`run_id`), and every 6 hours by an EventBridge rule (TTL sweep, 24 h).
S3 is the only resource type handled so far; other tagged resource types are reported.

### Lambdas live in the package
The Janitor and sign-in handlers are modules in `customer_agent_lab/lambdas/` and are
deployed from `src/` (they import only the standard library and boto3). This supersedes the
top-level `lambdas/` directory planned in ADR 0001, so the CLI can reuse the Janitor logic.

### Network restriction
Not tightened in this milestone. Options, recorded for later: Browser enterprise policies
(`URLBlocklist`/`URLAllowlist`), VPC mode with security groups and a network firewall, or
the Strands Box template (preview) for runtime egress allowlists.
