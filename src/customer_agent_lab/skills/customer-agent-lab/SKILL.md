---
name: customer-agent-lab
description: Write, run, and review customer-agent-lab tests, where an AI agent uses a product as a customer and an independent Judge reports findings. Use when the user wants to test a product or feature from the customer's point of view, write lab.yaml settings or a charter, run a test locally or on AgentCore, follow a cloud run, or summarize a report.md.
---

# Writing and running customer-agent-lab tests

customer-agent-lab runs a **Customer Agent** that uses a product the way a customer would,
using only the product's public guide. A separate **Judge** then rates what went wrong.
Your job is to help the user set up a good test, run it, and read the result. Do not take
part in the test yourself.

The user guide covers each topic in depth:
https://github.com/shimomut/customer-agent-lab/blob/main/docs/user-guide.md
Run `customer-agent-lab schema lab` for the description of every field.

All settings are in files named `lab.yaml`. For a test directory, the CLI merges the
`lab.yaml` files from its parent directories down to it, and the child wins (mappings merge
by key, lists are replaced, `null` removes). `customer-agent-lab show <dir>` prints the
merged result and which file set each key. Paths are relative to the file that sets them.

## The rule that matters most

The Customer Agent must stay a customer. **Never put product insider knowledge into
anything the Customer Agent sees.** That covers the guide sources, the charter's persona,
goal, focus, rough flow, and constraints, the `working_method` file, the workspace, and
fixture descriptions. Insider knowledge includes internal behavior, known bugs, workarounds,
expected values, internal tools, and non-public URLs. Giving it to the agent hides the
documentation gaps the test exists to find.

When the user offers insider knowledge, put it where only the Judge or the harness sees
it:

| Knowledge | Where it goes |
|---|---|
| How to build a test rig or precondition | `fixtures` (a CloudFormation stack) |
| A condition a customer would not cause, such as a node failure | `faults` (a script) |
| What counts as a bug, how severe, expected results of a test plan | a `rubric` file |
| Product facts, behavior notes, expected values | `references` files |

If you are unsure, ask the user, or leave it out.

## 1. Collect the public guide

- Ask which feature is under test and find the **public** documentation pages a customer
  would read: getting started, the feature page, troubleshooting.
- List them under `guide` (type `url`). Add their hosts to `allowed_domains`, plus
  `console.aws.amazon.com` and `signin.aws.amazon.com` if the customer would use the
  console.
- Do not summarize or rewrite the guide for the agent. Use the pages as they are.

## 2. Write the settings and a charter

Ask the user how they organize tests. One directory per test works, and so do shared
settings in a parent directory with one subdirectory per test.

```bash
customer-agent-lab new <dir> --shared        # settings shared by the tests below <dir>
customer-agent-lab new <dir>/<test-name>     # a test; only the charter if parents give the rest
customer-agent-lab validate <dir>
```

- Shared settings: `product`, guide, region, `account_role_arn` (a customer-equivalent role in a **dedicated
  test account**), budget, tags, and model IDs. Leave account IDs and role ARNs for the
  user to fill in. Do not invent them. Non-public values belong in a `lab.yaml` outside
  any public repository, for example in the user's campaign directory above the tests.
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
    section), or `permission` (each `value_to_verify` says an action is allowed or
    denied; the agent probes without side effects). Pick the one that matches what the
    user wants to learn.
- Use fixtures for preconditions the charter is *not* testing. When setup is the subject,
  leave it to the agent.
- Run `validate` until it passes.

## 3. Run

Confirm with the user before every run. A run creates real resources and costs money.

- Locally, with the user's test-account profile and a Bedrock model:

  ```bash
  customer-agent-lab run <test-dir> --target-profile <test-account-profile> \
    --platform-profile <bedrock-profile> --bedrock-region <region> --model <model-id>
  ```

  The same values can be defaults in `lab.yaml` (`run: {target_profile: ...}`).

  The CLI asks the user to confirm the target account. Do not pass `--yes` for the user.
- On the deployed platform: `customer-agent-lab cloud run <test-dir> --model <model-id>`.
  Follow it with `customer-agent-lab cloud tail <run_id>`. Fetch partial evidence with
  `cloud fetch <run_id>`.
- On a schedule: `customer-agent-lab cloud schedule create <test-dir> --expression
  'cron(0 3 * * ? *)'` (at most 4 runs a day, ends after 30 days by default). Creating a
  schedule starts recurring cost: confirm the expression and duration with the user first.
  `cloud schedule show <name>` lists recent runs.
- High-impact actions listed in `require_approval` need the user's decision: in the
  terminal locally, or `--approve "<statement>"` for cloud runs. Ask the user. Never
  approve on their behalf.

## 4. Read the report and decide what is next

`runs/<run_id>/report.md` has a summary, run conditions, findings by severity, finding
details, an exploration log, and an appendix with the evidence and the cleanup result.

- Summarize for the user: whether the goal was achieved, the critical and high findings,
  and the documentation gaps.
- Critical and high findings are listed under *needs human confirmation*. Say so. The
  Judge can be wrong.
- `agent-failure` findings are limits of the run, not product bugs. If they dominate,
  improve the charter or the working method, not the product verdict.
- A single run gives at most medium confidence. Suggest a re-run (`--repeat N`) when a
  finding needs confirmation, or after the user changes the charter. Then
  `customer-agent-lab aggregate runs/<id> runs/<id> ...` groups the findings: problems
  seen in 2 or more runs get high confidence. `--baseline <aggregate.json>` marks them
  new or still open against an earlier set. Problems that were not seen are not proof
  of a fix.
- Re-judge a run with `customer-agent-lab judge runs/<run_id>`. It uses the inputs the run
  recorded in `runs/<run_id>/inputs/`.
- Check the *Cleanup* section. Leftovers need the user to check the test account.
- Evidence may contain names the user considers private. Remind them to review it before
  sharing.
