# Architecture

This page describes the architecture as built. See [design.md](design.md) for purpose and
principles and [ADR 0000](decisions/0000-founding-decisions.md) for the founding decisions.

## Components

| Component | Kind | Role |
|---|---|---|
| Customer Agent | Strands agent on AgentCore Runtime | Pursues the charter's goal through APIs and the browser; saves evidence |
| Judge | Strands agent on AgentCore Runtime | Reads only the charter, guide, and evidence manifest; writes findings |
| Janitor | Lambda | Deletes resources by `run_id` tag and TTL |
| Sign-in URL | Lambda | Builds a console federation URL; never exposed to the model |

## Status

- M0 (schemas, samples, lint/test): done
- M1 (local prototype): done — see [ADR 0002](decisions/0002-local-prototype-tools.md)
- M2 (Judge and report): done — see [ADR 0003](decisions/0003-judge-and-report.md)
- M3 (AgentCore): done — see [ADR 0004](decisions/0004-agentcore-open-questions.md), [ADR 0005](decisions/0005-agentcore-deployment.md)
- M4 (account model, console sign-in, tag enforcement, Janitor): done, same-account mode — see [ADR 0006](decisions/0006-test-account-isolation.md)
- Real-product runs (separate test account, fixtures, CLI tools, scripts, wait): implemented — see [ADR 0007](decisions/0007-real-product-runs.md)
- Console test sessions (parallel fixtures, long runs, shared accounts): implemented — see [ADR 0008](decisions/0008-console-test-sessions.md)
- M5 (scheduled runs), M6 (aggregating repeated runs), M7 (more use cases): not started — #20, #21, #22

## Customer Agent tools (M1)

| Tool | Module | Local backend | AgentCore backend (M3) |
|---|---|---|---|
| `search_guide`, `read_guide_section`, `list_guide_sections`, `open_guide_link` | `tools/guide.py` | httpx + BeautifulSoup | same |
| `run_cli` (aws; kubectl/helm if configured) | `tools/api_exec.py` | policy-checked subprocess | Code Interpreter (tools installed at start) |
| `use_browser` | `tools/browser.py` | Playwright + inner operator loop | AgentCore Browser |
| `sign_in_to_console` | `tools/console.py` | URL from the target credentials | sign-in Lambda (same account) or the assumed test-account credentials |
| `run_script` (if `allow_scripts`) | `tools/scripts.py` | disabled | bash/python in Code Interpreter |
| `wait` | `tools/journal.py` | sleep within the time budget | same |
| `record_note`, `request_approval`, `finish` | `tools/journal.py` | terminal prompt | TBD |

## Run output

`runs/<run_id>/manifest.json` (schema: `schemas/manifest.schema.json`) lists every
evidence item and records product/charter/guide versions (sha256), models, region,
outcome, and token usage. `agent_transcript.json` holds the Customer Agent's own
conversation for debugging and is never given to the Judge (D3).

## Judge (M2)

Inputs: `manifest.json`, `inputs/charter.yaml`, guide snapshots, evidence files.
Tools (`agents/judge/tools.py`, read-only): `list_evidence`, `read_evidence`,
`view_screenshot`, `search_guide`, `read_guide_section`. Output: `report.json`
(`schemas/report.schema.json`, findings per `schemas/finding.schema.json`) and
`report.md` rendered by `report.py` ([design.md](design.md#report-structure) structure).

## Cloud (M3)

```
CLI (cloud run) ──InvokeAgentRuntime──▶ Customer Agent runtime ──▶ Code Interpreter (customer role)
      │                                     │                  └──▶ Browser (CDP)
      │                                     └──▶ s3://<bucket>/runs/<run_id>/
      └──InvokeAgentRuntime──▶ Judge runtime ──▶ reads runs/<run_id>/, writes report.*
```

Stack: `infra/platform` (`CustomerAgentLabPlatform`). Bundle: `make bundle`.

## Account model and cleanup (M4)

- `target.account_role_arn` omitted: the platform's `CustomerRole` is the customer (same
  account). Set: the local runner assumes it; the AgentCore backend rejects it for now.
- `CustomerRole` denies `s3:CreateBucket` without `product` and `run_id` request tags (D12).
- Sign-in Lambda (`lambdas/signin_url.py`): assumes `CustomerRole` (session `cal-<run_id>`)
  and returns a console login URL to the `sign_in_to_console` tool only.
- Janitor (`lambdas/janitor.py`): after each run (`janitor.json` in the run directory) and
  every 6 h (TTL sweep, 24 h). Deletes only `<prefix>-*` buckets of the run, or old ones with
  a `run_id` tag; untagged ones are reported. Also HyperPod clusters and CloudFormation
  stacks by `run_id` tag, in test accounts listed in `infra/platform/targets.json`.

## Test accounts (ADR 0007)

```
platform account                                  test account (infra/test_account)
  Customer runtime ──AssumeRole──▶ customer-agent-lab-customer ──creds per command──▶ sandbox
  Janitor Lambda  ──AssumeRole──▶ customer-agent-lab-janitor
```

Fixtures (`product.fixtures`, `charter.fixtures`) are CloudFormation stacks the runner
creates in the test account before the agent starts; their outputs go into the prompt.
A product directory may add `rubrics/<purpose>.md` (Judge) and `agent_method.md`
(working method only, no product knowledge).
