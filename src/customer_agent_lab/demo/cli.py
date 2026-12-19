"""``customer-agent-lab demo``: sign in once, record modules as takes, join takes (ADR 0031)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from customer_agent_lab.demo.record import TakeRefused, build_video, have_ffmpeg, record_take
from customer_agent_lab.demo.timeline import ModuleError, load_module

DEFAULT_STATE = Path("runs/demo/storage-state.json")


def add_parser(sub: Any) -> None:
    p = sub.add_parser("demo", help="record a scripted demo video, module by module (ADR 0031)")
    dsub = p.add_subparsers(dest="demo_command", required=True)

    login = dsub.add_parser(
        "login", help="open a browser, sign in by hand, and save the session for takes"
    )
    login.add_argument("url")
    login.add_argument("--test-dir", type=Path, help="lab.yaml directory (allowed_domains)")
    login.add_argument("--storage-state", type=Path, default=DEFAULT_STATE)

    rec = dsub.add_parser("record", help="record one module as a take")
    rec.add_argument("module", type=Path, help="module JSON")
    rec.add_argument("--test-dir", type=Path, help="lab.yaml directory (allowed_domains)")
    rec.add_argument("--out", type=Path, default=Path("runs/demo/takes"))
    rec.add_argument("--storage-state", type=Path, help="session saved by demo login")
    rec.add_argument(
        "--mask",
        action="append",
        default=[],
        metavar="TEXT=PLACEHOLDER",
        help="text the video must not show (an account ID, a name); repeatable",
    )
    rec.add_argument("--headed", action="store_true", help="show the browser while recording")
    rec.add_argument("--timeout", type=int, default=1800, help="seconds for the whole module")

    build = dsub.add_parser("build", help="join takes, in order, into one video")
    build.add_argument("output", type=Path)
    build.add_argument("takes", type=Path, nargs="+")


def _allowed(test_dir: Path | None, url: str) -> list[str]:
    if test_dir is None:
        from urllib.parse import urlsplit

        return [urlsplit(url).hostname or ""]
    from customer_agent_lab import lab

    settings = lab.load(test_dir).settings
    product = lab.product_view(settings)
    if product.get("evidence", {}).get("mask_account_ids", True):
        print(
            "note: this test masks account IDs in evidence; video cannot be masked after the "
            "fact, so pass --mask <account-id>=<placeholder> for anything on screen",
            file=sys.stderr,
        )
    return list(product.get("allowed_domains", []))


def _masks(values: list[str]) -> list[tuple[str, str]]:
    out = []
    for v in values:
        text, sep, placeholder = v.partition("=")
        if not text:
            raise ValueError(f"--mask needs TEXT=PLACEHOLDER: {v}")
        out.append((text, placeholder if sep else "•" * min(len(text), 12)))
    return out


def run(args: argparse.Namespace) -> int:
    try:
        if args.demo_command == "login":
            return _login(args)
        if args.demo_command == "record":
            return _record(args)
        result = build_video(args.output, args.takes)
    except (ModuleError, ValueError, RuntimeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


def _login(args: argparse.Namespace) -> int:
    from playwright.sync_api import sync_playwright

    from customer_agent_lab.domains import url_allowed

    allowed = _allowed(args.test_dir, args.url)
    if not url_allowed(args.url, allowed):
        raise ValueError(f"{args.url} is not in allowed_domains")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=False)
        context = browser.new_context()
        context.new_page().goto(args.url)
        input("Sign in in the browser window, then press Enter here to save the session... ")
        args.storage_state.parent.mkdir(parents=True, exist_ok=True)
        context.storage_state(path=str(args.storage_state))
        browser.close()
    os.chmod(args.storage_state, 0o600)
    print(
        f"saved {args.storage_state} (session cookies: keep it out of git, delete it after "
        "recording)"
    )
    return 0


def _record(args: argparse.Namespace) -> int:
    mod = load_module(args.module)
    if not have_ffmpeg():
        print("note: ffmpeg not found; the take is kept as WebM, uncut", file=sys.stderr)
    try:
        result = record_take(
            mod,
            args.out,
            allowed_domains=_allowed(args.test_dir, mod["url"]),
            storage_state=args.storage_state,
            mask=_masks(args.mask),
            headless=not args.headed,
            timeout_seconds=args.timeout,
        )
    except TakeRefused as e:
        print(f"take refused: {e}", file=sys.stderr)
        return 2
    print(
        f"{result['take']}: {result['measured_seconds']} s measured "
        f"({result['expected_seconds']} s planned), marks in "
        f"{args.out / (result['name'] + '.marks.json')}"
    )
    return 0
