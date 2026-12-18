"""Scaffolding: a commented ``lab.yaml`` to start from (#3, ADR 0013).

``new <dir>`` writes a complete test, or only the ``charter`` part when a parent
``lab.yaml`` already gives the rest. ``new <dir> --shared`` writes settings to share with
the tests below (everything except the charter). The generated files pass ``validate``
as they are. Placeholders in angle brackets mark what to fill in. Each file starts with a
``yaml-language-server`` line, so editors offer completion and the field descriptions.
"""

from __future__ import annotations

import re
from pathlib import Path

from customer_agent_lab import lab

REPO_URL = "https://github.com/shimomut/customer-agent-lab"
SCHEMA_BASE_URL = "https://raw.githubusercontent.com/shimomut/customer-agent-lab/main/schemas"


class ScaffoldError(ValueError):
    pass


def schema_ref(kind: str, local: bool) -> str:
    """Where the generated file's $schema points: the installed schema or the published one."""
    if local:
        from customer_agent_lab import config

        return config.schema_path(kind).resolve().as_uri()
    return f"{SCHEMA_BASE_URL}/{kind}.schema.json"


HEADER = """\
# yaml-language-server: $schema={schema}
# customer-agent-lab settings (ADR 0013). lab.yaml files in parent directories are merged
# first; this file wins. Fill in the <placeholders>, then run:
#   customer-agent-lab validate {dir_hint}
# Field descriptions: the schema above (editors show them), and the user guide:
#   {repo}/blob/main/docs/user-guide.md
# Keep account IDs and other non-public values out of public repositories: put them in
# a lab.yaml outside the repository, in a parent directory.
"""

SHARED = """
# The system under test, as the agents and the report name it.
product: {product}

# The public user guide a customer would read. It is the agent's only source of product
# knowledge. Use type: file for a local page (path relative to this file).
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
  # Pin the AWS CLI v2 in the AgentCore sandbox (default: the sandbox's own; ADR 0021).
  # aws_cli:
  #   version: 2.41.1
  #   sha256: <sha256-of-awscli-exe-linux-aarch64-2.41.1.zip>
  # Commands on instances and cluster nodes through Session Manager (ADR 0017).
  # node_commands:
  #   allowed_commands: [nvidia-smi, sinfo]
  #   timeout_seconds: 120   # per node session
  #   allow_scripts: false   # short bash scripts the agent wrote
  # Commands that print a sign-in URL to open, besides the built-in SageMaker ones
  # (ADR 0026). Add the URL's domain to allowed_domains.
  # presigned_url_commands:
  #   - command: aws example create-login-url
  #     url_field: LoginUrl
  # Non-public stage endpoints (service -> https URL). Set these only in a lab.yaml
  # outside the repository (D13).
  # endpoint_overrides:
  #   <service>: https://<endpoint>
  # Service models for APIs the public SDK/CLI does not ship yet, in the botocore layout
  # <service>/<api-version>/service-2.json. Outside the repository too.
  # service_models: ./models

# Hosts the guide reader and the browser may open (subdomains included).
allowed_domains:
  - docs.aws.amazon.com
  - console.aws.amazon.com
  - signin.aws.amazon.com

budget:
  max_usd_per_run: 5        # told to the agent; your test account's Budget is the hard limit
  max_minutes_per_run: 30   # enforced
  # max_turns: 150

tags:
  product: {product_tag}

# Bedrock model or inference profile IDs (`--model` overrides them for one run).
model:
  customer_agent: <bedrock-model-or-inference-profile-id>
  judge: <bedrock-model-or-inference-profile-id>

# Where run and cleanup execute: local (this machine, the default) or agentcore (the
# deployed platform, see cloud: below). --local / --agentcore override it (ADR 0019).
# backend: local

# Defaults for the CLI (command-line options win). Names only, never credentials.
# run:
#   target_profile: <test-account-profile>
#   platform_profile: <bedrock-profile>
#   bedrock_region: us-west-2
# cloud:
#   profile: <platform-profile>
#   region: us-west-2
"""

CHARTER = """
# The exploratory instruction (not a script): describe the customer and what they want,
# and let the agent find its way with the guide.
charter:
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

# Optional, each shown in {repo}/tree/main/products/example:
# rubric, references (Judge only), working_method, workspace, fixtures, faults, repeat.
"""


def _write_new(path: Path, text: str) -> Path:
    if path.exists():
        raise ScaffoldError(f"{path} already exists; not overwriting it")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def inherited(directory: Path) -> bool:
    """True if parent lab.yaml files already give everything but the charter."""
    parent = directory.resolve().parent
    if not parent.is_dir():
        return False
    found = lab.load(parent)
    return [k for k in found.missing() if not k.startswith("charter")] == []


def new_lab(directory: Path, shared: bool = False, local: bool = False) -> tuple[Path, str]:
    """Write ``directory/lab.yaml``. Returns the path and what was written: "test",
    "charter" (the rest comes from parent files), or "shared"."""
    product = directory.resolve().name
    fmt = {
        "schema": schema_ref("lab", local),
        "repo": REPO_URL,
        "dir_hint": directory,
        "product": product.replace("-", " ").title(),
        "product_tag": re.sub(r"[^a-z0-9]+", "-", product.lower()).strip("-") or "product",
    }
    if shared:
        kind, body = "shared", SHARED
    elif inherited(directory):
        kind, body = "charter", CHARTER
    else:
        kind, body = "test", SHARED + CHARTER
    text = (HEADER + body).format(**fmt)
    return _write_new(directory / lab.FILE_NAME, text), kind
