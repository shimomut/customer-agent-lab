# CLAUDE.md

Working rules for Claude Code in this repository. Read [docs/design.md](docs/design.md)
(purpose, principles, glossary), [docs/architecture.md](docs/architecture.md), and the ADRs in
`docs/decisions/` before non-trivial work.

## This repository will be public

Never commit, even in samples, tests, comments, or commit messages:
credentials, account IDs, email addresses, internal domains/URLs/tool names,
unreleased features or endpoints, non-public stages, or real test results.
Use placeholders such as `<test-account-id>`. Non-public configuration must be
loadable from outside the repo (D13). `make identifiers` (also run in CI
and by the `make hooks` git hooks) flags non-placeholder account IDs and private patterns.

## Backlog and discussions

- Track the backlog and bugs as GitHub Issues (labels such as `bug`, `enhancement`,
  `documentation`). One issue per change; reference it from commits and PRs (`#N`).
- Hold larger, open-ended discussions (direction, design options, new decisions) in
  GitHub Discussions. Record the outcome as an ADR, and file issues for the work.
- Write issues and discussions in English. They become public with the repository, so the
  rules above apply to them too.

## Decisions

Follow the founding decisions D1–D14 in [ADR 0000](docs/decisions/0000-founding-decisions.md)
and later ADRs as-is ([index](docs/decisions/README.md)). To change one, propose it with reasoning; once accepted, record it as
an ADR in `docs/decisions/NNNN-title.md`. Answers to open questions about AgentCore go there
too (see ADR 0004). Do not implement AgentCore features from guesses — check current
official docs first.

ADRs keep the reasons and are not rewritten; a later ADR that changes one adds a status
note to it. design.md, architecture.md, and the user guide describe the current state:
update them in the same change as the code, and link the ADR for the why.

## Layout

See [docs/decisions/0001-repository-layout.md](docs/decisions/0001-repository-layout.md).
Agent code is the `customer_agent_lab` package under `src/`. Lambdas are in
`customer_agent_lab/lambdas/` (standard library + boto3 only; ADR 0006); infra lives in
`infra/`; `schemas/` is the source of truth for data formats.

## Commands

`make help` lists utility targets (`make check` runs everything CI runs). Underlying commands:

```bash
uv sync && uv run playwright install chromium    # install (Python 3.12)
uv run pytest                                    # tests
uv run ruff check . && uv run ruff format .      # lint + format
uv run customer-agent-lab validate products/     # validate lab.yaml files and tests (ADR 0013)
uv run customer-agent-lab new <dir> [--shared]   # scaffold a commented lab.yaml
uv run customer-agent-lab show <dir>             # merged settings and where each came from
uv run customer-agent-lab run --help             # run a test: backend local | agentcore (ADR 0019)
uv run customer-agent-lab judge runs/<run_id>    # (re-)judge a run; `report` re-renders report.md
uv run customer-agent-lab aggregate runs/<id>... # group findings of repeated runs (ADR 0015)
uv run customer-agent-lab cleanup --help         # Janitor for a run (or --sweep), by backend
make cdk-diff / cdk-deploy / cloud-run           # AgentCore platform (see README)
make cloud-cleanup RUN_ID=... / cloud-sweep      # Janitor Lambda (ARGS="--dry-run <test_dir>")
uv run customer-agent-lab schedule --help        # scheduled cloud runs (ADR 0014)
uv run customer-agent-lab version                # this CLI's and the deployed platform's version
make test-account-deploy TEST_PROFILE=...        # roles + Budget in a test account (ADR 0007)
make release VERSION=X.Y.Z                       # bump, commit, tag on clean main; no push (ADR 0025)
```

## Implementation rules

- Python 3.12, uv, ruff, pytest. Keep `ruff check`, `ruff format --check`, and `pytest` green.
- Unit-test all logic that does not call a model (schema validation, reports, Janitor).
- Tools return structured data. Never put raw screenshots or DOM in the agent's context (D2).
- Tools sit behind interfaces with local (subprocess, Playwright) and AgentCore backends.
- The Judge must not see the Customer Agent's reasoning — only charter, guide, and evidence (D3).
- Model IDs come from configuration, never hard-coded (D7).
- All evidence for a run goes under one `run_id` folder (locally `runs/<run_id>/`, gitignored).
- Every AWS resource created during a test carries `product` and `run_id` tags where the request allows it; the Janitor attributes the rest from CloudTrail (D12, ADR 0027).
- Change a data format by editing the JSON Schema in `schemas/` first, then samples and tests.

## AWS changes

Never run `cdk deploy`, `cdk destroy`, or other write operations against AWS without the
user's explicit go-ahead for that change; show `cdk diff` first.

## Safety

Tests run only in dedicated test accounts with Budgets and per-run limits.
High-impact operations (GPU launches, destructive actions) require approval.
Always redact credentials (keys, tokens, sign-in URLs) in evidence, screenshots, and videos.
Account IDs and ARNs are masked by default (`evidence.mask_account_ids`); products for
internal testing turn this off because feature teams need them to investigate.
