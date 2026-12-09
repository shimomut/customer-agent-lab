"""Command-line entry point. Local runs start here (no AgentCore required)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from customer_agent_lab import config


def _validate_product_dir(product_dir: Path) -> list[str]:
    """Validate product.yaml and every charter in a product directory. Returns error messages."""
    problems: list[str] = []
    targets = [("product", product_dir / "product.yaml")]
    targets += [("charter", p) for p in sorted((product_dir / "charters").glob("*.yaml"))]
    for kind, path in targets:
        try:
            config.load(kind, path)
            print(f"ok      {path}")
        except (OSError, config.ValidationError) as e:
            problems.append(str(e))
            print(f"FAILED  {path}", file=sys.stderr)
    return problems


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


def _run(args: argparse.Namespace) -> int:
    from customer_agent_lab.runner import RunError, RunOptions, run_charter
    from customer_agent_lab.tools.journal import ConsoleApproval, DenyAll

    opts = RunOptions(
        product_dir=args.product_dir,
        charter_id=args.charter,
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
    )
    try:
        run_dirs = run_charter(opts)
    except (RunError, config.ValidationError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    for d in run_dirs:
        print(f"\nrun complete: {d}/manifest.json")
        if (d / "report.md").exists():
            print(f"report:       {d}/report.md")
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
            path = judge_and_report(
                run_dir,
                BedrockModel(model_id=model_id, boto_session=session),
                model_id,
                Path.cwd(),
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="customer-agent-lab")
    sub = parser.add_subparsers(dest="command", required=True)
    p_validate = sub.add_parser("validate", help="validate product directories")
    p_validate.add_argument("product_dirs", nargs="+", type=Path)

    p_run = sub.add_parser("run", help="run a charter locally and collect evidence")
    p_run.add_argument("product_dir", type=Path)
    p_run.add_argument("--charter", required=True, help="charter id (file name without .yaml)")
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

    p_judge = sub.add_parser("judge", help="judge finished runs and write report.json/report.md")
    p_judge.add_argument("run_dirs", nargs="+", type=Path)
    p_judge.add_argument("--model", help="judge model (default: the one recorded in the run)")
    p_judge.add_argument("--platform-profile", help="AWS profile used to call Amazon Bedrock")
    p_judge.add_argument("--bedrock-region", help="region for Amazon Bedrock calls")

    p_report = sub.add_parser("report", help="re-render report.md from report.json (no model)")
    p_report.add_argument("run_dirs", nargs="+", type=Path)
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
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
