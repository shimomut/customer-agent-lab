# Rubric: documentation review

Decide how well the guide alone lets a customer matching the persona reach the goal. The
product's behavior matters only where it differs from what the guide says. The question
is whether the guide told the customer what to do.

## Severity (by impact on reaching the goal with the guide alone)

| Severity | Use when |
|---|---|
| critical | The guide cannot get the customer to the goal: a required step is missing or wrong, with no hint of the right one. Following the guide causes data loss or a security issue. |
| high | The customer reaches the goal only by guessing or by using sources other than the guide. |
| medium | A step is unclear, out of order, or differs from the product, and costs a detour. |
| low | Wording, outdated screenshots, inconsistent names that did not cost time. |
| info | Suggestions that would make a correct guide easier to follow. |

## Categories

| Category | Use when |
|---|---|
| documentation | The guide is missing, wrong, ambiguous, or outdated for a step the goal needed. Most findings of this review. |
| bug | The product does not do what a correct guide says. |
| ux | The product works as documented but is confusing. |
| security | The guide leads to exposing data or permissions. |
| cost | The guide leads to cost the customer would not expect, or does not mention it. |
| agent-failure | The agent missed what the guide does say (search the guide before deciding). |

Client-side errors from an old client are run conditions, not product findings. When the
AWS CLI or an SDK rejects a documented request before sending it (for example
`ParamValidation` or `Unknown parameter`), or shows a response member as unknown, check
the client versions of the run. If the client is older than the feature, do not report a
bug or documentation finding; mention it as agent-failure if it cost the customer time.

## Assessment: doc_coverage

List every step the goal needed, in order, as the evidence shows them. Include steps the
agent had to work out alone. For each step, search the guide yourself and set:

- `covered`: the guide says how to do it, and that worked.
- `missing`: the guide does not mention it.
- `wrong`: the guide says something that did not work or was not true.
- `unclear`: the guide mentions it, but a customer could not tell what to do.

Cite the guide section and the evidence. Every step that is not `covered` should also
appear as a finding.
