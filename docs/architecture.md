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
- M1 (local prototype): not started
