# 0004: AgentCore open questions (former HANDOFF.md §10), verified 2026-12-09

- Status: accepted (facts as documented on the date above; re-check before relying on them)

Answers come from the official AgentCore developer guide, the CloudFormation and CDK
references, and the public SDK/starter-toolkit repositories. "Not documented" means we did
not find it and must not assume it.

| Question | Answer | Source |
|---|---|---|
| CLI / starter toolkit | The Python starter toolkit (`agentcore configure/launch`) is **deprecated**. The replacement is the AgentCore CLI (`npm install -g @aws/agentcore`: `create`, `dev`, `deploy`, `invoke`, ...), which generates CDK. This project writes its own CDK app (D8), so it uses neither. | [toolkit repo](https://github.com/aws/bedrock-agentcore-starter-toolkit), [CLI guide](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agentcore-get-started-cli.html) |
| CDK support | CloudFormation `AWS::BedrockAgentCore::*` types exist (Runtime, RuntimeEndpoint, BrowserCustom, CodeInterpreterCustom, Memory, Gateway, Policy, ...). **Stable L2 constructs** ship in `aws_cdk.aws_bedrockagentcore` (`Runtime`, `AgentRuntimeArtifact.from_asset`, `BrowserCustom`, `CodeInterpreterCustom`, ...). | [CFN](https://docs.aws.amazon.com/AWSCloudFormation/latest/TemplateReference/AWS_BedrockAgentCore.html), [CDK](https://docs.aws.amazon.com/cdk/api/v2/python/aws_cdk.aws_bedrockagentcore.html) |
| Runtime session limits | Max session lifetime 8 h (`maxLifetime`), idle timeout 15 min (configurable up to 8 h), synchronous request 15 min, async job 8 h, payload 100 MB, 2 vCPU/8 GB default, 1 GB session storage, ARM64 default. Long work runs as an async task with `/ping` reporting `HealthyBusy`. | [quotas](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/bedrock-agentcore-limits.html), [long-running](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-long-run.html) |
| Browser recordings as video | **No.** Recording (custom browsers only) writes DOM/event replay chunks (`batch_N.ndjson.gz`) to S3, replayed in the console. Video for demos (M7) must be produced another way (e.g. screen capture via CDP or Playwright). | [recording](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/browser-session-recording.html) |
| ffmpeg in Code Interpreter | Python wrappers (`imageio-ffmpeg`, `ffmpeg-python`, `moviepy`) are preinstalled; a system `ffmpeg` binary is not documented. Package installation needs the PUBLIC network mode and is not a documented feature. D14 (ffmpeg in a Runtime container or batch job) stands. | [libraries](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/code-interpreter-preinstalled-libraries.html) |
| Network restriction | Runtime, Browser, Code Interpreter: `PUBLIC` or `VPC` (security groups; NAT for internet). Code Interpreter also has `SANDBOX` (S3 only). Browser has per-session proxies (fail-open, not a network control) and Chromium enterprise policies. Domain-level egress allowlisting for Runtime exists only in the preview "Strands Box" template. No documented domain allowlist for Browser/Code Interpreter beyond VPC + firewalling. | [VPC](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agentcore-vpc.html), [proxies](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/browser-proxies.html), [Box](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-get-started-box.html) |
| Policy (Cedar) on tags | Policy governs **only tool calls through an AgentCore Gateway**, not direct SDK calls or Browser/Code Interpreter. Conditions can inspect tool input (`context.input has tags`). So D12 tag enforcement via Policy requires routing resource-creating actions through Gateway tools; otherwise enforce with IAM (`aws:RequestTag`) in the test account. | [policy](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/policy.html) |
| Cost by tags | AgentCore resources are taggable (50 tags), but tag-based attribution in Cost Explorer is **not documented**. Model inference cost can be attributed via IAM-principal cost allocation tags on runtime roles; runtime compute per agent via `CPUUsed-vCPUHours` / `MemoryUsed-GBHours` metrics. | [tagging](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/tagging.html), [per-agent cost](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/observability-per-agent-cost.html) |
| Console sign-in in AgentCore Browser | **Not documented**; no official sample found. Must be verified experimentally in M4. | — |

## Observability notes
- Strands emits OpenTelemetry GenAI spans. On Runtime, run under `opentelemetry-instrument`
  with `aws-opentelemetry-distro` (Linux arm64 build). CloudWatch Transaction Search must be
  enabled per account/region before tracing is enabled.
- Logs go to `/aws/bedrock-agentcore/runtimes/<agent_id>-<endpoint>`.

## Code Interpreter credentials
Neither `StartCodeInterpreterSession` nor the tool arguments accept environment variables or
credentials. Commands run with the **custom code interpreter's execution role**. This shapes
how the Customer Agent gets customer-equivalent permissions (see ADR 0005).
