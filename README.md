# customer-agent-lab

A multi-agent system that uses a product from the customer's point of view, with a
goal in mind, and independently evaluates the results.

- **Customer Agent** — given a *charter* (persona, goal, constraints, exit criteria),
  explores the product through its APIs and web console the way a customer would,
  and records evidence (screenshots, command output, traces).
- **Judge** — a separate agent that sees only the charter, the user guide, and the
  evidence, and produces a report of findings rated by severity.

Built on [Strands Agents](https://strandsagents.com/) and
[Amazon Bedrock AgentCore](https://aws.amazon.com/bedrock/agentcore/).

![Overview: users, the platform account, and the test account](docs/slides/architecture-0-overview.svg)

> **Status:** early development (milestones M1-M4: local and AgentCore runs, Judge, reports, console sign-in, and cleanup).
> See [docs/design.md](docs/design.md) for the design, [docs/architecture.md](docs/architecture.md)
> for how it is built, and [GitHub Issues](https://github.com/shimomut/customer-agent-lab/issues) for the roadmap.

## Use cases

Product testing, documentation quality review, issue reproduction, demo recording,
workshop pre-validation, and permission verification. Each use case changes only the
charter, the Judge's rubric, and the output format.

## ⚠️ Safety

- **Run only against dedicated test accounts.** The Customer Agent creates, modifies,
  and deletes real cloud resources. Never point it at an account that holds anything
  you care about.
- **Set spend limits.** Configure AWS Budgets in the test account in addition to the
  per-run budget and time limits in the test settings.
- **Operate only systems you are authorized to use.** The browser tool drives real
  websites; use it only on systems you own or have explicit permission to test.
- Screenshots and recordings can contain account IDs and other identifiers; review
  them before sharing.

## Getting started

Requires [uv](https://docs.astral.sh/uv/) (Python 3.12 is installed automatically).

### Install without cloning (test authors)

To write and run tests against an already deployed platform, install the CLI and keep
your tests anywhere, for example in a campaign directory of your own. The usual way is to
let your coding agent write and run the tests:

```bash
uv tool install git+https://github.com/shimomut/customer-agent-lab@v<X.Y.Z>    # the platform's release tag
customer-agent-lab install-browser                  # Chromium for local runs, once per machine
customer-agent-lab version                          # this CLI's version and the platform's
cd my-campaign
customer-agent-lab skill --install .claude/skills   # Claude Code; `skill` prints it for other agents
```

TAB completion of commands, options, test directories, and run ids (bash or zsh; add
the line to `~/.bashrc` or `~/.zshrc`):

```bash
eval "$(uvx --from argcomplete register-python-argcomplete customer-agent-lab)"
```

See [Shell completion](docs/user-guide.md#shell-completion) for other ways.

Then ask the agent, for example: "Write a customer-agent-lab test for <feature> from its
public getting-started guide, and run it locally." The skill, which comes with the user
guide and an example campaign at the CLI's version, walks the agent through collecting the
public guide, writing the files, showing you what the Customer Agent will see, running,
and reading the report. It asks you for the test-account profile, the model, and the
limits. Before each run, it shows you the target account and the plan (`run --check`).
Only after you confirm does it start the run, with `--confirm-account <id>`. See
[Working with a coding agent](docs/user-guide.md#working-with-a-coding-agent).

To write tests by hand:

```bash
customer-agent-lab new my-product --shared   # commented lab.yaml shared by the tests below
customer-agent-lab new my-product/first-run  # a test: its charter
customer-agent-lab validate my-product
customer-agent-lab show my-product/first-run # merged settings, and where each came from
customer-agent-lab show my-product/first-run --as customer-agent   # what the agent will see
```

Then run locally or on the platform with `run`: `backend: local | agentcore` in `lab.yaml`
chooses where, and `--local` / `--agentcore` override it. Follow a run with `tail`; on
the platform, `run --detach` returns at once, and `status`, `finish`, and `fetch` pick it
up later. List local runs with `runs`,
and re-judge or re-render with `judge` and `report`. The commands are the same as below;
`make` targets need a clone. Install the CLI at the version of the deployed platform
(ask its operator): the CLI and the runtimes exchange payloads, and newer options need a
matching runtime. Local runs do not use the platform. See the
[user guide](docs/user-guide.md) for writing tests. Deploying the platform itself still
needs a clone (`infra/`). Test-account owners can get the CloudFormation template from the
CLI: `customer-agent-lab test-account template --output test-account.yaml`.

### Work on the repository

```bash
make install   # uv sync + Playwright Chromium
make check     # lint, format check, tests, validate samples, identifier check
make hooks     # git hooks: block real account IDs in commits and commit messages
make help      # list all targets
```

The identifier check (`scripts/check_identifiers.py`) flags 12-digit account IDs other than
documented placeholders such as `123456789012` and `111122223333`. To also catch private
names (internal accounts, teams, hosts), list regular expressions, one per line, in a
gitignored `.private-patterns` file at the repository root, or point `CAL_PRIVATE_PATTERNS`
at a file elsewhere.

### Run a test locally

You need two AWS identities:

- **Target**: a profile for a *dedicated test account* with customer-equivalent
  permissions. The Customer Agent acts with these credentials.
- **Platform**: a profile (or the default credential chain) that can call Amazon Bedrock
  with the model you choose.

```bash
uv run customer-agent-lab run products/example/first-time-setup \
  --target-profile <test-account-profile> \
  --platform-profile <bedrock-profile> --bedrock-region us-west-2 \
  --model <bedrock-model-or-inference-profile-id>
```

The profiles, region, and model can be defaults in a `lab.yaml` (`run:` section) above the
test, for example in your campaign directory. Or put `TARGET_PROFILE`, `PLATFORM_PROFILE`,
and `MODEL` in a gitignored `local.mk` and run `make run` (`make runs` lists past runs).

The CLI shows the target identity and asks for confirmation before starting. Without a
terminal (a coding agent), `--check` prints the identity and the plan, and
`--confirm-account <account-id>` starts the run only in that account. `--approve
"<statement>"` approves the charter's `require_approval` actions in advance. Evidence
is written to `runs/<run_id>/` (`manifest.json`, `evidence/`, `journal.jsonl`), which
is gitignored. After the run, the Judge writes `report.json` and `report.md` to the
same directory (skip with `--no-judge`; re-judge with `customer-agent-lab judge
runs/<run_id>`, or `make judge`). Review output before sharing.

### Run on Amazon Bedrock AgentCore

`infra/platform` is a CDK app that deploys the platform into your account: an S3 bucket,
the Customer Agent and Judge runtimes, a custom Code Interpreter (whose execution role holds
the customer's permissions), and a custom Browser. It uses direct code deployment, so no
container engine is needed; Node.js is needed for the CDK CLI (`npx aws-cdk@2`).

```bash
make cdk-diff   PLATFORM_PROFILE=<profile>   # rebuild the bundle if stale, review changes
make cdk-deploy PLATFORM_PROFILE=<profile>
uv run customer-agent-lab version --profile <profile>  # which code the platform runs
make cloud-run  PLATFORM_PROFILE=<profile> MODEL=<bedrock-model-or-inference-profile-id>
```

`cloud-run` (`customer-agent-lab run <test_dir> --agentcore`, or `backend: agentcore` in
`lab.yaml`) uploads the test's inputs (merged settings and the files they name) to S3,
starts the run on AgentCore, judges it, and downloads
the run to `runs/<run_id>/`, then the Janitor deletes what the run created (result in
`janitor.json`; `make cloud-cleanup RUN_ID=...` / `make cloud-sweep` run it by hand, with
`ARGS=--dry-run` to preview). By default the customer role lives in the platform account and
is limited to S3 buckets named with the test's `target.resource_name_prefix`; it cannot create a
bucket without the `product` and `run_id` tags. Use a dedicated account. Setting
`target.account_role_arn` makes local runs assume that role instead (see
[ADR 0006](docs/decisions/0006-test-account-isolation.md)).

The CDK app rebuilds the runtime and Lambda bundles when the sources changed, so a plain
`cdk deploy` in `infra/platform` deploys current code too (`CAL_SKIP_BUNDLE=1` skips it).

Deploy shared platforms from a release tag; `make cdk-deploy` warns otherwise. How to cut
a release and what a version number promises: [docs/releasing.md](docs/releasing.md).

### Scheduled runs

`schedule create <test_dir> --expression 'cron(0 3 * * ? *)'` snapshots a test and
runs it on a schedule, with judging and cleanup, and without a redeploy
([ADR 0014](docs/decisions/0014-scheduled-runs.md)). Schedules run at most 4 times a day,
end after 30 days (`--days`, at most 90), and at most 2 scheduled runs are in progress at
once. `schedule list | show <name> | delete <name>` manage them. `show` lists recent
runs; `fetch <run_id>` downloads one.

### Separate test account

For products that create IAM roles or clusters, use a dedicated test account
([ADR 0007](docs/decisions/0007-real-product-runs.md)):

1. List the account in `infra/platform/targets.json` (gitignored; see
   `targets.example.json`) and run `make cdk-deploy`.
2. Deploy the roles into the test account with the platform's `CustomerRuntimeRoleArn` and
   `JanitorRoleArn` outputs:
   `make test-account-deploy TEST_PROFILE=<profile> TEST_STACK_ARGS="PlatformCustomerRuntimeRoleArn=... PlatformJanitorRoleArn=..."`
3. Set `target.account_role_arn` to the stack's `CustomerRoleArn` output.

Tests can also list `target.cli_tools` (`kubectl`, `helm`), pin the sandbox's AWS CLI
(`target.aws_cli`), allow scripts
(`target.allow_scripts`, AgentCore only), and define fixtures that the harness creates
before the agent starts. Keep non-public settings outside this repository, in a `lab.yaml`
in a parent directory of your tests.

### Separate platform deployments

To run unrelated work without touching a running platform, deploy a named copy: add
`DEPLOYMENT=<name>` (lowercase letters and digits) to the `cdk-*`, `cloud-*`, and
`test-account-deploy` targets. It gets its own stack (`CustomerAgentLabPlatform-<name>`),
runtimes, sandbox, bucket prefix (`cal<name>`), targets file
(`infra/platform/targets-<name>.json`), and test-account roles
(`customer-agent-lab-<name>-*`). Its runs tag resources with `deployment=<name>`, and each
deployment's Janitor deletes only resources with its own `deployment` tag (none for the
default deployment). The default deployment keeps its original names.

The Customer Agent can sign in to the AWS Management Console as the customer role
(`sign_in_to_console`). The login URL is a short-lived secret: it is opened in the browser
and redacted from evidence, and the model never sees it. Disable with `--no-console`.

## Concepts

| File | Purpose | Schema |
|---|---|---|
| `lab.yaml` (any level) | Settings, merged from parent directories down; the child wins. A directory whose settings are complete (guide, target, budget, models, and a `charter`, the exploratory instruction) is a test | [lab](schemas/lab.schema.json) |
| `runs/<run_id>/inputs/` | The merged settings and every file they name, as the run used them | [lab](schemas/lab.schema.json) |
| `runs/<run_id>/manifest.json` | Evidence collected in one run | [manifest](schemas/manifest.schema.json) |
| `runs/<run_id>/report.json` | Judge verdict and findings | [report](schemas/report.schema.json), [finding](schemas/finding.schema.json) |
| `runs/<run_id>/review.yaml` | A person's review of the findings: severity changes, dismissals, confirmations | [review](schemas/review.schema.json) |

Settings are configuration data; adding a test requires no redeployment.
The files in `products/example/` are samples with placeholder values.

To write your own tests, read the [user guide](docs/user-guide.md).

## Repository layout

```
src/customer_agent_lab/   Agents (Customer Agent, Judge), tools, runner, evidence store, CLI
schemas/                  JSON Schema for lab.yaml, finding, manifest, report, review, aggregate
products/example/         Sample lab.yaml settings and two tests
tests/                    Unit tests
docs/                     Design, architecture, user guide, decision records, diagrams (slides/)
infra/platform/           CDK app for the AgentCore platform (runtimes, Lambdas)
scripts/                  Runtime bundle builder, helpers
```

The Janitor and sign-in Lambdas live in `src/customer_agent_lab/lambdas/`.
`infra/test_account/` holds the CloudFormation template for a separate test account. See
[docs/decisions/](docs/decisions/).

## License

[MIT](LICENSE)
