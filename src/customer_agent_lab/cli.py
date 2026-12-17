"""Command-line entry point. Local runs start here (no AgentCore required)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from customer_agent_lab import config


def _validate(roots: list[Path], quiet: bool = False) -> list[dict[str, Any]]:
    """Check every lab.yaml under the given directories, and fully check each directory
    whose merged settings make a complete test. Returns one result per directory."""
    import tempfile

    from customer_agent_lab import lab

    results: list[dict[str, Any]] = []
    for root in roots:
        dirs = lab.find_dirs(root)
        if not dirs:
            results.append({"dir": str(root), "ok": False, "error": f"{root}: not a directory"})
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
                    results.append({"dir": str(d), "ok": True, "kind": "test", "name": found.name})
                    if not quiet:
                        print(f"ok      {d} (test {found.name})")
                elif (d / lab.FILE_NAME).is_file():
                    results.append({"dir": str(d), "ok": True, "kind": "shared"})
                    if not quiet:
                        print(f"ok      {d / lab.FILE_NAME} (shared settings)")
                else:
                    raise lab.LabError(f"not a test; missing: {found.missing()}")
            except (OSError, config.ValidationError, ValueError) as e:
                msg = str(e) if isinstance(e, config.ValidationError) else f"{d}: {e}"
                results.append({"dir": str(d), "ok": False, "error": msg})
                print(f"FAILED  {d}", file=sys.stderr)
    return results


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


def _confirm_target(assume_yes: bool, account: str | None = None):
    def confirm(identity) -> bool:
        print(
            f"Target account: {identity.account}\nIdentity:       {identity.arn}\n"
            "The Customer Agent will create and delete real resources here. "
            "This must be a dedicated test account.",
            file=sys.stderr,
        )
        if account is not None:  # ADR 0018: the user confirmed this account by its ID
            if account.strip() == identity.account:
                return True
            print(
                f"Refusing to run: the target is account {identity.account}, "
                f"not {account} (--confirm-account).",
                file=sys.stderr,
            )
            return False
        if assume_yes:
            return True
        if not sys.stdin.isatty():
            print(
                "Refusing to run without a terminal. Check the target with --check, then "
                "pass --confirm-account <account-id> once the user has confirmed it.",
                file=sys.stderr,
            )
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
    from customer_agent_lab import skill

    try:
        if args.check is not None:
            problem = skill.check(args.check)
            print(problem or f"up to date: {args.check / skill.NAME} ({skill.fingerprint()})")
            return 1 if problem else 0
        if args.install is None:
            print(skill.text() + skill.reference_listing(), end="")
            return 0
        target = skill.install(args.install, force=args.force)
    except skill.SkillError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"installed {target} (SKILL.md, references/, {skill.VERSION_FILE})")
    return 0


def _warn_stale_skills() -> None:
    from customer_agent_lab import skill

    try:
        for problem in skill.stale_copies():
            print(f"warning: {problem}", file=sys.stderr)
    except (skill.SkillError, OSError):
        pass  # a warning only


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
        if args.as_ == "customer-agent":
            from customer_agent_lab import preview

            view = preview.customer_view(args.dir)
            print(json.dumps(view, indent=2) if args.json else preview.render(view), end="")
            return 0
        found = lab.load(args.dir)
        if args.json:
            info = {
                "dir": str(found.dir),
                "files": [str(f) for f in found.files],
                "complete": found.is_test,
                "name": found.name if found.is_test else None,
                "missing": found.missing(),
                "settings": found.settings,
                "origins": {k: [str(f) for f in v] for k, v in found.origins.items()},
            }
            print(json.dumps(info, indent=2, default=str))
        else:
            print(lab.show(found), end="")
    except (config.ValidationError, ValueError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


def _runs(args: argparse.Namespace) -> int:
    from customer_agent_lab import runlist

    runs = runlist.list_runs(args.runs_dir)
    if args.json:
        print(json.dumps(runs, indent=2))
    elif not runs:
        print(f"no runs in {args.runs_dir}")
    else:
        for r in runs:
            print(runlist.line(r))
    return 0


def _print_merged(test_dir: Path) -> None:
    from customer_agent_lab import lab

    for f in lab.chain(test_dir):
        print(f"settings: {f}", file=sys.stderr)


def _plan(product: dict[str, Any], charter: dict[str, Any], bundle: Path, args) -> dict:
    """What a run will do and what it may cost, for the user to confirm (ADR 0018)."""
    from customer_agent_lab import fixtures
    from customer_agent_lab.runner import resolve_models

    budget = product["budget"]
    repeat = getattr(args, "repeat", None) or charter.get("repeat", 1)
    setup = fixtures.setup_minutes(product, charter, bundle)
    return {
        "test": charter["id"],
        "purpose": charter.get("purpose"),
        "region": product["target"]["regions"][0],
        "models": resolve_models(product, args.model),
        "repeat": repeat,
        "per_run": {
            "max_minutes": budget["max_minutes_per_run"],
            "max_usd_for_resources": budget["max_usd_per_run"],
            "fixture_setup_minutes_at_most": setup,
        },
        "at_most_minutes_total": repeat * (budget["max_minutes_per_run"] + setup),
        "fixtures": charter.get("fixtures", []),
        "faults": [f["name"] for f in charter.get("faults", [])],
        "require_approval": (charter.get("constraints") or {}).get("require_approval", []),
        "note": "max_usd is the agent's instruction, not enforced; model usage is extra",
    }


def _run_check(args: argparse.Namespace) -> int:
    """Print the target identity and the run plan without running (ADR 0018)."""
    from customer_agent_lab.runner import (
        RunError,
        apply_target,
        local_customer,
        prepare,
        target_role_arn,
    )

    try:
        prepared = prepare(args.test_dir)
    except (RunError, config.ValidationError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    try:
        product, charter = prepared.product, prepared.charter
        try:
            plan = _plan(product, charter, prepared.bundle_dir, args)
            role_arn = target_role_arn(product)
        except (RunError, ValueError) as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
        region = product["target"]["regions"][0]
        try:
            customer = apply_target(
                local_customer(args.target_profile, role_arn, region),
                product,
                prepared.bundle_dir,
            )
            assert customer.session is not None
            ident = customer.session().client("sts").get_caller_identity()
        except Exception as e:  # credentials, role assumption, STS
            print(f"error: could not check the target identity: {e}", file=sys.stderr)
            return 1
    finally:
        prepared.close()
    info = {"target": {"account": ident["Account"], "arn": ident["Arn"]}, "plan": plan}
    if args.json:
        print(json.dumps(info, indent=2))
    else:
        import yaml

        print(yaml.safe_dump(info, sort_keys=False, allow_unicode=True), end="")
        print(
            f"\nTo run: confirm with the user that {ident['Account']} is a dedicated test "
            f"account, then add --confirm-account {ident['Account']}."
        )
    return 0


def _run(args: argparse.Namespace) -> int:
    from customer_agent_lab.runner import RunError, RunOptions, run_test
    from customer_agent_lab.tools.journal import ConsoleApproval, DenyAll, StandingApproval

    if not args.target_profile:
        print("error: give --target-profile, or run.target_profile in lab.yaml", file=sys.stderr)
        return 1
    if args.check:
        return _run_check(args)
    if args.approve is not None and not args.approve.strip():
        print("error: --approve needs a statement", file=sys.stderr)
        return 1
    if args.no_approvals:
        approvals: Any = DenyAll()
    elif args.approve:
        approvals = StandingApproval(args.approve)
    else:
        approvals = ConsoleApproval()
        if not sys.stdin.isatty():
            print(
                "note: no terminal, so approval requests will be denied "
                '(give approvals in advance with --approve "<statement>")',
                file=sys.stderr,
            )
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
        approvals=approvals,
        confirm_target=_confirm_target(args.yes, args.confirm_account),
        judge=not args.no_judge,
        on_judge_error=lambda d, e: print(f"judge failed for {d}: {e}", file=sys.stderr),
        console_signin=not args.no_console,
        cleanup=not args.no_cleanup,
    )
    try:
        _print_merged(args.test_dir)
        if args.json:  # keep stdout for the JSON result; the agent's stream goes to stderr
            import contextlib

            with contextlib.redirect_stdout(sys.stderr):
                run_dirs = run_test(opts)
        else:
            run_dirs = run_test(opts)
    except (RunError, config.ValidationError, OSError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if args.json:
        from customer_agent_lab import runlist

        print(json.dumps([runlist.summarize(d) for d in run_dirs], indent=2))
        return 0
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

    from customer_agent_lab.agents.judge import judge
    from customer_agent_lab.agents.judge.judge import JudgeError
    from customer_agent_lab.models import bedrock_model
    from customer_agent_lab.runner import judge_and_report

    if args.inputs_from and (args.rubric or args.references):
        print("error: --inputs-from does not go with --rubric or --references", file=sys.stderr)
        return 2
    inputs = None  # the run's own inputs/
    if args.inputs_from:

        def inputs(run_dir, charter, manifest):
            return judge.test_inputs(charter, manifest, args.inputs_from)
    elif args.rubric or args.references:

        def inputs(run_dir, charter, manifest):
            return judge.file_inputs(run_dir, charter, args.rubric, args.references)

    session = boto3.Session(profile_name=args.platform_profile, region_name=args.bedrock_region)
    status = 0
    for run_dir in args.run_dirs:
        try:
            manifest = config.load("manifest", run_dir / "manifest.json")
            model_id = args.model or manifest["conditions"]["models"].get("judge")
            if not model_id:
                raise JudgeError("no judge model recorded; pass --model")
            path = judge_and_report(
                run_dir, bedrock_model(model_id, boto_session=session), model_id, inputs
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
        try:
            print(f"report: {write_report(run_dir)}")
        except (config.ValidationError, OSError) as e:
            print(f"error: {run_dir}: {e}", file=sys.stderr)
            status = 1
    return status


def _review(args: argparse.Namespace) -> int:
    from customer_agent_lab import review
    from customer_agent_lab.report import write_report

    try:
        review.record(
            args.run_dir,
            args.finding,
            reviewer=args.reviewer or review.default_reviewer(),
            severity=args.severity,
            dismiss=args.dismiss,
            confirm=args.confirm,
            note=args.note,
        )
        print(f"review: {args.run_dir / review.FILE_NAME}")
        print(f"report: {write_report(args.run_dir)}")
    except (review.ReviewError, config.ValidationError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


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
                if args.check:
                    ident = session.client("sts").get_caller_identity()
                    info = {
                        "platform": {"account": ident["Account"], "stack": args.stack},
                        "plan": _plan(product, charter, prepared.bundle_dir, args),
                        "timeout_minutes": timeout,
                    }
                    print(json.dumps(info, indent=2))
                    return 0
                log = lambda m: print(m, file=sys.stderr)  # noqa: E731
                run_id = client.start_run(
                    session,
                    platform,
                    prepared.bundle_dir,
                    args.model,
                    timeout,
                    judge=not args.no_judge,
                    cleanup=not args.no_cleanup,
                    janitor_target=client.janitor_target(product),
                    mask_accounts=product.get("evidence", {}).get("mask_account_ids", True),
                    approval=args.approve,
                    log=log,
                )
            finally:
                prepared.close()
            if args.detach:
                if args.json:
                    print(json.dumps({"run_id": run_id, "state": "running"}))
                else:
                    print(f"run id: {run_id}")
                    print(f"follow: customer-agent-lab cloud status {run_id}")
                    print(f"finish: customer-agent-lab cloud finish {run_id}")
                return 0
            run_dir = client.finish_run(session, platform, run_id, args.runs_dir, log=log)
            _print_cloud_result(run_dir, args.json)
        elif args.cloud_command == "finish":
            run_dir = client.finish_run(
                session,
                platform,
                args.run_id,
                args.runs_dir,
                log=lambda m: print(m, file=sys.stderr),
                timeout_minutes=args.timeout_minutes,
                judge=False if args.no_judge else None,
                cleanup=False if args.no_cleanup else None,
            )
            _print_cloud_result(run_dir, args.json)
        elif args.cloud_command == "status":
            info = client.run_status(session, platform, args.run_id, args.runs_dir)
            if args.json:
                print(json.dumps(info, indent=2))
            else:
                for key, value in info.items():
                    print(f"{key + ':':<12} {value}")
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


def _print_cloud_result(run_dir: Path, as_json: bool) -> None:
    if as_json:
        from customer_agent_lab import runlist

        print(json.dumps(runlist.summarize(run_dir), indent=2))
        return
    print(f"run downloaded: {run_dir}")
    if (run_dir / "report.md").exists():
        print(f"report:         {run_dir}/report.md")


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
    p_validate.add_argument("--json", action="store_true", help="print the results as JSON")

    p_show = sub.add_parser(
        "show", help="print the merged settings for a directory and where each key came from"
    )
    p_show.add_argument("dir", type=Path)
    p_show.add_argument(
        "--as",
        dest="as_",
        choices=["customer-agent"],
        help="only what the Customer Agent will see (review it for insider knowledge)",
    )
    p_show.add_argument("--json", action="store_true", help="print as JSON")
    p_runs = sub.add_parser("runs", help="list local runs with their outcome and findings")
    p_runs.add_argument("--runs-dir", type=Path, help="default: runs_dir in lab.yaml, else ./runs")
    p_runs.add_argument("--json", action="store_true", help="print as JSON")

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
    p_run.add_argument(
        "--check",
        action="store_true",
        help="print the target identity and the run plan, and exit without running",
    )
    p_run.add_argument(
        "--confirm-account",
        metavar="ACCOUNT_ID",
        help="run only if the target identity is in this account (no terminal needed)",
    )
    p_run.add_argument(
        "--approve",
        metavar="STATEMENT",
        help="approve the charter's require_approval actions in advance; every request is "
        "approved and recorded with this statement",
    )
    p_run.add_argument(
        "--json", action="store_true", help="print the result as JSON (progress on stderr)"
    )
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
    p_judge.add_argument(
        "--rubric", type=Path, help="judge with this rubric instead of the run's (ADR 0020)"
    )
    p_judge.add_argument(
        "--references",
        nargs="+",
        type=Path,
        metavar="FILE",
        help="judge with these reference files instead of the run's",
    )
    p_judge.add_argument(
        "--inputs-from",
        type=Path,
        metavar="TEST_DIR",
        help="judge with the current rubric and references of this test's lab.yaml",
    )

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
    p_review = sub.add_parser(
        "review", help="record a human decision on a finding in review.yaml (ADR 0020)"
    )
    p_review.add_argument("run_dir", type=Path)
    p_review.add_argument("finding", help="finding ID in report.json, e.g. F-001")
    p_review.add_argument("--severity", choices=["critical", "high", "medium", "low", "info"])
    p_review.add_argument("--dismiss", metavar="REASON", help="not a problem, and why")
    p_review.add_argument("--confirm", action="store_true", help="a person confirmed it")
    p_review.add_argument("--note", help="a note shown with the finding")
    p_review.add_argument("--reviewer", help="default: $CAL_REVIEWER, else the login name")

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
    p_crun.add_argument(
        "--detach", action="store_true", help="start the run and exit (then: status, finish)"
    )
    p_crun.add_argument(
        "--check", action="store_true", help="print the platform account and the plan; no run"
    )
    p_crun.add_argument("--json", action="store_true", help="print the result as JSON")
    p_cstatus = cloud_sub.add_parser("status", help="where a cloud run is (from S3)")
    p_cstatus.add_argument("run_id")
    p_cstatus.add_argument("--json", action="store_true")
    p_cfinish = cloud_sub.add_parser(
        "finish", help="wait for a started run, judge, download, and clean up (repeatable)"
    )
    p_cfinish.add_argument("run_id")
    p_cfinish.add_argument("--timeout-minutes", type=int, help="default: the run's own timeout")
    p_cfinish.add_argument("--no-judge", action="store_true")
    p_cfinish.add_argument("--no-cleanup", action="store_true", help="skip the Janitor")
    p_cfinish.add_argument("--json", action="store_true")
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
    p_skill.add_argument(
        "--check",
        metavar="SKILLS_DIR",
        type=Path,
        help="exit 1 if the copy in SKILLS_DIR differs from this CLI's skill",
    )
    sub.add_parser(
        "install-browser",
        help="install the Chromium build Playwright needs for local runs (once per machine)",
    )
    p_schema = sub.add_parser("schema", help="print a JSON Schema (lab, manifest, ...)")
    p_schema.add_argument("kind", choices=config.SCHEMA_KINDS)
    args = parser.parse_args(argv)
    if args.command in ("run", "fixtures", "cleanup", "judge", "aggregate", "cloud", "runs"):
        try:
            _apply_defaults(args)
        except (config.ValidationError, ValueError) as e:
            print(f"error: {e}", file=sys.stderr)
            return 1

    if args.command == "validate":
        results = _validate(args.dirs, quiet=args.json)
        problems = [r["error"] for r in results if not r["ok"]]
        if args.json:
            print(json.dumps(results, indent=2))
        else:
            for msg in problems:
                print(msg, file=sys.stderr)
        _warn_stale_skills()
        return 1 if problems else 0
    if args.command == "runs":
        return _runs(args)
    if args.command == "run":
        return _run(args)
    if args.command == "judge":
        return _judge(args)
    if args.command == "report":
        return _report(args)
    if args.command == "review":
        return _review(args)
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
