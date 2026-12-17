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

import json
import re
from pathlib import Path

from aws_cdk import CfnOutput, Duration, RemovalPolicy, Stack, Tags
from aws_cdk import aws_bedrockagentcore as agentcore
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as events_targets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_scheduler as scheduler
from aws_cdk import aws_stepfunctions as sfn
from aws_cdk import aws_stepfunctions_tasks as sfn_tasks
from constructs import Construct

BUNDLE_DIR = Path(__file__).resolve().parents[2] / "build" / "runtime"
LAMBDA_DIR = Path(__file__).resolve().parents[2] / "build" / "lambda"
# Test accounts this platform may act in (ADR 0007). Account-specific, so gitignored;
# see targets.example.json.
TARGETS_FILE = Path(__file__).resolve().parent / "targets.json"
DEPLOYMENT_RE = re.compile(r"^[a-z][a-z0-9]{0,11}$")


def deployment_names(deployment: str = "") -> dict[str, str]:
    """Names that must differ between platform deployments in one account. The default
    deployment ("") keeps the original names, so existing stacks are not replaced."""
    if deployment and not DEPLOYMENT_RE.match(deployment):
        raise ValueError(f"deployment must match {DEPLOYMENT_RE.pattern}")
    dash = f"-{deployment}" if deployment else ""
    under = f"_{deployment}" if deployment else ""
    return {
        "stack": f"CustomerAgentLabPlatform{dash}",
        "targets": f"targets{dash}.json",
        "customer_runtime": f"cal_customer_agent{under}",
        "judge_runtime": f"cal_judge{under}",
        "sandbox": f"cal_customer_sandbox{under}",
        "browser": f"cal_customer_browser{under}",
        "scheduled_run": f"CustomerAgentLabScheduledRun{dash}",
        "schedule_group": f"customer-agent-lab{dash}",
    }


def load_targets(path: Path = TARGETS_FILE) -> list[dict[str, str]]:
    if not path.is_file():
        return []
    targets = json.loads(path.read_text())["test_accounts"]
    for t in targets:
        if set(t) != {"account_id", "customer_role_arn", "janitor_role_arn"}:
            raise ValueError(
                f"{path}: each test account needs exactly account_id, "
                "customer_role_arn, janitor_role_arn"
            )
    return targets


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
        self,
        scope: Construct,
        construct_id: str,
        *,
        customer_bucket_prefix: str,
        deployment: str = "",
        version: str = "",
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        Tags.of(self).add("project", "customer-agent-lab")
        names = deployment_names(deployment)
        # Only named deployments get the tag/env, so the default stack synthesizes unchanged.
        dep_env = {"CAL_DEPLOYMENT": deployment} if deployment else {}
        if deployment:
            Tags.of(self).add("deployment", deployment)
        targets = load_targets(TARGETS_FILE.with_name(names["targets"]))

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
            code_interpreter_custom_name=names["sandbox"],
            description="Runs the Customer Agent's AWS CLI commands as the customer role",
            execution_role=customer_role,
            network_configuration=agentcore.CodeInterpreterNetworkConfiguration.using_public_network(),
        )
        browser = agentcore.BrowserCustom(
            self,
            "CustomerBrowser",
            browser_custom_name=names["browser"],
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
            description="Deletes resources created by test runs (tag-based; see janitor.py)",
            timeout=Duration.minutes(10),
            memory_size=256,
            environment={
                "CAL_RESOURCE_PREFIX": customer_bucket_prefix,
                **dep_env,
                "CAL_TARGET_ACCOUNTS": json.dumps(
                    {t["account_id"]: t["janitor_role_arn"] for t in targets}
                ),
            },
        )
        if targets:
            janitor_fn.add_to_role_policy(
                iam.PolicyStatement(
                    actions=["sts:AssumeRole"],
                    resources=[t["janitor_role_arn"] for t in targets],
                )
            )
        janitor_fn.add_to_role_policy(
            # tag:GetResources finds tagged leftovers to report (read-only, #11).
            iam.PolicyStatement(
                actions=["s3:ListAllMyBuckets", "tag:GetResources"], resources=["*"]
            )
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
        # target.service_models of a run (#28): only the run's sources.json and model files,
        # without ListBucket.
        janitor_fn.add_environment("CAL_BUCKET", bucket.bucket_name)
        janitor_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["s3:GetObject"],
                resources=[
                    bucket.arn_for_objects("runs/*/inputs/sources.json"),
                    bucket.arn_for_objects("runs/*/inputs/service_models/*"),
                ],
            )
        )
        # TTL sweeps: the platform account, and each configured test account.
        sweeps = [("JanitorSweep", {})] + [
            (f"JanitorSweep{t['account_id']}", {"account_id": t["account_id"]}) for t in targets
        ]
        for rule_id, extra in sweeps:
            events.Rule(
                self,
                rule_id,
                description="TTL sweep of tagged test-run resources",
                schedule=events.Schedule.rate(Duration.hours(6)),
                targets=[
                    events_targets.LambdaFunction(
                        janitor_fn,
                        event=events.RuleTargetInput.from_object(
                            {"sweep": True, "ttl_hours": SWEEP_TTL_HOURS, **extra}
                        ),
                    )
                ],
            )

        common_env = {"CAL_BUCKET": bucket.bucket_name, **dep_env}
        customer_rt = agentcore.Runtime(
            self,
            "CustomerAgentRuntime",
            runtime_name=names["customer_runtime"],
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
                max_lifetime=Duration.hours(8),  # cluster products take hours (ADR 0007)
            ),
            network_configuration=agentcore.RuntimeNetworkConfiguration.using_public_network(),
            tracing_enabled=True,
        )
        judge_rt = agentcore.Runtime(
            self,
            "JudgeRuntime",
            runtime_name=names["judge_runtime"],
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
        if targets:  # cross-account customer roles (ADR 0007)
            customer_rt.add_to_role_policy(
                iam.PolicyStatement(
                    actions=["sts:AssumeRole"],
                    resources=[t["customer_role_arn"] for t in targets],
                )
            )
        bucket.grant_read_write(customer_rt, "runs/*")
        bucket.grant_read(judge_rt, "runs/*")
        bucket.grant_put(judge_rt, "runs/*/report.*")
        bucket.grant_put(judge_rt, "runs/*/judge_error.json")  # async judging (ADR 0014)

        # --- Scheduled runs (ADR 0014) ---------------------------------------------------
        sm_name = names["scheduled_run"]
        sm_arn = f"arn:{self.partition}:states:{self.region}:{self.account}:stateMachine:{sm_name}"
        orchestrator_fn = lambda_fn(
            "ScheduledRunFunction",
            "customer_agent_lab.lambdas.scheduled_run.handler",
            None,
            description="Steps of a scheduled cloud run (see scheduled_run.py)",
            timeout=Duration.minutes(15),
            memory_size=256,
            environment={
                "CAL_BUCKET": bucket.bucket_name,
                "CAL_CUSTOMER_RUNTIME_ARN": customer_rt.agent_runtime_arn,
                "CAL_JUDGE_RUNTIME_ARN": judge_rt.agent_runtime_arn,
                "CAL_JANITOR_FUNCTION": janitor_fn.function_name,
            },
        )
        bucket.grant_read(orchestrator_fn, "schedules/*")
        bucket.grant_put(orchestrator_fn, "schedules/*/runs/*")
        bucket.grant_read_write(orchestrator_fn, "runs/*")
        janitor_fn.grant_invoke(orchestrator_fn)
        orchestrator_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["bedrock-agentcore:InvokeAgentRuntime"],
                resources=[
                    customer_rt.agent_runtime_arn,
                    f"{customer_rt.agent_runtime_arn}/*",
                    judge_rt.agent_runtime_arn,
                    f"{judge_rt.agent_runtime_arn}/*",
                ],
            )
        )
        # By name, not by reference: the state machine refers to this function (no cycle).
        orchestrator_fn.add_to_role_policy(
            iam.PolicyStatement(actions=["states:ListExecutions"], resources=[sm_arn])
        )

        def step(action: str) -> sfn_tasks.LambdaInvoke:
            payload = {"action": action, "state": sfn.JsonPath.object_at("$")}
            if action == "start":
                payload["state"] = {
                    "schedule": sfn.JsonPath.string_at("$.schedule"),
                    "state_machine_arn": sfn.JsonPath.string_at("$$.StateMachine.Id"),
                }
            return sfn_tasks.LambdaInvoke(
                self,
                f"Step-{action}",
                lambda_function=orchestrator_fn,
                payload=sfn.TaskInput.from_object(payload),
                payload_response_only=True,
                retry_on_service_exceptions=True,
            )

        record = step("record")
        cleanup = step("cleanup").next(record)
        done = sfn.Succeed(self, "Done")
        record.next(done)

        def catch(task: sfn_tasks.LambdaInvoke) -> sfn_tasks.LambdaInvoke:
            task.add_catch(cleanup, result_path="$.error")
            return task

        poll_judge = catch(step("poll_judge"))
        wait_judge = sfn.Wait(
            self, "WaitForJudge", time=sfn.WaitTime.duration(Duration.seconds(60))
        )
        judge = catch(step("judge"))
        judge.next(wait_judge)
        wait_judge.next(poll_judge)
        poll_judge.next(
            sfn.Choice(self, "Judged?")
            .when(sfn.Condition.string_equals("$.status", "judging"), wait_judge)
            .otherwise(cleanup)
        )
        poll_run = catch(step("poll_run"))
        wait_run = sfn.Wait(self, "WaitForRun", time=sfn.WaitTime.duration(Duration.minutes(2)))
        wait_run.next(poll_run)
        poll_run.next(
            sfn.Choice(self, "Ran?")
            .when(sfn.Condition.string_equals("$.status", "running"), wait_run)
            .when(sfn.Condition.string_equals("$.status", "ran"), judge)
            .otherwise(cleanup)
        )
        start = catch(step("start"))
        start.next(
            sfn.Choice(self, "Started?")
            .when(sfn.Condition.string_equals("$.status", "skipped"), record)
            .otherwise(wait_run)
        )
        state_machine = sfn.StateMachine(
            self,
            "ScheduledRun",
            state_machine_name=sm_name,
            definition_body=sfn.DefinitionBody.from_chainable(start),
            timeout=Duration.hours(10),  # runtime lifetime (8 h) + judging + cleanup
            logs=sfn.LogOptions(
                destination=logs.LogGroup(
                    self,
                    "ScheduledRunLogs",
                    retention=logs.RetentionDays.ONE_MONTH,
                    removal_policy=RemovalPolicy.DESTROY,
                ),
                level=sfn.LogLevel.ERROR,
            ),
        )
        schedule_group = scheduler.CfnScheduleGroup(
            self, "ScheduleGroup", name=names["schedule_group"]
        )
        scheduler_role = iam.Role(
            self,
            "SchedulerRole",
            description="Lets EventBridge Scheduler start scheduled runs, nothing else",
            assumed_by=iam.ServicePrincipal(
                "scheduler.amazonaws.com",
                conditions={"StringEquals": {"aws:SourceAccount": self.account}},
            ),
        )
        state_machine.grant_start_execution(scheduler_role)

        if version:  # which code this platform runs (#59)
            CfnOutput(self, "PlatformVersion", value=version)
        CfnOutput(self, "BucketName", value=bucket.bucket_name)
        CfnOutput(self, "CustomerRuntimeArn", value=customer_rt.agent_runtime_arn)
        CfnOutput(self, "JudgeRuntimeArn", value=judge_rt.agent_runtime_arn)
        CfnOutput(self, "CodeInterpreterId", value=sandbox.code_interpreter_id)
        CfnOutput(self, "BrowserId", value=browser.browser_id)
        CfnOutput(self, "CustomerRoleArn", value=customer_role.role_arn)
        CfnOutput(self, "SigninFunctionName", value=signin_fn.function_name)
        CfnOutput(self, "JanitorFunctionName", value=janitor_fn.function_name)
        CfnOutput(self, "ScheduledRunStateMachineArn", value=state_machine.state_machine_arn)
        CfnOutput(self, "ScheduleGroupName", value=schedule_group.ref)
        CfnOutput(self, "SchedulerRoleArn", value=scheduler_role.role_arn)
        # Principals a test-account stack must trust (infra/test_account).
        CfnOutput(self, "CustomerRuntimeRoleArn", value=customer_rt.role.role_arn)
        CfnOutput(self, "JanitorRoleArn", value=janitor_fn.role.role_arn)
