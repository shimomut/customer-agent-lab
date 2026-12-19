# 0016: More use cases: documentation review, reproduction, workshops, permissions (M7)

- Status: proposed
- Date: 2026-12-16
- Issue: #22
- Update (#66): `purpose: demo` is a rehearsal with its own rubric, and takes are
  recorded with `customer-agent-lab demo`; see [0031](0031-demo-video-recording.md).

## Context

design.md lists six use cases and says that only three things change between them: the
charter, the Judge's rubric, and the output format. Only product testing (`purpose:
test`) has a rubric. Other purposes fail with a clear error (ADR 0003). M7 is done when a
new use case needs nothing but those three things.

## Decision

### What a purpose selects
`charter.purpose` selects three things, and nothing else in the harness changes:

1. **The Customer Agent's opening and task** (`agents/customer_agent/prompt.py`): one
   short paragraph per purpose, for example "you are attending this workshop".
2. **The Judge's rubric** (`agents/judge/rubrics/<purpose>.md`): severity and category
   guidance, and what to assess. A test can still set its own `rubric` (ADR 0013).
3. **The output format**: an optional `assessment` object in `report.json`, with a
   structure per purpose. The Judge returns it as part of its structured verdict, and
   `report.md` renders it as a section after the summary. Findings keep one schema
   for every purpose, so aggregation (ADR 0015) works for all of them.

### The four purposes added

| Purpose | Agent is told | Assessment |
|---|---|---|
| `doc-review` | Use only the guide. When it does not say what to do, record a `doc_gap` note before trying anything else. | `doc_coverage`: each step the goal needed, and whether the guide `covered` it or it was `missing`, `wrong`, or `unclear` there, with a guide reference and evidence. |
| `reproduce` | Reproduce the reported situation described in the charter (opening exists since ADR 0007). | `reproduction`: `reproduced` yes/partially/no, the conditions, minimal steps, differences from the report, and evidence. |
| `workshop` | Attend the workshop in order. Record a `section` note when starting each section. | `workshop`: per section, whether it was completed (or completed with a workaround), stuck points, and minutes. Minutes come from the `section` notes' timestamps in code, not from the model. |
| `permission` | Check what the charter's `value_to_verify` lists as allowed or denied, with probes that do no harm (below). | `permission_checks`: each expectation, the expected and observed result (`allowed`, `denied`, `not_tested`), and evidence. An action expected to be denied but observed allowed is a `security` finding. |

### Safe probes for permission checks
Checking that a forbidden operation is denied means trying it, and if it is not denied,
it happens. The agent is told to probe without side effects first: read-only calls,
`--dry-run` where the API has it (`DryRunOperation` means allowed), or calls on
resources it created in this run. It must not try an operation on anything it did not
create. Anything else needs `require_approval`. The test account and its Budget stay the
hard boundary (ADR 0006, ADR 0007), as for every purpose.

### Not in this ADR
Demo video recording needs its own design. AgentCore Browser recordings are DOM replays,
not video (ADR 0004), and ffmpeg must not run in Lambda (D14). `purpose: demo` keeps
failing with a clear error that points to the issue.

## Consequences

- Adding a purpose means: an opening in `prompt.py`, a rubric file, and an assessment
  model with its schema and renderer. The runner, the tools, and the evidence stay the
  same.
- The `section` note kind is available to every purpose. Only `workshop` asks for it.
- A permission check that turns out to be allowed is real. The safe-probe rules lower
  the risk, and the test account limits it.
