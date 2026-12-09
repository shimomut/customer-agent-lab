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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="customer-agent-lab")
    sub = parser.add_subparsers(dest="command", required=True)
    p_validate = sub.add_parser("validate", help="validate product directories")
    p_validate.add_argument("product_dirs", nargs="+", type=Path)
    args = parser.parse_args(argv)

    if args.command == "validate":
        problems = [msg for d in args.product_dirs for msg in _validate_product_dir(d)]
        for msg in problems:
            print(msg, file=sys.stderr)
        return 1 if problems else 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
