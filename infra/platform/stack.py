"""Platform stack: S3 data bucket, Customer Agent and Judge runtimes, custom Code
Interpreter and Browser (M3); console sign-in and Janitor Lambdas (M4). Products and
charters are data in the bucket (D9), not stack code.

Security posture:
- Runtimes are invoked only with IAM SigV4 (AgentCore default authorizer).
- The bucket blocks all public access, enforces TLS, and uses SSE-S3.
- The Customer Agent's AWS CLI commands run inside the Code Interpreter with the
  "customer" role, scoped to S3 buckets named ``<prefix>-*``; making anything public is
  explicitly denied, and creating a bucket without ``product``/``run_id`` tags is denied
  (D12). The runtime roles never act as the customer (D10). Same-account mode (ADR 0006).
- Console sign-in: only the Customer Agent runtime may invoke the sign-in Lambda, which
  can assume only the customer role. The Janitor can delete only ``<prefix>-*`` buckets.
"""

from __future__ import annotations

from pathlib import Path

from aws_cdk import CfnOutput, Duration, RemovalPolicy, Stack, Tags
from aws_cdk import aws_bedrockagentcore as agentcore
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as targets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3 as s3
from constructs import Construct

BUNDLE_DIR = Path(__file__).resolve().parents[2] / "build" / "runtime"
LAMBDA_DIR = Path(__file__).resolve().parents[2] / "build" / "lambda"
SWEEP_TTL_HOURS = 24

PUBLIC_EXPOSURE_ACTIONS = [
    "s3:PutBucketPolicy",
    "s3:DeleteBucketPolicy",
    "s3:PutBucketAcl",
    "s3:PutObjectAcl",
    "s3:PutObjectVersionAcl",
    "s3:PutBucketPublicAccessBlock",
    "s3:PutAccountPublicAccessBlock",
    "s3:PutBucketOwnershipControls",
    "s3:PutBucketWebsite",
]


class PlatformStack(Stack):
    def __init__(
        self, scope: Construct, construct_id: str, *, customer_bucket_prefix: str, **kwargs
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        Tags.of(self).add("project", "customer-agent-lab")

        if not (BUNDLE_DIR / "main.py").exists() or not LAMBDA_DIR.exists():
            raise RuntimeError("build/runtime or build/lambda not found; run `make bundle` first")

        bucket = s3.Bucket(
            self,
            "Data",
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            enforce_ssl=True,
            encryption=s3.BucketEncryption.S3_MANAGED,
            object_ownership=s3.ObjectOwnership.BUCKET_OWNER_ENFORCED,
            removal_policy=RemovalPolicy.RETAIN,
            lifecycle_rules=[s3.LifecycleRule(prefix="runs/", expiration=Duration.days(90))],
        )

        # Role of the console sign-in Lambda; the customer role trusts it (role chaining).
        signin_role = iam.Role(
            self,
            "SigninFunctionRole",
            assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
            managed_policies=[
                iam.ManagedPolicy.from_aws_managed_policy_name(
                    "service-role/AWSLambdaBasicExecutionRole"
                )
            ],
        )

        # --- Customer-equivalent role used by the Code Interpreter sandbox ------------------
        customer_role = iam.Role(
            self,
            "CustomerRole",
            description="Customer-equivalent permissions for the Customer Agent's commands",
            assumed_by=iam.ServicePrincipal(
                "bedrock-agentcore.amazonaws.com",
                conditions={"StringEquals": {"aws:SourceAccount": self.account}},
            ),
        )
        prefix_arns = [
            f"arn:{self.partition}:s3:::{customer_bucket_prefix}-*",
            f"arn:{self.partition}:s3:::{customer_bucket_prefix}-*/*",
        ]
        customer_role.add_to_policy(
            iam.PolicyStatement(actions=["s3:ListAllMyBuckets"], resources=["*"])
        )
        customer_role.add_to_policy(iam.PolicyStatement(actions=["s3:*"], resources=prefix_arns))
        customer_role.add_to_policy(
            iam.PolicyStatement(
                effect=iam.Effect.DENY, actions=PUBLIC_EXPOSURE_ACTIONS, resources=["*"]
            )
        )
        # D12: resources must be tagged in the request that creates them (one statement per
        # tag, so that missing either tag denies).
        for tag in ("product", "run_id"):
            customer_role.add_to_policy(
                iam.PolicyStatement(
                    sid=f"DenyCreateBucketWithoutTag{tag.title().replace('_', '')}",
                    effect=iam.Effect.DENY,
                    actions=["s3:CreateBucket"],
                    resources=["*"],
                    conditions={"Null": {f"aws:RequestTag/{tag}": "true"}},
                )
            )
        customer_role.assume_role_policy.add_statements(
            iam.PolicyStatement(
                actions=["sts:AssumeRole"], principals=[iam.ArnPrincipal(signin_role.role_arn)]
            )
        )

        sandbox = agentcore.CodeInterpreterCustom(
            self,
            "CustomerSandbox",
            code_interpreter_custom_name="cal_customer_sandbox",
            description="Runs the Customer Agent's AWS CLI commands as the customer role",
            execution_role=customer_role,
            network_configuration=agentcore.CodeInterpreterNetworkConfiguration.using_public_network(),
        )
        browser = agentcore.BrowserCustom(
            self,
            "CustomerBrowser",
            browser_custom_name="cal_customer_browser",
            description="Browser for the Customer Agent",
            network_configuration=agentcore.BrowserNetworkConfiguration.using_public_network(),
        )

        # --- Runtimes ---------------------------------------------------------------------
        def artifact() -> agentcore.AgentRuntimeArtifact:
            return agentcore.AgentRuntimeArtifact.from_code_asset(
                path=str(BUNDLE_DIR),
                runtime=agentcore.AgentCoreRuntime.PYTHON_3_12,
                entrypoint=["main.py"],
            )

        # --- Lambdas (M4) -------------------------------------------------------------------
        def lambda_fn(name: str, handler: str, role: iam.IRole | None, **kw) -> lambda_.Function:
            return lambda_.Function(
                self,
                name,
                runtime=lambda_.Runtime.PYTHON_3_12,
                architecture=lambda_.Architecture.ARM_64,
                code=lambda_.Code.from_asset(str(LAMBDA_DIR)),
                handler=handler,
                role=role,
                log_group=logs.LogGroup(
                    self,
                    f"{name}Logs",
                    retention=logs.RetentionDays.ONE_MONTH,
                    removal_policy=RemovalPolicy.DESTROY,
                ),
                **kw,
            )

        signin_fn = lambda_fn(
            "SigninFunction",
            "customer_agent_lab.lambdas.signin_url.handler",
            signin_role,
            description="Console sign-in URL for the customer role (never logged)",
            timeout=Duration.seconds(30),
            environment={"CAL_CUSTOMER_ROLE_ARN": customer_role.role_arn},
        )
        signin_role.add_to_policy(
            iam.PolicyStatement(actions=["sts:AssumeRole"], resources=[customer_role.role_arn])
        )

        janitor_fn = lambda_fn(
            "JanitorFunction",
            "customer_agent_lab.lambdas.janitor.handler",
            None,
            description=f"Deletes {customer_bucket_prefix}-* buckets created by test runs",
            timeout=Duration.minutes(5),
            memory_size=256,
            environment={"CAL_RESOURCE_PREFIX": customer_bucket_prefix},
        )
        janitor_fn.add_to_role_policy(
            iam.PolicyStatement(actions=["s3:ListAllMyBuckets"], resources=["*"])
        )
        janitor_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "s3:GetBucketTagging",
                    "s3:GetBucketLocation",
                    "s3:ListBucket",
                    "s3:ListBucketVersions",
                    "s3:ListBucketMultipartUploads",
                    "s3:AbortMultipartUpload",
                    "s3:DeleteObject",
                    "s3:DeleteObjectVersion",
                    "s3:DeleteBucket",
                ],
                resources=prefix_arns,
            )
        )
        events.Rule(
            self,
            "JanitorSweep",
            description="TTL sweep of tagged test-run buckets",
            schedule=events.Schedule.rate(Duration.hours(6)),
            targets=[
                targets.LambdaFunction(
                    janitor_fn,
                    event=events.RuleTargetInput.from_object(
                        {"sweep": True, "ttl_hours": SWEEP_TTL_HOURS}
                    ),
                )
            ],
        )

        common_env = {"CAL_BUCKET": bucket.bucket_name}
        customer_rt = agentcore.Runtime(
            self,
            "CustomerAgentRuntime",
            runtime_name="cal_customer_agent",
            description="customer-agent-lab Customer Agent",
            agent_runtime_artifact=artifact(),
            environment_variables={
                **common_env,
                "CAL_ROLE": "customer",
                "CAL_CODE_INTERPRETER_ID": sandbox.code_interpreter_id,
                "CAL_BROWSER_ID": browser.browser_id,
                "CAL_SIGNIN_FUNCTION": signin_fn.function_name,
            },
            lifecycle_configuration=agentcore.LifecycleConfiguration(
                idle_runtime_session_timeout=Duration.minutes(15),
                max_lifetime=Duration.hours(2),
            ),
            network_configuration=agentcore.RuntimeNetworkConfiguration.using_public_network(),
            tracing_enabled=True,
        )
        judge_rt = agentcore.Runtime(
            self,
            "JudgeRuntime",
            runtime_name="cal_judge",
            description="customer-agent-lab Judge (no access to the test account)",
            agent_runtime_artifact=artifact(),
            environment_variables={**common_env, "CAL_ROLE": "judge"},
            lifecycle_configuration=agentcore.LifecycleConfiguration(
                idle_runtime_session_timeout=Duration.minutes(15),
                max_lifetime=Duration.hours(1),
            ),
            network_configuration=agentcore.RuntimeNetworkConfiguration.using_public_network(),
            tracing_enabled=True,
        )

        bedrock_invoke = iam.PolicyStatement(
            actions=["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
            resources=[
                f"arn:{self.partition}:bedrock:*::foundation-model/*",
                f"arn:{self.partition}:bedrock:*:{self.account}:inference-profile/*",
            ],
        )
        for rt in (customer_rt, judge_rt):
            rt.add_to_role_policy(bedrock_invoke)

        sandbox.grant_use(customer_rt)
        browser.grant_use(customer_rt)
        signin_fn.grant_invoke(customer_rt)
        bucket.grant_read(customer_rt, "products/*")
        bucket.grant_read_write(customer_rt, "runs/*")
        bucket.grant_read(judge_rt, "runs/*")
        bucket.grant_put(judge_rt, "runs/*/report.*")

        CfnOutput(self, "BucketName", value=bucket.bucket_name)
        CfnOutput(self, "CustomerRuntimeArn", value=customer_rt.agent_runtime_arn)
        CfnOutput(self, "JudgeRuntimeArn", value=judge_rt.agent_runtime_arn)
        CfnOutput(self, "CodeInterpreterId", value=sandbox.code_interpreter_id)
        CfnOutput(self, "BrowserId", value=browser.browser_id)
        CfnOutput(self, "CustomerRoleArn", value=customer_role.role_arn)
        CfnOutput(self, "SigninFunctionName", value=signin_fn.function_name)
        CfnOutput(self, "JanitorFunctionName", value=janitor_fn.function_name)
