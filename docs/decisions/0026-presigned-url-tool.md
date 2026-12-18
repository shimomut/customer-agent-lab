# 0026: Opening CLI-generated sign-in URLs without exposing them

- Status: accepted
- Date: 2026-12-18
- Issue: #72 (follows #71)

## Context

Guides often have the customer run a command that prints a bearer URL and open it in a
browser: `aws sagemaker create-presigned-domain-url` (SageMaker Studio), the MLflow,
notebook instance, and Partner AI App equivalents, and similar commands of other products.
Anyone holding such a URL can sign in until it expires.

Since #71 the masker redacts these URLs' tokens and signatures, so they no longer reach the
model or the evidence through `run_cli`. That also means the Customer Agent cannot open
them, and these steps went untested. Copying the URL through the model, as before #71, put
a credential into the transcript, the evidence, the report, and the Judge's input.

`sign_in_to_console` (D11) already solves the same problem for the console: the harness
makes the URL and opens it in the browser itself.

## Decision

A tool, `open_presigned_url(command, purpose)`, available on both backends:

- The agent passes the **full command as the guide gives it**. The command goes through
  `run_cli`'s parser and policy (allowed programs, denied options, file paths), so it
  cannot do more than `run_cli` could.
- It must also match an **allowlist of presign commands**. Each entry names the leading
  words of the command and the JSON field that holds the URL. Built in:

  | Command | URL field |
  |---|---|
  | `aws sagemaker create-presigned-domain-url` | `AuthorizedUrl` |
  | `aws sagemaker create-presigned-mlflow-app-url` | `AuthorizedUrl` |
  | `aws sagemaker create-presigned-mlflow-tracking-server-url` | `AuthorizedUrl` |
  | `aws sagemaker create-presigned-notebook-instance-url` | `AuthorizedUrl` |
  | `aws sagemaker create-partner-app-presigned-url` | `Url` |

  A test adds its own in `target.presigned_url_commands: [{command, url_field}]` (additive
  in `lab.yaml`, not breaking under ADR 0025). The program must be `aws` or one of
  `target.cli_tools`.
- `--query` and `--output` are rejected, and for `aws` the harness adds `--output json`, so
  the output it reads is the documented JSON.
- The URL must be `https://` and its host in `allowed_domains`; otherwise the tool returns
  an error naming the host only. `use_browser` needs the same domain afterwards anyway.
- The tool opens the URL in the browser backend and returns, and records, only the page it
  reached (masked URL, title), a screenshot, and the masked command. The URL is replaced by
  a placeholder in anything the browser returns before masking.
- When `run_cli` output contains a URL with a redacted token, its result carries a hint to
  use `open_presigned_url`. The Customer Agent's instructions name the tool.

Rejected: a preset name plus parameters. It keeps the input small, but moves the agent away
from the guide's own command, which is what the test is about.

## Consequences

- Guide steps "run this command and open the URL" are testable without a credential in any
  run output.
- A product whose command prints the URL in another shape (not JSON, or in a list) needs a
  small extension of `url_field`, or stays untested (#76).
- `s3 presign` and similar URLs that are downloaded rather than browsed are out of scope;
  they stay masked in `run_cli` output.
