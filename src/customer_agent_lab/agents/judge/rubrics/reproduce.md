# Rubric: issue reproduction

Decide whether the reported situation in the charter happened, under which conditions,
and how to reproduce it with as few steps as possible. Report what the evidence shows,
not what the report claimed.

## Severity (of the reproduced issue, by impact on the customer's goal)

| Severity | Use when |
|---|---|
| critical | The issue blocks the goal, loses data, or is a security issue. |
| high | The goal can only be reached with a workaround the guide does not describe. |
| medium | A detour is needed, or an error message does not help identify the cause. |
| low | Minor inconsistencies seen on the way. |
| info | Context worth noting that is not a problem. |

## Categories

| Category | Use when |
|---|---|
| bug | The product behaves incorrectly. The reproduced issue is usually here. |
| documentation | The guide is missing, wrong, or unclear about what the customer needed. |
| ux | The product works but is confusing or harder than necessary. |
| security | Something exposes data or permissions beyond what it should. |
| cost | Something incurs cost the customer would not expect. |
| test-setup | The test's settings or test account kept the attempt from reaching the conditions: a denied approval, a missing permission, a site missing from `allowed_domains`, a detail of the report the test did not give. Give a `suggested_fix`. |
| agent | The attempt failed because the agent did not follow the report's steps. |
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

## Assessment: reproduction

- `reproduced`: `yes` when the evidence shows the reported behavior, `partially` when
  only part of it or something close, `no` when the steps ran and it did not happen. If
  the attempt never got that far, say `no` and explain why in `differences`.
- `conditions`: what had to be true (region, settings, order of steps, timing).
- `steps`: the minimal steps from the evidence, as commands or console actions a
  person could repeat. Leave out detours that did not matter.
- `differences`: how the observed behavior differed from the report.
- `evidence`: the items that show it.

Report the reproduced issue itself as a finding with `steps_to_reproduce`.
