# 0009: Judge-only reference material

- Status: accepted; `judge_references` and the `references/` folder are superseded by `references` paths in `lab.yaml` ([ADR 0013](0013-cascading-lab-yaml.md)). Judge-only isolation stays; `judge --references`/`--inputs-from` can re-judge with updated references ([ADR 0020](0020-judge-output-and-human-review.md))
- Date: 2026-12-15

## Context

Rubrics (ADR 0007, 0008) carry severity conventions and a test plan's expected outcomes.
Product teams also have material that is neither: internal notes on how a feature
behaves, expected values, known limits. Writing that into a rubric mixes *how to judge*
with *what is true about the product*, and a rubric applies to one purpose or one
charter only. The Customer Agent must not see this material (D3, ADR 0007).

## Decision

- A product directory may hold reference files in `references/`.
  - The product's `judge_references` lists files used for every charter.
  - A charter's `references` lists more files for that charter.
- The runner checks the files before the run starts: UTF-8 text, at most 256 KB in total,
  plain file names. It snapshots them into `inputs/references/` of the run, as it does the
  rubric. The Judge reads only the snapshot, so re-judging a run uses the same material.
- The Judge prompt adds them as "reference material for you only". Documentation
  findings still compare the evidence with the guide, not with the references.
- `report.json` lists the references used, with their sha256 (`judge.references`).
  `report.md` shows them under Run conditions. `judge.rubric` now also names the rubric's
  source (`built-in`, `product`, or `charter`).
- The Customer Agent never gets these files. `validate` and the runner reject guide files
  or a workspace under `references/` or `rubrics/`.

## Consequences

- Rubrics stay about judging, and references hold product facts. Both stay out of the
  Customer Agent's context.
- On the local backend, the agent's shell runs on the operator's machine, where the
  product directory also lives. This is no change from rubrics. Containment for model-run
  commands is the policy-checked `run_cli` (ADR 0002). On AgentCore, commands run in the
  Code Interpreter, which has no copy of the product directory.
