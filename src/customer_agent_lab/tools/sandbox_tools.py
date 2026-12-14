"""Customer CLI tools besides the AWS CLI (ADR 0007), installed into the sandbox.

Pinned versions from the projects' official release URLs, verified with SHA-256 before
use. The sandbox is Linux arm64 (AgentCore Code Interpreter).
"""

from __future__ import annotations

import shlex
from dataclasses import dataclass

TOOLS_DIR = "/tmp/cal-bin"


@dataclass(frozen=True)
class ToolRelease:
    name: str
    version: str
    url: str
    sha256: str
    archive_member: str | None = None  # path inside a .tar.gz, if the download is an archive


RELEASES = {
    "kubectl": ToolRelease(
        "kubectl",
        "v1.33.0",
        "https://dl.k8s.io/release/v1.33.0/bin/linux/arm64/kubectl",
        "48541d119455ac5bcc5043275ccda792371e0b112483aa0b29378439cf6322b9",
    ),
    "helm": ToolRelease(
        "helm",
        "v3.18.4",
        "https://get.helm.sh/helm-v3.18.4-linux-arm64.tar.gz",
        "c0a45e67eef0c7416a8a8c9e9d5d2d30d70e4f4d3f7bea5de28241fffa8f3b89",
        archive_member="linux-arm64/helm",
    ),
}


def install_script(names: list[str], tools_dir: str = TOOLS_DIR) -> str:
    """A bash script that downloads, verifies, and installs the named tools. Fails on the
    first checksum mismatch, leaving nothing unverified on PATH."""
    unknown = [n for n in names if n not in RELEASES]
    if unknown:
        raise ValueError(f"unknown CLI tools: {', '.join(unknown)}")
    d = shlex.quote(tools_dir)
    lines = ["set -euo pipefail", f"mkdir -p {d}", "tmp=$(mktemp -d)"]
    for name in names:
        r = RELEASES[name]
        dl = f'"$tmp"/{shlex.quote(name)}.download'
        lines.append(f"curl -fsSL --proto =https -o {dl} {shlex.quote(r.url)}")
        lines.append(f'echo {shlex.quote(r.sha256)}"  "{dl} | sha256sum -c --status')
        if r.archive_member:
            lines.append(f'tar -xzf {dl} -C "$tmp" {shlex.quote(r.archive_member)}')
            src = f'"$tmp"/{shlex.quote(r.archive_member)}'
        else:
            src = dl
        lines.append(f"install -m 0755 {src} {d}/{shlex.quote(name)}")
    lines.append('rm -rf "$tmp"')
    lines.append(
        " && ".join(f"{d}/{shlex.quote(n)} version >/dev/null 2>&1 || true" for n in names)
    )
    return "\n".join(lines)
