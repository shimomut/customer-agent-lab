"""Build the AgentCore Runtime code bundle (direct code deployment, Linux arm64).

Output: build/runtime/ containing main.py, the customer_agent_lab package (with schemas),
and all runtime dependencies installed for aarch64 manylinux. CDK zips this folder as is.
No container engine is needed.

The runtime image lacks libatomic.so.1, which Playwright's bundled Node.js driver needs
(without it the browser tool fails with "Connection closed while reading from the
driver"). It is taken from the Amazon Linux 2023 package, pinned by SHA-256, into
native/lib/; the app puts that directory on LD_LIBRARY_PATH.

Also writes build/lambda/: just the package's lambdas (standard library + boto3 only).

``--if-stale`` builds only when the sources changed since the last build: the CDK app runs
it on every synth, so ``cdk deploy`` alone deploys current code (ADR 0014). The stamp
``build/bundle.sha256`` holds the sha256 of the inputs (src/, schemas/, uv.lock,
pyproject.toml, this script).
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "build" / "runtime"
LAMBDA_OUT = ROOT / "build" / "lambda"
STAMP = ROOT / "build" / "bundle.sha256"
PYTHON_VERSION = "3.12"
PLATFORM = "aarch64-manylinux_2_28"
LIBATOMIC_SHA256 = "a2c3b88d9a2b5d98d12dd6315d3f79824d37670d4452aa558a2188044f363c81"
LIBATOMIC_URL = (
    f"https://cdn.amazonlinux.com/al2023/blobstore/{LIBATOMIC_SHA256}/"
    "libatomic-11.5.0-5.amzn2023.0.3.aarch64.rpm"
)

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


def source_digest() -> str:
    """sha256 over every file that goes into the bundles, by path and content."""
    h = hashlib.sha256()
    files = [ROOT / "uv.lock", ROOT / "pyproject.toml", Path(__file__).resolve()]
    for top in (ROOT / "src" / "customer_agent_lab", ROOT / "schemas"):
        files += [
            p
            for p in top.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"
        ]
    for f in sorted(set(files)):
        h.update(f.relative_to(ROOT).as_posix().encode() + b"\0")
        h.update(hashlib.sha256(f.read_bytes()).digest())
    return h.hexdigest()


def is_current(digest: str) -> bool:
    return (
        STAMP.is_file()
        and STAMP.read_text().strip() == digest
        and (OUT / "main.py").is_file()
        and (LAMBDA_OUT / "customer_agent_lab").is_dir()
    )


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    digest = source_digest()
    if "--if-stale" in argv and is_current(digest):
        print(f"bundle: up to date ({OUT})")
        return 0
    STAMP.unlink(missing_ok=True)
    build()
    STAMP.write_text(digest + "\n")
    return 0


def build() -> None:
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
    add_libatomic(OUT / "native" / "lib")
    for junk in OUT.rglob("__pycache__"):
        shutil.rmtree(junk, ignore_errors=True)
    size = sum(p.stat().st_size for p in OUT.rglob("*") if p.is_file())
    print(f"bundle: {OUT} ({size / 1e6:.0f} MB uncompressed; limit 750 MB)")
    build_lambda()


def add_libatomic(dest: Path) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        rpm = Path(tmp) / "libatomic.rpm"
        with urllib.request.urlopen(LIBATOMIC_URL, timeout=60) as r:
            rpm.write_bytes(r.read())
        digest = hashlib.sha256(rpm.read_bytes()).hexdigest()
        if digest != LIBATOMIC_SHA256:
            raise SystemExit(f"libatomic package checksum mismatch: {digest}")
        tar = shutil.which("bsdtar") or "tar"  # bsdtar (macOS tar) reads RPM payloads
        subprocess.run([tar, "-xf", str(rpm), "-C", tmp], check=True)
        lib = Path(tmp) / "usr" / "lib64" / "libatomic.so.1"
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(lib.resolve(), dest / "libatomic.so.1")
    print(f"native: {dest / 'libatomic.so.1'}")


def build_lambda() -> None:
    if LAMBDA_OUT.exists():
        shutil.rmtree(LAMBDA_OUT)
    pkg = ROOT / "src" / "customer_agent_lab"
    (LAMBDA_OUT / "customer_agent_lab").mkdir(parents=True)
    shutil.copy2(pkg / "__init__.py", LAMBDA_OUT / "customer_agent_lab" / "__init__.py")
    shutil.copytree(
        pkg / "lambdas",
        LAMBDA_OUT / "customer_agent_lab" / "lambdas",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    print(f"lambda code: {LAMBDA_OUT}")


if __name__ == "__main__":
    sys.exit(main())
