# PYTHON_ARGCOMPLETE_OK
"""Command-line entry point. Local runs start here (no AgentCore required).

TAB completion (argcomplete, #46) runs this module on every TAB, up to ``autocomplete()``
in ``main``. Keep module-level imports light; import heavy modules inside the commands.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from customer_agent_lab import config
from customer_agent_lab.demo import cli as demo_cli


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


# CLI defaults from lab.yaml (ADR 0013): (section, key) per option attribute, by backend
# (ADR 0019). Commands without a backend choice have a single entry.
_RUN_DEFAULTS = {
    "target_profile": ("run", "target_profile"),
    "platform_profile": ("run", "platform_profile"),
    "bedrock_region": ("run", "bedrock_region"),
    "model": ("run", "model"),
}
_PLATFORM_DEFAULTS = {
    "profile": ("cloud", "profile"),
    "region": ("cloud", "region"),
    "stack": ("cloud", "stack"),
}
_BEDROCK_DEFAULTS = {k: _RUN_DEFAULTS[k] for k in ("platform_profile", "bedrock_region")}
_DEFAULTS: dict[str, dict[str, dict[str, tuple[str, str]]]] = {
    "run": {
        "local": _RUN_DEFAULTS,
        "agentcore": {**_PLATFORM_DEFAULTS, "model": ("cloud", "model")},
    },
    "cleanup": {
        "local": {"target_profile": ("run", "target_profile")},
        "agentcore": _PLATFORM_DEFAULTS,
    },
    "tail": {"local": {}, "agentcore": _PLATFORM_DEFAULTS},
    "fixtures": {"local": {"target_profile": ("run", "target_profile")}},
    "judge": {"local": _BEDROCK_DEFAULTS},
    "aggregate": {"local": _BEDROCK_DEFAULTS},
    "runs": {"local": {}},
    "status": {"agentcore": _PLATFORM_DEFAULTS},
    "finish": {"agentcore": _PLATFORM_DEFAULTS},
    "fetch": {"agentcore": _PLATFORM_DEFAULTS},
    "schedule": {"agentcore": {**_PLATFORM_DEFAULTS, "model": ("cloud", "model")}},
    "version": {"agentcore": _PLATFORM_DEFAULTS},
}
DEFAULT_STACK = "CustomerAgentLabPlatform"

# Options that only one backend takes (ADR 0019): command -> backend -> {attr: flag}.
# Giving one on the other backend is an error, not silently ignored.
_PLATFORM_FLAGS = {"profile": "--profile", "region": "--region", "stack": "--stack"}
_BACKEND_ONLY: dict[str, dict[str, dict[str, str]]] = {
    "run": {
        "local": {
            "target_profile": "--target-profile",
            "platform_profile": "--platform-profile",
            "bedrock_region": "--bedrock-region",
            "repeat": "--repeat",
            "max_turns": "--max-turns",
            "headed": "--headed",
            "record_video": "--record-video",
            "no_approvals": "--no-approvals",
            "yes": "--yes",
            "no_console": "--no-console",
        },
        "agentcore": {
            **_PLATFORM_FLAGS,
            "timeout_minutes": "--timeout-minutes",
            "detach": "--detach",
        },
    },
    "cleanup": {
        "local": {"target_profile": "--target-profile"},
        "agentcore": _PLATFORM_FLAGS,
    },
    "tail": {"local": {}, "agentcore": _PLATFORM_FLAGS},
}


def _settings_dir(args: argparse.Namespace) -> Path:
    """Where to look for lab.yaml defaults: the command's directory, else the cwd."""
    for attr in ("test_dir",):
        if isinstance(getattr(args, attr, None), Path):
            return getattr(args, attr)
    return Path.cwd()


def _resolve_backend(args: argparse.Namespace, found: Any) -> tuple[str, str]:
    """The backend for run, cleanup, or tail, and where the choice came from (ADR 0019)."""
    from customer_agent_lab import lab

    if args.backend:
        return args.backend, f"--{args.backend}"
    if args.command == "tail":  # a run id names one run: follow it where it is
        if (args.runs_dir / args.run_id / "journal.jsonl").is_file():
            return "local", f"a local run in {args.runs_dir}"
        return "agentcore", f"no local run in {args.runs_dir}"
    if found is not None and "backend" in found.settings:
        files = ", ".join(str(f) for f in found.origins.get("backend", []))
        return found.settings["backend"], f"backend in {files}"
    return lab.DEFAULT_BACKEND, "the default"


def _reject_other_backend(args: argparse.Namespace, source: str) -> None:
    for backend, flags in _BACKEND_ONLY[args.command].items():
        if backend == args.backend:
            continue
        given = [
            flag for attr, flag in flags.items() if getattr(args, attr, None) not in (None, False)
        ]
        if given:
            raise ValueError(
                f"{', '.join(given)} only {'works' if len(given) == 1 else 'work'} on the "
                f"{backend} backend, and this {args.command} uses {args.backend} ({source}); "
                f"pass --{backend} to use it"
            )


def _apply_defaults(args: argparse.Namespace) -> None:
    """Resolve the backend, then fill options the user did not give from the merged
    lab.yaml (run:, cloud:, runs_dir). Command-line options win."""
    from customer_agent_lab import lab

    d = _settings_dir(args)
    found = lab.load(d) if d.is_dir() else None
    settings = found.settings if found is not None else {}
    if hasattr(args, "runs_dir") and args.runs_dir is None:
        args.runs_dir = Path(settings["runs_dir"]) if "runs_dir" in settings else Path("runs")
    table = _DEFAULTS[args.command]
    if args.command in _BACKEND_ONLY:
        args.backend, source = _resolve_backend(args, found)
        _reject_other_backend(args, source)
        defaults = table[args.backend]
    else:
        (defaults,) = table.values()
    for attr, (section, key) in defaults.items():
        if getattr(args, attr, None) is None and key in (settings.get(section) or {}):
            setattr(args, attr, settings[section][key])
    if "stack" in defaults and args.stack is None:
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


def _account_confirmed(confirmed: str, target: str) -> bool:
    """--confirm-account: the account the user confirmed must be the run's target."""
    if confirmed.strip() == target:
        return True
    print(
        f"Refusing to run: the target is account {target}, not {confirmed} (--confirm-account).",
        file=sys.stderr,
    )
    return False


def _confirm_target(assume_yes: bool, account: str | None = None):
    def confirm(identity) -> bool:
        print(
            f"Target account: {identity.account}\nIdentity:       {identity.arn}\n"
            "The Customer Agent will create and delete real resources here. "
            "This must be a dedicated test account.",
            file=sys.stderr,
        )
        if account is not None:  # ADR 0018: the user confirmed this account by its ID
            return _account_confirmed(account, identity.account)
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
                "backend": {  # ADR 0019
                    "value": found.settings.get("backend", lab.DEFAULT_BACKEND),
                    "from": [str(f) for f in found.origins["backend"]]
                    if "backend" in found.origins
                    else "default",
                },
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
    # A run on AgentCore is one run (no repeat).
    repeat = 1 if args.backend == "agentcore" else args.repeat or charter.get("repeat", 1)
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
    _print_check(info, ident["Account"], args.json)
    return 0


def _print_check(info: dict[str, Any], account: str, as_json: bool) -> None:
    if as_json:
        print(json.dumps(info, indent=2))
        return
    import yaml

    print(yaml.safe_dump(info, sort_keys=False, allow_unicode=True), end="")
    print(
        f"\nTo run: confirm with the user that {account} is a dedicated test "
        f"account, then add --confirm-account {account}."
    )


def _run(args: argparse.Namespace) -> int:
    from customer_agent_lab.runner import RunError, RunOptions, run_test
    from customer_agent_lab.tools.journal import ConsoleApproval, DenyAll, StandingApproval

    if args.backend == "agentcore":
        return _run_agentcore(args)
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
        max_turns=args.max_turns or 150,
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
    """Janitor for one run or a TTL sweep: locally with the target credentials, or the
    platform's Janitor Lambda (agentcore backend)."""
    if args.backend == "agentcore":
        return _cleanup_agentcore(args)
    if args.test_dir is None:
        print("error: local cleanup needs the test directory (its target)", file=sys.stderr)
        return 1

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
            role = (target_role_arn(product) or "").rsplit("/", 1)[-1]
            result = janitor.run(
                session,
                prefix,
                ttl_hours=args.ttl_hours,
                dry_run=args.dry_run,
                deployment=dep,
                customer_roles={role} if role else None,  # runs of this role only (ADR 0027)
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
        baseline = aggregate.load_baseline(args.baseline) if args.baseline else None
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


def _on_platform(args: argparse.Namespace, action: Any) -> int:
    """Call ``action(session, platform)`` against the deployed platform (profile, region,
    stack). Errors print and return 1."""
    import boto3

    from customer_agent_lab.cloud import client

    try:
        session = boto3.Session(profile_name=args.profile, region_name=args.region)
        platform = client.load_platform(session, args.stack)
        return action(session, platform) or 0
    except (client.CloudError, config.ValidationError, OSError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


def _log(message: str) -> None:
    print(message, file=sys.stderr)


def _run_agentcore(args: argparse.Namespace) -> int:
    """A run on the deployed platform: upload the inputs, start it, and (unless --detach)
    wait, judge, download, and clean up (ADR 0005, 0018)."""

    def act(session: Any, platform: Any) -> int:
        from customer_agent_lab import fixtures
        from customer_agent_lab.cloud import client
        from customer_agent_lab.runner import RunError, prepare, target_role_arn
        from customer_agent_lab.version import full_version, mismatch_warning

        warning = mismatch_warning(full_version(), platform.version)
        if warning:
            _log(f"warning: {warning}")
        _print_merged(args.test_dir)
        try:
            prepared = prepare(args.test_dir)
        except RunError as e:
            raise ValueError(str(e)) from e
        try:
            product, charter = prepared.product, prepared.charter
            try:
                role_arn = target_role_arn(product)
                plan = _plan(product, charter, prepared.bundle_dir, args) if args.check else {}
            except RunError as e:
                raise ValueError(str(e)) from e
            # The agent's budget starts after the fixtures are ready.
            timeout = args.timeout_minutes or (
                product["budget"]["max_minutes_per_run"]
                + fixtures.setup_minutes(product, charter, prepared.bundle_dir)
                + 15
            )
            ident = session.client("sts").get_caller_identity()
            target = client.run_target(role_arn, platform, ident["Account"])
            if args.check:  # #54: the account the run acts in, not only the platform's
                info = {
                    "target": target,
                    "platform": {"account": ident["Account"], "stack": args.stack},
                    "plan": plan,
                    "timeout_minutes": timeout,
                }
                _print_check(info, target["account"], args.json)
                return 0
            _log(
                f"Target account: {target['account']}\nRole:           {target['role']}\n"
                "The Customer Agent will create and delete real resources here."
            )
            if args.confirm_account is not None and not _account_confirmed(
                args.confirm_account, target["account"]
            ):
                return 1
            if charter.get("repeat", 1) != 1:
                _log(f"note: a run on AgentCore runs once (repeat {charter['repeat']} is local)")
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
                log=_log,
            )
        finally:
            prepared.close()
        if args.detach:
            if args.json:
                print(json.dumps({"run_id": run_id, "state": "running"}))
            else:
                print(f"run id: {run_id}")
                print(f"follow: customer-agent-lab status {run_id}")
                print(f"finish: customer-agent-lab finish {run_id}")
            return 0
        run_dir = client.finish_run(session, platform, run_id, args.runs_dir, log=_log)
        _print_cloud_result(run_dir, args.json)
        return 0

    return _on_platform(args, act)


def _finish(args: argparse.Namespace) -> int:
    def act(session: Any, platform: Any) -> None:
        from customer_agent_lab.cloud import client

        run_dir = client.finish_run(
            session,
            platform,
            args.run_id,
            args.runs_dir,
            log=_log,
            timeout_minutes=args.timeout_minutes,
            judge=False if args.no_judge else None,
            cleanup=False if args.no_cleanup else None,
        )
        _print_cloud_result(run_dir, args.json)

    return _on_platform(args, act)


def _status(args: argparse.Namespace) -> int:
    def act(session: Any, platform: Any) -> None:
        from customer_agent_lab.cloud import client

        info = client.run_status(session, platform, args.run_id, args.runs_dir)
        if args.json:
            print(json.dumps(info, indent=2))
        else:
            for key, value in info.items():
                print(f"{key + ':':<12} {value}")

    return _on_platform(args, act)


def _cleanup_agentcore(args: argparse.Namespace) -> int:
    def act(session: Any, platform: Any) -> None:
        from customer_agent_lab.cloud import client

        event: dict = {"dry_run": args.dry_run}
        if args.test_dir is not None:  # the test account and region of its target
            event.update(client.janitor_target(_target_settings(args.test_dir)))
        if args.sweep:
            event.update(sweep=True, ttl_hours=args.ttl_hours)
        else:
            event["run_id"] = args.run_id
        result = client.invoke_janitor(session, platform, event)
        print(
            json.dumps(result, indent=2, default=str)
            if args.json
            else client.summarize_janitor(result)
        )

    return _on_platform(args, act)


def _tail(args: argparse.Namespace) -> int:
    from customer_agent_lab import tail

    fmt = tail.TimeFormat(utc=args.utc, long=args.long)
    if args.backend == "local":
        run_dir = args.runs_dir / args.run_id
        if not run_dir.is_dir():
            print(f"error: no local run {run_dir}", file=sys.stderr)
            return 1
        tail.tail_local(run_dir, follow=not args.once, fmt=fmt)
        return 0

    def act(session: Any, platform: Any) -> None:
        from customer_agent_lab.cloud import client

        client.tail_run(session, platform, args.run_id, follow=not args.once, fmt=fmt)

    return _on_platform(args, act)


def _fetch(args: argparse.Namespace) -> int:
    def act(session: Any, platform: Any) -> None:
        from customer_agent_lab.cloud import client

        run_dir = client.fetch_run(session, platform, args.run_id, args.runs_dir, log=_log)
        print(f"run downloaded: {run_dir}")

    return _on_platform(args, act)


def _print_cloud_result(run_dir: Path, as_json: bool) -> None:
    if as_json:
        from customer_agent_lab import runlist

        print(json.dumps(runlist.summarize(run_dir), indent=2))
        return
    print(f"run downloaded: {run_dir}")
    if (run_dir / "report.md").exists():
        print(f"report:         {run_dir}/report.md")


def _schedule(args: argparse.Namespace) -> int:
    return _on_platform(args, lambda session, platform: _schedule_on(args, session, platform))


def _schedule_on(args: argparse.Namespace, session: Any, platform: Any) -> None:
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


class _VersionAction(argparse.Action):
    """``--version``: computed only when given (it runs git), not on every TAB."""

    def __init__(self, option_strings: list[str], dest: str, **kwargs: Any) -> None:
        super().__init__(option_strings, dest, nargs=0, default=argparse.SUPPRESS, **kwargs)

    def __call__(self, parser: argparse.ArgumentParser, *_: Any) -> None:
        from customer_agent_lab.version import full_version

        print(f"{parser.prog} {full_version()}")
        parser.exit()


def _version(args: argparse.Namespace) -> int:
    """This CLI's version and the deployed platform's (#59)."""
    import boto3
    from botocore.exceptions import BotoCoreError, ClientError

    from customer_agent_lab.cloud import client
    from customer_agent_lab.version import full_version, mismatch_warning

    cli_version = full_version()
    try:
        session = boto3.Session(profile_name=args.profile, region_name=args.region)
        platform: dict[str, Any] | None = client.platform_version(session, args.stack)
        error = None
    except (client.CloudError, BotoCoreError, ClientError) as e:  # no credentials, no stack
        platform, error = None, str(e)
    warning = mismatch_warning(cli_version, platform["version"]) if platform else None
    if args.json:
        out: dict[str, Any] = {"cli": cli_version, "platform": platform}
        if error:
            out["platform_error"] = error
        if warning:
            out["warning"] = warning
        print(json.dumps(out, indent=2))
        return 1 if error else 0
    print(f"customer-agent-lab {cli_version}")
    if platform is None:
        print(f"platform           unavailable: {error}", file=sys.stderr)
        return 1
    shown = platform["version"] or "unknown (deployed before versions were recorded)"
    print(
        f"platform           {shown} (stack {platform['stack']}, {platform['status']}, "
        f"last deployed {platform['updated']})"
    )
    if warning:
        print(f"warning: {warning}", file=sys.stderr)
        return 0
    note = _version_note(cli_version, platform["version"])
    if note:
        print(f"note: {note}")
    return 0


def _version_note(cli_version: str, platform_version: str | None) -> str | None:
    """Whether this CLI and the platform may run different code. An installed CLI has no
    commit (``0.0.1``), so only its release is compared."""
    if not platform_version:
        return None
    if "+" not in cli_version:
        if platform_version.split("+")[0] != cli_version:
            return "the platform runs a different release than this CLI"
        return None
    if platform_version != cli_version:
        return "the platform was deployed from different code; `make cdk-diff` shows it"
    if platform_version.endswith(".dirty"):
        return "deployed with uncommitted changes; `make cdk-diff` shows any difference"
    return None


def _add_backend_options(
    p: argparse.ArgumentParser,
    local: str = "run on this machine",
    agentcore: str = "run on the deployed AgentCore platform",
) -> None:
    g = p.add_mutually_exclusive_group()
    g.add_argument(
        "--local",
        dest="backend",
        action="store_const",
        const="local",
        help=f"{local} (overrides backend in lab.yaml)",
    )
    g.add_argument(
        "--agentcore",
        dest="backend",
        action="store_const",
        const="agentcore",
        help=f"{agentcore} (overrides backend in lab.yaml)",
    )


def _add_platform_options(p: argparse.ArgumentParser, mark: str = "") -> None:
    p.add_argument(
        "--profile", help=f"{mark}AWS profile for the platform account (default: cloud.profile)"
    )
    p.add_argument("--region", help=f"{mark}platform region (default: cloud.region)")
    p.add_argument(
        "--stack", help=f"{mark}platform stack name (default: cloud.stack, else {DEFAULT_STACK})"
    )


# -- TAB completion (#46) -----------------------------------------------------------------

_FILE_DESTS = frozenset({"output", "baseline"})  # files: argcomplete's default completion


def _runs_root(parsed_args: argparse.Namespace) -> Path:
    return getattr(parsed_args, "runs_dir", None) or Path("runs")


def _complete_dirs(prefix: str, **_: Any) -> list[str]:
    """Directories only, like a shell's ``cd`` completion."""
    head, slash, tail = prefix.rpartition("/")
    head += slash  # "" or "<dir>/"
    try:
        entries = sorted(p for p in Path(head or ".").expanduser().iterdir() if p.is_dir())
    except OSError:
        return []
    hidden = tail.startswith(".")
    return [f"{head}{p.name}/" for p in entries if hidden or not p.name.startswith(".")]


def _complete_run_dirs(prefix: str, parsed_args: argparse.Namespace, **_: Any) -> list[str]:
    """Run folders under runs/ (or --runs-dir); other paths complete as directories."""
    root = _runs_root(parsed_args)
    runs = [f"{root}/{name}/" for name in _complete_run_ids(prefix, parsed_args)]
    return [r for r in runs if r.startswith(prefix)] or _complete_dirs(prefix)


def _complete_run_ids(prefix: str, parsed_args: argparse.Namespace, **_: Any) -> list[str]:
    """Run ids of the local runs (runs/ or --runs-dir), newest first."""
    try:
        dirs = [p for p in _runs_root(parsed_args).iterdir() if p.is_dir()]
    except OSError:
        return []
    return sorted((p.name for p in dirs if p.name != "aggregates"), reverse=True)


def _set_completers(parser: argparse.ArgumentParser) -> None:
    """Attach completers by argument name, through every subcommand."""
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for sub in set(action.choices.values()):
                _set_completers(sub)
        elif action.dest == "run_dirs":
            action.completer = _complete_run_dirs  # type: ignore[attr-defined]
        elif action.dest == "run_id":
            action.completer = _complete_run_ids  # type: ignore[attr-defined]
        elif action.type is Path and action.nargs != 0 and action.dest not in _FILE_DESTS:
            action.completer = _complete_dirs  # type: ignore[attr-defined]


def _autocomplete(parser: argparse.ArgumentParser) -> None:
    """Answer a TAB completion request and exit; no-op unless the shell asked (#46)."""
    if "_ARGCOMPLETE" not in os.environ:
        return
    import argcomplete

    _set_completers(parser)
    argcomplete.autocomplete(parser)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="customer-agent-lab")
    parser.add_argument(
        "--version", action=_VersionAction, help="print this CLI's version and exit"
    )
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

    p_run = sub.add_parser(
        "run",
        help="run a test, judge it, and clean up: on this machine or on AgentCore (backend)",
        description="Run a test. Where it runs comes from backend in lab.yaml (default "
        "local); --local / --agentcore override it. Options marked [local] or [agentcore] "
        "work only on that backend.",
    )
    p_run.add_argument(
        "test_dir", type=Path, help="a directory whose lab.yaml settings are complete"
    )
    _add_backend_options(p_run)
    p_run.add_argument(
        "--target-profile",
        help="[local] AWS profile with customer-equivalent permissions in a dedicated test "
        "account (default: run.target_profile in lab.yaml)",
    )
    p_run.add_argument(
        "--platform-profile",
        help="[local] AWS profile used to call Amazon Bedrock (default: default chain)",
    )
    p_run.add_argument("--bedrock-region", help="[local] region for Amazon Bedrock calls")
    p_run.add_argument(
        "--model",
        help="Bedrock model or inference profile ID for all agents "
        "(default: run.model, or cloud.model on agentcore)",
    )
    p_run.add_argument("--repeat", type=int, help="[local] override the test's repeat count")
    p_run.add_argument("--max-turns", type=int, help="[local] turn cap (default 150)")
    p_run.add_argument("--runs-dir", type=Path, help="default: runs_dir in lab.yaml, else ./runs")
    p_run.add_argument("--headed", action="store_true", help="[local] show the browser window")
    p_run.add_argument("--record-video", action="store_true", help="[local] record browser video")
    p_run.add_argument(
        "--no-approvals", action="store_true", help="[local] deny all approval requests"
    )
    p_run.add_argument(
        "--yes", action="store_true", help="[local] skip the target-account confirmation"
    )
    p_run.add_argument(
        "--check",
        action="store_true",
        help="print the target account (and identity, or role on agentcore) and the run "
        "plan, and exit without running",
    )
    p_run.add_argument(
        "--confirm-account",
        metavar="ACCOUNT_ID",
        help="run only if the target account is this one (no terminal needed); agentcore: "
        "the account of target.account_role_arn, or the platform account",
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
    p_run.add_argument("--no-console", action="store_true", help="[local] no console sign-in tool")
    p_run.add_argument("--no-cleanup", action="store_true", help="skip the Janitor after runs")
    p_run.add_argument(
        "--timeout-minutes",
        type=int,
        help="[agentcore] how long to wait (default: run budget + fixture setup + 15)",
    )
    p_run.add_argument(
        "--detach",
        action="store_true",
        help="[agentcore] start the run and exit (then: status, finish)",
    )
    _add_platform_options(p_run, "[agentcore] ")

    p_fix = sub.add_parser(
        "fixtures", help="create a test's fixtures without a run (e.g. to inspect by hand)"
    )
    p_fix.add_argument("test_dir", type=Path)
    p_fix.add_argument("--fixture", action="append", help="fixture name (default: all defined)")
    p_fix.add_argument("--target-profile", help="AWS profile for the test account")
    p_clean = sub.add_parser(
        "cleanup",
        help="delete resources a run created (Janitor): locally or the platform's Janitor",
        description="Run the Janitor for one run, or a TTL sweep. local: with the target "
        "credentials of the test directory. agentcore: the platform's Janitor Lambda; the "
        "test directory, if given, names the test account and region.",
    )
    p_clean.add_argument(
        "test_dir",
        type=Path,
        nargs="?",
        help="a directory whose lab.yaml gives target (required on local)",
    )
    _add_backend_options(p_clean)
    which = p_clean.add_mutually_exclusive_group(required=True)
    which.add_argument("--run-id", help="clean up one run")
    which.add_argument("--sweep", action="store_true", help="TTL sweep of tagged resources")
    p_clean.add_argument("--ttl-hours", type=float, default=24)
    p_clean.add_argument("--target-profile", help="[local] AWS profile for the test account")
    p_clean.add_argument("--dry-run", action="store_true", help="only list what would go")
    p_clean.add_argument("--json", action="store_true", help="print the full result")
    _add_platform_options(p_clean, "[agentcore] ")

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

    # Commands for runs on the deployed platform (ADR 0019: no `cloud` prefix).
    p_status = sub.add_parser("status", help="where a run on AgentCore is (from S3)")
    p_status.add_argument("run_id")
    p_status.add_argument("--json", action="store_true")
    p_finish = sub.add_parser(
        "finish",
        help="wait for a run started on AgentCore, judge, download, and clean up (repeatable)",
    )
    p_finish.add_argument("run_id")
    p_finish.add_argument("--timeout-minutes", type=int, help="default: the run's own timeout")
    p_finish.add_argument("--no-judge", action="store_true")
    p_finish.add_argument("--no-cleanup", action="store_true", help="skip the Janitor")
    p_finish.add_argument("--json", action="store_true")
    p_tail = sub.add_parser(
        "tail",
        help="follow a run's journal: a local run in runs/, else the run on AgentCore",
    )
    p_tail.add_argument("run_id")
    _add_backend_options(p_tail, "read the local run's journal", "read the journal in S3")
    p_tail.add_argument("--once", action="store_true", help="print what is there and exit")
    p_tail.add_argument(
        "--utc", action="store_true", help="times in UTC, marked Z (default: local time)"
    )
    p_tail.add_argument(
        "--long",
        action="store_true",
        help="times with the date and UTC offset, e.g. 2026-12-16 14:03:22+09:00",
    )
    p_fetch = sub.add_parser("fetch", help="download a run on AgentCore from S3")
    p_fetch.add_argument("run_id")
    for p in (p_status, p_finish, p_fetch, p_tail):
        p.add_argument("--runs-dir", type=Path, help="default: runs_dir in lab.yaml, else ./runs")
    for p in (p_status, p_finish, p_fetch):
        _add_platform_options(p)
    _add_platform_options(p_tail, "[agentcore] ")

    p_sched = sub.add_parser("schedule", help="scheduled runs on AgentCore (ADR 0014)")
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
    sched_parsers = [p_screate, sched_sub.add_parser("list", help="list schedules")]
    for cmd, text in (("show", "a schedule and its recent runs"), ("delete", "delete a schedule")):
        sched_parsers.append(sched_sub.add_parser(cmd, help=text))
        sched_parsers[-1].add_argument("name")
    for p in sched_parsers:
        _add_platform_options(p)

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
    p_version = sub.add_parser("version", help="this CLI's version and the deployed platform's")
    _add_platform_options(p_version)
    p_version.add_argument("--json", action="store_true", help="print as JSON")
    demo_cli.add_parser(sub)
    p_schema = sub.add_parser("schema", help="print a JSON Schema (lab, manifest, ...)")
    p_schema.add_argument("kind", choices=config.SCHEMA_KINDS)
    _autocomplete(parser)
    args = parser.parse_args(argv)
    if args.command in _DEFAULTS:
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
    if args.command == "status":
        return _status(args)
    if args.command == "finish":
        return _finish(args)
    if args.command == "tail":
        return _tail(args)
    if args.command == "fetch":
        return _fetch(args)
    if args.command == "schedule":
        return _schedule(args)
    if args.command == "new":
        return _new(args)
    if args.command == "migrate":
        return _migrate(args)
    if args.command == "show":
        return _show(args)
    if args.command == "demo":
        return demo_cli.run(args)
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
    if args.command == "version":
        return _version(args)
    if args.command == "schema":
        print(json.dumps(config.load_schema(args.kind), indent=2))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
