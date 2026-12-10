# 0005: Running on AgentCore (M3)

- Status: accepted
- Date: 2026-12-09

Builds on the facts in [ADR 0004](0004-agentcore-open-questions.md).

## Decisions

### Own CDK app with L2 constructs, direct code deployment
`infra/platform` is a CDK (Python) app using `aws_cdk.aws_bedrockagentcore` (D8). The
deprecated starter toolkit and the AgentCore CLI are not used. Runtimes use **direct code
deployment** (`AgentRuntimeArtifact.from_code_asset`): `make bundle` installs dependencies
for Linux arm64 with `uv` into `build/runtime/`, so no container engine is needed.
OpenTelemetry auto-instrumentation is started from `main.py` rather than an
`opentelemetry-instrument` wrapper, so the entrypoint does not depend on console scripts.

### One bundle, two runtimes
The same bundle backs both runtimes; `CAL_ROLE` selects `customer` or `judge`. Each has its
own execution role:

| Runtime | Can | Cannot |
|---|---|---|
| Customer Agent | invoke Bedrock models; use the custom Code Interpreter and Browser; read `products/*`; read/write `runs/*` | act as the customer itself |
| Judge | invoke Bedrock models; read `runs/*`; write `runs/*/report.*` | touch the test account, Code Interpreter, Browser, or products |

### Customer permissions come from the Code Interpreter's execution role
Code Interpreter has no API to pass credentials or environment variables; commands run with
the custom code interpreter's execution role. That role is the **customer role**: in M3 it
lives in the platform account and allows S3 only on buckets named `<prefix>-*`
(`product.target.resource_name_prefix`, `cal` for the example), with an explicit deny on
every S3 action that can make data public. No credentials pass through the agent process
or the model. M4 moves the customer role into a separate test account.

The AWS CLI policy checks from M1 still apply before anything is sent; the validated argv is
shell-quoted element by element (`build_shell_command`), so the sandbox's shell sees exactly
the checked command.

### Browser: custom AgentCore Browser over CDP
A `BrowserCustom` (PUBLIC network) gives the runtime role a precise resource to be granted
on. `AgentCoreBrowser` connects Playwright with `connect_over_cdp` using SigV4-signed
headers; the allowed-domain routing and screenshot masking are unchanged from M1.

### Long runs are async; orchestration is client-side for now
The customer runtime starts the run in a background thread registered as an async task
(`/ping` reports `HealthyBusy`) and returns the run id immediately. Evidence is written to the
session's local disk and uploaded to `s3://<bucket>/runs/<run_id>/` at the end (`error.json`
on failure). The CLI (`customer-agent-lab cloud run`) syncs the product to S3, invokes the
customer runtime, polls for `manifest.json`, invokes the Judge runtime synchronously, and
downloads the run. Moving orchestration into the platform is M5 (scheduled runs).

### Security posture
- Invocation: AgentCore's default IAM SigV4 authorizer only. The app's `0.0.0.0` bind exists
  only inside the AgentCore microVM, which publishes nothing else.
- Data bucket: all four Block Public Access settings, TLS-only bucket policy, SSE-S3,
  bucket-owner-enforced ownership, `runs/` expire after 90 days, retained on stack deletion.

## Consequences / known gaps
- Evidence is uploaded only when a run ends; a crashed session loses in-flight evidence.
- Network egress is not restricted beyond the browser's allowed-domain routing (PUBLIC
  network mode). VPC mode or Strands Box (preview) are options for M4.
- Browser session recording is not enabled; its format is replay data, not video.
