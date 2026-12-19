# User guide for test authors

This guide covers how to write good tests with customer-agent-lab: `lab.yaml` settings,
the charter, and the optional files around them, and how to read the results. The
[README](../README.md) covers installing and running. The ADRs in [decisions/](decisions/)
record *why* things work this way. The schema [`schemas/lab.schema.json`](../schemas/lab.schema.json)
describes every field. With the `# yaml-language-server: $schema=...` line at the top of a file, editors
show those descriptions as you type.

## Working with a coding agent

Most test authors don't write these files by hand. They ask the coding agent on their
machine to do it ([ADR 0018](decisions/0018-coding-agents-drive-the-cli.md)):

```bash
customer-agent-lab skill --install .claude/skills   # Claude Code; `skill` prints it for others
```

Then ask, for example, "Write a customer-agent-lab test for <feature>, using its public
getting-started guide, and run it locally." The skill has the agent ask you for what only
you can give, such as the test-account profile, the model, and the limits. It keeps
insider knowledge away from the Customer Agent. It ships with this guide and an example
campaign as references, at the version of the installed CLI.

The agent works without a terminal, so the CLI asks for your decisions as options:

- `run <test> --check` prints the target account and the plan (models, limits, longest
  total time, approvals) without running anything, on either backend. After you confirm
  the account, the agent runs `run <test> --confirm-account <account-id>`. `--yes` is
  for people (local runs).
- `--approve "<statement>"` approves the charter's `require_approval` actions in advance,
  in your words. Without it, approval requests are denied when there is no terminal.
- `run --detach` on the AgentCore backend starts the run and returns. `status` and
  `finish` pick it up later, so judging and cleanup do not depend on the agent's session.
- `--json` on `validate`, `show`, `run`, `status`, `finish`, `cleanup`, and `runs` gives
  results as data.
- `skill --check .claude/skills` and `validate` warn when the installed skill is older
  than the CLI. Update it with `skill --install .claude/skills --force`.

## Shell completion

The CLI completes commands, options, and their values with TAB
([argcomplete](https://github.com/kislyuk/argcomplete)): directories for test
directories, folders under `runs/` for `judge`, `report`, and `aggregate`, and local run
ids for `tail`, `status`, `finish`, and `fetch`. Activate it once per shell, in
`~/.bashrc` or `~/.zshrc` (zsh needs `compinit`, which most setups already run):

```bash
eval "$(register-python-argcomplete customer-agent-lab)"
```

`register-python-argcomplete` comes with argcomplete. When the CLI is installed with
`uv tool install`, that script is not on your `PATH`; use
`eval "$(uvx --from argcomplete register-python-argcomplete customer-agent-lab)"`
instead. Or, with argcomplete installed for your shell (`pipx install argcomplete`),
`activate-global-python-argcomplete` turns it on for every program that supports it.

## How a run works

1. You give a **test directory**. Its `lab.yaml` settings, merged with those of its
   parent directories, say what the product is, where its guide lives, and the
   **charter**: who the customer is and what they want.
2. The harness copies the merged settings and every file they name into the run
   (`runs/<run_id>/inputs/`). It creates any **fixtures** the test defines, then starts the **Customer
   Agent**. The agent reads the guide and uses the product through the AWS CLI and the
   browser, with a customer's permissions in a test account. It records notes and evidence.
3. The **Judge** reads only the charter, the guide, the evidence, and the rubric. It never
   sees the agent's reasoning. It writes `report.json` and `report.md`.
4. The **Janitor** deletes what the run created.

Everything for one run is in `runs/<run_id>/`, including its inputs, so a run can be
re-judged from its own directory.

![Overview: users, the platform account, and the test account](slides/architecture-0-overview.svg)

## Settings: lab.yaml

All settings live in files named `lab.yaml`, at any directory level (ADR 0013). For a
test directory, the CLI reads the `lab.yaml` there and in each parent directory, and
merges them from the top down. The child wins:

- mappings (such as `target` or `budget`) merge key by key;
- scalars and lists (such as `guide` or `references`) are replaced;
- `null` removes an inherited key, for example `fixtures: {base-cluster: null}`.

The search stops at a file with `root: true`, at your home directory (included), or at
the filesystem root. A directory whose merged settings are complete is a **test**: it has
`product`, `guide`, `target`, `allowed_domains`, `budget`, `tags`, `model`, and a
`charter` with `persona`, `goal`, and `exit_criteria`.

![Test definitions: cascading lab.yaml](slides/architecture-2-lab-yaml.svg)

How you arrange the directories is up to you. One directory per test with everything in
it works. So does a tree:

```
my-campaign/
├── lab.yaml               # run: profiles, model; private values such as account_role_arn
└── my-product/
    ├── lab.yaml           # product, guide, target, budget, tags, shared fixtures
    ├── first-run/
    │   └── lab.yaml       # charter
    └── share-a-file/
        ├── lab.yaml       # charter, rubric: judge/rubric.md, references: [...]
        └── judge/
            └── rubric.md  # Judge only
```

Start from a commented template, check, and see what a directory gets:

```bash
customer-agent-lab new my-product --shared     # settings for the tests below
customer-agent-lab new my-product/first-run    # a test (only the charter, if parents give the rest)
customer-agent-lab validate my-campaign        # every lab.yaml, and every complete test
customer-agent-lab show my-product/first-run   # merged settings, and which file set each key
customer-agent-lab schema lab                  # print the schema
```

[`products/example/`](../products/example/) shows every option, with the optional ones
commented out. Old product directories (`product.yaml` and `charters/`) convert with
`customer-agent-lab migrate <dir>`.

**Paths** (guide files, `working_method`, `workspace`, `rubric`, `references`, fixture
`parameters_file`, fault `script`) are relative to the `lab.yaml` that sets them. Nothing
is found by file name convention.

Keep settings for non-public work **outside this repository**. A `lab.yaml` in a parent
directory of your own (for example your campaign directory) can hold the account role,
stage, and profiles, while the tests stay shareable. Settings are configuration data, so
adding a test needs no redeployment.

### CLI defaults: backend, run, cloud, runs_dir

Options you would otherwise type every time can go into `lab.yaml`. Command-line options
win. Names and IDs only, never credentials:

```yaml
backend: local            # where run and cleanup execute: local or agentcore
run:                      # run, fixtures, cleanup, judge on the local backend
  target_profile: <test-account-profile>
  platform_profile: <bedrock-profile>
  bedrock_region: us-west-2
  model: <model-id>       # overrides model for all agents
cloud:                    # the platform: run and cleanup on agentcore, status, finish,
  profile: <platform-profile>   #   tail, fetch, schedule
  region: us-west-2
  stack: CustomerAgentLabPlatform
  model: <model-id>
runs_dir: runs            # relative to this file; default ./runs in the current directory
```

Commands that take a directory read these from its settings. The others (`judge`,
`report`, `status`, `finish`, `tail`, `fetch`) read them from the current directory.

### Where a run executes: backend

`backend` says where `run` and `cleanup` execute
([ADR 0019](decisions/0019-backend-in-lab-yaml.md)):

- `local` (the default): on your machine, with the `run:` defaults.
- `agentcore`: on the deployed platform, with the `cloud:` defaults (see
  [Following a cloud run](#following-a-cloud-run)).

It cascades like every other setting, so `backend: agentcore` in a campaign's top
`lab.yaml` sends every test below it to AgentCore. `--local` or `--agentcore` overrides
it for one call. `show <dir>` prints which file set it, or that it is the default.

Some options exist on one backend only. Giving one on the other backend is an error that
names the option and where the backend came from:

| Command | Local only | AgentCore only |
|---|---|---|
| `run` | `--target-profile`, `--platform-profile`, `--bedrock-region`, `--repeat`, `--max-turns`, `--headed`, `--record-video`, `--no-approvals`, `--yes`, `--no-console` | `--profile`, `--region`, `--stack`, `--timeout-minutes`, `--detach` |
| `cleanup` | `--target-profile` | `--profile`, `--region`, `--stack` |

A run on `agentcore` uses the code deployed on the platform, not your CLI's.
`customer-agent-lab version` prints both (`--version` prints only the CLI's): from a source
checkout they read `0.1.0+g<commit>`, with `.dirty` for uncommitted changes to the code,
and it notes when they differ. When the CLI and the platform are different MINOR
releases (`0.1.x` and `0.2.x`), `version` and `run` warn: they may not work together, so
install the CLI at the platform's release tag ([releasing.md](releasing.md)). A platform
deployed before versions were recorded shows `unknown` until its next deploy.

`status`, `finish`, `fetch`, `schedule`, and `version` always use the platform. `tail <run_id>`
reads a local run's journal when `runs/<run_id>/` holds one, and the platform's copy
otherwise (`--local` / `--agentcore` to choose).

### What the product is

The essentials:

- `product`: the name of the system under test, as the agents and the report name it.
- `guide`: the public pages a customer would read. The guide is the agent's only
  sanctioned source of product knowledge. Every page loaded is saved as evidence, so the
  Judge can tell "the guide says X" from "the agent guessed X".
- `allowed_domains`: hosts the guide reader and the browser may open. Add the console
  and sign-in domains if the charter uses the console. Navigation anywhere else is blocked
  and recorded.
- `target`: region, an optional `account_role_arn` (a customer-equivalent role in a
  dedicated test account), and what the customer has installed (`cli_tools`).
- `budget`: `max_minutes_per_run` is enforced, and so is `max_turns` (default 150).
  `max_usd_per_run` is only told to the agent, so the test account's cost Budget is the
  real limit.
- `tags`: `product` is required. The harness adds `run_id` and tells the agent to tag
  what it creates where the request accepts tags. Untagged creates (console wizards,
  one-click setup) are allowed: the Janitor finds what the run created from CloudTrail
  and tags it ([ADR 0027](decisions/0027-attribute-runs-from-cloudtrail.md)).
- `model`: Bedrock model or inference profile IDs. `--model` overrides them for one run.
- `name` (optional): the test name in reports. Default: the test directory's name.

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
  tools (shells, sessions) are not supported by `run_cli`; see `node_commands`.
- `target.aws_cli`: pins the AWS CLI v2 that the agent uses in the AgentCore sandbox
  ([ADR 0021](decisions/0021-pin-the-aws-cli.md)). Without it, the agent uses the
  sandbox's own AWS CLI, which can be older than the CLI your customers run. An old CLI
  rejects request fields it does not know before sending them (`ParamValidation`,
  `Unknown parameter`) and shows new response members as unknown. Pin a version when the
  feature needs a recent CLI:

  ```yaml
  target:
    aws_cli:
      version: 2.41.1                  # from the AWS CLI v2 changelog
      sha256: <sha256-of-the-archive>  # of awscli-exe-linux-aarch64-<version>.zip
      # arch: aarch64                  # default; the AgentCore sandbox is Linux arm64
  ```

  When the run starts, the sandbox downloads the official archive
  `https://awscli.amazonaws.com/awscli-exe-linux-<arch>-<version>.zip`, checks its
  SHA-256, and installs it in front of its own CLI (the installer runs without sudo).
  The run fails if the architecture or the checksum does not match. AWS publishes a PGP
  signature for each archive, not a checksum, so get the SHA-256 once: download the
  archive and its `.sig`, verify the signature as the AWS CLI install guide describes
  ("Installing past releases"), then run `sha256sum` on the archive. A child `lab.yaml`
  that changes `version` must also change `sha256`. Locally, your installed `aws` is
  used. Cloud runs need a platform at this version.

  Either way, the run records the client versions (`aws --version`, and boto3 and
  botocore in the sandbox's python3) under Run conditions, and the Judge sees them.
- `target.node_commands`: lets the agent run commands on instances and cluster nodes with
  `run_on_nodes`, as a customer would in `aws ssm start-session` shells (ADR 0017). The
  agent cannot drive a terminal, so each call opens a standard Session Manager session
  per node, runs one command, and closes it. One call can target many nodes:

  - instance or managed node IDs (`i-...`, `mi-...`, comma-separated)
  - one HyperPod node (`sagemaker-cluster:<cluster-id>_<group>-<instance-id>`)
  - all running nodes of a HyperPod cluster or instance group
    (`hyperpod:<cluster-name>`, `hyperpod:<cluster-name>/<group>`)
  - running EC2 instances by tag (`tag:<key>=<value>`)

  At most 64 nodes per call, 8 at a time. Nodes with the same result are grouped for the
  agent; the evidence keeps every node's output and exit code.

  ```yaml
  target:
    node_commands:
      allowed_commands: [nvidia-smi, sinfo, squeue, df, ls, cat]
      denied_options: []          # optional
      timeout_seconds: 120        # optional, per node command (max 900; see below)
      allow_scripts: false        # optional: short bash scripts the agent wrote
  ```

  The harness checks each command before any session starts: one plain command (no
  pipes, `;`, `&&`, redirection, `$VAR`, backquotes, or subshells), a program from
  `allowed_commands`, no instance metadata service, no process environments. The check
  follows the shell's quoting: `grep -E "a|b" file` is one plain command, because the
  `|` is inside quotes. Inside double quotes, `$`, backquotes, backslashes, and `!` are
  still rejected, because the shell expands them there; inside single quotes nothing is. Shells,
  `su`/`sudo`, `env`/`printenv`, and remote shells are never allowed. Commands often run
  as root on the node (HyperPod sessions start as root), so keep the list to what the
  guide needs. With `allow_scripts`, the agent can instead pass a bash script it wrote
  (at most 2500 bytes); scripts are not checked and are recorded in full. Output is
  masked like any other command. `run_cli` rejects `aws ssm start-session` and
  `aws ecs execute-command`.

  A call has one time limit for all its nodes. A command still running then is reported
  as timed out with the output so far, and the call is recorded in the evidence even if
  it fails. On AgentCore, a call ends after about 255 seconds (below the Code
  Interpreter client's 300-second read timeout), so a longer `timeout_seconds` does not
  apply there; the agent is told the limit and splits longer polling into several calls
  (ADR 0022). Locally, `timeout_seconds` applies as set.

  The customer's role needs `ssm:StartSession` on the nodes, plus the read calls that
  find them (`sagemaker:DescribeCluster` and `sagemaker:ListClusterNodes`, or
  `ec2:DescribeInstances`). On AgentCore, the official Session Manager plugin (pinned
  version, checked with SHA-256) is installed when the run starts; `plugin` (url,
  sha256, archive_member) overrides it. Locally, your installed `session-manager-plugin`
  is used.
- `target.presigned_url_commands`: commands that print a sign-in or presigned URL the
  customer opens in a browser, besides the built-in ones (ADR 0026). The Customer Agent
  calls `open_presigned_url` with the command; the harness runs it like `run_cli`, reads
  the URL from its JSON output, and opens it in the browser. The URL and its token never
  reach the model or the evidence. Built in: `aws sagemaker create-presigned-domain-url`
  (Studio), `create-presigned-mlflow-app-url`, `create-presigned-mlflow-tracking-server-url`,
  `create-presigned-notebook-instance-url`, and `create-partner-app-presigned-url`. Add
  the URL's domain (for example `sagemaker.aws`) to `allowed_domains`.

  ```yaml
  target:
    presigned_url_commands:
      - command: aws example create-login-url   # program and subcommands, no options
        url_field: LoginUrl                     # key in the JSON output; a.b for nested keys
  ```

  The program is `aws` or one of `cli_tools`. For `aws`, the harness adds `--output json`;
  other programs must print JSON themselves.
- `target.shells`: interactive shells (ADR 0028). The agent calls `open_shell` with
  `bash`, `aws ...` (for example `aws ssm start-session` to a node, or a port forward), or
  a `cli_tools` program, then `shell_send` to type into it and read what it printed, and
  `close_shell`. State carries over between calls, as in a terminal; what is typed is
  bounded by the role's permissions, not checked by the harness. At most 4 shells, each at
  most 55 minutes; all are closed at the end of the run. Always available on AgentCore.
  On the local backend they run on your machine, so they are off unless you set
  `shells: {local: true}`. Locally the browser can open a forwarded port when
  `allowed_domains` lists `localhost`; on AgentCore the browser cannot reach the sandbox,
  so the agent checks the port with `curl` or reports the step as not tested. Port 8080 is
  already in use in the AgentCore sandbox; the agent uses another port and says so.
- `target.identity_center`: sign in to product UIs that accept only IAM Identity Center
  users, such as SageMaker Unified Studio (ADR 0030). The agent calls
  `sign_in_as_identity_center_user` with the URL the guide opens; the harness enters the
  user name, password, and an MFA code. Set up the test user once per test account:

  1. Enable IAM Identity Center. An account instance keeps the change inside the test
     account; it serves only products that support account instances (Amazon Managed
     Grafana does not; use an organization instance for it).
  2. Create a user, set its password, and sign in once as that user to register an
     authenticator app. Keep the secret key the registration shows (the base32 text
     behind the QR code).
  3. Assign the user to the product (for example the Unified Studio domain).
  4. Store `{"username": ..., "password": ..., "totp_secret": ...}` in Secrets Manager in
     the test account and set `secret_id` to its name or ARN.

  ```yaml
  target:
    identity_center:
      secret_id: <secret-name>
    allowed_domains: [signin.aws, awsapps.com, ...]   # plus the product's domain
  ```

  The values never reach the model or the evidence; the masker redacts the password and
  secret in any output. Recorded video can show the user name and the one-time code as it
  is typed.
- `target.image_builds`: container image builds (ADR 0029). Guides that have the
  customer run `docker build` and `docker push` to Amazon ECR cannot do that in the
  sandbox, so the agent calls `build_image`: the harness zips the build context the agent
  wrote, uploads it to a staging bucket, and runs a CodeBuild project with a fixed
  buildspec (ECR login, build, push). Deploy the test-account template with
  `ImageBuilds=true` and use its outputs:

  ```yaml
  target:
    image_builds:
      project: <ImageBuildProject output>
      bucket: <ImageBuildBucket output>
  ```

  The report's header lists the steps that ran through this substitute. The push uses the
  project's role, not the customer's.
- `target.allow_scripts`: lets the agent run its own bash or python scripts in the cloud
  sandbox, as a customer would for polling or summaries. Scripts are recorded in full.
  This is never enabled on the local backend, which is your machine.

  On AgentCore, one `run_cli` or `run_script` call runs for at most 285 seconds, below
  the Code Interpreter client's 300-second read timeout. A script is stopped then and
  reported as timed out with its output so far; a longer `timeout_minutes` is clamped,
  and the agent is told so and splits longer polling into several calls. Calls are never
  retried, so a command does not run twice, and a call whose backend call fails is still
  recorded (ADR 0022, #58). Locally, `run_cli` keeps its 300-second limit.
- `target.endpoint_overrides`: points services at a non-public endpoint, to test a
  feature before launch. Keys are service names as in the AWS CLI; values are https URLs.
  Set this in a parent `lab.yaml` outside the repository, never in a shared test:

  ```yaml
  target:
    endpoint_overrides:
      <service>: https://<endpoint>
  ```

  The agent's CLI and fault scripts get `AWS_ENDPOINT_URL_<SERVICE>`. Fixtures and the
  Janitor use the endpoint for that service's clients. Platform clients (Bedrock, run
  storage) never use it. The report and manifest name only the overridden services. The
  URLs and hosts are masked in evidence and in what the model sees. The scheduled TTL
  sweep does not know a test's overrides, so resources that only the override endpoint
  can see are cleaned by the run's own cleanup, or by `cleanup <test_dir> --sweep` or
  `cleanup <test_dir> --run-id <run_id>` (on either backend).
- `target.service_models`: service models (API definitions) for an API that the public
  SDK and CLI do not ship yet. Point it at the model file as the service team provides
  it, `<service>-<api-version>.normal.json` (`<service>` is the AWS CLI service name), or
  at a directory. A directory can hold such files, the botocore layout
  `<service>/<api-version>/service-2.json` with optional data files such as
  `paginators-1.json` and `waiters-2.json`, or both. Like `endpoint_overrides`, set it in
  a parent `lab.yaml` outside the repository, and never commit an unreleased model:

  ```yaml
  target:
    service_models: ./<service>-<api-version>.normal.json   # relative to this lab.yaml
    endpoint_overrides:
      <service>: https://<endpoint>
  ```

  A provided model replaces the whole public model of that service and API version, so
  commands that were released after the provided model was built are missing from the
  agent's CLI. Ask the service team for a current model.

  The models are copied into the run's inputs in the botocore layout, with their sha256.
  The agent's `aws` CLI and fault scripts get `AWS_DATA_PATH`, so `aws <service> help`
  and the new commands work. Fixtures and the Janitor load the models for their clients too. On AgentCore the
  models are written into the sandbox, and the Janitor Lambda reads them from the run's
  inputs. The report and manifest name only the services and API versions. An existing
  service keeps its public endpoint rules. A new service without an
  `endpoint-rule-set-1.json` is called at `https://<endpointPrefix>.<region>.amazonaws.com`.
  For any other endpoint, add an `endpoint_overrides` entry. The scheduled TTL sweep does not load a test's models.
- `workspace`: a directory whose files are copied into the agent's working directory, for
  the persona's own tools (for example a load generator).
- `working_method`: a Markdown file with how the persona works, added to the agent's
  instructions (see below).
- `evidence.mask_account_ids` (default `true`): replaces account IDs with `<account-id>`
  in evidence, screenshots, and what the model sees. Turn it off only for internal
  testing, where the feature team needs real ARNs to investigate. Credentials are always
  redacted: access keys, secret keys, session tokens, and the tokens and signatures in
  sign-in and presigned URLs (console `SigninToken`, SigV4 `X-Amz-Signature`, SageMaker
  `token` / `authToken`).

## Writing a charter

A charter is an exploratory test instruction, **not a script**. Describe a customer and
what they want, then let the agent find its way with the guide. Detailed steps would keep
the agent from showing where the guide falls short.

```yaml
charter:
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
- `rough_flow` is optional and only a hint. `repeat` (next to `charter`, not inside it)
  runs the test several times. Recurring findings are more trustworthy.
- `purpose` (default `test`) selects the built-in Judge rubric and the report format
  (see *Purpose* below).

A one-off or generated test is just another directory with a `lab.yaml` that holds the
charter. Put it under the directory whose settings it should inherit.

### Purpose: what kind of run this is

`charter.purpose` (default `test`) picks the Customer Agent's opening, the Judge's
rubric, and an extra section in the report
([ADR 0016](decisions/0016-more-use-cases.md)):

| Purpose | The agent | The report adds |
|---|---|---|
| `test` | tries to reach the goal as a customer | (findings only) |
| `doc-review` | uses only the guide and records a `doc_gap` note wherever it falls short | *Documentation coverage*: each step the goal needed, and whether the guide covered it |
| `reproduce` | reproduces the situation the charter describes | *Reproduction*: reproduced or not, conditions, minimal steps |
| `workshop` | attends the workshop in order, with a `section` note at each section | *Workshop*: outcome, stuck points, and minutes per section |
| `demo` | rehearses a recorded demo: walks the happy path with a `section` note per journey step and notes what would spoil a take | *Demo plan*: per step, whether it can be filmed, what to route around, the end screen, and minutes |
| `permission` | checks each `value_to_verify` ("listing buckets is allowed", "deleting other teams' buckets is denied") with probes that do no harm | *Permission checks*: expected and observed, with gaps first |

For `permission`, write each expectation in `value_to_verify` as an action and the
expected result. The agent probes with read-only calls, `--dry-run`, or resources it
created, never anything else. An allowed action is still real, so keep the test account
dedicated.

### Recording a demo video

A demo is built from short modules, each recorded as its own take, so a product change
costs one take, not the whole video ([ADR 0031](decisions/0031-demo-video-recording.md)).
Local backend only for now.

1. **Rehearse**: run a test with `purpose: demo`. Read the *Demo plan*: steps marked
   `route_around` or `no` say what to avoid or leave out. Use an account with no one
   else's data, and clear first-run prompts and consent banners before recording.
2. **Script**: write one module JSON per journey step, in your test directory:

   ```json
   {"name": "m01-create", "url": "https://console.example.com/start", "ready": "main",
    "viewport": [1600, 900],
    "steps": [
      {"pause": 1200},
      {"click": "@Create", "ms": 900},
      {"type": "#name", "text": "demo-project", "seed": 11},
      {"click": "@Submit", "ms": 900},
      {"wait": "~Created", "timeout": 60000},
      {"pause": 3000}
    ]}
   ```

   Targets are CSS selectors, `@Text` (a control by text or aria-label), `~Text` (the
   element containing Text), or `=Label` (a form field by its label). `pause` is pacing;
   `wait` and `gone` are correctness and fail the take on timeout, so never wait for the
   product with a `pause`. `type` needs a `seed` so a retake types identically; allow
   about 95 ms per character. Other steps: `ring`, `scroll`, `set`, `follow` (approve an
   agent's dialogs until it stops), and `caption`. The step reference is in
   `customer_agent_lab/demo/timeline.py`.
3. **Sign in once**: `customer-agent-lab demo login <url> --test-dir <dir>` opens a
   browser; sign in by hand and press Enter. The session is saved to
   `runs/demo/storage-state.json` (session cookies: delete it after recording).
4. **Record**: `customer-agent-lab demo record <module.json> --test-dir <dir>
   --storage-state runs/demo/storage-state.json --mask <account-id>=<placeholder>`. Only
   the page's viewport is recorded. The take is refused if a selector stops matching, a
   wait times out, or the typed text differs. Takes and their `.marks.json` (the measured
   time of every step) go to `runs/demo/takes/`. Needs ffmpeg to cut and encode; without
   it, the raw WebM is kept.
5. **Join**: `customer-agent-lab demo build runs/demo/demo.mp4 runs/demo/takes/m01-*.mp4
   ...` checks that the takes match, joins them, and prints the module boundaries.

Write the narration yourself, against the marks and boundaries, and set the pauses from
the audio's length. Never take numbers from the product's own generated text.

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

Every fixture defined in the merged settings is created. Define shared ones in a parent
`lab.yaml`, and drop one in a test with `null`:

```yaml
# my-product/lab.yaml
fixtures:
  base-cluster:
    type: cloudformation
    description: A cluster with two nodes, already running.
    template_url: https://<public-template-url>
    parameters_file: fixtures/base-cluster.json   # relative to this file
    capabilities: [CAPABILITY_NAMED_IAM]
    timeout_minutes: 60

# my-product/cluster-setup/lab.yaml (this test sets the cluster up itself)
fixtures: {base-cluster: null}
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
faults:
  node-failure:
    script: faults/node-failure.py   # .py (boto3 available) or .sh; relative to this file
    description: Marks one worker node unhealthy.   # the Judge sees this, the agent does not
    timeout_minutes: 10
    high_impact: true                # ask the operator before each injection
    after_minutes: 20                # from the start of the agent's session
```

Every fault defined is used. Give it `after_minutes`, `agent_can_trigger`, or both.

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
| The `charter` | `rubric`: severity conventions, expected outcomes, known behavior |
| The guide pages | The evidence and the guide |
| `working_method`: how to explore, record, and keep evidence | |
| The `workspace` files | `references`: product facts |
| Fixture descriptions and outputs | |
| Names of faults it may trigger (`agent_can_trigger`) | Fault scripts, descriptions, and results |

To see exactly what the Customer Agent will get, run
`customer-agent-lab show <test> --as customer-agent`. It prints the agent's system prompt,
built by the same code as a run, plus the guide sources, the allowed domains, and the
workspace files, and it lists what stays hidden. Review it before the first run.

What goes where is decided by the key, not the folder. A file named by `rubric`,
`references`, or a fault `script` may not also be given to the agent (as a guide file, the
working method, or inside the workspace); `validate` and `run` reject that.

- `working_method` is for working method only, for example "take a screenshot after
  each console page you change". It must not contain product knowledge beyond the guide.
- Insider know-how belongs elsewhere. How to build a test rig goes into fixtures. What
  counts as a bug, and how severe, and the expected results for a test plan go into a
  `rubric` file. Set it in a parent `lab.yaml` to share it.
- Product facts the Judge should know, such as internal behavior notes, expected values,
  and known limits, go into `references` files. They are copied into the run and listed
  in the report. A child `lab.yaml` replaces the whole list, so repeat the shared ones
  when you add more. Documentation findings still compare the evidence with the guide,
  not with these notes.

## Reading the report

`report.md` has eight sections:

1. **Summary**: whether the Judge thinks the goal was achieved (`yes`, `partially`, `no`,
   or `blocked`), the agent's own outcome, product findings by severity, findings about
   the run by category, elapsed time, and model usage. Critical and high findings are
   listed under *needs human confirmation*. Confirm them before acting on them.
   *Customer Agent context* says whether the agent still saw its whole conversation, or
   how often its oldest messages were replaced by a summary and after which turn. After a
   summary, the agent may forget details the summary left out; keep that in mind when you
   read a late `agent-failure` finding.
2. **Run conditions**: the test, its merged settings and guide versions (sha256), models,
   rubric and its source, Judge references, region, stage, backend, and the client
   versions the agent's commands ran with (`aws --version`; boto3 and botocore in the
   sandbox; see `target.aws_cli`). The settings
   themselves are in `inputs/lab.yaml`, and `inputs/sources.json` lists the files merged.
3. **Findings** about the product, ordered by severity. Findings are problems only.
4. **Finding details**: impact on the goal, what the guide said, what happened, evidence,
   and a recommendation.
5. **Test setup, agent, and harness**: findings about the run, not the product, with
   their details and the suggested fixes of `test-setup` findings (see below).
6. **Confirmed behavior**: for each promised value, whether the customer experienced it,
   and other behavior the evidence shows working as the guide, the charter, or the Judge
   references say (for example measured values that match). These are not findings and
   are not counted by severity.

   **Not tested** follows when the run could not perform some guide steps: each step,
   why (no tool for it, not allowed by the test, out of time, other), and the evidence.
   The Customer Agent records these with `record_not_tested`; the Judge lists them and
   adds steps the evidence shows were skipped. The findings say nothing about these
   steps, so a report with no product findings may still have untested parts.
7. **Exploration log**: where the agent got stuck, where it guessed beyond the guide,
   documentation gaps, and failures on the run's side.
8. **Appendix**: the evidence list.

Notes:

- Three categories are about the run, not the product
  ([ADR 0024](decisions/0024-test-setup-findings.md)). They are not counted with the
  product findings, in the report, `runs`, or `aggregate`:

  | Category | Meaning | What to do |
  |---|---|---|
  | `test-setup` | A gap in the test's settings or test account: a site missing from `allowed_domains`, a permission the goal needs but the customer's role lacks (in a `permission` test, outside the actions it probes), information the charter or guide should have given, a denied approval | Read the suggested fix, decide, and change the test yourself |
  | `agent` | A mistake of the Customer Agent: it misread the guide or skipped a step | Re-run; if it recurs, improve the charter or the working method |
  | `harness` | A defect of the framework's tools (a tool error, a page that could not be loaded) | Report it as an issue of this repository |

- Each `test-setup` finding has a **suggested fix**: where (`lab_yaml`, `test_account`,
  or `cli_option`), the key (for example `allowed_domains`, an IAM action, or
  `--approve`), and the change, backed by the finding's evidence. Nothing applies it
  automatically. Fix the test, then run it again.
- `blocked` means a gap in the test setup kept the goal from being evaluated. It says
  nothing about the product. The goal assessment says how far the customer got first.
- Reports judged before the split use `agent-failure`. They are read as `agent` and
  marked *judged as agent-failure*; re-judge the run (`judge runs/<run_id>`) to classify
  them as `test-setup`, `agent`, or `harness`.
- A single run gives at most `medium` confidence. Re-run (`repeat`, `--repeat`) to see
  whether a finding recurs.
- `customer-agent-lab runs` lists local runs with their outcome, product findings by
  severity, findings about the run (`run:test-setup:1,...`), and cleanup result. With
  `--json`, each run has `findings` (product, by severity), `run_findings` (by
  category), and `suggested_fixes` (finding, title, `where`, `key`, `change`,
  `evidence`).
- `customer-agent-lab judge runs/<run_id>` re-judges a run with the inputs it ran with.
  `report` re-renders `report.md` without a model.
- After you change the rubric or a reference (for example "this behavior is expected"),
  re-judge the run with the new files instead of running it again
  ([ADR 0020](decisions/0020-judge-output-and-human-review.md)):

  ```bash
  customer-agent-lab judge runs/<run_id> --inputs-from <test-dir>   # the test's current lab.yaml
  customer-agent-lab judge runs/<run_id> --rubric my-rubric.md --references notes.md
  ```

  `--inputs-from` takes the rubric and references from the test's merged settings (the
  built-in rubric if it names none). `--rubric` and `--references` replace only what you
  give. The charter, the guide, and the evidence stay the ones the run recorded: re-judging
  never changes `inputs/` or `evidence/`. A copy of the files used goes to
  `runs/<run_id>/judge-inputs/<time>/`, and the earlier `report.json` is kept as
  `report.<judged_at>.json`. *Run conditions* shows the rubric and references with their
  sha256, and that the run was re-judged.
- `agent_transcript.jsonl` in the run folder is the Customer Agent's whole conversation,
  one message per line, written as it happens (so it is there even if the run crashed),
  with a `summarized` line each time the context was summarized (the summary text and
  which lines it replaced). It is for investigating the agent. The Judge never sees it.
- Model usage is in the summary. AWS cost of what the agent created shows up in the test
  account's billing, under the run's tags.
- Review evidence before sharing it. Account IDs are masked by default and credentials
  always are, but screenshots can still show names you consider private.

## Reviewing findings

The Judge can be wrong. Record your decisions in `runs/<run_id>/review.yaml` instead of
editing `report.json`, which stays the Judge's output
([ADR 0020](decisions/0020-judge-output-and-human-review.md)):

```bash
customer-agent-lab review runs/<run_id> F-002 --dismiss "Expected: the guide says so"
customer-agent-lab review runs/<run_id> F-001 --severity low --note "Workaround is documented"
customer-agent-lab review runs/<run_id> F-003 --confirm
```

Each command adds or replaces the entry for one finding and re-renders `report.md`.
`--reviewer` names you (default: `$CAL_REVIEWER`, else your login name). You can also
write the file by hand (`customer-agent-lab schema review` prints its schema):

```yaml
reviewer: <your-name>
reviewed_at: "2026-12-16T09:00:00Z"
findings:
  - id: F-001
    title: Share link expires too soon   # optional; see below
    severity: low
    note: The workaround is in the guide.
  - id: F-002
    dismissed: true
    reason: Expected behavior.
  - id: F-003
    confirmed: true
```

- `report` (and `judge`, `cleanup`) render the review into `report.md`: findings are
  counted with the reviewed severities, a changed severity shows the Judge's next to it,
  and dismissed findings move to *Dismissed findings* with the reason. A confirmed
  finding no longer needs human confirmation.
- `runs --json` counts findings with the reviewed severities and says so
  (`"severities": "reviewed"`, with the Judge's counts in `findings_judge`). `aggregate`
  leaves dismissed findings out, uses the reviewed severities, and gives a problem with a
  confirmed finding `high` confidence.
- Finding IDs are assigned each time a run is judged. An entry with a `title` applies only
  while the finding with that ID still has that title. An entry without one applies only
  to the report named by its `judged_at`, or to the current report if it has none. The
  `review` command writes both. After a re-judge, entries that no longer match are listed
  under *Review entries not applied*, not applied to another finding.

## Aggregating repeated runs

One run gives at most `medium` confidence. Run a test several times (`--repeat N`, or a
schedule), then group the findings by problem
([ADR 0015](decisions/0015-aggregate-runs.md)):

```bash
customer-agent-lab aggregate runs/<run_id_1> runs/<run_id_2> runs/<run_id_3>
customer-agent-lab aggregate runs/<new_1> runs/<new_2> --baseline <earlier>/aggregate.json
```

- A model (default: the runs' Judge model, `--model` to change it) groups findings that
  describe the same problem. It sees only the findings in `report.json`. `--no-model`
  groups by exact category and title instead.
- Each problem shows the runs it appeared in (`2/3`) and its highest severity. A problem
  found in 2 or more runs gets `high` confidence.
- Findings about the run (`test-setup`, `agent`, `harness`) are grouped apart from the
  product findings and listed under *Test setup, agent, and harness*, so you can see how
  often the same harness defect or setup gap recurs. Each run's product `findings` count
  leaves them out; `run_findings` counts them by category. A baseline from before the
  split may say `agent-failure`; it is read as `agent`.
- Guide steps the runs could not perform are listed under *Not tested*, with how many
  runs reported each (grouped by step text, no model).
- With `--baseline`, each problem is `new` or `still_open`, and earlier problems that did
  not show up are listed as *not seen*. Not seeing a problem is not proof it is fixed.
- Output: `aggregate.json` and `aggregate.md` in `runs/aggregates/<test>-<time>/` (or
  `--out`). All runs must be judged runs of the same test. Fetch cloud runs first
  (`fetch`).

## Following a cloud run

On the `agentcore` backend (`backend: agentcore`, or `--agentcore`), `run <test_dir>`
uploads the run's inputs (the merged settings and the files they name) and prints the run
id. It then waits for the run, judges it, downloads it, and cleans up. A run on AgentCore
is one run: `repeat` applies to local runs. With `--detach`, it returns right after the
start. `status <run_id>` then shows where the run is: `running`, `failed`, `ran`,
`judge_failed`, or `judged`, and whether it has been cleaned up. `finish <run_id>` does
the rest: it waits, judges unless a report exists, downloads, and runs the Janitor. You
can repeat it, for example after an interrupted `run`. `run --check` prints the target
account and role (the account of `target.account_role_arn`, or the platform account when
it is not set), the platform account, and the run plan, without starting anything.
`--confirm-account <account-id>` starts the run only if the target is that account, as
for local runs. `customer-agent-lab tail <run_id>`
follows the journal while the run is in progress and prints the S3 path of each new
screenshot. Evidence files reach S3 within about a minute of capture. `fetch <run_id>`
downloads the run: when it has finished, everything; while it is in progress, what has
been uploaded so far. These commands take `--profile`, `--region`, and `--stack` for the
platform; the defaults come from `cloud:` in `lab.yaml`.

`tail <run_id>` also follows a local run: when `runs/<run_id>/journal.jsonl` exists, it
reads that file and prints local screenshot paths. `--once` prints what is there and
exits.

`tail` prints each entry's time in your local time zone (`14:03:22`). `--utc` prints UTC
instead, marked with `Z` (`05:03:22Z`). `--long` adds the date and the UTC offset
(`2026-12-16 14:03:22+09:00`, or `2026-12-16 05:03:22Z` with `--utc`), which helps when a
run crosses midnight. An entry without a valid time prints with an empty time column.

## Scheduled runs

Run a test on a schedule on the deployed platform, without anyone at a terminal
([ADR 0014](decisions/0014-scheduled-runs.md)):

```bash
customer-agent-lab schedule create my-product/first-time-setup \
  --expression 'cron(0 3 * * ? *)' --timezone UTC --days 30
customer-agent-lab schedule show first-time-setup   # recent runs
customer-agent-lab fetch <run_id>                     # download one
customer-agent-lab schedule delete first-time-setup
```

- The test is snapshotted when you create the schedule. Later edits change nothing until
  you run `create --replace`.
- Limits: `rate()` of 6 hours or longer, or `cron()` with one minute and at most 4 hours;
  at most 30 days by default and 90 at most (`--days`); at most 10 schedules per platform;
  at most 2 scheduled runs in progress (more are skipped and recorded as `skipped`).
- Nobody can approve during a scheduled run. `require_approval` actions and high-impact
  faults are denied unless you pass `--approve STATEMENT`, which is recorded in every
  run.
- `cloud.schedule` in `lab.yaml` can hold `expression`, `days`, and `timezone` defaults.
  Creating the schedule is still an explicit command.

## Cleanup

After each run, the Janitor deletes resources tagged with the run's `run_id`, including
fixtures, in dependency order. First it reads CloudTrail for what the run created with or
without tags: every create call of the run's role sessions (`cal-<run_id>`) and of roles
the run created. It tags those resources with the run's `run_id`, and deletes IAM roles
the run created ([ADR 0027](decisions/0027-attribute-runs-from-cloudtrail.md)). CloudTrail
delivers events in about 5 minutes, so the TTL sweep looks again later. It covers SageMaker HyperPod clusters, CloudFormation
stacks, and S3 buckets. It also deletes stacks a product console created for the run's
fixtures (ADR 0008). The result is written to `janitor.json` and shown by the CLI.

- **Kept on purpose**: CloudWatch Logs log groups that services create for the run. They
  are evidence for the feature team. SageMaker lineage entities (contexts, actions,
  artifacts) that SageMaker creates with the run's tags are listed here too; they cost
  nothing. Deleted SageMaker projects that the tagging API still returns are skipped.
- **Found in CloudTrail**: what was attributed to the run, and create calls whose resource
  could not be identified (check those by hand). Resources that services create on their
  own (a cluster's instances, a domain's file system) go with their parent.
  Same-account runs (no `target.account_role_arn`) are not attributed: their sessions
  are not named for the run, so S3 buckets there still need tags when created.
- **Reported, not deleted**: untagged resources that look old, and any other resource
  type tagged with the run's `run_id`. The Janitor finds these through the Resource Groups
  Tagging API (for example EBS volumes or security groups the agent created outside a
  stack). Resources a stack owns go with the stack. Check the account when the Janitor
  reports leftovers.

The result is also shown in `report.md`, under *Appendix → Cleanup*.
- `--no-cleanup` keeps everything for inspection. Clean up later with
  `customer-agent-lab cleanup <test_dir> --run-id <run_id>` (the local Janitor, or the
  platform's on the `agentcore` backend). A periodic sweep removes leftovers past their
  TTL.
