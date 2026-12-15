# User guide for test authors

This guide covers how to write good tests with customer-agent-lab: a product file, charters,
and the optional files around them, and how to read the results. The
[README](../README.md) covers installing and running. The ADRs in [decisions/](decisions/)
record *why* things work this way. The schemas in [`schemas/`](../schemas/) describe every
field. With the `# yaml-language-server: $schema=...` line at the top of a file, editors
show those descriptions as you type.

Working with a coding agent? `customer-agent-lab skill --install .claude/skills` installs a
skill that follows this guide.

## How a run works

1. You give a **product directory** (what the product is and where its guide lives) and a
   **charter** (who the customer is and what they want).
2. The harness creates any **fixtures** the charter needs, then starts the **Customer
   Agent**. The agent reads the guide and uses the product through the AWS CLI and the
   browser, with a customer's permissions in a test account. It records notes and evidence.
3. The **Judge** reads only the charter, the guide, the evidence, and the rubric. It never
   sees the agent's reasoning. It writes `report.json` and `report.md`.
4. The **Janitor** deletes what the run created.

Everything for one run is in `runs/<run_id>/`.

## Product directory

Start from a commented template:

```bash
customer-agent-lab new product my-product          # product.yaml and charters/
customer-agent-lab new charter my-product first-run
customer-agent-lab validate my-product
customer-agent-lab schema product                  # print a schema
```

```
my-product/
├── product.yaml          # required
├── charters/
│   └── <id>.yaml         # one file per charter; the id must match the file name
├── rubrics/              # optional, Judge only
│   ├── test.md           # replaces the built-in rubric for purpose "test"
│   └── <name>.md         # selected by a charter's `rubric: <name>`
├── references/           # optional, Judge only: product facts (ADR 0009)
├── faults/               # optional, harness only: fault scripts (ADR 0011)
├── agent_method.md       # optional, working method for the Customer Agent
├── fixtures/             # optional, parameter files for fixtures (any path works)
└── <workspace>/          # optional, files copied into the agent's working directory
```

[`products/example/`](../products/example/) shows every file and option, with the
optional ones commented out.

Keep product directories for non-public work **outside this repository**, and pass their
path to the CLI. Products are configuration data, so adding one needs no redeployment.

### product.yaml

The essentials:

- `guide`: the public pages a customer would read. The guide is the agent's only
  sanctioned source of product knowledge. Every page loaded is saved as evidence, so the
  Judge can tell "the guide says X" from "the agent guessed X".
- `allowed_domains`: hosts the guide reader and the browser may open. Add the console
  and sign-in domains if the charter uses the console. Navigation anywhere else is blocked
  and recorded.
- `target`: region, an optional `account_role_arn` (a customer-equivalent role in a
  dedicated test account), and what the customer has installed (`cli_tools`).
- `budget`: `max_minutes_per_run` is enforced. `max_usd_per_run` is only told to the
  agent, so the test account's cost Budget is the real limit.
- `tags`: `product` is required. The harness adds `run_id` and tells the agent to tag
  everything it creates. The Janitor finds resources by these tags.
- `model`: Bedrock model or inference profile IDs. `--model` overrides them for one run.

Other options:

- `target.cli_tools`: tools the customer has installed besides the AWS CLI. The agent
  runs them through `run_cli`. Use a preset (`kubectl`, `helm`: pinned versions, commands
  that open listeners or proxies are denied) or define your own (ADR 0010):

  ```yaml
  cli_tools:
    - kubectl
    - name: examplectl
      version: 1.2.3
      url: https://<official-release-url>/examplectl-linux-arm64.tar.gz
      sha256: <sha256-of-the-download>
      archive_member: examplectl/bin/examplectl
      allowed_subcommands: [list, describe, apply]   # optional allowlist
      denied_options: [--listen]
      file_options: [--config]                       # paths must be in the working directory
  ```

  On AgentCore the binary (Linux arm64) is downloaded and checked against `sha256` when
  the run starts. Locally, your installed binary of the same name is used. Interactive
  tools (shells, sessions) are not supported yet.
- `target.allow_scripts`: lets the agent run its own bash or python scripts in the cloud
  sandbox, as a customer would for polling or summaries. Scripts are recorded in full.
  This is never enabled on the local backend, which is your machine.
- `workspace`: a directory whose files are copied into the agent's working directory, for
  the persona's own tools (for example a load generator).
- `evidence.mask_account_ids` (default `true`): replaces account IDs with `<account-id>`
  in evidence, screenshots, and what the model sees. Turn it off only for internal
  testing, where the feature team needs real ARNs to investigate. Credentials are always
  redacted.

## Writing a charter

A charter is an exploratory test instruction, **not a script**. Describe a customer and
what they want, then let the agent find its way with the guide. Detailed steps would keep
the agent from showing where the guide falls short.

```yaml
id: first-time-setup
purpose: test
persona: >
  A backend engineer who has used AWS for a year but never this service.
goal: >
  Store a file in the service and give a teammate read access to it.
value_to_verify:
  - Setup takes minutes, not hours.
focus:
  - Whether the permission steps in the guide are complete.
constraints:
  forbidden_actions:
    - Make any data public.
  require_approval:
    - Create anything that costs more than a few dollars an hour.
exit_criteria:
  - The teammate can read the file.
  - You are stuck and the guide does not help.
  - The time budget is used up.
```

Guidelines:

- **Goal**: an outcome in the customer's terms ("serve predictions from my model"), not
  a feature checklist. Whether it was achieved is the pass criterion.
- **Persona**: what they already know. A persona who "knows Kubernetes but not this
  service" tests different gaps than one who knows neither.
- **Value to verify**: the promises the product makes. The Judge reports whether each
  one was experienced.
- **Constraints**: forbid what a customer must not do in your test account (touch other
  workloads, make data public). Do not forbid ways a real customer could reach a state;
  see fixtures below. `require_approval` makes the agent ask first. Locally you answer
  in the terminal. Cloud runs need `--approve "<statement>"`, which approves every request
  and records the statement.
- **Exit criteria**: include success, being stuck, and limits, so the agent knows when to
  stop.
- `rough_flow` is optional and only a hint. `repeat` runs the charter several times.
  Recurring findings are more trustworthy.

A one-off or generated charter does not have to live in `charters/`.
`run <product_dir> --charter-file <path>` (and `cloud run`, or `make run CHARTER_FILE=...`)
runs it against the product. Its rubric and fixtures must still exist in the product
directory, and the file is snapshotted into the run as usual.

### Fixtures are shortcuts, not boundaries

A fixture is a CloudFormation stack the harness creates before the agent starts, for a
precondition the charter is *not* testing (for example an existing cluster, when the
charter tests a feature on that cluster). Its outputs are given to the agent as "your
existing environment". When setup itself is the subject, leave it to the agent and the
guide.

The agent may still do anything a real customer could do to reach the state a test
needs: create another cluster, pick another version, change settings. Charters should
state the state to reach and leave that room. If the agent cannot reach it from public
information, that is a finding about the product.

Define fixtures in `product.yaml` and list them in the charter:

```yaml
# product.yaml
fixtures:
  base-cluster:
    type: cloudformation
    description: A cluster with two nodes, already running.
    template_url: https://<public-template-url>
    parameters_file: fixtures/base-cluster.json
    capabilities: [CAPABILITY_NAMED_IAM]
    timeout_minutes: 60

# charters/<id>.yaml
fixtures: [base-cluster]
```

Parameter values may use `{run_id}`, `{run_id_short}`, `{region}`, and
`{fixture:<name>.<OutputKey>}`. Independent fixtures are created in parallel. Fixture
time does not count against the agent's budget. `customer-agent-lab fixtures` creates
them without a run, so you can inspect them by hand.

### Faults: conditions a customer would not cause

Some tests need a condition a real customer would not create on purpose, such as a node
hardware error or a failing health check. The harness injects these. Telling the agent
how, or that it is coming, would spoil the test (ADR 0011).

```yaml
# product.yaml
faults:
  node-failure:
    script: faults/node-failure.py   # .py (boto3 available) or .sh
    description: Marks one worker node unhealthy.   # the Judge sees this, the agent does not
    timeout_minutes: 10
    high_impact: true                # ask the operator before each injection

# charters/<id>.yaml
faults:
  - name: node-failure
    after_minutes: 20                # from the start of the agent's session
```

- The script runs with the test account's customer credentials, so it needs
  `target.account_role_arn`. It gets `CAL_RUN_ID`, `CAL_REGION`, `CAL_TAGS` (put these on
  anything it creates), and `CAL_FIXTURES` (fixture outputs). Exit 0 when the fault is in
  place.
- `agent_can_trigger: true` gives the agent a `trigger_fault` tool that names the fault,
  and nothing more. Use it when the persona would plausibly cause the condition, for
  example in a resilience test.
- Each injection is `fault` evidence for the Judge, and is listed under Run conditions in
  the report. The Judge does not report the fault itself as a bug. It judges how the
  product and the guide helped the customer notice and recover.

## What the Customer Agent may and may not see

The Customer Agent must stay a customer. Anything you give it that a customer would not
have hides exactly the documentation gaps the agent exists to find.

| Goes to the Customer Agent | Goes only to the Judge |
|---|---|
| The charter (except `rubric`) | Rubrics: severity conventions, expected outcomes, known behavior |
| The guide pages | The evidence and the guide |
| `agent_method.md`: how to explore, record, and keep evidence | |
| Fixture descriptions and outputs | Reference files in `references/` |
| Names of faults it may trigger (`agent_can_trigger`) | Fault scripts, descriptions, and results |

- `agent_method.md` is for working method only, for example "take a screenshot after
  each console page you change". It must not contain product knowledge beyond the guide.
- Insider know-how belongs elsewhere. How to build a test rig goes into fixtures. What
  counts as a bug, and how severe, goes into `rubrics/<purpose>.md`. Expected results for
  a specific test plan go into a charter rubric (`rubric: <name>`).
- Product facts the Judge should know, such as internal behavior notes, expected values,
  and known limits, go into `references/`. List them in the product's `judge_references`
  (every charter) or a charter's `references`. They are snapshotted into the run and
  listed in the report. Documentation findings still compare the evidence with the guide,
  not with these notes.

## Reading the report

`report.md` has six sections:

1. **Summary**: whether the Judge thinks the goal was achieved, the agent's own outcome,
   findings by severity, elapsed time, and model usage. Critical and high findings are
   listed under *needs human confirmation*. Confirm them before acting on them.
2. **Run conditions**: product, charter, and guide versions (sha256), models, rubric and
   its source, Judge references, region, stage, backend.
3. **Findings**, ordered by severity.
4. **Finding details**: impact on the goal, what the guide said, what happened, evidence,
   and a recommendation.
5. **Exploration log**: where the agent got stuck, where it guessed beyond the guide,
   documentation gaps, and agent-side failures.
6. **Appendix**: the evidence list.

Notes:

- `agent-failure` findings come from the agent or its tools, not the product. Read them
  as limits of this run, not as product bugs.
- A single run gives at most `medium` confidence. Re-run (`repeat`, `--repeat`) to see
  whether a finding recurs.
- `customer-agent-lab judge runs/<run_id>` re-judges a run, for example after you change
  a rubric. `report` re-renders `report.md` without a model.
- Model usage is in the summary. AWS cost of what the agent created shows up in the test
  account's billing, under the run's tags.
- Review evidence before sharing it. Account IDs are masked by default and credentials
  always are, but screenshots can still show names you consider private.

## Following a cloud run

`cloud run` prints the run id. `customer-agent-lab cloud tail <run_id>` follows the
journal while the run is in progress and prints the S3 path of each new screenshot.
Evidence files reach S3 within about a minute of capture. `cloud fetch <run_id>` downloads
the run: when it has finished, everything; while it is in progress, what has been uploaded
so far.

## Cleanup

After each run, the Janitor deletes resources tagged with the run's `run_id`, including
fixtures, in dependency order. It covers SageMaker HyperPod clusters, CloudFormation
stacks, and S3 buckets. It also deletes stacks a product console created for the run's
fixtures (ADR 0008). The result is written to `janitor.json` and shown by the CLI.

- **Kept on purpose**: CloudWatch Logs log groups that services create for the run. They
  are evidence for the feature team.
- **Reported, not deleted**: untagged resources that look old, and any other resource
  type tagged with the run's `run_id`. The Janitor finds these through the Resource Groups
  Tagging API (for example EBS volumes or security groups the agent created outside a
  stack). Resources a stack owns go with the stack. Check the account when the Janitor
  reports leftovers.

The result is also shown in `report.md`, under *Appendix → Cleanup*.
- `--no-cleanup` keeps everything for inspection. Clean up later with
  `customer-agent-lab cleanup <product_dir> --run-id <run_id>` (or `cloud cleanup`). A
  periodic sweep removes leftovers past their TTL.
