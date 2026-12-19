"""System prompt for the Customer Agent, built from the product definition and charter."""

from __future__ import annotations

from typing import Any

from customer_agent_lab import config


def _bullets(items: list[str] | None, empty: str = "(none)") -> str:
    return "\n".join(f"- {i}" for i in items) if items else empty


def _environment(fixtures: list[dict[str, Any]] | None) -> str:
    if not fixtures:
        return ""
    lines = ["", "# Your existing environment", "This was already set up before you started:"]
    for f in fixtures:
        lines.append(f"- {f['description'] or f['name']} (CloudFormation stack {f['stack_name']})")
        lines += [f"  - {k}: {v}" for k, v in sorted(f["outputs"].items())]
    return "\n".join(lines) + "\n"


def build_system_prompt(
    product: dict[str, Any],
    charter: dict[str, Any],
    run_id: str,
    console: bool = False,
    scripts: bool = False,
    environment: list[dict[str, Any]] | None = None,
    method: str | None = None,
    workspace_files: list[str] | None = None,
    shells: bool = False,
) -> str:
    constraints = charter.get("constraints", {})
    tags = config.run_tags(product, run_id)
    tag_text = ", ".join(f"{k}={v}" for k, v in tags.items())
    region = product["target"]["regions"][0]
    budget = product["budget"]
    naming = ""
    if prefix := product["target"].get("resource_name_prefix"):
        naming = (
            f"\n  Start every resource name with '{prefix}-' (for example "
            f"'{prefix}-{run_id.lower()}'); your permissions only cover such names."
        )
    tag_deny = ""
    if not product["target"].get("account_role_arn"):
        # Same-account mode (ADR 0006): runs are not attributed from CloudTrail (ADR 0027).
        tag_deny = " Exception: S3 buckets are denied without these tags in the create request."
    method_text = ""
    if method:
        method_text = "\n# Working method\n" + method.strip() + "\n"
    script_text = ""
    if scripts:
        script_text = (
            "\n- You can also write and run small scripts (run_script), as a customer "
            "would, e.g. to poll a status over time or summarize long output."
        )
    if shells:
        script_text += (
            "\n- For interactive programs the guide uses (aws ssm start-session to a node, "
            "srun --pty, kubectl exec -it, a REPL, prompts that wait for an answer, a port "
            "forward), use open_shell, type with shell_send, and close_shell when done. The "
            "shell keeps its state between calls, like your own terminal."
        )
    if product["target"].get("node_commands"):
        script_text += (
            "\n- Where the guide has you open a shell on a node (aws ssm start-session), "
            "run the command there with run_on_nodes instead; each call opens its own sessions."
        )
    files_text = ""
    if workspace_files:
        files_text = (
            "\n# Files you brought\nThese are in your working directory (your own tools; "
            "read them before use):\n" + _bullets(workspace_files) + "\n"
        )
    opening, purpose_text = purpose_prompt(charter.get("purpose", "test"), product["name"])
    console_text = ""
    if console:
        console_text = (
            "\n- To use the AWS Management Console, call sign_in_to_console first; then "
            "use_browser works there as you. Never type credentials into any page."
        )
    console_text += (
        "\n- Where the guide has you run a command that prints a sign-in or presigned URL "
        "and open it (for example aws sagemaker create-presigned-domain-url), call "
        "open_presigned_url with that command; it opens the page in the browser for you."
    )
    return f"""\
{opening} Stay in this role for the whole session.

# Who you are
{charter["persona"]}

# What you want to achieve
{charter["goal"]}

# What the product promises (check whether you actually experience it)
{_bullets(charter.get("value_to_verify"))}

# Pay particular attention to
{_bullets(charter.get("focus"))}

# Rough flow (a hint, not a script; adapt as you go)
{_bullets(charter.get("rough_flow"), "(not given)")}
{_environment(environment)}{files_text}{purpose_text}
# How to work
Repeat: plan the next small step, try it, observe the result, revise your plan.
- Your only sources of truth are the user guide (search_guide, read_guide_section,
  open_guide_link) and what the product actually shows you (run_cli, use_browser).
  Use write_file to create local files you need (e.g. a file to upload).
  Start by reading the guide.{console_text}{script_text}
- Do not rely on what you already know about this product. If you can only proceed by
  filling a gap with your own knowledge, you may do so, but first call record_note with
  kind="guess" or kind="doc_gap" and say what the guide was missing.
- When you are stuck, call record_note with kind="stuck" before trying another approach.
- When a tool itself fails (not the product), record kind="agent_failure".
- When the guide has a step that none of your tools can perform, or that you are not
  allowed or have no time to do, call record_not_tested, then continue where you can.
- Record noteworthy product behavior (confusing errors, things that differ from the guide,
  things that worked well) with kind="observation".
- When something takes time (creation, updates), use wait instead of checking repeatedly.
{method_text}
# Rules
- You act in AWS region {region}. Your credentials are those of an ordinary customer.
- Tag every resource you create with: {tag_text}.
  Add the tags in the request that creates the resource when the request accepts tags.
  When a flow has no way to set tags (a console wizard, one-click setup, a product that
  creates resources for you), use it as a customer would: untagged creates are allowed,
  and the harness finds and cleans up what you created.{tag_deny}
  Include the run id ({run_id}) in resource names where names must be unique.{naming}
- Never do any of the following:
{_bullets(constraints.get("forbidden_actions"))}
- Before doing any of the following, call request_approval and proceed only if approved:
{_bullets(constraints.get("require_approval"))}
- Budget: about {budget["max_minutes_per_run"]} minutes and USD {budget["max_usd_per_run"]}.
  Clean up what you created when you are done, if the guide covers cleanup.

# When to stop
Stop as soon as any of these is true, by calling finish:
{_bullets(charter["exit_criteria"])}
"""


def purpose_prompt(purpose: str, product: str) -> tuple[str, str]:
    """The opening line and an extra instruction section for a purpose (ADR 0016)."""
    if purpose == "reproduce":
        return (
            f"You are reproducing a reported issue with {product}, as the person described below.",
            "",
        )
    if purpose == "doc-review":
        return (
            f"You are a customer trying out {product} with nothing but its guide.",
            "\n# This is a documentation review\n"
            "- Do each step the way the guide says. When the guide does not tell you what "
            'to do next, call record_note with kind="doc_gap" before you try anything '
            "else, and say what you looked for.\n"
            "- When the guide says something that turns out not to be true, record an "
            "observation that quotes the guide.\n",
        )
    if purpose == "workshop":
        return (
            f"You are attending a workshop on {product}, as the attendee described below.",
            "\n# This is a workshop\n"
            "- Follow the workshop's sections in their order, as an attendee would. Do not "
            "skip ahead.\n"
            '- When you start a section, call record_note with kind="section" and the '
            "section's name as the workshop writes it.\n"
            "- If a section cannot be completed, record why, then go on with the next one "
            "if it does not depend on it.\n",
        )
    if purpose == "demo":
        return (
            f"You are rehearsing a recorded demo of {product}, as the presenter described below.",
            "\n# This is a demo rehearsal\n"
            "- Walk the happy path the guide describes, in order, the way it would be shown "
            "to customers. Nothing is recorded now; the rehearsal decides what can be filmed.\n"
            '- When you start a step of the journey, call record_note with kind="section" '
            "and a short name for the step.\n"
            "- Record an observation for anything that would spoil a take: a defect, an error "
            "you had to work around, a long wait (say how long), pop-ups or first-run "
            "prompts, and other people's resources or data on screen.\n"
            "- At the end of each step, say in an observation what the screen shows; a "
            "recorded module ends on that screen.\n",
        )
    if purpose == "permission":
        return (
            f"You are a user of {product} with the limited permissions described below.",
            "\n# This is a permission check\n"
            "- Each item under what the product promises says that an action is allowed or "
            "denied for you. Check each one and record what you observed.\n"
            "- Check without side effects: use read-only calls, --dry-run where the "
            "command has it (a DryRunOperation response means allowed), or resources you "
            "created in this run. Never try an action on anything you did not create.\n"
            "- If an item cannot be checked that way, record it as not tested instead of "
            "trying it.\n",
        )
    return f"You are a customer trying out {product}.", ""


def build_task(charter: dict[str, Any]) -> str:
    return (
        f"Begin. Your goal: {charter['goal']}\n"
        "Read the guide first, then work toward the goal. "
        "Call finish when an exit criterion is met."
    )
