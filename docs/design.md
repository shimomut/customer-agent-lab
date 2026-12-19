# Design

This document explains why customer-agent-lab is built the way it is: its purpose, its core
principles, and the terms it uses. See [architecture.md](architecture.md) for how it is built,
[ADR 0000](decisions/0000-founding-decisions.md) for the founding decisions (D1–D14), and
`docs/decisions/` for every later decision.

## Purpose

customer-agent-lab is **a multi-agent system that uses a product from the customer's point of
view, with a goal in mind, and independently evaluates the results**. It has two agents
with separate roles:

- **Customer Agent**: pursues the goal through both APIs and a web browser, and collects evidence.
- **Judge**: reviews only the evidence, the charter, and the guide, and writes a detailed
  report with severity ratings.

The two agents never talk to each other. The Customer Agent hands off evidence, and the
Judge evaluates it (D3). Ordinary code, not an agent, does deterministic work such as cleanup (D5).

The same Customer Agent may run as several parallel sessions, for example one per persona
or one per repeat. The work is split into more agents only when there is a clear need (D6).

- **Inputs**: a test instruction (a *charter*), the user guide, and access to a test account.
- **Output**: a detailed report with severity ratings, backed by evidence (screenshots,
  logs, traces).

The platform is **Amazon Bedrock AgentCore**. The project also aims to give hands-on
experience with AgentCore's capabilities (Runtime, Browser, Code Interpreter, Memory,
Gateway, Identity, Policy, Observability, Evaluations).

### Use cases

The first use case is product testing. The same framework is meant to support the others too:

| Use case | Description |
|---|---|
| Product testing | Give a persona and a goal; check whether the goal can be achieved |
| Documentation quality review | Measure how complete the documentation is by whether the goal can be achieved using only the guide |
| Issue reproduction | Reproduce a reported situation and capture reproduction steps and evidence |
| Demo video recording | Explore → script → record → edit |
| Workshop pre-validation | Run through a workshop as an attendee; find where people get stuck and how long it takes |
| Permission verification | Act as a low-privilege user and confirm that forbidden operations really are forbidden |

Only three things change from one use case to another: **the charter**, **the Judge's
rubric**, and **the output format**. `charter.purpose` selects the rubric and the output format: all
of them have built-in ones ([ADR 0016](decisions/0016-more-use-cases.md)). For demo video
recording, the run is the rehearsal; takes are recorded with `customer-agent-lab demo`
([ADR 0031](decisions/0031-demo-video-recording.md)).

## Core principles

### Give a charter, not a step-by-step script (exploratory testing)

Fixed, detailed test steps keep the agent from adapting. A test instruction is therefore a
**charter**, not a script:

- Persona (for example, an engineer using this service for the first time)
- What they want to achieve
- The value the product promises, to check that a customer can actually experience it
- Focus areas (optional)
- Rough flow (optional)
- Constraints (budget, time, forbidden actions)
- Exit criteria (goal achieved, stuck, budget exhausted)

The agent repeats a loop: plan, try, observe, revise the plan. That is also why there is no
up-front planner that breaks the charter into detailed test cases (D4).

### Rigor comes from the record, not from the script

- The pass criterion is **whether the goal was achieved**, not whether particular steps were followed.
- The record also shows where the agent got stuck, how often it had to guess beyond the
  guide, elapsed time, and cost.
- Reproduction steps are written afterwards from the execution trace.
- The same charter runs several times, or with several personas. Issues that recur are
  high-confidence findings.

### Enforce the customer's point of view by design

Prompt instructions alone are not enough. The boundaries are enforced technically:

- **Network**: traffic goes only to public AWS endpoints (or a stage endpoint configured outside the
  repository, D13) and explicitly allowed documentation sites.
- **Tools**: no internal tools or data sources are registered.
- **Basis for judgment**: only the provided guide and the actual responses of the UI and
  APIs. If the agent can proceed only by filling gaps with the model's prior knowledge,
  that is recorded as a documentation gap.
- **Permissions**: only the IAM permissions a customer would have.

## Findings and severity

Severity reflects **impact on the goal**. The Judge's rubric
(`src/customer_agent_lab/agents/judge/rubrics/<purpose>.md`) holds the current severity
table. The finding format is defined in `schemas/finding.schema.json`.

- Findings are for problems only. Behavior that worked as promised is reported as
  confirmed behavior, outside the findings.
- Categories say what a finding is about. `bug`, `documentation`, `ux`, `security`, and
  `cost` are about the product. `test-setup` (a gap in the test's settings or test
  account: `lab.yaml`, role permissions, `allowed_domains`, information missing from the
  charter or guide, a denied approval), `agent` (a mistake of the Customer Agent), and
  `harness` (a defect of the framework's tools) are about the run. Run findings are not
  counted with the product findings, in a report or an aggregate, and are listed in their
  own section ([ADR 0024](decisions/0024-test-setup-findings.md)).
- Each `test-setup` finding has a `suggested_fix`: where (`lab_yaml`, `test_account`, or
  `cli_option`), the key, and the change. Applying it is the user's decision; nothing
  changes a test automatically.
- `goal_achieved` is `yes`, `partially`, `no`, or `blocked`. `blocked` means a gap in the
  test setup kept the goal from being evaluated; `goal_assessment` says how far the
  customer got.
- A single run gives at most `medium` confidence. `high` confidence requires a finding to
  recur across runs or to be confirmed by a human.
- A human should confirm critical and high findings before they are final, to guard
  against Judge mistakes. The person records that, and any severity change or dismissal,
  in the run's `review.yaml`. The report, `runs`, and `aggregate` apply it; the Judge's
  `report.json` is never edited
  ([ADR 0020](decisions/0020-judge-output-and-human-review.md)).

## Report structure

1. Summary: whether the goal was achieved, product findings by severity, run findings by
   category, elapsed time and cost, number of runs, and whether the Customer Agent's
   context was summarized ([ADR 0023](decisions/0023-customer-agent-conversation-manager.md))
2. Run conditions: test, settings and guide versions, models, region, stage, client
   versions (AWS CLI, SDK). An old client is a run condition, not a product finding
   ([ADR 0021](decisions/0021-pin-the-aws-cli.md))
3. Product findings, ordered by severity
4. Details of each product finding
5. Test setup, agent, and harness: findings about the run, with the suggested fixes of
   `test-setup` findings ([ADR 0024](decisions/0024-test-setup-findings.md))
6. Confirmed behavior: promised values the customer experienced, and other behavior the
   evidence shows working (not findings, not counted by severity;
   [ADR 0020](decisions/0020-judge-output-and-human-review.md)). Then *Not tested*: guide
   steps the run could not perform and why (no tool for it, not allowed by the test, out of
   time), so the report shows where its coverage ends (#76)
7. Exploration log: where the agent got stuck, where it guessed, failures on the run's side
8. Appendix: evidence list, links to traces

## Glossary

| Term | Meaning |
|---|---|
| `lab.yaml` | A settings file at any directory level; files are merged from the top down and the child wins (ADR 0013) |
| Test (test directory) | A directory whose merged `lab.yaml` settings are complete; the unit of `run`. The word applies to every use case (documentation review, reproduction, workshops, permissions), not only product testing, so a `test-setup` finding is a gap in any test directory's setup |
| Charter | The `charter:` section of a test: an instruction that combines a persona, goal, value, constraints, and exit criteria |
| Guide | The public documentation the Customer Agent may read; its only sanctioned source of product knowledge |
| Working method, Workspace | How the persona works, and the persona's own files: also given to the Customer Agent |
| Rubric, Reference | What counts as a bug and expected results, and product facts: given only to the Judge |
| Customer Agent | The agent that uses the product from the customer's point of view |
| Judge | An independent agent that determines findings and severities from the evidence |
| Janitor | A Lambda function that deletes resources created during tests |
| Evidence | Screenshots, command output, logs, traces |
| Manifest | The list of evidence collected in one run |
| run_id | The ID of one run, used in tags and evidence folders |
| Stage | The target environment. This repository covers only public endpoints; `target.endpoint_overrides`, set outside the repository, points services elsewhere (D13) |
| Fixture | A precondition (CloudFormation stack) the harness creates before a run (ADR 0007) |
| Fault | A condition the harness injects during a run, hidden from the Customer Agent (ADR 0011) |
| Run inputs | The merged settings and every file they name, copied into `runs/<run_id>/inputs/` |
| Review | A person's decisions on a run's findings (`review.yaml`): severity changes, dismissals, confirmations; `report.json` stays the Judge's output (ADR 0020) |
| Aggregate | Findings of repeated runs of one test, grouped by problem with recurrence counts (ADR 0015) |
| Backend | Where `run` and `cleanup` execute: `local` (this machine) or `agentcore` (the platform); `backend` in `lab.yaml` (ADR 0019) |
| Platform, Deployment | The deployed AgentCore stack; a named copy of it (ADR 0005, 0012) |
| Platform account, Test account | Where the platform runs; where the customer acts (ADR 0006, 0007) |
