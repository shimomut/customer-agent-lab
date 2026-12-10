"""CDK app for the customer-agent-lab platform. Account/region come from the CLI profile."""

import os

import aws_cdk as cdk
from stack import PlatformStack

app = cdk.App()
PlatformStack(
    app,
    "CustomerAgentLabPlatform",
    customer_bucket_prefix=app.node.try_get_context("customerBucketPrefix") or "cal",
    env=cdk.Environment(
        account=os.environ.get("CDK_DEFAULT_ACCOUNT"),
        region=os.environ.get("CDK_DEFAULT_REGION"),
    ),
)
app.synth()
