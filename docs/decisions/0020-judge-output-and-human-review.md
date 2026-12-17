# 0020: Judge output and human review

- Status: proposed
- Date: 2026-12-16
- Issues: #49

## Context

ADR 0003 made `report.json` the Judge's typed verdict and `report.md` a rendering of it.
Using the reports showed a gap between what the Judge writes and what a reader needs:

- The Judge prompt allowed "notable positives as info findings". In a product run the
  Judge reported "the timings match the guide and the reference notes" as an `info` /
  `bug` finding. Readers took it for a problem, and it was counted with the real ones.
  The rubrics define `info` as suggestions or context, not as positive results.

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

## Consequences

- Reports written before this change have no `confirmations` and no evidence on
  `value_assessment`. Both are optional in the schema, so they still validate and render.
