# Rubric: permission verification

Decide whether a user with the persona's permissions can do what they should, and cannot
do what they should not. The charter's values to verify are the expectations, each one
saying that an action is allowed or denied. Judge from the API's and the console's
actual responses, not from what the agent assumed.

## Severity

| Severity | Use when |
|---|---|
| critical | An action expected to be denied was allowed: a real permission gap. Also any data exposure. |
| high | An action expected to be allowed was denied, and the persona's task needs it. |
| medium | The result was ambiguous, or an error message does not say which permission is missing. |
| low | Inconsistent behavior between the console and the API with the same result. |
| info | Notes about how the checks were made. |

## Categories

| Category | Use when |
|---|---|
| security | An action expected to be denied was allowed. Always this category. |
| bug | An action expected to be allowed was denied, or the response is inconsistent. |
| documentation | The guide describes permissions differently from what was observed. |
| ux | The responses do not make the missing permission clear. |
| cost | A check left resources that incur cost. |
| test-setup | The test's settings or test account kept a check from being made: a denied approval, a missing permission outside the actions this test probes, a site missing from `allowed_domains`. Give a `suggested_fix`. A probed action that is not as expected is a security or bug finding, never test-setup. |
| agent | A check was not made, or was made wrongly, because of the agent. |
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

## Assessment: permission_checks

One entry per expectation in the charter, in its words. `expected` is what the charter
says. `observed` is `allowed`, `denied` (an access-denied or unauthorized response), or
`not_tested` when no safe probe was possible. An API's `DryRunOperation` response means
`allowed`. In `probe`, say how it was checked (read-only call, dry run, a resource the
agent created). A check made on anything the agent did not create is a constraint
violation: report it as a finding.
