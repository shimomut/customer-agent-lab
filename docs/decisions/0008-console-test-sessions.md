# 0008: Scripted console test sessions and shared accounts

- Status: accepted; untagged console stacks no longer need `UntaggedStackNamePatterns` ([ADR 0027](0027-attribute-runs-from-cloudtrail.md)); charter rubrics and budget overrides are now `rubric` (a path) and `budget` in a test's `lab.yaml` ([ADR 0013](0013-cascading-lab-yaml.md))
- Date: 2026-12-14

## Context

The next product test is a console feature. The feature team wrote a test plan for a
testing session: 20 cases with steps and expected outcomes, run on five prepared
clusters. Running it with this framework needs things ADR 0007 did not cover:

- Several fixtures, one of which must be created in another fixture's VPC.
- Expected outcomes that the Judge needs but the Customer Agent should not see. An agent
  that knows the expected text tends to report it.
- A session of five to six hours with long waits, many more model calls than the default
  turn limit, and a context window that drops older messages.
- Two browser tabs on the same page, and links that open new tabs.
- Stacks the product console creates on the customer's behalf (one per add-on,
  named after the parent resource). They do not carry the run tags.
- The feature is shown only to specific accounts, and the account for this test also
  hosts the platform and other workloads. ADR 0007 keeps such tests out of the platform
  account. Here that is not possible.

## Decisions

### Fixtures: parallel, with dependencies
Independent fixtures are created in parallel. A parameter value may use
`{fixture:<name>.<OutputKey>}`. The fixture then starts once `<name>` is ready. An explicit
`depends_on` list is also accepted. The cloud client's wait and the sandbox session
lifetimes include the longest chain of fixture timeouts, because the agent's time budget
starts only after the fixtures are ready.

### Charter-level rubric and budget
- `rubric: <name>` selects `rubrics/<name>.md` in the product directory for the Judge. It
  replaces the product's `rubrics/<purpose>.md`. Expected outcomes of a test plan go here.
  The guide holds the steps only.
- `budget` overrides the product's `max_minutes_per_run` and `max_total_tokens_per_run`,
  and sets `max_turns` (default 150), for this charter only.

### Long sessions
- A `progress` note kind, and a `review_my_notes` tool that returns the agent's own notes.
  This lets the agent recover its place after older messages leave the context window.
  It returns only what the agent itself recorded, so no harness or Judge data leaks in.
- The browser tool can open tabs and switch between them (`new_tab`, `switch_tab`). The
  page state lists the open tabs when there is more than one.

### Console-created stacks
In run mode, the Janitor also deletes a root stack that has no `run_id` tag if its name
contains the fixture stack prefix `cal` as a token and the run's short id as a token (for example
`console-cal-hp-a-<short>-addon`). The fixture stack prefix is the same in every
platform deployment; the bucket prefix is not, so it is not used here. Such stacks are deleted first, because they
depend on the run's tagged stacks. The test-account template gets
`UntaggedStackNamePatterns`, which exempts such names from the CreateStack tag rule. The
console cannot add our tags to stacks it creates.

### Shared-account mode
When a test must run in an account that also holds other workloads, the test-account
template is deployed there with:
- `MutableStackNamePatterns`: the customer may change or delete only stacks whose names
  match (the run's fixtures and the stacks a console creates for them).
- `ProtectedResourceArns`: read-only access to the listed resources (other workloads'
  resources, and the platform's own roles, bucket, functions, and
  AgentCore resources).
- `RequireRunTagForClusterChanges`: cluster mutations require a `run_id` tag.

The charter also forbids touching anything outside the run. These denies are a safety
net, not the main boundary. A dedicated account is still preferred. Use this mode only
when the product gives no other choice, and record why in the product definition.

## Consequences
- Resources a console creates outside stacks (for example one attached by
  hand) are not covered by the name rule. The Janitor reports nothing for them, so check
  the account after the run.
- In shared-account mode the customer role still has broad rights on resources that are
  not on the protected list. Keep the list current with what the account holds.
