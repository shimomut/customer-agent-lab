# 0030: Signing in as an IAM Identity Center user

- Status: accepted (the first product to check is open; see Consequences)
- Date: 2026-12-18
- Issue: #75

## Context

`sign_in_to_console` (D11) signs the browser in as the customer IAM role. Some product
UIs accept only IAM Identity Center (IdC) users: SageMaker Unified Studio, Amazon Managed
Grafana workspaces (HyperPod observability), and others. The Customer Agent could not
reach them.

Decisions on #75 (2026-12-18): the test user lives in an IdC account instance in the test
account, so the organization's management account does not change; MFA stays on, with
the password and TOTP secret in Secrets Manager in the test account and the code computed
by the tool; Managed Grafana first.

Facts (IAM Identity Center User Guide, checked 2026-12-18):

- An account instance serves supported AWS managed applications in one account and
  Region; there is at most one per account. It has no permission sets, so no AWS account
  access through the portal.
- The table of AWS managed applications marks **Amazon Managed Grafana as not supporting
  account instances**. SageMaker Unified Studio supports them; SageMaker Studio does not.

## Decision

- A tool `sign_in_as_identity_center_user(start_url)`, enabled by
  `target.identity_center: {secret_id, region, sign_in_hosts}`. It does not depend on the
  kind of IdC instance: any IdC user whose sign-in is user name, password, and TOTP works.
- When the run starts, the harness reads the secret (JSON `username`, `password`,
  `totp_secret`) with its test-account session and registers the password and TOTP secret
  with the masker at once, before the agent can run a command. A failure to read it stops
  the run with the error type only.
- The tool opens `start_url`, then, only while the page is on a sign-in host (default
  `signin.aws` and `awsapps.com` and their subdomains), fills the visible inputs it
  recognizes: user name, password, and an RFC 6238 code it computes. It enters a code only
  with at least 5 seconds of its period left, and never the same code twice. It never
  types into the product's own pages. A page it cannot fill (a new-password prompt or MFA
  registration) returns `needs_attention`; a step that repeats returns `failed`.
- The browser backends get two harness-only primitives, `form_inputs` and `fill_input`;
  the browser operator model does not get them.
- No screenshot is taken during sign-in; one is taken after it. Evidence holds the steps
  taken and the final page, never the values. The one-time code is replaced in the tool's
  own records; it is not masked everywhere, because six digits are too common.
- The test user is set up once per test account by the operator (user guide): enable an
  account instance, create the user, set the password, register an authenticator app and
  keep its secret key, assign the user to the product, and store the secret.

## Consequences

- UIs behind IdC can be tested; the flow is checked in a cloud run after deploy.
- Because Managed Grafana does not support account instances, Grafana needs either an
  organization instance (a change outside the test account) or a different sign-in. That
  choice is the operator's; until then SageMaker Unified Studio is the first product to
  check.
- A local run that records video can show the user name and, briefly, the one-time code
  as it is typed (the password field shows dots). The code expires within 30 seconds and
  is accepted once.
- The customer role can read the secret with `run_cli`; the masker redacts its values in
  any output.
