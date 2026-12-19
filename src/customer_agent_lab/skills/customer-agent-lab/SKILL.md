---
name: customer-agent-lab
description: Write, run, and review customer-agent-lab tests, where an AI agent uses a product as a customer and an independent Judge reports findings. Use when the user wants to test a product or feature from the customer's point of view, write lab.yaml settings or a charter, run a test locally or on AgentCore, follow a cloud run, or summarize a report.md.
---

# Writing and running customer-agent-lab tests

customer-agent-lab runs a **Customer Agent** that uses a product the way a customer would,
using only the product's public guide. A separate **Judge** then rates what went wrong.
Your job is to help the user set up a good test, run it, and read the result. Do not take
part in the test yourself.

## References

These files are in `references/`, next to this file, and match the installed CLI:

- `references/user-guide.md`: the user guide. It covers every topic below in depth. Read
  its sections when you need them.
- `references/example/`: a sample campaign. `lab.yaml` holds the shared settings, and each
  subdirectory is a test: `first-time-setup`, `share-with-teammate` (a rubric and Judge
  references), and `bucket-permissions` (`purpose: permission`). There are also a fixture
  template, a fault script, a working method, and a workspace. Copy patterns from it, not
  its values.
- `customer-agent-lab schema lab` prints the description of every field.

If this skill was printed rather than installed, the end of the output lists where these
files are. `customer-agent-lab skill --check <skills-dir>` tells you whether an installed copy
matches the CLI. If it does not, ask the user before you run `skill --install <dir> --force`.

All settings are in files named `lab.yaml`. For a test directory, the CLI merges the
`lab.yaml` files from its parent directories down to it, and the child wins (mappings merge
by key, lists are replaced, `null` removes). `customer-agent-lab show <dir>` prints the
merged result and which file set each key. Paths are relative to the file that sets them.
Most commands take `--json`. Use it when you read results; logs go to stderr.

## The rule that matters most

The Customer Agent must stay a customer. **Never put product insider knowledge into
anything the Customer Agent sees.** That covers the guide sources, the charter's persona,
goal, focus, rough flow, and constraints, the `working_method` file, the workspace, and
fixture descriptions. Insider knowledge includes internal behavior, known bugs, workarounds,
expected values, internal tools, and non-public URLs. Giving it to the agent hides the
documentation gaps the test exists to find. This applies to what *you* know too, for
example from the product's source code in this workspace.

When the user offers insider knowledge, put it where only the Judge or the harness sees
it:

| Knowledge | Where it goes |
|---|---|
| How to build a test rig or precondition | `fixtures` (a CloudFormation stack) |
| A condition a customer would not cause, such as a node failure | `faults` (a script) |
| What counts as a bug, how severe, expected results of a test plan | a `rubric` file |
| Product facts, behavior notes, expected values | `references` files |

If you are unsure, ask the user, or leave it out.

## 0. Ask first

Collect these answers before you write anything. Ask only about what you can't find in
existing `lab.yaml` files (`show <dir>`).

- The feature under test, and what the user wants to learn (`purpose`, below).
- Where tests live: an existing campaign directory, or a new one. Non-public values
  (account IDs, role ARNs, non-public stages) go in a `lab.yaml` outside any public
  repository.
- Local run or the deployed platform: `backend: local` (default) or `backend: agentcore`
  in `lab.yaml`. For local runs: the AWS profile for the **dedicated test account**
  (`run.target_profile`), the profile and region for Amazon Bedrock, and the model ID.
  For AgentCore: the platform profile and region (`cloud:`).
- The limits: minutes and USD per run, and how many runs (`repeat`).
- Insider knowledge the Judge should have (rubric, references), and preconditions to
  build with fixtures.

Never invent account IDs, role ARNs, profiles, or model IDs. Leave placeholders and ask.

## 1. Collect the public guide

- Find the **public** documentation pages a customer would read: getting started, the
  feature page, troubleshooting.
- List them under `guide` (type `url`). Add their hosts to `allowed_domains`, plus
  `console.aws.amazon.com` and `signin.aws.amazon.com` if the customer would use the
  console.
- Do not summarize or rewrite the guide for the agent. Use the pages as they are.

## 2. Write the settings and a charter

One directory per test works, and so do shared settings in a parent directory with one
subdirectory per test (as in `references/example/`).

```bash
customer-agent-lab new <dir> --shared        # settings shared by the tests below <dir>
customer-agent-lab new <dir>/<test-name>     # a test; only the charter if parents give the rest
customer-agent-lab validate <dir>            # --json for one result per directory
```

- Shared settings: `product`, guide, region, `account_role_arn` (a customer-equivalent role in a **dedicated
  test account**), budget, tags, model IDs, `backend`, and `run:` / `cloud:` CLI
  defaults.
- Charter: an exploratory instruction, **not a script**.
  - `persona`: who the customer is and what they already know.
  - `goal`: an outcome in the customer's terms.
  - `value_to_verify`: what the product promises.
  - `focus`: optional.
  - `constraints`: what must not happen in the test account. Do not forbid steps a real
    customer could take to reach a state.
  - `exit_criteria`: success, being stuck, and limits.
  - Avoid step lists. `rough_flow` is only a hint.
  - `purpose`: `test` (default), `doc-review` (does the guide alone suffice),
    `reproduce` (a reported issue), `workshop` (an attendee's run-through, timed per
    section), `permission` (each `value_to_verify` says an action is allowed or
    denied; the agent probes without side effects), or `demo` (a rehearsal for a
    recorded demo; takes are then recorded with `customer-agent-lab demo`, ADR 0031). Pick the one that matches what the
    user wants to learn.
- Use fixtures for preconditions the charter is *not* testing. When setup is the subject,
  leave it to the agent.
- Run `validate` until it passes.

Then review what the Customer Agent will see, together with the user:

```bash
customer-agent-lab show <test-dir> --as customer-agent
```

It prints the agent's system prompt (charter, working method, fixture descriptions, rules),
the guide sources, the allowed domains, and the workspace files. Material for the Judge
only is listed as hidden. Look for insider knowledge, and fix the files if you find any.

## 3. Run

A run creates real resources in the test account and costs money: model usage, plus what
the agent creates. Before every run, tell the user what it will do and get a yes.

The same commands work on both backends. `run` and `cleanup` go where `backend` in
`lab.yaml` says (`show <dir>` prints where it came from); `--local` or `--agentcore`
overrides it for one call. An option of the other backend is an error, not ignored.

### Locally

```bash
customer-agent-lab run <test-dir> --check          # target identity and plan; runs nothing
```

`--check` prints the target account and identity, the models, the region, `repeat`, the
limits per run, the longest possible total time, the fixtures, the faults, and the
`require_approval` actions. Show the user the account ID and the plan, and ask:

- Is this account a dedicated test account? Never decide this yourself.
- Are the time and cost acceptable?
- For each `require_approval` action, approve it in advance or deny it?

Then start the run with the account ID the user confirmed:

```bash
customer-agent-lab run <test-dir> --confirm-account <account-id> --json
customer-agent-lab run <test-dir> --confirm-account <account-id> \
  --approve "<the user's own words>" --json      # only if the user approved in advance
```

- Never pass `--yes`, and never write an `--approve` statement for the user. Without
  `--approve`, approval requests are denied, because your shell has no terminal.
- A run takes up to the plan's total minutes. Start it as a background command, and
  check its output now and then. Do not wait in the foreground.
- Profiles, region, and model come from `run:` in `lab.yaml`, or from `--target-profile`,
  `--platform-profile`, `--bedrock-region`, and `--model`.
- `--json` prints one summary per run on stdout: outcome, judged goal, findings by
  severity, cleanup, and the path to `report.md`. `customer-agent-lab runs --json` lists
  all local runs.

### On the deployed platform

```bash
customer-agent-lab run <test-dir> --agentcore --check    # target account, role, plan; runs nothing
customer-agent-lab run <test-dir> --agentcore --confirm-account <account-id> \
  --detach --json                               # starts it, prints the run id
customer-agent-lab status <run_id> --json     # running, failed, ran, judged; cleaned up?
customer-agent-lab tail <run_id> --once       # the journal so far
customer-agent-lab finish <run_id> --json     # wait, judge, download, clean up
```

- `--agentcore` is not needed when `backend: agentcore` is set in `lab.yaml`.
- `--check` prints the **target** account and role: the account of
  `target.account_role_arn`, or the platform account when it is not set. That is where
  the Customer Agent acts. Ask the user the same questions as for a local run, and pass
  the account they confirmed with `--confirm-account`. The run refuses to start in any
  other account.
- Prefer `--detach`. Without it, `run` waits in your shell, and if the shell ends,
  judging and cleanup don't happen. `finish` completes the run at any time, and you
  can repeat it. If `status` shows `next`, run that command.
- Approvals: `--approve "<statement>"`, given by the user, as for local runs.
- `fetch <run_id>` downloads partial evidence while a run is in progress.
- `status`, `finish`, `tail`, `fetch`, and `schedule` take `--profile`, `--region`, and
  `--stack`; the defaults come from `cloud:` in `lab.yaml`.
- On a schedule: `customer-agent-lab schedule create <test-dir> --expression
  'cron(0 3 * * ? *)'` (at most 4 runs a day, ends after 30 days by default). Creating a
  schedule starts recurring cost: confirm the expression and duration with the user first.
  `schedule show <name>` lists recent runs.

### Other commands

- `customer-agent-lab fixtures <test-dir>` creates only a test's fixtures, for example
  to look at a precondition by hand. It prints a run id. Remove them with
  `cleanup <test-dir> --run-id <id>`. Confirm with the user first, because they are real
  resources.
- `customer-agent-lab cleanup <test-dir> --run-id <id>` runs the Janitor for one run,
  locally or the platform's Janitor, by `backend`. `--sweep` instead of `--run-id`
  removes tagged leftovers past their TTL. Run `--dry-run` first, and show the user the
  list.
- `tail <run_id>` follows a local run in `runs/` too.

### When something fails

| Symptom | Likely cause and fix |
|---|---|
| `could not check the target identity`, `ExpiredToken`, `AccessDenied` on `AssumeRole` | The user's credentials: ask them to refresh the profile, or check `account_role_arn` and the role's trust policy. |
| `model IDs ... are placeholders` | Set `model` in `lab.yaml`, or pass `--model`. Ask the user for the ID. |
| `AccessDeniedException` from Bedrock, or the model is not found | The platform profile has no access to that model in that region. Ask the user. |
| `no guide pages could be loaded`, or the agent can't open a page | A wrong URL, or a host missing from `allowed_domains`. |
| `approval ... denied` in the journal | No `--approve`, and no terminal. Expected unless the user approved in advance. The Judge reports it as a `test-setup` finding with `--approve` as the suggested fix; ask the user before re-running with it. |
| `platform stack ... not found` | `--profile`, `--region`, or `--stack` (or `cloud:` in `lab.yaml`) does not match the deployed platform. |
| `... only works on the local backend` (or `agentcore`) | The option belongs to the other backend. Check `backend` with `show <dir>`, or pass `--local` / `--agentcore`. |
| The run ends early with `budget_exhausted` | The limits are too low for the goal: raise `budget` or narrow the charter. |

Report errors to the user with their full text. Don't retry runs on your own: each run
costs money.

## 4. Read the report and decide what is next

`runs/<run_id>/report.md` has a summary, run conditions, product findings by severity,
finding details, findings about the run (test setup, agent, harness), confirmed behavior, steps not tested, an exploration log, and an appendix with the evidence and
the cleanup result. `report.json` has the same content as data.

- Summarize for the user: whether the goal was achieved, the critical and high findings,
  and the documentation gaps.
- Findings are problems only. What worked (promised values experienced, values that
  match the guide or references) is under *Confirmed behavior*, not in the counts.
- *Not tested* lists guide steps the run could not perform. Tell the user: no findings
  about a step does not mean it works when it was not tested.
- Critical and high findings are listed under *needs human confirmation*. Say so. The
  Judge can be wrong.
- `test-setup`, `agent`, and `harness` findings are about the run, not the product, and
  are not in the product counts. Never report them to the user as product bugs.
  - `test-setup`: a gap in the test's settings or test account. Each has a suggested fix
    (`where`: `lab_yaml`, `test_account`, or `cli_option`; `key`; `change`), also in
    `runs --json` under `suggested_fixes`. Show the user the fix with its evidence and
    ask. Applying it is the user's decision: do not edit `lab.yaml`, change the test
    account, or add `--approve` on your own.
  - `agent`: a mistake of the Customer Agent. If it recurs, suggest a clearer charter or
    working method.
  - `harness`: a defect of this framework's tools. Suggest reporting it as an issue.
- `goal_achieved: blocked` means a setup gap kept the goal from being evaluated. Say that
  it tells nothing about the product, and lead with the suggested fixes.
- An older report may say `agent-failure`; it is read as `agent`. Re-judging the run
  (`judge runs/<run_id>`) classifies it again.
- A single run gives at most medium confidence. Suggest a re-run (`--repeat N`) when a
  finding needs confirmation, or after the user changes the charter. Then
  `customer-agent-lab aggregate runs/<id> runs/<id> ...` groups the findings: problems
  seen in 2 or more runs get high confidence. `--baseline <aggregate.json>` marks them
  new or still open against an earlier set. Problems that were not seen are not proof
  of a fix.
- Re-judge a run with `customer-agent-lab judge runs/<run_id>`. It uses the inputs the run
  recorded in `runs/<run_id>/inputs/`. After the user changes the test's rubric or
  references, add `--inputs-from <test-dir>` (or `--rubric <file> --references <file>...`)
  to re-judge with the new files instead of running again. Never edit files under
  `runs/<run_id>/inputs/` or `evidence/`. The earlier report is kept as
  `report.<judged_at>.json`.
- When the user decides on a finding (wrong severity, expected behavior, confirmed),
  record it with `customer-agent-lab review runs/<run_id> <F-id> --severity <s>`,
  `--dismiss "<reason>"`, `--confirm`, or `--note "<text>"`, using the user's own words
  for the reason. Never edit `report.json`. `runs --json` and `aggregate` then use the
  reviewed severities.
- Check the *Cleanup* section. Leftovers need the user to check the test account.
- Evidence may contain names the user considers private. Remind them to review it before
  sharing.
