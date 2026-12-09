# customer-agent-lab

A multi-agent system that uses a product from the customer's point of view, with a
goal in mind, and independently evaluates the results.

- **Customer Agent** — given a *charter* (persona, goal, constraints, exit criteria),
  explores the product through its APIs and web console the way a customer would,
  and records evidence (screenshots, command output, traces).
- **Judge** — a separate agent that sees only the charter, the user guide, and the
  evidence, and produces a report of findings rated by severity.

Built on [Strands Agents](https://strandsagents.com/) and
[Amazon Bedrock AgentCore](https://aws.amazon.com/bedrock/agentcore/).

> **Status:** early development (milestone M0: schemas and samples).
> See [HANDOFF.md](HANDOFF.md) for the design and roadmap.

## Use cases

Product testing, documentation quality review, issue reproduction, demo recording,
workshop pre-validation, and permission verification. Each use case changes only the
charter, the Judge's rubric, and the output format.

## ⚠️ Safety

- **Run only against dedicated test accounts.** The Customer Agent creates, modifies,
  and deletes real cloud resources. Never point it at an account that holds anything
  you care about.
- **Set spend limits.** Configure AWS Budgets in the test account in addition to the
  per-run budget and time limits in the product definition.
- **Operate only systems you are authorized to use.** The browser tool drives real
  websites; use it only on systems you own or have explicit permission to test.
- Screenshots and recordings can contain account IDs and other identifiers; review
  them before sharing.

## Getting started

Requires [uv](https://docs.astral.sh/uv/) (Python 3.12 is installed automatically).

```bash
uv sync
uv run pytest
uv run customer-agent-lab validate products/example
```

## Concepts

| File | Purpose | Schema |
|---|---|---|
| `products/<product>/product.yaml` | Guide sources, target account/region, allowed domains, budget, models | [product](schemas/product.schema.json) |
| `products/<product>/charters/<id>.yaml` | Exploratory test instruction (not a script) | [charter](schemas/charter.schema.json) |
| Finding (Judge output) | One issue with severity, evidence, and recommendation | [finding](schemas/finding.schema.json) |

Products and charters are configuration data; adding one requires no redeployment.
The files in `products/example/` are samples with placeholder values.

## Repository layout

```
src/customer_agent_lab/   Agents (Customer Agent, Judge), tools, config loading, CLI
schemas/                  JSON Schema for product, charter, finding
products/example/         Sample product definition and charter
tests/                    Unit tests
docs/                     Architecture notes and decision records
```

Planned: `lambdas/` (Janitor, sign-in URL) and `infra/` (CDK platform stack,
CloudFormation test-account stack). See
[docs/decisions/0001-repository-layout.md](docs/decisions/0001-repository-layout.md).

## License

[MIT](LICENSE)
