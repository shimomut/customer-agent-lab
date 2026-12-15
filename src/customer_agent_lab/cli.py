"""Command-line entry point. Local runs start here (no AgentCore required)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from customer_agent_lab import config


def _validate_product_dir(product_dir: Path) -> list[str]:
    """Validate product.yaml and every charter in a product directory. Returns error messages."""
    problems: list[str] = []
    targets = [("product", product_dir / "product.yaml")]
    targets += [("charter", p) for p in sorted((product_dir / "charters").glob("*.yaml"))]
    product = None
    for kind, path in targets:
        try:
            data = config.load(kind, path)
            if kind == "product":
                from customer_agent_lab import references

                references.check_agent_inputs(data)
                product = data
            elif product is not None:
                _check_charter_refs(product_dir, product, data)
            print(f"ok      {path}")
        except (OSError, config.ValidationError, ValueError) as e:
            problems.append(f"{path}: {e}" if isinstance(e, ValueError) else str(e))
            print(f"FAILED  {path}", file=sys.stderr)
    return problems


def _check_charter_refs(product_dir: Path, product: dict, charter: dict) -> None:
    """Files and fixtures a charter refers to must exist (schemas cannot check this)."""
    from customer_agent_lab import fixtures

    if (name := charter.get("rubric")) and not (product_dir / "rubrics" / f"{name}.md").is_file():
        raise ValueError(f"rubric file rubrics/{name}.md not found")
    from customer_agent_lab import references

    references.resolve(product_dir, product, charter)
    from customer_agent_lab import faults

    faults.check(product_dir, product, charter)
    used = charter.get("fixtures", [])
    defined = product.get("fixtures", {})
    if missing := [n for n in used if n not in defined]:
        raise ValueError(f"fixtures not defined by the product: {missing}")
    deps = fixtures.dependencies(product_dir, {n: defined[n] for n in used})
    for n, d in deps.items():
        if extra := sorted(d - set(used)):
            raise ValueError(f"fixture {n} depends on {extra}, which the charter does not use")


def _confirm_target(assume_yes: bool):
    def confirm(identity) -> bool:
        print(
            f"Target account: {identity.account}\nIdentity:       {identity.arn}\n"
            "The Customer Agent will create and delete real resources here. "
            "This must be a dedicated test account.",
            file=sys.stderr,
        )
        if assume_yes:
            return True
        if not sys.stdin.isatty():
            print("Refusing to run without --yes when stdin is not a terminal.", file=sys.stderr)
            return False
        return input("Continue? [y/N] ").strip().lower() in ("y", "yes")

    return confirm


def _check_charter_file(product_dir: Path, path: Path) -> dict:
    """Validate a charter given by path, including what it refers to in the product."""
    product = config.load_product(product_dir / "product.yaml")
    charter = config.load_charter(path)
    _check_charter_refs(product_dir, product, charter)
    return charter


def _add_charter_args(p: argparse.ArgumentParser) -> None:
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--charter", help="charter id (charters/<id>.yaml in the product directory)")
    group.add_argument(
        "--charter-file",
        type=Path,
        help="run a charter file from anywhere (snapshotted into the run as usual)",
    )


def test_account_template() -> Path:
    """The test-account CloudFormation template: packaged, or infra/ in a source checkout."""
    from importlib import resources

    packaged = resources.files("customer_agent_lab") / "infra" / "test_account.yaml"
    if packaged.is_file():
        return Path(str(packaged))
    return Path(__file__).resolve().parents[2] / "infra" / "test_account" / "template.yaml"


def _skill(args: argparse.Namespace) -> int:
    from importlib import resources

    text = (
        resources.files("customer_agent_lab") / "skills" / "customer-agent-lab" / "SKILL.md"
    ).read_text(encoding="utf-8")
    if args.install is None:
        print(text, end="")
        return 0
    target = args.install / "customer-agent-lab" / "SKILL.md"
    if target.exists() and not args.force:
        print(f"error: {target} exists (use --force to overwrite)", file=sys.stderr)
        return 1
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    print(f"installed {target}")
    return 0


def _new(args: argparse.Namespace) -> int:
    from customer_agent_lab import scaffold

    try:
        if args.new_command == "product":
            written = scaffold.new_product(args.product_dir, args.id, args.name, args.local_schema)
            print(f"wrote {written[0]} and {args.product_dir / 'charters'}/")
            print(f"next: customer-agent-lab new charter {args.product_dir} <charter-id>")
        else:
            path = scaffold.new_charter(args.product_dir, args.charter_id, args.local_schema)
            print(f"wrote {path}")
            print(f"next: customer-agent-lab validate {args.product_dir}")
    except scaffold.ScaffoldError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


def _run(args: argparse.Namespace) -> int:
    from customer_agent_lab.runner import RunError, RunOptions, run_charter
    from customer_agent_lab.tools.journal import ConsoleApproval, DenyAll

    opts = RunOptions(
        product_dir=args.product_dir,
        charter_id=args.charter or "",
        charter_file=args.charter_file,
        runs_root=args.runs_dir,
        target_profile=args.target_profile,
        platform_profile=args.platform_profile,
        bedrock_region=args.bedrock_region,
        model_override=args.model,
        repeat=args.repeat,
        max_turns=args.max_turns,
        headless=not args.headed,
        record_video=args.record_video,
        approvals=DenyAll() if args.no_approvals else ConsoleApproval(),
        confirm_target=_confirm_target(args.yes),
        judge=not args.no_judge,
        on_judge_error=lambda d, e: print(f"judge failed for {d}: {e}", file=sys.stderr),
        console_signin=not args.no_console,
        cleanup=not args.no_cleanup,
    )
    try:
        if args.charter_file:
            _check_charter_file(args.product_dir, args.charter_file)
        run_dirs = run_charter(opts)
    except (RunError, config.ValidationError, OSError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    for d in run_dirs:
        print(f"\nrun complete: {d}/manifest.json")
        if (d / "report.md").exists():
            print(f"report:       {d}/report.md")
        if (d / "janitor.json").exists():
            print(f"cleanup:      {_janitor_summary(d / 'janitor.json')}")
    return 0


def _janitor_summary(path: Path) -> str:
    import json

    from customer_agent_lab.cloud.client import summarize_janitor

    return summarize_janitor(json.loads(path.read_text()))


def _cleanup(args: argparse.Namespace) -> int:
    """Local Janitor: delete what a run created, using the target credentials."""
    import json

    from customer_agent_lab.cloud.client import summarize_janitor
    from customer_agent_lab.lambdas import janitor
    from customer_agent_lab.runner import RunError, local_customer, target_role_arn

    product = config.load_product(args.product_dir / "product.yaml")
    prefix = product["target"].get("resource_name_prefix")
    if not prefix:
        print("error: the product has no target.resource_name_prefix", file=sys.stderr)
        return 1
    region = product["target"]["regions"][0]
    dep = os.environ.get("CAL_DEPLOYMENT") or None  # same scope as that deployment's Janitor
    try:
        customer = local_customer(args.target_profile, target_role_arn(product), region)
        session = customer.session()
        if args.sweep:
            result = janitor.run(
                session, prefix, ttl_hours=args.ttl_hours, dry_run=args.dry_run, deployment=dep
            )
        else:
            result = janitor.run(
                session, prefix, run_id=args.run_id, dry_run=args.dry_run, deployment=dep
            )
    except (ValueError, RunError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, default=str) if args.json else summarize_janitor(result))
    return 0


def _fixtures(args: argparse.Namespace) -> int:
    """Create product fixtures without a run, e.g. to look at a finding by hand. They are
    tagged with a fresh run id; remove them with `cleanup <product_dir> --run-id <id>`."""
    import json

    from customer_agent_lab import fixtures
    from customer_agent_lab.evidence import new_run_id, utcnow
    from customer_agent_lab.runner import RunError, local_customer, target_role_arn

    product = config.load_product(args.product_dir / "product.yaml")
    region = product["target"]["regions"][0]
    run_id = new_run_id()
    print(f"run id: {run_id} (clean up with: cleanup {args.product_dir} --run-id {run_id})")
    try:
        customer = local_customer(args.target_profile, target_role_arn(product), region)
        env = fixtures.prepare(
            customer.session(),
            product,
            {"fixtures": args.fixture},
            args.product_dir,
            run_id,
            region,
            log=lambda m: print(f"{utcnow()} {m}", flush=True),
        )
    except (fixtures.FixtureError, RunError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(json.dumps({"run_id": run_id, "fixtures": env}, indent=2))
    return 0


def _judge(args: argparse.Namespace) -> int:
    import boto3
    from strands.models import BedrockModel

    from customer_agent_lab.agents.judge.judge import JudgeError
    from customer_agent_lab.runner import judge_and_report

    session = boto3.Session(profile_name=args.platform_profile, region_name=args.bedrock_region)
    status = 0
    for run_dir in args.run_dirs:
        try:
            manifest = config.load("manifest", run_dir / "manifest.json")
            model_id = args.model or manifest["conditions"]["models"].get("judge")
            if not model_id:
                raise JudgeError("no judge model recorded; pass --model")
            fallbacks = []
            if args.product:  # only for runs recorded without a charter snapshot
                fallbacks = sorted(
                    (args.product / "charters").glob(f"{manifest['charter']['id']}.yaml")
                )
            path = judge_and_report(
                run_dir,
                BedrockModel(model_id=model_id, boto_session=session),
                model_id,
                fallbacks,
            )
            print(f"report: {path}")
        except (JudgeError, config.ValidationError, OSError) as e:
            print(f"error: {run_dir}: {e}", file=sys.stderr)
            status = 1
    return status


def _report(args: argparse.Namespace) -> int:
    from customer_agent_lab.report import write_report

    status = 0
    for run_dir in args.run_dirs:
        if not (run_dir / "report.json").exists():
            print(f"error: {run_dir} has not been judged yet (run `judge` first)", file=sys.stderr)
            status = 1
            continue
        print(f"report: {write_report(run_dir)}")
    return status


def _cloud(args: argparse.Namespace) -> int:
    import boto3

    from customer_agent_lab.cloud import client

    session = boto3.Session(profile_name=args.profile, region_name=args.region)
    try:
        platform = client.load_platform(session, args.stack)
        if args.cloud_command == "sync-products":
            n = client.sync_products(session, platform, args.product_dirs)
            print(f"uploaded {n} files to s3://{platform.bucket}/products/")
        elif args.cloud_command == "run":
            from customer_agent_lab import fixtures
            from customer_agent_lab.runner import effective_product

            product = config.load_product(args.product_dir / "product.yaml")
            charter_yaml = None
            if args.charter_file:
                charter = _check_charter_file(args.product_dir, args.charter_file)
                charter_yaml = args.charter_file.read_text(encoding="utf-8")
            else:
                charter = config.load_charter(
                    args.product_dir / "charters" / f"{args.charter}.yaml"
                )
            client.sync_products(session, platform, [args.product_dir])
            # The agent's budget starts after the fixtures are ready.
            timeout = args.timeout_minutes or (
                effective_product(product, charter)["budget"]["max_minutes_per_run"]
                + fixtures.setup_minutes(product, charter, args.product_dir)
                + 15
            )
            run_dir = client.cloud_run(
                session,
                platform,
                product["id"],
                charter["id"],
                args.model,
                timeout,
                args.runs_dir,
                judge=not args.no_judge,
                log=lambda m: print(m, file=sys.stderr),
                cleanup=not args.no_cleanup,
                janitor_target=client.janitor_target(product),
                mask_accounts=product.get("evidence", {}).get("mask_account_ids", True),
                approval=args.approve,
                charter_yaml=charter_yaml,
            )
            print(f"run downloaded: {run_dir}")
            if (run_dir / "report.md").exists():
                print(f"report:         {run_dir}/report.md")
        elif args.cloud_command in ("cleanup", "sweep"):
            event: dict = {"dry_run": args.dry_run}
            if args.product:
                event.update(
                    client.janitor_target(config.load_product(args.product / "product.yaml"))
                )
            if args.cloud_command == "sweep":
                event.update(sweep=True, ttl_hours=args.ttl_hours)
            else:
                event["run_id"] = args.run_id
            print(client.summarize_janitor(client.invoke_janitor(session, platform, event)))
        elif args.cloud_command == "tail":
            client.tail_run(session, platform, args.run_id, follow=not args.once)
        elif args.cloud_command == "fetch":
            print(
                "run downloaded: "
                + str(
                    client.fetch_run(
                        session,
                        platform,
                        args.run_id,
                        args.runs_dir,
                        log=lambda m: print(m, file=sys.stderr),
                    )
                )
            )
    except (client.CloudError, config.ValidationError, OSError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="customer-agent-lab")
    sub = parser.add_subparsers(dest="command", required=True)
    p_validate = sub.add_parser("validate", help="validate product directories")
    p_validate.add_argument("product_dirs", nargs="+", type=Path)

    p_run = sub.add_parser("run", help="run a charter locally and collect evidence")
    p_run.add_argument("product_dir", type=Path)
    _add_charter_args(p_run)
    p_run.add_argument(
        "--target-profile",
        required=True,
        help="AWS profile with customer-equivalent permissions in a dedicated test account",
    )
    p_run.add_argument(
        "--platform-profile",
        help="AWS profile used to call Amazon Bedrock (default: default chain)",
    )
    p_run.add_argument("--bedrock-region", help="region for Amazon Bedrock calls")
    p_run.add_argument("--model", help="Bedrock model or inference profile ID for all agents")
    p_run.add_argument("--repeat", type=int, help="override the charter's repeat count")
    p_run.add_argument("--max-turns", type=int, default=150)
    p_run.add_argument("--runs-dir", type=Path, default=Path("runs"))
    p_run.add_argument("--headed", action="store_true", help="show the browser window")
    p_run.add_argument("--record-video", action="store_true", help="record browser video")
    p_run.add_argument("--no-approvals", action="store_true", help="deny all approval requests")
    p_run.add_argument("--yes", action="store_true", help="skip the target-account confirmation")
    p_run.add_argument("--no-judge", action="store_true", help="collect evidence only")
    p_run.add_argument("--no-console", action="store_true", help="no console sign-in tool")
    p_run.add_argument("--no-cleanup", action="store_true", help="skip the Janitor after runs")

    p_fix = sub.add_parser(
        "fixtures", help="create product fixtures without a run (e.g. to inspect by hand)"
    )
    p_fix.add_argument("product_dir", type=Path)
    p_fix.add_argument("--fixture", action="append", required=True, help="fixture name")
    p_fix.add_argument("--target-profile", help="AWS profile for the test account")
    p_clean = sub.add_parser("cleanup", help="delete resources a run created (Janitor, local)")
    p_clean.add_argument("product_dir", type=Path)
    which = p_clean.add_mutually_exclusive_group(required=True)
    which.add_argument("--run-id", help="clean up one run")
    which.add_argument("--sweep", action="store_true", help="TTL sweep of tagged resources")
    p_clean.add_argument("--ttl-hours", type=float, default=24)
    p_clean.add_argument("--target-profile", help="AWS profile for the test account")
    p_clean.add_argument("--dry-run", action="store_true", help="only list what would go")
    p_clean.add_argument("--json", action="store_true", help="print the full result")

    p_judge = sub.add_parser("judge", help="judge finished runs and write report.json/report.md")
    p_judge.add_argument("run_dirs", nargs="+", type=Path)
    p_judge.add_argument("--model", help="judge model (default: the one recorded in the run)")
    p_judge.add_argument("--platform-profile", help="AWS profile used to call Amazon Bedrock")
    p_judge.add_argument("--bedrock-region", help="region for Amazon Bedrock calls")
    p_judge.add_argument(
        "--product",
        type=Path,
        help="product dir to find the charter in, for runs recorded without a charter snapshot",
    )

    p_report = sub.add_parser("report", help="re-render report.md from report.json (no model)")
    p_report.add_argument("run_dirs", nargs="+", type=Path)

    p_cloud = sub.add_parser("cloud", help="run on Amazon Bedrock AgentCore (deployed platform)")
    p_cloud.add_argument("--profile", help="AWS profile for the platform account")
    p_cloud.add_argument("--region", help="platform region")
    p_cloud.add_argument("--stack", default="CustomerAgentLabPlatform", help="platform stack name")
    p_cloud.add_argument("--runs-dir", type=Path, default=Path("runs"))
    cloud_sub = p_cloud.add_subparsers(dest="cloud_command", required=True)
    p_sync = cloud_sub.add_parser("sync-products", help="upload product directories to S3")
    p_sync.add_argument("product_dirs", nargs="+", type=Path)
    p_crun = cloud_sub.add_parser("run", help="run a charter in the cloud and download results")
    p_crun.add_argument("product_dir", type=Path)
    _add_charter_args(p_crun)
    p_crun.add_argument("--model", help="Bedrock model or inference profile ID for all agents")
    p_crun.add_argument("--timeout-minutes", type=int, help="default: run budget + 15")
    p_crun.add_argument("--no-judge", action="store_true")
    p_crun.add_argument("--no-cleanup", action="store_true", help="skip the Janitor")
    p_crun.add_argument(
        "--approve",
        metavar="STATEMENT",
        help="approve the charter's require_approval actions in advance (cloud runs have no "
        "terminal); every request is approved and recorded with this statement",
    )
    p_cclean = cloud_sub.add_parser("cleanup", help="invoke the Janitor for one run")
    p_cclean.add_argument("run_id")
    p_sweep = cloud_sub.add_parser("sweep", help="invoke the Janitor's TTL sweep")
    p_sweep.add_argument("--ttl-hours", type=float, default=24)
    for p in (p_cclean, p_sweep):
        p.add_argument("--dry-run", action="store_true")
        p.add_argument("--product", type=Path, help="product dir: clean its test account/region")
    p_tail = cloud_sub.add_parser("tail", help="follow a running cloud run's journal")
    p_tail.add_argument("run_id")
    p_tail.add_argument("--once", action="store_true", help="print what is there and exit")
    p_fetch = cloud_sub.add_parser("fetch", help="download a run from S3")
    p_fetch.add_argument("run_id")

    p_new = sub.add_parser("new", help="write a commented starting point for a product or charter")
    new_sub = p_new.add_subparsers(dest="new_command", required=True)
    p_np = new_sub.add_parser("product", help="product.yaml and a charters/ folder")
    p_np.add_argument("product_dir", type=Path)
    p_np.add_argument("--id", help="product id (default: the directory name)")
    p_np.add_argument("--name", help="product name (default: from the id)")
    p_nc = new_sub.add_parser("charter", help="charters/<id>.yaml in a product directory")
    p_nc.add_argument("product_dir", type=Path)
    p_nc.add_argument("charter_id")
    for p in (p_np, p_nc):
        p.add_argument(
            "--local-schema",
            action="store_true",
            help="point $schema at the installed schema file instead of the published URL",
        )
    p_ta = sub.add_parser("test-account", help="the CloudFormation stack for a test account")
    ta_sub = p_ta.add_subparsers(dest="test_account_command", required=True)
    p_tat = ta_sub.add_parser(
        "template", help="print (or write) the test-account template (ADR 0007)"
    )
    p_tat.add_argument("--output", type=Path, help="write to this file instead of stdout")
    p_skill = sub.add_parser(
        "skill", help="print the agent skill for writing and running tests, or install it"
    )
    p_skill.add_argument(
        "--install",
        metavar="SKILLS_DIR",
        type=Path,
        help="copy it to SKILLS_DIR/customer-agent-lab/SKILL.md (e.g. .claude/skills)",
    )
    p_skill.add_argument("--force", action="store_true", help="overwrite an existing copy")
    sub.add_parser(
        "install-browser",
        help="install the Chromium build Playwright needs for local runs (once per machine)",
    )
    p_schema = sub.add_parser("schema", help="print a JSON Schema (product, charter, ...)")
    p_schema.add_argument("kind", choices=config.SCHEMA_KINDS)
    args = parser.parse_args(argv)

    if args.command == "validate":
        problems = [msg for d in args.product_dirs for msg in _validate_product_dir(d)]
        for msg in problems:
            print(msg, file=sys.stderr)
        return 1 if problems else 0
    if args.command == "run":
        return _run(args)
    if args.command == "judge":
        return _judge(args)
    if args.command == "report":
        return _report(args)
    if args.command == "fixtures":
        return _fixtures(args)
    if args.command == "cleanup":
        return _cleanup(args)
    if args.command == "cloud":
        return _cloud(args)
    if args.command == "new":
        return _new(args)
    if args.command == "test-account":
        text = test_account_template().read_text(encoding="utf-8")
        if args.output:
            args.output.write_text(text, encoding="utf-8")
            print(f"wrote {args.output}")
        else:
            print(text, end="")
        return 0
    if args.command == "skill":
        return _skill(args)
    if args.command == "install-browser":
        import subprocess

        # The tool's own interpreter, so the browser matches the installed Playwright.
        return subprocess.call([sys.executable, "-m", "playwright", "install", "chromium"])
    if args.command == "schema":
        print(json.dumps(config.load_schema(args.kind), indent=2))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
