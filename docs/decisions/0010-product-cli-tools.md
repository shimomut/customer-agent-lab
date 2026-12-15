# 0010: Product-defined CLI tools

- Status: accepted
- Date: 2026-12-15

## Context

`target.cli_tools` was a fixed list (`kubectl`, `helm`) with versions and policies in the
code (ADR 0007). Other products need other tools. Adding each tool to the code would make
product needs a framework release, which goes against D9.

## Decision

- Each `target.cli_tools` entry is either a built-in preset by name, or the product's own
  definition:
  - `name`: the executable name and installed file name. It must not be `aws` or a preset.
  - `url`: HTTPS only.
  - `sha256`: required.
  - `version`: optional, for the record.
  - `archive_member`: the binary's path inside a `.tar.gz` or `.zip`, if the download
    is an archive.
- The presets keep their pinned versions and policies.
- Each tool has its own `run_cli` policy:
  - `allowed_subcommands`: an optional allowlist for the first positional argument.
  - `denied_subcommands`.
  - `denied_options`, in addition to the credential options denied for every tool
    (`--token`, `--password`, `--kubeconfig`, ...).
  - `file_options`: options whose value is a local file. The file must be inside the
    working directory; an `https://` URL is also accepted.
- On AgentCore, tools are downloaded into the sandbox when the run starts. The SHA-256 is
  checked before anything is put on PATH. Locally, the operator's installed binary of the
  same name is used, and the run fails if it is missing.
- The product author is responsible for the policy. For tools with powerful subcommands,
  prefer `allowed_subcommands`. Deny anything that opens listeners or proxies, starts
  interactive sessions, copies arbitrary local files, or installs plugins.

## Out of scope

Interactive sessions, such as a shell on a node or `aws ssm start-session`, need their
own design: #23.

## Consequences

- A new product tool is a product configuration change, not a code change.
- Positional file arguments cannot be checked generically. Only `file_options` are
  checked. Containment on AgentCore is the single-run sandbox; locally the policy is
  defense in depth, as in ADR 0002.
