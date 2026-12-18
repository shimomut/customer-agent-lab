# 0000: Founding decisions (D1–D14)

- Status: accepted
- Date: 2026-12-15 (recorded here). The decisions were made in the design phase, before any code.

## Context

The design-phase handoff document (former `HANDOFF.md` §3) listed fourteen decisions that the
project has followed since. This ADR records them so that changes follow the normal ADR flow.
Later ADRs that refine a decision are noted in the last column.

## Decisions

| # | Decision | Rationale | Later refinements |
|---|---|---|---|
| D1 | **API and browser operations live in a single agent (the Customer Agent).** | Customers move back and forth between the two. Permissions and goals are the same, so there is no reason to split. | |
| D2 | **Browser operation is wrapped as a tool.** Fine-grained actions happen inside the tool. The agent receives only a summary of what was done and what was seen, plus links to evidence. | Screenshots and DOM would bloat the context, and retries stay inside the tool. | ADR 0002 |
| D3 | **The Judge is a separate, independent agent.** It judges using only the charter, the guide, and the evidence. | An executor that judges its own run tends to be lenient. The Judge never sees the executor's trial and error. | ADR 0003, ADR 0008 (expected outcomes visible only to the Judge), ADR 0009 (Judge-only references), ADR 0011 (faults hidden from the Customer Agent) |
| D4 | **No up-front Planner that breaks the work into detailed test cases.** | Conflicts with exploratory testing ([design.md](../design.md#give-a-charter-not-a-step-by-step-script-exploratory-testing)). | |
| D5 | **The Janitor (cleanup) is a Lambda function, not an agent.** | Deleting resources by tag and TTL is deterministic work, and reliability matters most. | ADR 0006, ADR 0007 |
| D6 | **Start with few agents** (Customer Agent and Judge). Split further only when traces show a need. | Splitting too much loses context at handoffs and adds latency and cost. | ADR 0002 |
| D7 | **Agents are written with Strands Agents (Python) and deployed to AgentCore Runtime.** The model on Bedrock can be switched through configuration. | Simple integration with AgentCore. | ADR 0005 |
| D8 | **IaC is CDK (Python).** The stack that installs the role in the test account is kept separate, so it can also be distributed as plain CloudFormation. | CDK packages the code and containers. What customers install in their test account stays small. | ADR 0004, ADR 0005, ADR 0007 |
| D9 | **Stacks contain only the platform.** Products and test content are **configuration data** (for example, in S3). | Adding a product or changing focus areas requires no redeployment. | ADR 0010 (product-defined CLI tools) |
| D10 | **Runtime authentication uses AssumeRole into a role in a separate account.** | No long-lived access keys or passwords, and permissions can be scoped to what a customer has. | ADR 0006, ADR 0007 |
| D11 | **Console login in the browser uses a federation sign-in URL built from temporary credentials.** A tool backed by Lambda generates the URL. The LLM never sees the URL or the token. | Keeps credentials out of the model's context. | ADR 0006 |
| D12 | **Every resource created during a test carries tags (`product`, `run_id`, and others).** Create operations without tags are denied. (Changed by ADR 0027: tagged where the request allows it; the Janitor attributes the rest from CloudTrail.) | Required for both the Janitor and cost tracking. | ADR 0004 and ADR 0006: enforced with IAM (`aws:RequestTag`), because AgentCore Policy governs only Gateway tool calls |
| D13 | **The target stage (endpoints) can be switched through configuration.** This repository deals only with public endpoints. | Configuration for non-public environments can be added from outside this repository. | ADR 0007 |
| D14 | **Video editing (ffmpeg) runs in a Runtime container or a batch job, not in Lambda.** | Likely to hit Lambda's time limit. | ADR 0004 (confirmed) |

## Consequences

- Follow these decisions as they are. To change one, propose the change with reasoning
  (for larger changes, in a GitHub Discussion). Once it is accepted, record it in a new ADR
  that names the decision it supersedes, and update the last column here.
- The rest of the former `HANDOFF.md` lives elsewhere:
  - Purpose, principles, and glossary: [design.md](../design.md)
  - Architecture: [architecture.md](../architecture.md)
  - Data formats: `schemas/`
  - Severity: the Judge rubric
  - Repository layout: ADR 0001
  - Open questions: ADR 0004
  - Working rules: `CLAUDE.md`
  - Remaining milestones M5–M7: GitHub Issues
