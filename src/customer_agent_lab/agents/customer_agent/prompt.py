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
    method_text = ""
    if method:
        method_text = "\n# Working method\n" + method.strip() + "\n"
    script_text = ""
    if scripts:
        script_text = (
            "\n- You can also write and run small scripts (run_script), as a customer "
            "would, e.g. to poll a status over time or summarize long output."
        )
    files_text = ""
    if workspace_files:
        files_text = (
            "\n# Files you brought\nThese are in your working directory (your own tools; "
            "read them before use):\n" + _bullets(workspace_files) + "\n"
        )
    opening = f"You are a customer trying out {product['name']}."
    if charter.get("purpose") == "reproduce":
        opening = (
            f"You are reproducing a reported issue with {product['name']}, as the person "
            "described below."
        )
    console_text = ""
    if console:
        console_text = (
            "\n- To use the AWS Management Console, call sign_in_to_console first; then "
            "use_browser works there as you. Never type credentials into any page."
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
{_environment(environment)}{files_text}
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
- Record noteworthy product behavior (confusing errors, things that differ from the guide,
  things that worked well) with kind="observation".
- When something takes time (creation, updates), use wait instead of checking repeatedly.
{method_text}
# Rules
- You act in AWS region {region}. Your credentials are those of an ordinary customer.
- Tag every resource you create with: {tag_text}.
  Add the tags in the request that creates the resource (not afterwards): creating a
  resource without them is denied. If a create request is denied, check this first.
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


def build_task(charter: dict[str, Any]) -> str:
    return (
        f"Begin. Your goal: {charter['goal']}\n"
        "Read the guide first, then work toward the goal. "
        "Call finish when an exit criterion is met."
    )
