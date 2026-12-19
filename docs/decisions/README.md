# Decision records

Each ADR records one decision and why it was made, as it stood on its date. ADRs are not
rewritten later. When a later ADR changes a decision, the earlier one gets a status note
that points to it. For how things work now, read [design.md](../design.md),
[architecture.md](../architecture.md), and the [user guide](../user-guide.md). They are
kept up to date and link to the ADRs for the reasons.

To propose a change, open a GitHub Discussion. Once it is accepted, add `NNNN-title.md`
here (the next number), list it below, and update the current-state docs.

| ADR | Title | Status |
|---|---|---|
| [0000](0000-founding-decisions.md) | Founding decisions (D1–D14) | accepted |
| [0001](0001-repository-layout.md) | Repository layout | accepted, partly superseded by 0013 |
| [0002](0002-local-prototype-tools.md) | Local prototype tools (M1) | accepted |
| [0003](0003-judge-and-report.md) | Judge and report (M2) | accepted, partly changed by 0020, 0023, and 0024 |
| [0004](0004-agentcore-open-questions.md) | AgentCore open questions (former HANDOFF.md §10), verified 2026-12-09 | accepted (facts as of 2026-12-09; re-check before relying on them) |
| [0005](0005-agentcore-deployment.md) | Running on AgentCore (M3) | accepted |
| [0006](0006-test-account-isolation.md) | Test account model, console sign-in, tag enforcement, cleanup (M4) | accepted |
| [0007](0007-real-product-runs.md) | Running real products in a separate test account | accepted, partly superseded by 0013 |
| [0008](0008-console-test-sessions.md) | Scripted console test sessions and shared accounts | accepted, partly superseded by 0013 |
| [0009](0009-judge-references.md) | Judge-only reference material | accepted, partly superseded by 0013, extended by 0020 |
| [0010](0010-product-cli-tools.md) | Product-defined CLI tools | accepted |
| [0011](0011-fault-injection.md) | Fault injection by the harness | accepted, partly superseded by 0013 |
| [0012](0012-who-needs-a-clone.md) | Who needs a clone | accepted, release process in 0025 |
| [0013](0013-cascading-lab-yaml.md) | One cascading settings file (`lab.yaml`) instead of products and charters | accepted |
| [0014](0014-scheduled-runs.md) | Scheduled cloud runs and a one-step platform deploy (M5) | proposed, command names changed by 0019 |
| [0015](0015-aggregate-runs.md) | Aggregating repeated runs (M6) | proposed, extended by 0020 and 0024 |
| [0016](0016-more-use-cases.md) | More use cases: documentation review, reproduction, workshops, permissions (M7) | proposed; demo added by 0031 |
| [0017](0017-commands-on-nodes.md) | Commands on nodes through Session Manager | accepted |
| [0018](0018-coding-agents-drive-the-cli.md) | Coding agents drive the CLI | proposed, command names changed by 0019 |
| [0019](0019-backend-in-lab-yaml.md) | One set of commands: the backend comes from `lab.yaml` | proposed |
| [0020](0020-judge-output-and-human-review.md) | Judge output and human review | proposed |
| [0021](0021-pin-the-aws-cli.md) | Pinning the AWS CLI in the sandbox and recording client versions | proposed, category changed by 0024 |
| [0022](0022-run-on-nodes-time-limits.md) | Time limits of run_on_nodes | proposed; extended to run_cli and run_script (#58) |
| [0023](0023-customer-agent-conversation-manager.md) | The Customer Agent's conversation manager and live transcript | proposed |
| [0024](0024-test-setup-findings.md) | Test-setup, agent, and harness findings apart from product findings | proposed |
| [0025](0025-release-process-and-version-policy.md) | Release process and version policy | accepted |
| [0026](0026-presigned-url-tool.md) | Opening CLI-generated sign-in URLs without exposing them | accepted |
| [0027](0027-attribute-runs-from-cloudtrail.md) | Attribute what a run created from CloudTrail, not only from tags | accepted |
| [0028](0028-interactive-shells.md) | Interactive shells and port forwards | accepted |
| [0029](0029-image-builds-through-codebuild.md) | Container image builds through CodeBuild | accepted |
| [0030](0030-identity-center-sign-in.md) | Signing in as an IAM Identity Center user | accepted |
| [0031](0031-demo-video-recording.md) | Demo video recording (`purpose: demo`) | accepted (local); AgentCore pending |
