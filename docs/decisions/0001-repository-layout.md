# 0001: Repository layout

- Status: accepted; the product directory layout (`products/<id>/product.yaml`, `charters/`) is superseded by [ADR 0013](0013-cascading-lab-yaml.md)
- Date: 2026-12-09

## Context

The former HANDOFF.md §8 proposed a draft layout with top-level `agents/` and `local/` directories.
Agents, tools, configuration loading, and report generation all share code (schemas,
data models, tool interfaces), and they must be importable both by tests and by the
AgentCore Runtime container.

## Decision

All agent-side Python code lives in a single installable package under `src/`:

```
src/customer_agent_lab/
├── agents/customer_agent/   # Strands Customer Agent
├── agents/judge/            # Strands Judge
├── tools/                   # tool interfaces + local and AgentCore backends
├── config.py                # load/validate product, charter, finding
└── cli.py                   # local entry point (replaces the draft's local/)
lambdas/
├── janitor/                 # separate deploy units with their own handler
└── signin_url/
infra/
├── platform/                # CDK (Python) app
└── test_account/            # plain CloudFormation template
schemas/                     # JSON Schema (packaged into the wheel at build time)
products/example/            # publishable samples only
tests/
docs/{architecture.md,decisions/}
runs/                        # local evidence and reports (gitignored)
```

Directories are created when the milestone that needs them starts. The top-level
`lambdas/` directory was superseded by `customer_agent_lab/lambdas/` (ADR 0006).

## Consequences

- One `pyproject.toml`, one lockfile, one import root (`customer_agent_lab`). The
  `src/` layout prevents tests from accidentally importing uninstalled code.
- Lambdas stay outside the package so their deployment bundles remain small; shared
  logic they need should be kept dependency-free.
- `schemas/` stays at the repository root (as the former HANDOFF.md required) and is
  force-included into the wheel; `config.py` falls back to the root copy in a checkout.
