# 0013: One cascading settings file (`lab.yaml`) instead of products and charters

- Status: accepted
- Date: 2026-12-15
- Supersedes the product/charter file layout of ADR 0001 and ADR 0007, and the selection
  rules in ADR 0008 (charter rubric), ADR 0009 (`judge_references`), and ADR 0011 (fault
  definition vs. use). The decisions behind them stay.

## Context

The framework assumed two fixed levels: a product directory (`product.yaml`, `charters/`,
`rubrics/`, ...) and charters inside it. Teams organize tests differently. One team wants
a directory per test run on an already deployed platform. Another wants shared settings
per organization, per feature, and per test plan. Execution settings (profiles, model,
platform stack) had no file at all outside a clone (#24). A fixed hierarchy does not fit
these cases. Settings that cascade like `CLAUDE.md` do.

## Decision

### One file name at any level
- Every level uses the same file, `lab.yaml`. The name may change later; the code keeps it
  in one constant.
- One schema (`schemas/lab.schema.json`) covers what `product.yaml`, the charter, and the
  execution settings held.

```yaml
root: true                 # optional: stop looking further up
name: share-with-teammate  # test name in reports (default: the directory name)
product: Amazon S3         # name of the system under test, shown to the agents
guide: [...]
allowed_domains: [...]
target: {...}              # regions, account_role_arn, cli_tools, ...
budget: {...}
tags: {product: ...}       # D12: the product tag stays, naming the system under test
model: {...}
evidence: {...}
charter:                   # what the Customer Agent is asked to do (D4: not a script)
  purpose: test
  persona: ...
  goal: ...
  value_to_verify: [...]
  focus: [...]
  rough_flow: [...]
  constraints: {...}
  exit_criteria: [...]
repeat: 1
working_method: method.md        # to the Customer Agent (former agent_method.md)
workspace: tools/                # copied into the agent's working directory
rubric: rubrics/plan.md          # Judge only (default: built-in rubric for the purpose)
references: [notes.md]           # Judge only (ADR 0009)
fixtures: {name: {...}}          # created before the run (ADR 0007)
faults: {name: {...}}            # injected during the run (ADR 0011)
run: {...}                       # local-run defaults: target_profile, platform_profile, ...
cloud: {...}                     # platform: profile, region, stack, model
runs_dir: runs
```

### Cascade
- For a test directory, the CLI reads `lab.yaml` there and in each parent directory. It
  stops at a file with `root: true`, at the home directory (included), at a directory
  listed in `CAL_LAB_CEILING_DIRECTORIES` (like Git's ceiling directories; tests use it),
  or at the filesystem root.
  Files are merged from the top down, so the child wins.
  - Mappings merge key by key.
  - Scalars and lists are replaced by the child's value.
  - `null` removes an inherited key, for example `fixtures: {base-cluster: null}`.
- Any directory whose merged settings are complete (`charter` with persona, goal, and
  exit criteria, plus product, guide, target, allowed_domains, budget, tags, and model)
  is a test. `charter.purpose` defaults to `test`. It runs with
  `customer-agent-lab run <dir>` or `cloud run <dir>`. The `--charter` option goes away.
- The CLI prints the files it merged. `customer-agent-lab show <dir>` prints the merged
  settings and where each top-level key came from.

### Paths
- Files are named by keys, never found by convention: `guide` entries of type `file`,
  `working_method`, `workspace`, `rubric`, `references`, fixture `parameters_file`, and
  fault `script`. A relative path is relative to the `lab.yaml` that set it, and is
  resolved before merging. The old fixed locations (`rubrics/<purpose>.md`,
  `agent_method.md`, `references/`, `faults/`) are gone.
- Folders that hold Judge-only or harness-only files are still protected. A path used for
  `rubric`, `references`, or a fault `script` may not also be used for `guide`,
  `working_method`, or `workspace`.

### Fixtures and faults: defined means used
- A fixture or fault under `fixtures` or `faults` is used by the test. A parent level can
  define shared ones, and a child removes one with `null`.
- The trigger of a fault (`after_minutes`, `agent_can_trigger`) moves into its
  definition.

### CLI defaults
`run:` (target_profile, platform_profile, bedrock_region, model), `cloud:` (profile,
region, stack, model), and `runs_dir` give defaults for options. Command-line options win.
Commands that take a directory read the settings for it; the others read those for the
current directory. These keys are not part of a test and are not copied into the bundle.

### Purpose selects the rubric and the output format
- `charter.purpose` selects the built-in rubric (unless `rubric` is set) and the report
  format. Only the `test` format exists now. Other purposes (#22) add a rubric and,
  where needed, a format, without changing the structure.

### Recording and isolation
- Each run saves, in `inputs/`, a self-contained bundle:
  - the merged settings (`lab.yaml`, with `root: true` and paths relative to `inputs/`),
  - the lab.yaml files merged and where each copied file came from, with sha256
    (`sources.json`; paths relative to the top of the cascade, so no home paths),
  - a copy of every referenced file, in fixed places: `guide/`, `method.md`,
    `workspace/<name>/` for the agent; `rubric.md`, `references/`, `faults/` for the
    Judge and the harness; `fixtures/` for parameter files.

  The run, the Judge, and cloud runs read only the bundle. Re-judging uses only the run
  directory. The manifest records the test name, the product tag, and the sha256 of
  `inputs/lab.yaml`.
- What the Customer Agent and the Judge see is still decided by key (D3, ADR 0009,
  ADR 0011):
  - The Customer Agent gets `charter` (without rubric or references), the guide,
    `working_method`, the workspace, and fixture descriptions and outputs.
  - The Judge gets the charter, the guide, the evidence, `rubric`, `references`, and the
    fault records.

### Cloud runs
The CLI resolves the settings locally and uploads the run's inputs (merged settings and
referenced files) to `runs/<run_id>/inputs/`. The runtime runs from them. `sync-products`
and the S3 `products/` prefix go away. This changes the runtime, so it needs a platform
deploy (ADR 0012: CLI and platform at the same version).

### Migration
There are no outside users yet, so the old layout is dropped instead of kept alongside.
`customer-agent-lab migrate <product_dir>` converts an old product directory:
- the shared parts go into `lab.yaml` in the product directory,
- each charter becomes a subdirectory with its own `lab.yaml`,
- convention files become explicit paths.

The example product is converted the same way.

## Terms

| Term | Meaning |
|---|---|
| `lab.yaml` | Settings file at any level, merged top-down, child wins |
| Test (test directory) | A directory whose merged settings are complete; the unit of `run` |
| Charter | The `charter:` section: the exploratory instruction (D4) |
| Guide, Working method, Workspace | What the Customer Agent may use |
| Fixture, Fault | Preconditions and conditions the harness creates |
| Rubric, Reference | What only the Judge uses |
| Run, run_id, Evidence, Manifest, Report | One execution and its records |
| Platform, Deployment, Platform account, Test account, Customer role, Stage | Where things run (ADR 0006, 0007, 0012) |

Product (as a directory or file), the charter file, and campaign are no longer terms.

## Consequences

- Teams choose their own hierarchy. One directory per test, and deep organization
  trees, both work.
- Inherited settings are less visible than files side by side. `show`, and the list of
  merged files printed by every command, make up for it.
- #24 (campaign settings) is covered by the `run:` and `cloud:` sections. Its separate
  file is not needed.
- docs/design.md, the user guide, the skill, the example, and the schemas are updated
  together with the implementation.
