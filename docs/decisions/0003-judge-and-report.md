# 0003: Judge and report (M2)

- Status: accepted; findings are for problems only and confirmed behavior is reported
  apart, `judge` can re-judge with an updated rubric or references, and human
  confirmation is recorded in `review.yaml` ([ADR 0020](0020-judge-output-and-human-review.md));
  the Customer Agent's conversation is now `agent_transcript.jsonl`, written as it
  happens, and still not given to the Judge ([ADR 0023](0023-customer-agent-conversation-manager.md));
  `agent-failure` is replaced by `test-setup`, `agent`, and `harness`, counted apart from
  product findings, and `goal_achieved` can be `blocked` ([ADR 0024](0024-test-setup-findings.md))
- Date: 2026-12-09

## Decisions

### Inputs are limited to charter, guide snapshots, and evidence (D3)
The Judge reads `manifest.json`, the charter snapshot (`inputs/charter.yaml`, matched to
the manifest by sha256), the guide pages exactly as the Customer Agent saw them, and
evidence files. It never sees `agent_transcript.json`, has no credentials for the test
account, and its tools are read-only and confined to the run directory. It can view
screenshots as images.

### The agent's notes and outcome are claims, not facts
The prompt tells the Judge to verify the Customer Agent's notes and final outcome
against command output, screenshots, and the guide. Before accepting a "documentation
gap", it must search the guide itself; if the guide covers the point, the finding is
`agent-failure`. (M1 showed why: a guide-parsing bug made the agent report a false gap.)

### Structured verdict, deterministic post-processing
The Judge returns a typed verdict (Strands structured output, `agents/judge/models.py`).
Code then orders findings by severity, assigns IDs (`F-001`, ...), maps cited evidence
numbers to file paths, and validates each finding against `finding.schema.json` and the
whole report against `report.schema.json`. `report.md` is rendered from
`report.json` without a model, so it can be regenerated at any time (`report` command).

### Confidence and human confirmation
A single run can produce at most `medium` confidence; `high` is reserved for findings
that recur across runs or are confirmed by a human (former HANDOFF.md 5.3, aggregation in M6).
Critical and high findings are listed under `needs_human_confirmation`.

### Rubrics are files per charter purpose
`agents/judge/rubrics/<purpose>.md` holds the severity table, categories, and what to
assess. Only `test` exists; other purposes fail clearly until their rubric is added (M7).

## Consequences
- `run` judges each run by default (`--no-judge` to skip); a Judge failure does not lose
  the run's evidence. `judge` re-judges existing runs.
