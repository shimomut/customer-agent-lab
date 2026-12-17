# 0015: Aggregating repeated runs (M6)

- Status: proposed; aggregates use the severities and confirmations of each run's
  `review.yaml` and leave dismissed findings out ([ADR 0020](0020-judge-output-and-human-review.md));
  test-setup, agent, and harness findings are grouped and listed apart from the product
  problems, and baselines with `agent-failure` are read as `agent` ([ADR 0024](0024-test-setup-findings.md))
- Date: 2026-12-16
- Issue: #21

## Context

A test can run several times (`repeat`, scheduled runs in ADR 0014), but each run is
judged and reported on its own. ADR 0003 caps a single run at `medium` confidence and
reserves `high` for findings that recur across runs or that a human confirms. Nothing
counts recurrences yet, and nothing compares a set of runs with an earlier one.

The issue asked to evaluate AgentCore Evaluations and Memory for this. Facts from the
official developer guide (checked 2026-12-16):

- **Evaluations** scores an agent's own behavior from its OpenTelemetry traces with
  LLM-as-a-judge evaluators (built-in ones such as helpfulness and tool accuracy, or
  custom ones). It runs online on sampled sessions, on demand for given spans or traces,
  or as a batch job over sessions in CloudWatch Logs, and returns scores per evaluator.
- **Memory** gives an agent short-term memory within a session and long-term memory
  across sessions. Long-term memory holds insights extracted from conversations, such as
  preferences, facts, and summaries.

## Decision

### Our own aggregation over report.json, not Evaluations or Memory
- M6 aggregates **findings about the product**. Evaluations scores **the agent**. Its
  input is the agent's traces, including the Customer Agent's reasoning, and the Judge
  must not see that (D3). It also produces scores per evaluator, not product findings.
- Memory would carry knowledge from one run into the next. Each run must be a fresh
  customer, so the Customer Agent gets no memory. The Judge judges only the charter, the
  guide, and the evidence (D3), so it gets none either. History is the run directories
  and `report.json` files themselves: deterministic, reproducible, and already in S3.
- Evaluations may still be useful later to watch the Customer Agent's own quality
  (harness health, for example its `agent-failure` findings). That would be a separate
  issue and a separate ADR.

### `customer-agent-lab aggregate <run_dir>...`
- Input: judged runs of one test (same `test.name` and product tag). Runs with different
  settings (`test.sha256`) may be aggregated. The aggregate lists each run's sha256, so a
  reader can see which runs used which settings.
- Grouping: one model call puts findings that describe the same problem into groups. It
  sees only the findings from `report.json` (title, category, severity, actual,
  expected, guide reference), never evidence or transcripts. Code checks that every
  finding is in exactly one group, and any finding left out becomes a group of its own.
  `--no-model` groups by exact category and normalized title instead (offline, and for
  tests). The model ID comes from `--model` or the runs' Judge model (D7).
- Counting is code, not the model. For each group: the runs it appears in (`k/N`), the
  highest severity, and the member findings by run and ID.
- Confidence: a group found in 2 or more runs is `high` (ADR 0003, recurrence). A group
  from one run keeps the best confidence of its findings, at most `medium`.
- Diff: `--baseline <aggregate.json>` maps each group to a baseline group, in the same
  model call or by title with `--no-model`. Each group is marked `new` or `still_open`.
  Baseline groups that do not appear are listed as `not_seen`, never as "fixed": a
  problem not seen in N runs is not proof that it is gone.
- Output: `aggregate.json` (schema `schemas/aggregate.schema.json`) and `aggregate.md`,
  in `--out` (default `<runs_dir>/aggregates/<test>-<timestamp>/`). No AWS resources are
  involved. Cloud and scheduled runs are aggregated after `cloud fetch`.

## Consequences

- The model may group differently each time. The aggregate records the grouping and the
  model, and `--no-model` gives a deterministic baseline.
- Human confirmation, the other route to `high` in ADR 0003, is still not recorded.
  That would need a way to mark a finding as confirmed and is left for later.
- Scheduled runs (ADR 0014) do not aggregate automatically yet. An operator fetches the
  runs and aggregates them.
