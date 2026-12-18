# 0025: Release process and version policy

- Status: accepted
- Date: 2026-12-18
- Issue: #60

## Context

ADR 0012 says "releases are git tags" and that test authors install the CLI at the
platform's version, but not how a release is made or what a version number promises.
The version stayed `0.0.1` in two places (`pyproject.toml` and `__init__.py`), with no tags
or GitHub Releases. Before other teams use the framework (#19), they need to know which
tag to install and when an upgrade needs action from them.

The CLI and the platform exchange payloads (inputs bundle, `client.json`, runtime
invocations, Lambda events), so a CLI and a platform from different releases may not work
together. `customer-agent-lab version` (#59) shows both versions but only noted that they
differ.

## Decision

### SemVer 0.x

Versions are `0.MINOR.PATCH`. Until 1.0, a breaking change bumps MINOR; anything else
bumps PATCH. Move to 1.0 once the rollout has settled.

**Breaking** means a change that needs action from a user, a test author, or an operator:

- `lab.yaml` (`schemas/lab.schema.json`): a file that validated before fails, or means
  something different.
- CLI commands, options, and `--json` output that coding agents and scripts rely on
  (ADR 0018).
- Payloads between the CLI and the AgentCore runtimes or Lambdas.
- Run output formats (`manifest`, `report`, `finding`, `review`, `aggregate` schemas), so
  that older `runs/` can no longer be re-judged or re-rendered.
- The bundled skill, when its instructions no longer match the CLI.

### One version source

`src/customer_agent_lab/__init__.py` holds the version. `pyproject.toml` reads it
(`dynamic = ["version"]`, `[tool.hatch.version]`), and a unit test checks that they
cannot drift. The runtime bundle copies the source, so the platform reports the same
version.

### Change history: GitHub Releases only

No CHANGELOG file. Release notes are generated from merged PRs and issues, grouped by label
(`.github/release.yml`). Two labels mark what needs attention: `breaking` and
`platform-redeploy` (the change takes effect in cloud runs only after a platform deploy).
The release author writes a short summary of both at the top of the notes.

### Deploy from tags, warn otherwise

- Shared platforms are deployed only from a release tag (`vX.Y.Z`). `make cdk-deploy`
  warns when HEAD is not the tag of the current version or the code has uncommitted
  changes. Deploying a development platform from any checkout stays possible.
- `run --agentcore` and `version` warn when the CLI and the platform differ in
  MAJOR.MINOR, naming the tag to install. A PATCH difference keeps the existing note.
- `make release VERSION=X.Y.Z` bumps the version on a clean, pushed `main`, commits, and
  tags. It does not push; the operator pushes, creates the GitHub Release, and deploys.

The steps are in [docs/releasing.md](../releasing.md).

## Consequences

- Test authors install `@vX.Y.Z` and upgrade when the platform's MINOR changes; the
  warning tells them when.
- Every PR that is breaking or needs a redeploy gets the matching label, so the notes are
  right without a hand-written changelog.
- The platform's `PlatformVersion` output shows a release (`0.1.0+g<commit>`) only when it
  was deployed from a tag; anything else is a development deploy.
- ADR 0012's "releases are git tags" is now specified here.
