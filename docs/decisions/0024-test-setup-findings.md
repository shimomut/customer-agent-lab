# 0024: Test-setup, agent, and harness findings apart from product findings

- Status: proposed
- Date: 2026-12-16
- Issue: #47

## Context

ADR 0003 gave findings one category for everything that was not the product:
`agent-failure`, "the problem came from the executing agent or its tools". Using the
reports showed three different things behind it, with different owners:

- **Gaps in the test's setup.** A documentation site missing from `allowed_domains`, a
  permission the goal needs but the customer's role lacks, a detail the charter should
  have given (an existing resource name), an approval that was denied because nobody
  approved in advance. The test author fixes these in `lab.yaml`, the test account, or
  the `run` command line.
- **Mistakes of the Customer Agent.** It misread the guide or skipped a step. A re-run,
  or a clearer charter or working method, is the answer.
- **Defects of the framework's tools.** A tool error, a page that could not be parsed.
  These belong in this repository's issues, and are worth counting across runs.

They were also counted with the product findings. A run stopped by a missing
`allowed_domains` entry showed a `critical` finding in the severity counts and
`goal_achieved: no`, which reads as a product failure. The same happened in `aggregate`.

"Test" in `test-setup` is the test directory, the unit of `run` (design.md glossary). It
applies to every use case (`doc-review`, `reproduce`, `workshop`, `permission`), not only
product testing.

## Decision

### Three run categories instead of `agent-failure`
- `test-setup`: the test's settings or test account stopped the customer: `lab.yaml`
  (for example `allowed_domains`, `budget`, the charter), role permissions outside what
  a `permission` test probes, information missing from the charter or guide that the
  test should provide, or a denied approval.
- `agent`: a mistake of the Customer Agent.
- `harness`: a defect of the framework's tools.

`bug`, `documentation`, `ux`, `security`, and `cost` are product categories. The run
categories never count toward the product severity counts (report summary, `runs`,
the `findings` of each run in `aggregate`, the `findings` of cloud and scheduled run
summaries). They get their own section in `report.md` (5. *Test setup, agent, and
harness*) and in `aggregate.md`. `aggregate` groups them apart from product findings
(the grouper is called separately for each side, so a group never mixes them) and
counts them per run in `run_findings`, so a harness defect can be counted across runs.
Human confirmation of critical and high findings (ADR 0003, ADR 0020) is unchanged and
applies to all categories. A product that denies what the guide says the customer may do
is still a product finding; in a `permission` test, the probed actions are the product
under test and are never `test-setup`.

### `goal_achieved: blocked`
A fourth value, for when a setup gap kept the goal from being evaluated. It says nothing
about the product. `goal_assessment` records how far the customer got before the block.
The Judge's structured verdict rejects `blocked` without at least one `test-setup`
finding naming the gap, so the model is asked to correct it.

### A structured suggested fix for each `test-setup` finding
`suggested_fix` has `where` (`lab_yaml`, `test_account`, or `cli_option`), `key` (for
example `allowed_domains`, an IAM action, or `--approve`), and `change` in words; the
finding's evidence backs it. The finding schema requires it for `test-setup` and allows
it on no other category; the Judge's model rejects a `test-setup` finding without one.
It is shown in `report.md` (a table and each finding's details), in `runs --json`
(`suggested_fixes`, with the finding's evidence), and the skill tells coding agents to
show it to the user and ask. Applying it stays the user's decision: nothing edits a test,
the test account, or the command line automatically. The old-client rule of ADR 0021 now
reports a costly old client as `test-setup` with a fix for `target.aws_cli`.

### The Judge classifies from evidence (D3)
The Judge still sees only the charter, the guide, the rubric and references, and the
evidence. It decides the category from what the evidence shows (for example
`blocked_navigation` in a browser report, a denied approval in the journal, an
`AccessDenied` on an action the charter needs), not from the Customer Agent's own
explanation. It does not see `lab.yaml` beyond the charter, so `key` is its best
reading of the evidence; the rubrics and the prompt name the common keys.

### Existing reports with `agent-failure`
Reports are evidence of how a run was judged and are never rewritten. Schemas no longer
accept `agent-failure` for new output. On read, `report.md` rendering, `runs`, `review`,
and `aggregate` map `agent-failure` to `agent` (`categories.upgrade`), mark it *judged as
agent-failure* in `report.md`, and point to re-judging (`judge runs/<run_id>`) for the
three-way split. `agent` is the closest of the three and keeps old reports out of the
product counts. A baseline `aggregate.json` with an `agent-failure` group is read the
same way (`aggregate.load_baseline`). The journal note kind `agent_failure` that the
Customer Agent records is unchanged: it is a claim in the evidence, not a category.

## Consequences

- Product severity counts and aggregate problems no longer include setup gaps, agent
  mistakes, or harness defects. Comparing counts with reports from before this change
  needs care: old `agent-failure` findings were counted before and are not now.
- `report.md` has eight sections instead of seven.
- The Judge can still put a finding in the wrong side. The user can dismiss it in
  `review.yaml` (ADR 0020); changing a category by review is not supported yet.
- A suggested fix can be wrong, because the Judge does not see the whole `lab.yaml` or
  the test account. Keeping it a suggestion is deliberate.
