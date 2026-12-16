"""Command-line entry point. Local runs start here (no AgentCore required)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from customer_agent_lab import config


def _validate(roots: list[Path]) -> list[str]:
    """Check every lab.yaml under the given directories, and fully check each directory
    whose merged settings make a complete test. Returns error messages."""
    import tempfile

    from customer_agent_lab import lab

    problems: list[str] = []
    for root in roots:
        dirs = lab.find_dirs(root)
        if not dirs:
            problems.append(f"{root}: not a directory")
            continue
        for d in dirs:
            try:
                found = lab.load(d)
                if not found.files:
                    raise lab.LabError(f"no {lab.FILE_NAME} here or in parent directories")
                if found.is_test:
                    with tempfile.TemporaryDirectory() as tmp:
                        bundle = Path(tmp) / "inputs"
                        lab.bundle(found, bundle)
                        lab.check_bundle(bundle, lab.read_bundle(bundle))
                    print(f"ok      {d} (test {found.name})")
                elif (d / lab.FILE_NAME).is_file():
                    print(f"ok      {d / lab.FILE_NAME} (shared settings)")
                else:
                    raise lab.LabError(f"not a test; missing: {found.missing()}")
            except (OSError, config.ValidationError, ValueError) as e:
                problems.append(str(e) if isinstance(e, config.ValidationError) else f"{d}: {e}")
                print(f"FAILED  {d}", file=sys.stderr)
    return problems


# CLI defaults from lab.yaml (ADR 0013): (section, key) per option attribute.
_RUN_DEFAULTS = {
    "target_profile": ("run", "target_profile"),
    "platform_profile": ("run", "platform_profile"),
    "bedrock_region": ("run", "bedrock_region"),
    "model": ("run", "model"),
}
_DEFAULTS: dict[str, dict[str, tuple[str, str]]] = {
    "run": _RUN_DEFAULTS,
    "fixtures": {"target_profile": ("run", "target_profile")},
    "cleanup": {"target_profile": ("run", "target_profile")},
    "judge": {k: _RUN_DEFAULTS[k] for k in ("platform_profile", "bedrock_region")},
    "aggregate": {k: _RUN_DEFAULTS[k] for k in ("platform_profile", "bedrock_region")},
    "cloud": {
        "profile": ("cloud", "profile"),
        "region": ("cloud", "region"),
        "stack": ("cloud", "stack"),
        "model": ("cloud", "model"),
    },
}
DEFAULT_STACK = "CustomerAgentLabPlatform"


def _settings_dir(args: argparse.Namespace) -> Path:
    """Where to look for lab.yaml defaults: the command's directory, else the cwd."""
    for attr in ("test_dir", "lab_dir"):
        if isinstance(getattr(args, attr, None), Path):
            return getattr(args, attr)
    return Path.cwd()


def _apply_defaults(args: argparse.Namespace) -> None:
    """Fill options the user did not give from the merged lab.yaml (run:, cloud:,
    runs_dir). Command-line options win."""
    from customer_agent_lab import lab

    d = _settings_dir(args)
    settings = lab.load(d).settings if d.is_dir() else {}
    for attr, (section, key) in _DEFAULTS.get(args.command, {}).items():
        if getattr(args, attr, None) is None and key in (settings.get(section) or {}):
            setattr(args, attr, settings[section][key])
    if hasattr(args, "runs_dir") and args.runs_dir is None:
        args.runs_dir = Path(settings["runs_dir"]) if "runs_dir" in settings else Path("runs")
    if args.command == "cloud" and args.stack is None:
        args.stack = DEFAULT_STACK
    if getattr(args, "schedule_command", None) == "create":
        scheduled = (settings.get("cloud") or {}).get("schedule") or {}
        for key in ("expression", "days", "timezone"):
            if getattr(args, key, None) is None and key in scheduled:
                setattr(args, key, scheduled[key])


def _target_settings(directory: Path) -> dict:
    """Merged settings with at least target and tags (fixtures, cleanup)."""
    from customer_agent_lab import lab

    settings = lab.load(directory).settings
    if "target" not in settings:
        raise lab.LabError(f"no target settings for {directory} (lab.yaml)")
    return settings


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
        path, kind = scaffold.new_lab(args.dir, shared=args.shared, local=args.local_schema)
    except (scaffold.ScaffoldError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    what = {
        "test": "a complete test",
        "charter": "the charter of a test (the rest comes from parent lab.yaml files)",
        "shared": "settings shared by the tests below it",
    }[kind]
    print(f"wrote {path}: {what}")
    if kind == "shared":
        print(f"next: customer-agent-lab new {args.dir}/<test-name>")
    else:
        print(f"next: customer-agent-lab validate {args.dir}")
    return 0


def _migrate(args: argparse.Namespace) -> int:
    from customer_agent_lab import migrate, scaffold

    try:
        written = migrate.migrate(
            args.product_dir, scaffold.schema_ref("lab", args.local_schema), args.dry_run
        )
    except migrate.MigrateError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    for path in written:
        print(f"{'would write' if args.dry_run else 'wrote'} {path}")
    if not args.dry_run:
        print(
            f"next: customer-agent-lab validate {args.product_dir}; then remove product.yaml "
            "and charters/ (comments were not carried over)"
        )
    return 0


def _show(args: argparse.Namespace) -> int:
    from customer_agent_lab import lab

    try:
        print(lab.show(lab.load(args.dir)), end="")
    except (config.ValidationError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


def _print_merged(test_dir: Path) -> None:
    from customer_agent_lab import lab

    for f in lab.chain(test_dir):
        print(f"settings: {f}", file=sys.stderr)


def _run(args: argparse.Namespace) -> int:
    from customer_agent_lab.runner import RunError, RunOptions, run_test
    from customer_agent_lab.tools.journal import ConsoleApproval, DenyAll

    if not args.target_profile:
        print("error: give --target-profile, or run.target_profile in lab.yaml", file=sys.stderr)
        return 1
    opts = RunOptions(
        test_dir=args.test_dir,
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
        _print_merged(args.test_dir)
        run_dirs = run_test(opts)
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
    from customer_agent_lab.runner import (
        RunError,
        apply_target,
        local_customer,
        target_role_arn,
    )

    try:
        product = _target_settings(args.test_dir)
    except (config.ValidationError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    prefix = product["target"].get("resource_name_prefix")
    if not prefix:
        print("error: no target.resource_name_prefix in lab.yaml", file=sys.stderr)
        return 1
    region = product["target"]["regions"][0]
    dep = os.environ.get("CAL_DEPLOYMENT") or None  # same scope as that deployment's Janitor
    try:
        customer = apply_target(
            local_customer(args.target_profile, target_role_arn(product), region),
            product,
            Path(args.test_dir),
        )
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
    """Create a test's fixtures without a run, e.g. to look at a finding by hand. They are
    tagged with a fresh run id; remove them with `cleanup <dir> --run-id <id>`."""
    import json

    from customer_agent_lab import fixtures
    from customer_agent_lab.evidence import new_run_id, utcnow
    from customer_agent_lab.runner import (
        RunError,
        apply_target,
        local_customer,
        target_role_arn,
    )

    try:
        product = _target_settings(args.test_dir)
    except (config.ValidationError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if "tags" not in product:
        print("error: no tags in lab.yaml", file=sys.stderr)
        return 1
    names = args.fixture or list(product.get("fixtures") or {})
    if not names:
        print("error: no fixtures defined in lab.yaml", file=sys.stderr)
        return 1
    region = product["target"]["regions"][0]
    run_id = new_run_id()
    print(f"run id: {run_id} (clean up with: cleanup {args.test_dir} --run-id {run_id})")
    try:
        customer = apply_target(
            local_customer(args.target_profile, target_role_arn(product), region),
            product,
            Path(args.test_dir),
        )
        env = fixtures.prepare(
            customer.session(),
            product,
            {"fixtures": names},
            args.test_dir,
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

    from customer_agent_lab.agents.judge.judge import JudgeError
    from customer_agent_lab.models import bedrock_model
    from customer_agent_lab.runner import judge_and_report

    session = boto3.Session(profile_name=args.platform_profile, region_name=args.bedrock_region)
    status = 0
    for run_dir in args.run_dirs:
        try:
            manifest = config.load("manifest", run_dir / "manifest.json")
            model_id = args.model or manifest["conditions"]["models"].get("judge")
            if not model_id:
                raise JudgeError("no judge model recorded; pass --model")
            path = judge_and_report(
                run_dir, bedrock_model(model_id, boto_session=session), model_id
            )
            print(f"report: {path}")
        except (JudgeError, config.ValidationError, OSError) as e:
            print(f"error: {run_dir}: {e}", file=sys.stderr)
            status = 1
    return status


def _aggregate(args: argparse.Namespace) -> int:
    from datetime import UTC, datetime

    from customer_agent_lab import aggregate

    try:
        runs = aggregate.load_runs(args.run_dirs)
        baseline = config.load("aggregate", args.baseline) if args.baseline else None
        if args.no_model:
            grouper, grouping = aggregate.group_by_title, {"method": "title"}
        else:
            import boto3

            from customer_agent_lab.models import bedrock_model

            first = config.load("manifest", args.run_dirs[0] / "manifest.json")
            model_id = args.model or first["conditions"]["models"].get("judge")
            if not model_id:
                raise aggregate.AggregateError("no judge model recorded; pass --model")
            session = boto3.Session(
                profile_name=args.platform_profile, region_name=args.bedrock_region
            )
            grouper = aggregate.model_grouper(bedrock_model(model_id, boto_session=session))
            grouping = {"method": "model", "model": model_id}
        agg = aggregate.aggregate(runs, grouper, grouping, baseline)
        out = args.out or (
            args.runs_dir / "aggregates" / f"{runs.test['name']}-{datetime.now(UTC):%Y%m%dT%H%M%SZ}"
        )
        print(f"aggregate: {aggregate.write(agg, out)}")
    except (aggregate.AggregateError, config.ValidationError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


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
        if args.cloud_command == "run":
            from customer_agent_lab import fixtures
            from customer_agent_lab.runner import RunError, prepare

            _print_merged(args.test_dir)
            try:
                prepared = prepare(args.test_dir)
            except RunError as e:
                raise ValueError(str(e)) from e
            try:
                product, charter = prepared.product, prepared.charter
                # The agent's budget starts after the fixtures are ready.
                timeout = args.timeout_minutes or (
                    product["budget"]["max_minutes_per_run"]
                    + fixtures.setup_minutes(product, charter, prepared.bundle_dir)
                    + 15
                )
                run_dir = client.cloud_run(
                    session,
                    platform,
                    prepared.bundle_dir,
                    args.model,
                    timeout,
                    args.runs_dir,
                    judge=not args.no_judge,
                    log=lambda m: print(m, file=sys.stderr),
                    cleanup=not args.no_cleanup,
                    janitor_target=client.janitor_target(product),
                    mask_accounts=product.get("evidence", {}).get("mask_account_ids", True),
                    approval=args.approve,
                )
            finally:
                prepared.close()
            print(f"run downloaded: {run_dir}")
            if (run_dir / "report.md").exists():
                print(f"report:         {run_dir}/report.md")
        elif args.cloud_command in ("cleanup", "sweep"):
            event: dict = {"dry_run": args.dry_run}
            if args.lab_dir:
                event.update(client.janitor_target(_target_settings(args.lab_dir)))
            if args.cloud_command == "sweep":
                event.update(sweep=True, ttl_hours=args.ttl_hours)
            else:
                event["run_id"] = args.run_id
            print(client.summarize_janitor(client.invoke_janitor(session, platform, event)))
        elif args.cloud_command == "schedule":
            _cloud_schedule(args, session, platform)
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


def _cloud_schedule(args: argparse.Namespace, session: Any, platform: Any) -> None:
    from customer_agent_lab.cloud import schedules

    if args.schedule_command == "create":
        from customer_agent_lab import fixtures, lab
        from customer_agent_lab.cloud import client
        from customer_agent_lab.runner import RunError, prepare

        if not args.expression:
            raise ValueError("--expression is required (or cloud.schedule.expression in lab.yaml)")
        _print_merged(args.test_dir)
        try:
            prepared = prepare(args.test_dir)
        except RunError as e:
            raise ValueError(str(e)) from e
        try:
            product, charter = prepared.product, prepared.charter
            name = args.name or schedules.default_name(prepared.settings["name"])
            meta = {
                "test": {
                    "name": prepared.settings["name"],
                    "product": product["id"],
                    "sha256": lab.bundle_sha256(prepared.bundle_dir),
                },
                "model": args.model,
                "approval": args.approve,
                "janitor_target": client.janitor_target(product),
                "timeout_minutes": product["budget"]["max_minutes_per_run"]
                + fixtures.setup_minutes(product, charter, prepared.bundle_dir)
                + 15,
            }
            out = schedules.create(
                session,
                platform,
                name,
                prepared.bundle_dir,
                args.expression,
                meta=meta,
                days=args.days or schedules.DEFAULT_DAYS,
                timezone=args.timezone,
                replace=args.replace,
            )
        finally:
            prepared.close()
        print(f"schedule {out['name']}: {args.expression}, until {out['end_date']}")
    elif args.schedule_command == "list":
        for s in schedules.list_schedules(session, platform):
            print(f"{s['Name']}\t{s.get('State', '')}")
    elif args.schedule_command == "show":
        info = schedules.show(session, platform, args.name)
        print(json.dumps(info, indent=2, default=str))
    elif args.schedule_command == "delete":
        schedules.delete(session, platform, args.name)
        print(f"deleted schedule {args.name} (its inputs and run records stay in S3)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="customer-agent-lab")
    sub = parser.add_subparsers(dest="command", required=True)
    p_validate = sub.add_parser(
        "validate", help="check lab.yaml files and every complete test under the directories"
    )
    p_validate.add_argument("dirs", nargs="+", type=Path)

    p_show = sub.add_parser(
        "show", help="print the merged settings for a directory and where each key came from"
    )
    p_show.add_argument("dir", type=Path)

    p_run = sub.add_parser("run", help="run a test locally and collect evidence")
    p_run.add_argument(
        "test_dir", type=Path, help="a directory whose lab.yaml settings are complete"
    )
    p_run.add_argument(
        "--target-profile",
        help="AWS profile with customer-equivalent permissions in a dedicated test account "
        "(default: run.target_profile in lab.yaml)",
    )
    p_run.add_argument(
        "--platform-profile",
        help="AWS profile used to call Amazon Bedrock (default: default chain)",
    )
    p_run.add_argument("--bedrock-region", help="region for Amazon Bedrock calls")
    p_run.add_argument("--model", help="Bedrock model or inference profile ID for all agents")
    p_run.add_argument("--repeat", type=int, help="override the test's repeat count")
    p_run.add_argument("--max-turns", type=int, default=150)
    p_run.add_argument("--runs-dir", type=Path, help="default: runs_dir in lab.yaml, else ./runs")
    p_run.add_argument("--headed", action="store_true", help="show the browser window")
    p_run.add_argument("--record-video", action="store_true", help="record browser video")
    p_run.add_argument("--no-approvals", action="store_true", help="deny all approval requests")
    p_run.add_argument("--yes", action="store_true", help="skip the target-account confirmation")
    p_run.add_argument("--no-judge", action="store_true", help="collect evidence only")
    p_run.add_argument("--no-console", action="store_true", help="no console sign-in tool")
    p_run.add_argument("--no-cleanup", action="store_true", help="skip the Janitor after runs")

    p_fix = sub.add_parser(
        "fixtures", help="create a test's fixtures without a run (e.g. to inspect by hand)"
    )
    p_fix.add_argument("test_dir", type=Path)
    p_fix.add_argument("--fixture", action="append", help="fixture name (default: all defined)")
    p_fix.add_argument("--target-profile", help="AWS profile for the test account")
    p_clean = sub.add_parser("cleanup", help="delete resources a run created (Janitor, local)")
    p_clean.add_argument("test_dir", type=Path, help="a directory whose lab.yaml gives target")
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

    p_agg = sub.add_parser(
        "aggregate", help="group the findings of repeated runs of one test (ADR 0015)"
    )
    p_agg.add_argument("run_dirs", nargs="+", type=Path)
    p_agg.add_argument("--baseline", type=Path, help="an earlier aggregate.json to compare with")
    p_agg.add_argument("--out", type=Path, help="output directory (default: runs/aggregates/...)")
    p_agg.add_argument("--model", help="model for grouping (default: the runs' Judge model)")
    p_agg.add_argument(
        "--no-model", action="store_true", help="group by category and title (no model call)"
    )
    p_agg.add_argument("--platform-profile")
    p_agg.add_argument("--bedrock-region")
    p_agg.add_argument("--runs-dir", type=Path)
    p_report = sub.add_parser("report", help="re-render report.md from report.json (no model)")
    p_report.add_argument("run_dirs", nargs="+", type=Path)

    p_cloud = sub.add_parser("cloud", help="run on Amazon Bedrock AgentCore (deployed platform)")
    p_cloud.add_argument("--profile", help="AWS profile for the platform account")
    p_cloud.add_argument("--region", help="platform region")
    p_cloud.add_argument("--stack", help=f"platform stack name (default: {DEFAULT_STACK})")
    p_cloud.add_argument("--runs-dir", type=Path)
    cloud_sub = p_cloud.add_subparsers(dest="cloud_command", required=True)
    p_crun = cloud_sub.add_parser("run", help="run a test in the cloud and download results")
    p_crun.add_argument("test_dir", type=Path)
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
        p.add_argument(
            "--lab",
            dest="lab_dir",
            type=Path,
            help="directory whose lab.yaml target gives the test account and region",
        )
    p_sched = cloud_sub.add_parser("schedule", help="scheduled cloud runs (ADR 0014)")
    sched_sub = p_sched.add_subparsers(dest="schedule_command", required=True)
    p_screate = sched_sub.add_parser(
        "create", help="snapshot a test and run it on a schedule (no redeploy)"
    )
    p_screate.add_argument("test_dir", type=Path)
    p_screate.add_argument(
        "--expression", help="rate(6 hours) or longer, cron(m h ...) with at most 4 hours, at()"
    )
    p_screate.add_argument("--name", help="schedule name (default: the test name)")
    p_screate.add_argument("--days", type=int, help="end the schedule after N days (default 30)")
    p_screate.add_argument("--timezone", help="time zone of a cron() expression, e.g. UTC")
    p_screate.add_argument("--model", help="Bedrock model or inference profile ID")
    p_screate.add_argument(
        "--approve",
        metavar="STATEMENT",
        help="standing approval for require_approval actions, recorded in every run",
    )
    p_screate.add_argument(
        "--replace", action="store_true", help="update an existing schedule and its snapshot"
    )
    sched_sub.add_parser("list", help="list schedules")
    for cmd, text in (("show", "a schedule and its recent runs"), ("delete", "delete a schedule")):
        sched_sub.add_parser(cmd, help=text).add_argument("name")
    p_tail = cloud_sub.add_parser("tail", help="follow a running cloud run's journal")
    p_tail.add_argument("run_id")
    p_tail.add_argument("--once", action="store_true", help="print what is there and exit")
    p_fetch = cloud_sub.add_parser("fetch", help="download a run from S3")
    p_fetch.add_argument("run_id")

    p_new = sub.add_parser(
        "new",
        help="write a commented lab.yaml: a test, its charter only (when parent lab.yaml "
        "files give the rest), or --shared settings",
    )
    p_new.add_argument("dir", type=Path)
    p_new.add_argument(
        "--shared", action="store_true", help="settings for the tests below (no charter)"
    )
    p_mig = sub.add_parser(
        "migrate", help="convert an old product directory (product.yaml, charters/) to lab.yaml"
    )
    p_mig.add_argument("product_dir", type=Path)
    p_mig.add_argument("--dry-run", action="store_true", help="only list the files")
    for p in (p_new, p_mig):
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
    p_schema = sub.add_parser("schema", help="print a JSON Schema (lab, manifest, ...)")
    p_schema.add_argument("kind", choices=config.SCHEMA_KINDS)
    args = parser.parse_args(argv)
    if args.command in ("run", "fixtures", "cleanup", "judge", "aggregate", "cloud"):
        try:
            _apply_defaults(args)
        except (config.ValidationError, ValueError) as e:
            print(f"error: {e}", file=sys.stderr)
            return 1

    if args.command == "validate":
        problems = _validate(args.dirs)
        for msg in problems:
            print(msg, file=sys.stderr)
        return 1 if problems else 0
    if args.command == "run":
        return _run(args)
    if args.command == "judge":
        return _judge(args)
    if args.command == "report":
        return _report(args)
    if args.command == "aggregate":
        return _aggregate(args)
    if args.command == "fixtures":
        return _fixtures(args)
    if args.command == "cleanup":
        return _cleanup(args)
    if args.command == "cloud":
        return _cloud(args)
    if args.command == "new":
        return _new(args)
    if args.command == "migrate":
        return _migrate(args)
    if args.command == "show":
        return _show(args)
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
