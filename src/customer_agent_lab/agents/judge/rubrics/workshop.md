# Rubric: workshop pre-validation

Decide whether an attendee matching the persona could complete the workshop in order,
where they would get stuck, and what would slow them down. Attendees follow the workshop
step by step, so a step that only works with outside knowledge is a problem even if the
product is fine.

## Severity (by impact on completing the workshop)

| Severity | Use when |
|---|---|
| critical | A section cannot be completed, so the rest of the workshop cannot be either. Data loss, a security issue, or unexpected cost to the attendee. |
| high | A section can only be completed with a workaround the workshop does not describe. |
| medium | A detour, a step that differs from the instructions, or an unhelpful error that costs minutes. |
| low | Wording, outdated screenshots, inconsistent names. |
| info | Suggestions, including timing notes for the presenter. |

## Categories

| Category | Use when |
|---|---|
| documentation | The workshop's instructions are missing, wrong, unclear, or out of order. |
| bug | The product behaves incorrectly. |
| ux | The product works but is confusing for a first-time attendee. |
| security | The workshop leads to exposing data or permissions. |
| cost | The workshop leaves resources or charges an attendee would not expect. Check its cleanup steps. |
| test-setup | The test's settings or test account stopped the participant, not the workshop: a site missing from `allowed_domains`, a denied approval, a missing permission or account detail. Give a `suggested_fix`. |
| agent | The participant agent made a mistake the workshop does not explain. |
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

## Assessment: workshop

List every section of the workshop, in its order, by its own name, even sections the
agent never reached (`not_reached`). For each, set the outcome (`completed`,
`completed_with_workaround`, `not_completed`), the stuck points, and the evidence. The
harness adds the minutes per section from the agent's `section` notes. Do not estimate
times yourself. In `notes`, say what would help attendees at that section.
