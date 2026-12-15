"""CDK app for the customer-agent-lab platform. Account/region come from the CLI profile.

Context ``deployment`` (optional) names a separate, independent copy of the platform in the
same account, for example ``-c deployment=perf``: stack ``CustomerAgentLabPlatform-perf``,
suffixed runtime/sandbox names, its own targets file ``targets-perf.json``, and a Janitor
that only touches resources tagged ``deployment=perf``.
"""

import os

import aws_cdk as cdk
from stack import PlatformStack, deployment_names

app = cdk.App()
deployment = app.node.try_get_context("deployment") or ""
names = deployment_names(deployment)
PlatformStack(
    app,
    names["stack"],
    customer_bucket_prefix=app.node.try_get_context("customerBucketPrefix") or "cal",
    deployment=deployment,
    env=cdk.Environment(
        account=os.environ.get("CDK_DEFAULT_ACCOUNT"),
        region=os.environ.get("CDK_DEFAULT_REGION"),
    ),
)
app.synth()
