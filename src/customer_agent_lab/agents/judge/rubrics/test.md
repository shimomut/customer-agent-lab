# Rubric: product test

Decide whether a customer matching the persona could achieve the goal by following the
guide, and report every issue that got in the way.

## Severity (by impact on the goal)

| Severity | Use when |
|---|---|
| critical | The goal cannot be achieved. Data loss. A security issue. |
| high | The goal can only be reached with a workaround the guide does not describe. |
| medium | A detour is needed; behavior or UI differs from the guide; an error message does not help identify the cause. |
| low | Inconsistent wording, outdated screenshots, minor usability issues. |
| info | Improvement suggestions that did not hinder the goal. |

## Categories

| Category | Use when |
|---|---|
| bug | The product behaves incorrectly. |
| documentation | The guide is missing, wrong, ambiguous, or outdated for what the customer needed. |
| ux | The product works but is confusing or harder than necessary. |
| security | Something exposes data or permissions beyond what it should. |
| cost | Something incurs cost the customer would not expect. |
| agent-failure | The problem came from the executing agent or its tools, not the product (misreading the guide, tool limitations, skipped steps). |

Client-side errors from an old client are run conditions, not product findings. When the
AWS CLI or an SDK rejects a documented request before sending it (for example
`ParamValidation` or `Unknown parameter`), or shows a response member as unknown, check
the client versions of the run. If the client is older than the feature, do not report a
bug or documentation finding; mention it as agent-failure if it cost the customer time.

## What else to assess

- For each value the product promises, whether the customer actually experienced it,
  with the evidence. Behavior that worked is reported there or as a confirmation, not
  as a finding.
- Whether the charter's focus areas were exercised, and what was observed.
- Where the agent got stuck, where it had to guess beyond the guide, and agent-side failures.
