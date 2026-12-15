---
name: customer-agent-lab
description: Write, run, and review customer-agent-lab tests, where an AI agent uses a product as a customer and an independent Judge reports findings. Use when the user wants to test a product or feature from the customer's point of view, write a product file or charter, run a charter locally or on AgentCore, follow a cloud run, or summarize a report.md.
---

# Writing and running customer-agent-lab tests

customer-agent-lab runs a **Customer Agent** that uses a product the way a customer would,
using only the product's public guide. A separate **Judge** then rates what went wrong.
Your job is to help the user set up a good test, run it, and read the result. Do not take
part in the test yourself.

The user guide covers each topic in depth:
https://github.com/shimomut/customer-agent-lab/blob/main/docs/user-guide.md
Run `customer-agent-lab schema product` or `customer-agent-lab schema charter` for the
description of every field.

## The rule that matters most

The Customer Agent must stay a customer. **Never put product insider knowledge into
anything the Customer Agent sees.** That covers the guide sources, the charter's persona,
goal, focus, rough flow, and constraints, `agent_method.md`, the workspace, and fixture
descriptions. Insider knowledge includes internal behavior, known bugs, workarounds,
expected values, internal tools, and non-public URLs. Giving it to the agent hides the
documentation gaps the test exists to find.

When the user offers insider knowledge, put it where only the Judge or the harness sees
it:

| Knowledge | Where it goes |
|---|---|
| How to build a test rig or precondition | `fixtures` in product.yaml (a CloudFormation stack) |
| A condition a customer would not cause, such as a node failure | `faults` (a script under `faults/`) |
| What counts as a bug, and how severe | `rubrics/<purpose>.md` |
| Expected results of a test plan | a charter rubric, `rubric: <name>` |
| Product facts, behavior notes, expected values | `references/` with `judge_references` or the charter's `references` |

If you are unsure, ask the user, or leave it out.

## 1. Collect the public guide

- Ask which feature is under test and find the **public** documentation pages a customer
  would read: getting started, the feature page, troubleshooting.
- List them under `guide` (type `url`). Add their hosts to `allowed_domains`, plus
  `console.aws.amazon.com` and `signin.aws.amazon.com` if the customer would use the
  console.
- Do not summarize or rewrite the guide for the agent. Use the pages as they are.

## 2. Write the product file and a charter

```bash
customer-agent-lab new product <dir>               # commented product.yaml + charters/
customer-agent-lab new charter <dir> <charter-id>
customer-agent-lab validate <dir>
```

- Product: guide, region, `account_role_arn` (a customer-equivalent role in a **dedicated
  test account**), budget, tags, and model IDs. Leave account IDs and role ARNs for the
  user to fill in. Do not invent them.
- Charter: an exploratory instruction, **not a script**.
  - `persona`: who the customer is and what they already know.
  - `goal`: an outcome in the customer's terms.
  - `value_to_verify`: what the product promises.
  - `focus`: optional.
  - `constraints`: what must not happen in the test account. Do not forbid steps a real
    customer could take to reach a state.
  - `exit_criteria`: success, being stuck, and limits.
  - Avoid step lists. `rough_flow` is only a hint.
- Use fixtures for preconditions the charter is *not* testing. When setup is the subject,
  leave it to the agent.
- Run `validate` until it passes.

## 3. Run

Confirm with the user before every run. A run creates real resources and costs money.

- Locally, with the user's test-account profile and a Bedrock model:

  ```bash
  customer-agent-lab run <dir> --charter <id> --target-profile <test-account-profile> \
    --platform-profile <bedrock-profile> --bedrock-region <region> --model <model-id>
  ```

  The CLI asks the user to confirm the target account. Do not pass `--yes` for the user.
- On the deployed platform: `customer-agent-lab cloud run <dir> --charter <id> --model <model-id>`.
  Follow it with `customer-agent-lab cloud tail <run_id>`. Fetch partial evidence with
  `cloud fetch <run_id>`.
- `--charter-file <path>` runs a charter that is not in `charters/`.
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
  finding needs confirmation, or after the user changes the charter.
- Re-judge after changing a rubric or references: `customer-agent-lab judge runs/<run_id>`.
- Check the *Cleanup* section. Leftovers need the user to check the test account.
- Evidence may contain names the user considers private. Remind them to review it before
  sharing.
