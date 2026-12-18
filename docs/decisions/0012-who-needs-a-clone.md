# 0012: Who needs a clone

- Status: accepted; the release process and version policy are in ADR 0025
- Date: 2026-12-15

## Context

Test authors should not need the repository (#6). The platform is deployed with a CDK
app (`infra/platform`) and a runtime bundle that `scripts/build_runtime_bundle.py` builds
from `uv.lock` and the source tree (ADR 0005). #7 asked whether platform operators should
also work without a clone.

## Decision

| Role | Needs | Commands |
|---|---|---|
| Test author | The CLI (`uv tool install git+...@<version>`) | `new`, `validate`, `run`, `cloud run/tail/fetch`, `judge`, `report`, `skill` |
| Test-account owner | The CLI and the AWS CLI | `test-account template`, then `aws cloudformation deploy` |
| Platform operator | A clone of the repository at the release being deployed | `make cdk-diff`, `make cdk-deploy`, `make test-account-deploy` |

- Platform deployment stays clone-only. Operators are few, and building the bundle from
  `uv.lock` keeps the deployed runtimes reproducible. Shipping the CDK app in the package
  would mean pinning the runtime to whatever the operator's tool environment resolved.
- Test authors install the CLI **at the platform's version**. The CLI and the runtimes
  exchange payloads, and new options (for example `charter_yaml` for `--charter-file`)
  need a runtime that knows them. Local runs do not use the platform.
- Releases are git tags. The operator deploys from a tag and tells test authors which tag
  to install.

## Consequences

- No `platform` commands in the CLI. The `make` targets are the operator interface.
- Checking that the CLI and the deployed runtime versions match is a possible later
  improvement. For now it is documented.
