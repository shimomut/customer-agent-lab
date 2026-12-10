"""Build the AgentCore Runtime code bundle (direct code deployment, Linux arm64).

Output: build/runtime/ containing main.py, the customer_agent_lab package (with schemas),
and all runtime dependencies installed for aarch64 manylinux. CDK zips this folder as is.
No container engine is needed.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "build" / "runtime"
PYTHON_VERSION = "3.12"
PLATFORM = "aarch64-manylinux_2_28"

MAIN = '''"""AgentCore Runtime entrypoint for customer-agent-lab."""

try:  # OpenTelemetry auto-instrumentation (ADOT); tracing is optional, never fatal.
    from opentelemetry.instrumentation.auto_instrumentation import initialize

    initialize()
except Exception as e:  # pragma: no cover
    print(f"OpenTelemetry auto-instrumentation disabled: {e}")

from customer_agent_lab.cloud.app import main

main()
'''


def run(*cmd: str) -> None:
    print("+", " ".join(cmd), flush=True)
    subprocess.run(cmd, cwd=ROOT, check=True)


def main() -> int:
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    requirements = ROOT / "build" / "runtime-requirements.txt"
    run(
        "uv",
        "export",
        "--frozen",
        "--no-dev",
        "--group",
        "runtime",
        "--no-emit-project",
        "--no-hashes",
        "--output-file",
        str(requirements),
    )
    run(
        "uv",
        "pip",
        "install",
        "--quiet",
        "--target",
        str(OUT),
        "--python-platform",
        PLATFORM,
        "--python-version",
        PYTHON_VERSION,
        "--only-binary",
        ":all:",
        "-r",
        str(requirements),
    )
    shutil.copytree(
        ROOT / "src" / "customer_agent_lab",
        OUT / "customer_agent_lab",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    shutil.copytree(ROOT / "schemas", OUT / "customer_agent_lab" / "schemas")
    (OUT / "main.py").write_text(MAIN)
    for junk in OUT.rglob("__pycache__"):
        shutil.rmtree(junk, ignore_errors=True)
    size = sum(p.stat().st_size for p in OUT.rglob("*") if p.is_file())
    print(f"bundle: {OUT} ({size / 1e6:.0f} MB uncompressed; limit 750 MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
