# Releases and versions

How releases are made and what a version number promises. The reasons are in
[ADR 0025](decisions/0025-release-process-and-version-policy.md).

## Versions

Versions follow SemVer 0.x: `0.MINOR.PATCH`. Until 1.0, a **breaking** change bumps
MINOR; anything else bumps PATCH.

A change is breaking when a user, test author, or operator has to act:

- a `lab.yaml` that validated before fails or means something different;
- a CLI command, option, or `--json` output changes incompatibly;
- the payloads between the CLI and the platform (runtimes, Lambdas) change;
- older `runs/` can no longer be re-judged or re-rendered;
- the bundled skill no longer matches the CLI.

A CLI and a platform at different MAJOR.MINOR may not work together:
`customer-agent-lab run --agentcore` and `customer-agent-lab version` warn and name the tag
to install. From a source checkout the version reads `0.1.0+g<commit>` (`.dirty` with
uncommitted code).

The version is set in one place, `src/customer_agent_lab/__init__.py`; `pyproject.toml`
reads it from there.

## Labels

Release notes are generated from merged PRs and issues, grouped by label
([`.github/release.yml`](../.github/release.yml)). Label each change when it is merged:

| Label | Meaning |
|---|---|
| `breaking` | needs action from a user, test author, or operator (bumps MINOR) |
| `platform-redeploy` | takes effect in cloud runs only after the platform is deployed |
| `enhancement`, `bug`, `documentation` | the usual categories |
| `skip-changelog` | left out of the notes |

## Cutting a release

From a clone, on `main`, with everything merged and pushed:

```bash
make check                          # what CI runs
make release VERSION=0.1.0          # bumps __init__.py, commits "Release v0.1.0", tags v0.1.0
git push origin main v0.1.0
gh release create v0.1.0 --generate-notes
```

`make release` stops unless the tree is clean, `main` matches `origin/main`, the version is
newer, and the tag is new. It never pushes.

Edit the release notes: at the top, summarize the breaking changes (what to do) and
whether the platform needs a redeploy.

## Deploying a release

Deploy shared platforms only from a release tag:

```bash
git checkout v0.1.0
make cdk-diff   PLATFORM_PROFILE=<profile>
make cdk-deploy PLATFORM_PROFILE=<profile>
uv run customer-agent-lab version --profile <profile>   # platform 0.1.0+g<commit>
```

`make cdk-deploy` warns when HEAD is not the release tag or the code has uncommitted
changes. That is fine for a development platform, not for a shared one.

Then tell test authors the tag:

```bash
uv tool install --force git+https://github.com/shimomut/customer-agent-lab@v0.1.0
customer-agent-lab skill --install .claude/skills   # refresh an installed skill
```
