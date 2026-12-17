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
| agent-failure | The agent or its tools failed, not the workshop or the product. |

Client-side errors from an old client are run conditions, not product findings. When the
AWS CLI or an SDK rejects a documented request before sending it (for example
`ParamValidation` or `Unknown parameter`), or shows a response member as unknown, check
the client versions of the run. If the client is older than the feature, do not report a
bug or documentation finding; mention it as agent-failure if it cost the customer time.

## Assessment: workshop

List every section of the workshop, in its order, by its own name, even sections the
agent never reached (`not_reached`). For each, set the outcome (`completed`,
`completed_with_workaround`, `not_completed`), the stuck points, and the evidence. The
harness adds the minutes per section from the agent's `section` notes. Do not estimate
times yourself. In `notes`, say what would help attendees at that section.
