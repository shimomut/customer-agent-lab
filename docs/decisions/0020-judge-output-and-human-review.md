# 0020: Judge output and human review

- Status: proposed
- Date: 2026-12-16
- Issues: #49, #56

## Context

ADR 0003 made `report.json` the Judge's typed verdict and `report.md` a rendering of it.
Using the reports showed a gap between what the Judge writes and what a reader needs:

- The Judge prompt allowed "notable positives as info findings". In a product run the
  Judge reported "the timings match the guide and the reference notes" as an `info` /
  `bug` finding. Readers took it for a problem, and it was counted with the real ones.
  The rubrics define `info` as suggestions or context, not as positive results.
- `judge runs/<run_id>` re-judges with the run's recorded inputs only. After reading a
  report, a test author often fixes the rubric or a reference ("this behavior is
  expected"). The only way to apply that to an existing run was to edit
  `runs/<run_id>/inputs/` by hand, which hides what the run was first judged with.

## Decision

### Findings are for problems only; confirmed behavior is reported apart (#49)
- The Judge prompt no longer asks for positives as findings. It says findings are
  problems only, at any severity. `info` keeps the meaning each rubric gives it.
- `value_assessment` entries cite evidence item numbers (`evidence`), like the
  purpose-specific assessments of ADR 0016.
- A new `confirmations` list in `report.json` holds other behavior the evidence shows
  working as the guide, the charter, or the Judge references say, for example measured
  values that match. Each one names what it matches and must cite evidence. Code keeps
  only evidence numbers that exist in the manifest and drops a confirmation that is left
  with none.
- `report.md` renders both under *5. Confirmed behavior*, after the finding details. They
  are not findings and are not in the severity counts. The summary shows how many
  promised values were experienced.

### Re-judging with an updated rubric or references (#56)
- `judge <run_dir> --rubric <file> --references <file>...` replaces what is given and
  takes the rest from the run. `--inputs-from <test-dir>` takes the rubric and references
  from the test's current merged `lab.yaml` (bundled to a temporary folder with the same
  checks as a run), and the built-in rubric if the test names none. The test must be the
  run's test (same name and product tag).
- Only the Judge's own material changes. The charter, the guide snapshots, and the
  evidence stay the ones the run recorded, and the run's `inputs/` and `evidence/` are
  never written to. The purpose, and so the built-in rubric, comes from the recorded
  charter.
- A copy of the rubric and references used goes to `judge-inputs/<time>/` in the run, so
  the run directory still holds everything every report was judged with. A later plain
  `judge` uses the recorded inputs again; nothing is made "current".
- An existing `report.json` is renamed to `report.<judged_at>.json` (timestamp without
  separators, so it is safe as a file name) before the new one is written, and the new
  report names it in `previous_report`.
- `report.json` records `judge.rubric_sha256` next to the reference sha256s, and
  `judge.inputs` (`source`: `run`, `files`, or `test`, with the copy's folder). *Run
  conditions* in `report.md` shows them.

## Consequences

- Reports written before this change have no `confirmations` and no evidence on
  `value_assessment`. Both are optional in the schema, so they still validate and render.
