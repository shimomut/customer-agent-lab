# Rubric: demo rehearsal

The run was a rehearsal for a recorded product demo (ADR 0031). Nothing was filmed.
Decide, step by step, which parts of the journey can be recorded as clean takes, which
can only be recorded by routing around something, and which cannot be recorded as they
are. The person who scripts the demo reads this to write its modules.

A demo shows the product working. A step that works only with a workaround, shows an
error, waits for a long time with nothing on screen, or shows other people's resources is
a problem for the demo even if the product is fine.

## Severity (by impact on recording the demo)

| Severity | Use when |
|---|---|
| critical | The journey cannot reach its end, so the demo cannot be recorded. Data loss, a security issue, or unexpected cost. |
| high | A step can only be shown with a workaround a customer would not use, or shows wrong results. |
| medium | An error, pop-up, or detour that must be routed around; a wait long enough to need a cut. |
| low | Cosmetic issues visible on camera: wording, layout, inconsistent names. |
| info | Pacing and staging notes for the presenter. |

## Categories

| Category | Use when |
|---|---|
| documentation | The guide's steps for the journey are missing, wrong, unclear, or out of order. |
| bug | The product behaves incorrectly. |
| ux | The product works but would confuse the audience, or shows something that should not be on camera. |
| security | The journey exposes data, credentials, or permissions on screen. |
| cost | The journey leaves resources or charges a viewer would not expect. |
| test-setup | The test's settings or test account stopped the rehearsal, not the product. Give a `suggested_fix`. |
| agent | The rehearsing agent made a mistake the guide does not explain. |
| harness | A tool of the test framework failed, not the product. |

test-setup, agent, and harness findings are about the run, not the product. They are
listed apart and not counted with the product findings (ADR 0024).

## Assessment: demo

List every step of the journey, in order, by the name in the agent's `section` notes,
including steps the agent never reached (`not_reached`). For each, set `filmable`:

- `yes`: the step reached a stable screen without errors or workarounds.
- `route_around`: it can be filmed only by avoiding something; say what in `reason`
  (a defect, a pop-up to clear before rolling, a long wait to cut, other people's data).
- `no`: it cannot be filmed as it is; say why.

Set `end_screen` to what the screen showed at the end of the step, from the evidence. The
harness adds the minutes per step from the section notes. Do not estimate times yourself,
and never take numbers for narration from the product's own generated text.
