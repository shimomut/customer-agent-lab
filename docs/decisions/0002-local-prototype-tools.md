# 0002: Local prototype tools (M1)

- Status: accepted
- Date: 2026-12-09

## Context

M1 needs the Customer Agent to use APIs and a browser locally, with backends that can be
swapped for AgentCore Code Interpreter and Browser in M3 (former HANDOFF.md §9).

## Decisions

### Browser tool runs a small operator loop inside the tool
`use_browser(instruction)` runs an inner Strands agent (the *browser operator*) with
primitive actions (go_to, click, type_text, read_page, ...). Page text and element
lists stay in the operator's context; the Customer Agent receives only a short
DONE / SAW / RESULT report and screenshot paths.

This implements D2 ("fine-grained actions and retries happen inside the tool") and is
not an additional agent in the D6 sense: it has no role, goal, or judgment of its own
and cannot call the Customer Agent's tools. Its model is configurable
(`model.browser_operator`, defaulting to `model.customer_agent`).

### API execution is AWS CLI only, via a policy-checked subprocess
- Executable allowlist: `aws`. No shell.
- Credentials are resolved in-process from `--target-profile` and passed as environment
  variables; `HOME`, `AWS_CONFIG_FILE`, and `AWS_SHARED_CREDENTIALS_FILE` point into the
  run workspace, so other local profiles are unreachable.
- Commands that return credentials (`configure`, `sts assume-role`, `get-session-token`,
  `ecr get-login-password`, `iam create-access-key`, ...) and `--profile` are rejected.
- Local file arguments must stay inside the run workspace.
- Output is masked (test account ID → `<account-id>`, credential-shaped strings
  redacted) before it is saved or returned to the model. The agent may write
  `<account-id>` in commands; it is substituted before execution.

This is defense in depth for a local prototype, not a sandbox.

### Network restriction is partial locally
The guide reader and browser only open https URLs on `allowed_domains` (subdomains
included). The browser blocks disallowed top-level and iframe navigations but not
sub-resources (scripts, images), because product consoles load assets from CDNs.
Enforced network restriction is an M3/M4 item (former HANDOFF.md §10, see ADR 0004).

### Tools run sequentially
Both agents use Strands' `SequentialToolExecutor`. A customer acts one step at a time,
and concurrent calls made evidence order ambiguous (a read raced a delete in an early run).

### Deferred
- Console sign-in (D11) is M4; in M1 the browser is used for public pages only.
- USD budget enforcement needs per-model pricing; M1 enforces wall-clock time
  (`max_minutes_per_run`), turns (`--max-turns`), and optional `max_total_tokens_per_run`,
  and records token usage in the manifest. Browser operator tokens are not yet included.
- Tag enforcement (D12) is by instruction only until Policy (M4).
