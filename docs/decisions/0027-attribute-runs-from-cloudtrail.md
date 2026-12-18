# 0027: Attribute what a run created from CloudTrail, not only from tags

- Status: accepted
- Date: 2026-12-18
- Issue: #67 (follows #63)

## Context

D12 says every resource a test creates carries `product` and `run_id` tags, and that
creates without them are denied. In practice this had two costs:

- **The agent left the customer's path.** Console wizards, one-click setup, and products
  that create resources for the customer have no tag fields (ADR 0008). An agent that
  expects untagged creates to fail avoids those flows, so the paths customers use most went
  untested.
- **Untagged resources leaked.** The test account enforced tags only on CloudFormation
  `CreateStack` (ADR 0007). Resources from direct API calls or the console could stay
  untagged, and the Janitor could only report them.

The operator decided (2026-12-18): let the customer create resources their own way; the
Janitor may delete anything created within the run; do not deny high-cost creates in IAM
(approvals, Budgets, per-run limits, and the Janitor guard them); remove the create-time
tag denies once attribution works.

What CloudTrail offers (public documentation, checked 2026-12-18):

- Management events are delivered "within an average of about 5 minutes", without a
  guarantee. `LookupEvents` returns management events of one region for 90 days, two
  requests per second, one lookup attribute per call, 50 events per page. IAM events are
  in us-east-1.
- An assumed-role session's events carry `assumed-role/<role>/<session name>`. Calls that
  services make with the caller's credentials (forward access sessions, CloudFormation
  without a service role) keep the caller's identity, with `invokedBy`.
- When a service assumes a role passed to it, its events do not link back to the caller.
- `responseElements` is null for calls without a response and omitted above 100 KB.
- `SourceIdentity` persists across role chaining, but a session that sets it can only
  assume roles whose trust policy allows `sts:SetSourceIdentity`. Roles a customer creates
  from a guide do not, so setting it would break customer flows.

## Decision

### Attribution

Runs act through role sessions named `cal-<run_id>` (the customer role, and the console
sign-in). The Janitor reads the write events of the run's window (from 10 minutes before
the run id's time until now) in the run's region and in us-east-1, and attributes:

1. every successful event of a `cal-<run_id>` session;
2. events whose session issuer is a role the run created (`CreateRole`), transitively.

From create calls (`Create*`, `Run*`, `Allocate*`, `Copy*`, `Import*`, `Register*`,
`Request*`) it takes the created resource's ARN: an ARN in the response whose key names
the created thing (`TrainingJobArn` for `CreateTrainingJob`, `role.arn` for `CreateRole`,
`StackId` for `CreateStack`), plus instance IDs of `RunInstances` and bucket names of
`CreateBucket`. Other ARNs in a response (a parent cluster, a role passed in) are never
taken, so a run cannot claim what it did not create. Create calls without such an ARN are
reported as `unattributed_creates`.

### Cleanup

- The Janitor tags attributed resources with the run's `run_id` (and its `deployment`)
  through the Resource Groups Tagging API, before its tag-based planners run, so they are
  deleted like tagged ones. It never re-tags a resource that carries another run's
  `run_id` or another deployment's tag. Resources the tagging API cannot tag are reported.
- IAM roles the run created are deleted directly, last (policies detached first).
- Resources that services create on their own (instances of a HyperPod cluster, a
  domain's EFS) are not attributed; they go with their parent, or need a per-service rule
  in the Janitor.
- The TTL sweep attributes again over `ttl_hours` plus 24 hours, to catch late events. A
  sweep only attributes sessions of its own deployment's customer role
  (`<NamePrefix>-customer`, derived from the Janitor role), so deployments sharing a test
  account never claim each other's runs.
- `janitor.json` lists what was attributed (`attributed`) and what could not be
  (`unattributed_creates`); `report.md` shows both under *Cleanup*.

### Denies

- The test-account template no longer denies `CreateStack` without `run_id` and `product`
  tags. `UntaggedStackNamePatterns` stays as an unused parameter so existing parameter
  files deploy.
- Account, billing, audit, long-lived credential, protected-resource, and shared-account
  cluster rules stay.
- The same-account customer role (ADR 0006) keeps its tag condition on `CreateBucket`:
  that role is the Code Interpreter's execution role, whose sessions are not named for the
  run, so its creates cannot be attributed.
- No IAM deny for high-cost creates.

The Customer Agent is told that untagged creates are allowed and that the harness cleans
up, and to tag when the request accepts tags (tags still help the sweep and cost tracking).

## Consequences

- D12 changes from "create operations without tags are denied" to "resources are tagged
  where the request allows it; the Janitor attributes the rest from CloudTrail".
- A Janitor run right after a short run may miss events not delivered yet; the sweep picks
  them up. Cleanup of untagged resources can lag by up to the sweep interval.
- The Janitor needs `cloudtrail:LookupEvents`, `tag:TagResources`, and IAM role deletion in
  test accounts; its test-account role already has them. A redeploy of the test-account
  stack removes the `CreateStack` denies.
- Resources created through pre-existing roles passed to services, and resources services
  create themselves, still need their parents' cleanup or a per-service rule.
