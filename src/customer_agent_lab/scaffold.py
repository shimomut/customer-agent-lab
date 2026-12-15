"""Scaffolding: commented starting points for a product directory and a charter (#3).

The generated files pass ``validate`` as they are. Placeholders in angle brackets mark
what to fill in. Each file starts with a ``yaml-language-server`` line, so editors offer
completion and the field descriptions from the schema.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_URL = "https://github.com/shimomut/customer-agent-lab"
SCHEMA_BASE_URL = "https://raw.githubusercontent.com/shimomut/customer-agent-lab/main/schemas"
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")


class ScaffoldError(ValueError):
    pass


def schema_ref(kind: str, local: bool) -> str:
    """Where the generated file's $schema points: the installed schema or the published one."""
    if local:
        from customer_agent_lab import config

        return config.schema_path(kind).resolve().as_uri()
    return f"{SCHEMA_BASE_URL}/{kind}.schema.json"


PRODUCT_TEMPLATE = """\
# yaml-language-server: $schema={schema}
# Product definition for customer-agent-lab. Fill in the <placeholders>, then run:
#   customer-agent-lab validate {dir_hint}
# Field descriptions: the schema above (editors show them), and the user guide:
#   {repo}/blob/main/docs/user-guide.md
# Keep account IDs and other non-public values out of public repositories.
id: {id}
name: {name}

# The public user guide a customer would read. It is the agent's only source of product
# knowledge. Use type: file for a page in this directory (local runs).
guide:
  - type: url
    value: https://docs.aws.amazon.com/<path-to-the-getting-started-page>

target:
  # A customer-equivalent role in a dedicated test account (ADR 0007). Needed for
  # fixtures, faults, and anything beyond S3 in the same-account setup.
  # account_role_arn: arn:aws:iam::<test-account-id>:role/<customer-role>
  regions: [us-west-2]
  # Resources the agent creates are named <prefix>-...; the same-account customer role is
  # scoped to it.
  resource_name_prefix: cal
  # CLI tools besides the AWS CLI: kubectl, helm, or your own definition (ADR 0010).
  # cli_tools: [kubectl]

# Hosts the guide reader and the browser may open (subdomains included).
allowed_domains:
  - docs.aws.amazon.com
  - console.aws.amazon.com
  - signin.aws.amazon.com

budget:
  max_usd_per_run: 5        # told to the agent; your test account's Budget is the hard limit
  max_minutes_per_run: 30   # enforced

tags:
  product: {id}

# Bedrock model or inference profile IDs (`--model` overrides them for one run).
model:
  customer_agent: <bedrock-model-or-inference-profile-id>
  judge: <bedrock-model-or-inference-profile-id>

# Optional; each one is shown in {repo}/tree/main/products/example:
# evidence.mask_account_ids, workspace, judge_references, fixtures, faults.
"""

CHARTER_TEMPLATE = """\
# yaml-language-server: $schema={schema}
# A charter is an exploratory test instruction, not a script: describe the customer and
# what they want, and let the agent find its way with the guide. Run it with:
#   customer-agent-lab run <product_dir> --charter {id} ...
id: {id}
purpose: test

# Who the customer is and what they already know.
persona: <A role and experience level, e.g. a backend developer new to this service>

# What they want to achieve, in their own terms. Achieving it is the pass criterion.
goal: <An outcome, e.g. serve predictions from my model behind an HTTPS endpoint>

# Promises the product makes; the Judge reports whether each one was experienced.
value_to_verify:
  - <e.g. Setup takes minutes, not hours>

# Optional areas to pay attention to.
focus:
  - <e.g. Whether error messages help find the cause>

constraints:
  # What the customer must not do in your test account. Do not forbid ways a real
  # customer could reach a state (fixtures are shortcuts, not boundaries).
  forbidden_actions:
    - Modifying resources not created in this run
  # High-impact actions the agent must ask about first.
  require_approval: []

exit_criteria:
  - Goal achieved
  - Failed at the same point three times in a row
  - Budget or time limit reached

# Optional: fixtures: [...], faults: [...], rubric: <name>, references: [...],
# budget: {{max_minutes_per_run: ..., max_turns: ...}}, repeat: 1.
"""


def _write_new(path: Path, text: str) -> Path:
    if path.exists():
        raise ScaffoldError(f"{path} already exists; not overwriting it")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def new_product(
    product_dir: Path, product_id: str | None = None, name: str | None = None, local: bool = False
) -> list[Path]:
    """Write product.yaml and an empty charters/ folder. Returns the files written."""
    product_id = product_id or product_dir.resolve().name
    if not SLUG_RE.match(product_id):
        raise ScaffoldError(
            f"product id '{product_id}' must be lowercase letters, digits, and hyphens (pass --id)"
        )
    text = PRODUCT_TEMPLATE.format(
        schema=schema_ref("product", local),
        repo=REPO_URL,
        id=product_id,
        name=name or product_id.replace("-", " ").title(),
        dir_hint=product_dir,
    )
    written = [_write_new(product_dir / "product.yaml", text)]
    (product_dir / "charters").mkdir(exist_ok=True)
    return written


def new_charter(product_dir: Path, charter_id: str, local: bool = False) -> Path:
    """Write charters/<id>.yaml in an existing product directory."""
    if not SLUG_RE.match(charter_id):
        raise ScaffoldError(f"charter id '{charter_id}' must be lowercase letters, digits, hyphens")
    if not (product_dir / "product.yaml").is_file():
        raise ScaffoldError(f"{product_dir} has no product.yaml (run `new product` first)")
    text = CHARTER_TEMPLATE.format(schema=schema_ref("charter", local), id=charter_id)
    return _write_new(product_dir / "charters" / f"{charter_id}.yaml", text)
