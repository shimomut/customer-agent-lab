# 0021: Pinning the AWS CLI in the sandbox and recording client versions

- Status: proposed (implemented; not yet verified in a cloud run); `agent-failure` is replaced
  by `test-setup` for an old client ([ADR 0024](0024-test-setup-findings.md))
- Date: 2026-12-16
- Issue: #55

## Context

The AgentCore Code Interpreter sandbox ships its own AWS CLI, and the harness used it as
it was. In one run it was a few minor versions older than the current public CLI, and
boto3 was not installed. The old CLI's service model did not know a documented request
field, so the request was rejected client-side (`ParamValidation: Unknown parameter`),
and a response member showed as unknown. The agent worked around it, and the Judge first
reported it as a product problem. Customers usually run a current CLI, so the run did
not match their experience. `target.service_models` is for unreleased APIs, not for "use
a current public CLI".

Facts from the AWS CLI user guide ("Installing past releases of the AWS CLI version 2",
checked 2026-12-16):

- A specific Linux release is `https://awscli.amazonaws.com/awscli-exe-linux-x86_64-<version>.zip`
  or `.../awscli-exe-linux-aarch64-<version>.zip`.
- Each archive has a PGP signature (`<archive>.zip.sig`) to check with `gpg` and the
  AWS CLI team's public key. AWS does not publish SHA-256 checksums.
- `./aws/install -i <install-dir> -b <bin-dir>` installs without sudo into directories
  the user can write; `--update` replaces an existing installation.

## Decision

### `target.aws_cli`
- A product pins the CLI with `target.aws_cli: {version, sha256, arch}`. `version` is a
  v2 version (`2.x.y`); `sha256` is required; `arch` is `aarch64` (default) or `x86_64`.
  There is no `url`: it is always the official archive for the version and arch.
- It cascades like any `target` key (ADR 0013). A child that changes `version` must
  change `sha256` too; if it does not, the checksum fails and the run stops.
- On AgentCore, the sandbox installs it when the session starts, before `cli_tools`,
  the same way as ADR 0010: download over HTTPS, check SHA-256, then unpack. The archive
  is unpacked with Python's `zipfile`, keeping the executable bits (no `unzip` needed),
  and installed with `aws/install -i /tmp/cal-aws-cli -b /tmp/cal-bin --update`. The bin
  directory comes first on PATH, so `aws` is the pinned CLI for `run_cli`, scripts, node
  sessions, and the harness's own probes. Any failure fails the run start.
- Locally the operator's installed `aws` is used, as for `cli_tools`.

### Default: no pin (the sandbox's own CLI)
A recent default would need a SHA-256 in the code. AWS publishes signatures, not
checksums, so the framework would have to download and verify each release itself and
update the default often; a stale default would be the same problem with an extra step.
Checking the PGP signature in the sandbox instead would depend on `gpg` being there,
which is not documented. So pinning is opt-in, and the product author records the
SHA-256 once, from an archive whose signature they verified. Recording the client
versions in every run (below) makes an old sandbox CLI visible without a pin.

### Architecture
The sandbox is Linux arm64, like the `cli_tools` presets and the Session Manager plugin
(ADR 0010, ADR 0017), so `arch` defaults to `aarch64`. The install script compares
`uname -m` with `arch` before downloading and fails with a clear message, instead of
installing a binary that cannot run.

### Client versions in the run conditions
- After the customer identity is known, the runner records `conditions.clients` in the
  manifest: the first line of `aws --version` and where that CLI came from (`sandbox`,
  `pinned`, `local`), plus `boto3` and `botocore` of the sandbox's `python3` (`null`
  if not installed). Locally only the CLI is recorded: there, python is the harness's
  own, not the customer's. A probe that fails leaves its entry out.
- The report lists them under Run conditions, and the Judge's prompt includes them.
- The built-in rubrics say that client-side validation errors from an old client are run
  conditions, not product findings (at most agent-failure).
- The conditions live in the manifest, where the other run conditions are; report.json
  does not repeat them.

## Consequences

- Teams testing new features can make the sandbox match a current customer CLI.
- The pinned CLI is downloaded once per run (tens of MB) and adds some seconds to the
  session start.
- Cloud runs need a platform deployed at this version (ADR 0012).
- Products must update the pin themselves; the framework does not track releases.
