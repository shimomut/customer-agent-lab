"""CDK app for the customer-agent-lab platform. Account/region come from the CLI profile.

The runtime and Lambda bundles are rebuilt first when the sources changed, so
``cdk deploy`` alone deploys current code (ADR 0014). ``CAL_SKIP_BUNDLE=1`` skips that.

Context ``deployment`` (optional) names a separate, independent copy of the platform in the
same account, for example ``-c deployment=perf``: stack ``CustomerAgentLabPlatform-perf``,
suffixed runtime/sandbox names, its own targets file ``targets-perf.json``, and a Janitor
that only touches resources tagged ``deployment=perf``.
"""

import os
import subprocess
import sys
from pathlib import Path

import aws_cdk as cdk
from stack import PlatformStack, deployment_names

from customer_agent_lab.version import full_version

if not os.environ.get("CAL_SKIP_BUNDLE"):
    script = Path(__file__).resolve().parents[2] / "scripts" / "build_runtime_bundle.py"
    # stdout carries the cloud assembly for some CDK commands; build output goes to stderr.
    subprocess.run([sys.executable, str(script), "--if-stale"], check=True, stdout=sys.stderr)

app = cdk.App()
deployment = app.node.try_get_context("deployment") or ""
names = deployment_names(deployment)
PlatformStack(
    app,
    names["stack"],
    customer_bucket_prefix=app.node.try_get_context("customerBucketPrefix") or "cal",
    deployment=deployment,
    version=full_version(),
    env=cdk.Environment(
        account=os.environ.get("CDK_DEFAULT_ACCOUNT"),
        region=os.environ.get("CDK_DEFAULT_REGION"),
    ),
)
app.synth()
