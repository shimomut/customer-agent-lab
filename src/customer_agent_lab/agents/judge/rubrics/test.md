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
| test-setup | The test's settings or test account stopped the customer, not the product: a site missing from `allowed_domains`, a denied approval, a permission the goal needs but the customer's role lacks, information the test should have given. Give a `suggested_fix`. |
| agent | The customer agent made a mistake: misread the guide, skipped a step, gave up early. |
| harness | A tool of the test framework failed (a tool error, a page that could not be loaded or parsed), not the product. |

test-setup, agent, and harness findings are about the run, not the product. They are
listed apart and not counted with the product findings (ADR 0024). If a test-setup gap
kept the goal from being evaluated, set goal_achieved to blocked.

Client-side errors from an old client are run conditions, not product findings. When the
AWS CLI or an SDK rejects a documented request before sending it (for example
`ParamValidation` or `Unknown parameter`), or shows a response member as unknown, check
the client versions of the run. If the client is older than the feature, do not report a
bug or documentation finding; if it cost the customer time, report it as test-setup with
a suggested_fix for `target.aws_cli` in lab_yaml.

## What else to assess

- For each value the product promises, whether the customer actually experienced it,
  with the evidence. Behavior that worked is reported there or as a confirmation, not
  as a finding.
- Whether the charter's focus areas were exercised, and what was observed.
- Where the agent got stuck, where it had to guess beyond the guide, and failures on the
  run's side (setup, agent, tools).
