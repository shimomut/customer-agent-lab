# Architecture

The authoritative design is in [HANDOFF.md](../HANDOFF.md) (§4 architecture, §3
decisions). This page will track the as-built architecture as milestones land.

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

## Customer Agent tools (M1)

| Tool | Module | Local backend | AgentCore backend (M3) |
|---|---|---|---|
| `search_guide`, `read_guide_section`, `list_guide_sections`, `open_guide_link` | `tools/guide.py` | httpx + BeautifulSoup | same |
| `run_aws_cli` | `tools/api_exec.py` | policy-checked subprocess | Code Interpreter |
| `use_browser` | `tools/browser.py` | Playwright + inner operator loop | AgentCore Browser |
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
`report.md` rendered by `report.py` (HANDOFF.md section 7 structure).

## Cloud (M3)

```
CLI (cloud run) ──InvokeAgentRuntime──▶ Customer Agent runtime ──▶ Code Interpreter (customer role)
      │                                     │                  └──▶ Browser (CDP)
      │                                     └──▶ s3://<bucket>/runs/<run_id>/
      └──InvokeAgentRuntime──▶ Judge runtime ──▶ reads runs/<run_id>/, writes report.*
```

Stack: `infra/platform` (`CustomerAgentLabPlatform`). Bundle: `make bundle`.
