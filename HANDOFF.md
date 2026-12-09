# Handoff Document (for Claude Code)

> Project name (tentative): **customer-agent-lab**
> Status: design phase (no code yet)
> This document is written for a public repository. Do not add anything internal or confidential (internal tools, unreleased features, non-public endpoints, account IDs, etc.).

---

## 1. Purpose

Build **a multi-agent system that uses a product from the customer's point of view, with a goal in mind, and independently evaluates the results**. It consists of two agents with separate roles:

- **Customer Agent**: pursues the goal by operating both APIs and a web browser, and collects evidence
- **Judge**: reviews only the evidence, the charter, and the guide, and produces a detailed report with severity ratings

The two agents do not converse with each other. The Customer Agent hands off evidence, and the Judge evaluates it (see D3). Deterministic work such as cleanup is done by ordinary code, not by agents (see D5).

The same Customer Agent may run as multiple sessions in parallel (for example, one per persona or per repeat). Further splitting into more agents happens only when there is a clear need (see D6).

- Inputs: a test instruction (a "charter"), the user guide, and a way to access a test account
- Output: a detailed report with severity ratings, backed by evidence (screenshots, logs, traces)

The platform is **Amazon Bedrock AgentCore**. Another goal of this project is to gain hands-on understanding of AgentCore's capabilities (Runtime, Browser, Code Interpreter, Memory, Gateway, Identity, Policy, Observability, Evaluations).

### Intended use cases
The first use case is product testing, but the same framework should support the following:

| Use case | Description |
|---|---|
| Product testing | Give a persona and a goal; check whether the goal can be achieved |
| Documentation quality review | Measure how complete the documentation is by whether the goal can be achieved using only the guide |
| Issue reproduction | Reproduce a reported situation and capture reproduction steps and evidence |
| Demo video recording | Explore → script → record → edit (ffmpeg) |
| Workshop pre-validation | Run through a workshop as an attendee; find where people get stuck and how long it takes |
| Permission verification | Act as a low-privilege user and confirm that forbidden operations really are forbidden |

The goal is a design where only three things change per use case: **the charter**, **the Judge's evaluation rubric**, and **the output format**.

---

## 2. Core principles

### 2.1 Give a "charter", not a step-by-step script (exploratory testing)
Fixing detailed test steps up front prevents the agent from adapting. So the test instruction is a **charter**, not a script:

- Persona (e.g., an engineer using this service for the first time)
- What they want to achieve
- The value the product promises (verify that it can actually be experienced)
- Focus areas (optional)
- Rough flow (optional)
- Constraints (budget, time, forbidden actions)
- Exit criteria (goal achieved, stuck, budget exhausted)

The agent repeats a loop of "plan → try → observe → revise the plan".

### 2.2 Rigor comes from the record, not from the script
- The pass criterion is **whether the goal was achieved**, not whether specific steps were followed.
- Also record where the agent got stuck, how many times it had to guess beyond the guide, elapsed time, and cost.
- Reproduction steps are generated afterwards from the execution trace.
- Run the same charter multiple times, or with multiple personas, and treat recurring issues as high-confidence findings.

### 2.3 Enforce the customer's point of view by design
Do not rely on prompt instructions alone; enforce the boundaries technically.

- **Network**: allow traffic only to public AWS endpoints and explicitly allowed documentation sites
- **Tools**: do not register any internal tools or data sources
- **Basis for judgment**: only the provided guide and the actual responses of the UI and APIs. If the agent can only proceed by filling gaps with the model's prior knowledge, record that as a "documentation gap"
- **Permissions**: grant only the IAM permissions a customer would have

---

## 3. Decisions (with rationale)

When working in Claude Code, follow these decisions as-is. If you believe one should change, propose the change with your reasoning instead of changing it silently.

| # | Decision | Rationale |
|---|---|---|
| D1 | **API and browser operations live in a single agent (the Customer Agent)** | Customers move back and forth between the two. Permissions and goals are the same, so there is no reason to split |
| D2 | **Wrap browser operation as a tool.** Fine-grained actions happen inside the tool; the agent only receives a summary of "what was done and what was seen" plus links to evidence | Prevents screenshots and DOM from bloating the context, and keeps retries inside the tool |
| D3 | **The Judge is a separate, independent agent.** It judges using only the charter, the guide, and the evidence | An executor judging its own run tends to be lenient. The Judge never sees the executor's trial and error |
| D4 | **No up-front Planner that breaks the work into detailed test cases** | Conflicts with the exploratory testing principle (2.1) |
| D5 | **The Janitor (cleanup) is a Lambda function, not an agent** | Deleting resources by tag and TTL is deterministic work; reliability matters most |
| D6 | **Start with few agents** (Customer Agent and Judge). Split further only when traces show a need | Over-splitting loses context at handoffs and adds latency and cost |
| D7 | **Write agents with Strands Agents (Python) and deploy them to AgentCore Runtime** | Simple integration with AgentCore. The model (on Bedrock) must be switchable via configuration |
| D8 | **IaC is CDK (Python).** The stack that installs the role into the test account is kept separate so it can also be distributed as plain CloudFormation | CDK handles packaging of code and containers. What customers install into their test account stays small |
| D9 | **Stacks contain only the platform.** Products and test content are **configuration data** (e.g., in S3) | Adding a product or changing focus areas requires no redeployment |
| D10 | **Runtime authentication uses AssumeRole into a role in a separate account** | No long-lived access keys or passwords. Permissions can be scoped to customer-equivalent |
| D11 | **Console login in the browser uses a federation sign-in URL built from temporary credentials.** URL generation happens behind a tool (in Lambda); the LLM never sees the URL or token | Keeps credentials out of the model's context |
| D12 | **Every resource created during a test must carry tags (`product`, `run_id`, etc.).** Create operations without tags are denied by Policy | Required for both the Janitor and cost tracking |
| D13 | **The target stage (endpoints) is switchable via configuration.** The public repository only deals with public endpoints | Configuration for non-public environments can be added from outside this repository |
| D14 | **Video editing (ffmpeg) runs in a Runtime container or a batch job, not in Lambda** | Likely to hit Lambda's time limit |

---

## 4. Architecture

```
                     ┌──────────────────────────────────────────────┐
 EventBridge         │ Platform account                             │
 Scheduler ─────────▶│  AgentCore Runtime                           │
 (scheduled runs)    │   ├─ Customer Agent (Strands)                │
 CLI ───────────────▶│   │   ├─ Tool: API/CLI exec (Code Interpreter)│
 (manual runs)       │   │   ├─ Tool: browser (AgentCore Browser)    │
                     │   │   ├─ Tool: read / search the guide        │
                     │   │   └─ Tool: get sign-in URL ─▶ Lambda      │
                     │   └─ Judge (Strands)                         │
                     │  AgentCore Memory / Observability / Evaluations│
                     │  S3: charters, guides, evidence, reports     │
                     │  Lambda: Janitor (scheduled via EventBridge) │
                     └───────────────┬──────────────────────────────┘
                                     │ sts:AssumeRole
                     ┌───────────────▼──────────────────────────────┐
                     │ Test account (one per product recommended)    │
                     │  IAM role with customer-equivalent permissions│
                     │  SCPs (restrict regions, instance types)      │
                     │  AWS Budgets (spend limit)                    │
                     └──────────────────────────────────────────────┘
```

### Flow of a single run
1. Receive a run request (charter ID and target product)
2. Load the product definition, charter, and guide from S3, and record which versions were loaded
3. AssumeRole into the test account's role
4. The Customer Agent explores according to the charter, saving evidence for each step to S3
5. When an exit criterion is met, build an evidence list (the manifest)
6. The Judge reads the manifest, the charter, and the guide, and determines findings and severities
7. Save the report (Markdown, and PDF if needed) to S3
8. The Janitor deletes resources tagged with this `run_id` (and periodically deletes any leftovers past their TTL)

---

## 5. Data formats (draft)

Finalize these formats in the first implementation and place them as JSON Schema under `schemas/`. The following are starting points.

### 5.1 Product definition (`products/<product>/product.yaml`)
```yaml
id: example-service
name: Example Service
guide:
  - type: url
    value: https://docs.aws.amazon.com/...    # public documentation
  - type: s3
    value: s3://<bucket>/guides/example-service/v1.md
target:
  account_role_arn: arn:aws:iam::<test-account-id>:role/<customer-like-role>
  regions: [us-west-2]
  stage: prod                 # stages other than prod are defined outside this repository
  endpoint_overrides: {}      # e.g. { sagemaker: https://... }
allowed_domains:              # domains allowed for the browser and guide search
  - docs.aws.amazon.com
  - console.aws.amazon.com
budget:
  max_usd_per_run: 20
  max_minutes_per_run: 60
tags:
  product: example-service
model:
  customer_agent: <bedrock-model-or-inference-profile-id>
  judge: <bedrock-model-or-inference-profile-id>
```

### 5.2 Charter (`products/<product>/charters/<charter>.yaml`)
```yaml
id: first-time-setup
purpose: test                 # test | doc-review | reproduce | demo | workshop | permission
persona: An ML engineer using this service for the first time, comfortable with basic AWS operations
goal: Follow the guide to create the resources and run the sample workload once
value_to_verify:
  - Getting started takes only a few steps
focus:                        # focus areas; may be added later
  - Whether error messages help identify the root cause
rough_flow:                   # optional; keep it coarse
  - Prerequisites
  - Create resources
  - Run the workload
  - Clean up
constraints:
  forbidden_actions:
    - Deleting production data
  require_approval:
    - Launching GPU instances
exit_criteria:
  - Goal achieved
  - Failed at the same point three times in a row
  - Budget or time limit reached
repeat: 2                     # how many times to run this charter
```

### 5.3 Finding
```yaml
id: F-001
severity: high                # critical | high | medium | low | info
category: documentation       # bug | documentation | ux | security | cost | agent-failure
title: Step 3 of the guide does not mention a required permission
goal_impact: workaround required   # impact on the goal
steps_to_reproduce: [...]
expected: ...                 # derived from the guide
actual: ...
guide_reference: <URL or heading>
evidence:
  - s3://.../screenshots/step-012.png
  - <link to trace>
recommendation: ...
confidence: high              # recurred across runs, or confirmed by a human
```

`agent-failure` distinguishes **failures on the agent's side** (e.g., a failed browser action) from product issues.

---

## 6. Severity criteria

Severity is determined by **impact on the goal**.

| Severity | Criteria |
|---|---|
| Critical | The goal cannot be achieved. Data loss. A security issue |
| High | Cannot proceed without a workaround not described in the guide |
| Medium | A detour is needed. Behavior or UI differs from the guide. Error messages are unclear |
| Low | Inconsistent wording, outdated screenshots, minor usability issues |
| Info | Improvement suggestions |

Critical and High findings are expected to be confirmed by a human before they are finalized (to guard against Judge misjudgments).

---

## 7. Report structure

1. Summary: whether the goal was achieved, counts by severity, elapsed time and cost, number of runs
2. Run conditions: product, charter and guide versions, models, region, stage
3. List of findings (ordered by severity)
4. Details for each finding (fields from 5.3)
5. Exploration log: where the agent got stuck, where it guessed, agent-side failures
6. Appendix: evidence list, links to traces

---

## 8. Repository layout (draft)

```
customer-agent-lab/
├── README.md
├── HANDOFF.md                  # this document
├── CLAUDE.md                   # short working rules for Claude Code (points to HANDOFF.md)
├── LICENSE
├── pyproject.toml
├── agents/
│   ├── customer_agent/         # the Strands agent
│   ├── judge/
│   └── tools/                  # api_exec, browser, guide_reader, signin_url
├── lambdas/
│   ├── janitor/
│   └── signin_url/
├── infra/
│   ├── platform/               # CDK (Python): Runtime, S3, Lambda, Scheduler, etc.
│   └── test_account/           # plain CloudFormation: customer-equivalent role, Budgets
├── schemas/                    # JSON Schema for product / charter / finding
├── products/
│   └── example/                # only samples that are safe to publish
├── local/                      # entry point for running locally without AgentCore
├── tests/
└── docs/
    ├── architecture.md
    └── decisions/              # architecture decision records (ADRs)
```

---

## 9. Milestones

| Stage | Scope | Done when |
|---|---|---|
| M0 | Repository setup: schemas, sample product definition and charter, lint and test configuration | `pytest` passes |
| M1 | **Local prototype.** Write the Customer Agent in Strands, using API execution and browser operation (local Playwright is fine). Save evidence locally | One full pass from charter to evidence works against a simple service |
| M2 | Judge and report generation | A severity-rated report is produced from M1's evidence |
| M3 | Move to AgentCore: deploy to Runtime, switch to Browser and Code Interpreter, Observability | One run completes in the cloud |
| M4 | Test account isolation: AssumeRole, sign-in URL Lambda, network restrictions, Policy, tag enforcement, Janitor | Runs work without any local credentials |
| M5 | Consolidate in CDK; scheduled runs via EventBridge Scheduler | `cdk deploy` alone creates the environment |
| M6 | Repeated runs and confidence, Evaluations, Memory (diff against previous runs) | Results from multiple runs of a charter can be aggregated |
| M7 | Additional use cases (demo recording, documentation review, etc.) | New use cases are added by swapping the rubric and output format |

In M1 and M2, abstract tools behind interfaces so that the local implementations (Playwright, subprocess) and the AgentCore implementations (Browser, Code Interpreter) are interchangeable.

---

## 10. Open questions (not yet verified)

Verify these against the latest official documentation before implementation, or when reaching the relevant stage. Do not implement based on guesses.

- [ ] AgentCore CLI / starter toolkit command names and usage (`agentcore configure` / `launch`, etc.)
- [ ] How far CDK supports AgentCore resources (L1 `CfnXxx` only, or L2 constructs as well)
- [ ] Maximum session duration of AgentCore Runtime, and differences between compute types
- [ ] Whether AgentCore Browser session recordings can be used directly as video files
- [ ] Whether Code Interpreter includes ffmpeg, and whether packages can be added
- [ ] Which mechanisms (VPC, proxy, configuration) can restrict network destinations for Runtime and Browser, and to what extent
- [ ] Whether AgentCore Policy (Cedar) can control tool calls based on conditions such as the presence of tags
- [ ] To what extent AgentCore resource costs can be separated by tags
- [ ] Whether console login via a federation sign-in URL works smoothly from AgentCore Browser

Record the results under `docs/decisions/`.

---

## 11. Rules

### Public repository rules
- **Never commit**: credentials, account IDs, email addresses, internal domains or URLs, unreleased features or endpoints, real test results
- Use placeholders for sample values (e.g., `<test-account-id>`)
- Configuration for non-public environments (stages, endpoints, etc.) must be loadable from outside this repository and never committed to it
- Add local evidence, reports, `.env`, and `cdk.out` to `.gitignore`. Add secret scanning to CI if possible

### Safety rules
- Tests are assumed to run in **dedicated test accounts**. State this in the README as well
- Always include a spend limit (Budgets) and per-run budget and time limits
- High-impact operations (launching GPUs, destructive operations, etc.) require approval before execution
- The browser may only operate systems you are authorized to use. State this explicitly in the README
- Mask account IDs, email addresses, and credentials so they do not appear in videos or screenshots

### Implementation rules (proposed)
- Python 3.12, uv for package management, ruff for lint and formatting, pytest for tests
- Write unit tests for logic that does not call a model (schema validation, report generation, Janitor)
- Tools return structured data. Never put raw screenshots or DOM directly into the agent's context
- All evidence for a run goes into a folder per `run_id`

---

## 12. Glossary

| Term | Meaning |
|---|---|
| Charter | A test instruction combining persona, goal, value, constraints, and exit criteria |
| Customer Agent | The agent that uses the product from the customer's point of view |
| Judge | An independent agent that determines findings and severities from evidence |
| Janitor | A Lambda function that deletes resources created during tests |
| Evidence | Screenshots, command output, logs, traces |
| Manifest | The list of evidence collected in a single run |
| run_id | An ID identifying a single run. Used in tags and evidence folders |
| Stage | The target environment (only prod in the public repository) |
