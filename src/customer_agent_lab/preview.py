"""What the Customer Agent will see in a test, for review before a run (ADR 0018, #40).

Built with the same prompt code as a run, so the preview cannot drift from it. Values
known only during a run (the run id, fixture stack names and outputs) are placeholders.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from customer_agent_lab import lab
from customer_agent_lab.agents.customer_agent.prompt import build_system_prompt
from customer_agent_lab.workspace import collect

RUN_ID = "<run-id>"


def customer_view(directory: Path) -> dict[str, Any]:
    """The Customer Agent's inputs for the test in ``directory``, and what it does not get."""
    settings = lab.test_settings(lab.load(directory))
    lab.check_isolation(settings)
    product, charter = lab.product_view(settings), lab.charter_view(settings)
    method = None
    if settings.get("working_method"):
        method = Path(settings["working_method"]).read_text(encoding="utf-8")
    workspace_files: list[str] = []
    if settings.get("workspace"):
        workspace_files = [p for p, _ in collect(Path(settings["workspace"]))]
    environment = [
        {
            "name": name,
            "description": (f or {}).get("description", ""),
            "stack_name": "<created at run time>",
            "outputs": {},
        }
        for name, f in (settings.get("fixtures") or {}).items()
    ]
    prompt = build_system_prompt(
        product,
        charter,
        RUN_ID,
        console=True,  # local runs sign in unless --no-console; cloud runs when available
        scripts=bool(product["target"].get("allow_scripts")),
        environment=environment,
        method=method,
        workspace_files=workspace_files,
    )
    return {
        "test": settings["name"],
        "system_prompt": prompt,
        "guide": product["guide"],
        "allowed_domains": product.get("allowed_domains", []),
        "workspace_files": workspace_files,
        "hidden": {
            "rubric": settings.get("rubric"),
            "references": list(settings.get("references", [])),
            "faults": sorted(settings.get("faults") or {}),
            "fixture_templates": sorted(settings.get("fixtures") or {}),
        },
    }


def render(view: dict[str, Any]) -> str:
    def bullets(items: list[Any]) -> str:
        return "\n".join(f"- {i}" for i in items) if items else "(none)"

    hidden = view["hidden"]
    guide = [f"{g['type']}: {g['value']}" for g in view["guide"]]
    return (
        f"# What the Customer Agent sees in {view['test']}\n"
        "Review this for insider knowledge: internal behavior, known bugs, workarounds,\n"
        "expected values, internal tools, non-public URLs. Values in <...> are filled in\n"
        "during the run. The guide pages themselves are read by the agent as they are.\n\n"
        "## System prompt\n\n"
        f"{view['system_prompt'].rstrip()}\n\n"
        f"## Guide sources\n{bullets(guide)}\n\n"
        f"## Allowed domains (browser)\n{bullets(view['allowed_domains'])}\n\n"
        f"## Workspace files (the agent can read these)\n{bullets(view['workspace_files'])}\n\n"
        "## Not shown to the Customer Agent\n"
        f"- rubric: {hidden['rubric'] or '(built-in)'}\n"
        f"- references: {len(hidden['references'])} file(s)\n"
        f"- faults: {', '.join(hidden['faults']) or '(none)'}\n"
        f"- fixture templates: {', '.join(hidden['fixture_templates']) or '(none)'}"
        " (only their descriptions and outputs appear above)\n"
    )
