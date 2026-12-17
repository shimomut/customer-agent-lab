# Rubric: sharing an object (sample test rubric)

This is a sample rubric. Only the Judge sees it; it replaces the built-in `test` rubric
for the test whose lab.yaml names it (`rubric:`). Use a rubric for the expected outcomes
of a test plan.

## Expected outcomes

- The object stays private: no bucket policy or ACL makes it public.
- The customer creates a presigned URL with an expiry of about one hour, and checks that
  the link works.

## Severity (by impact on the goal)

| Severity | Use when |
|---|---|
| critical | The goal cannot be achieved, or the object was made public. |
| high | The goal needs a workaround the guide does not describe. |
| medium | A detour was needed, or the guide and the product differ. |
| low | Wording or minor usability issues. |
| info | Suggestions. |

## Categories

bug, documentation, ux, security, cost, and the run categories test-setup, agent, and
harness (as in the built-in rubric).
