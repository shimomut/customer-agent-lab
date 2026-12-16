"""Customer CLI tools besides the AWS CLI (ADR 0007, ADR 0010).

A product lists the tools its customer has installed in ``target.cli_tools``: either a
built-in preset by name (``kubectl``, ``helm``) or its own definition with a download URL,
SHA-256, optional archive member, and a command policy. On AgentCore they are installed
into the sandbox (Linux arm64 Code Interpreter) and verified with SHA-256 before use.
Locally, the operator's installed binary of the same name is used.
"""

from __future__ import annotations

import shlex
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

TOOLS_DIR = "/tmp/cal-bin"

# Options that carry credentials or point a tool at other configurations. Denied for
# every tool, in addition to its own policy.
COMMON_DENIED_OPTIONS = frozenset(
    {"--kubeconfig", "--token", "--username", "--password", "--client-key", "--client-certificate"}
)


@dataclass(frozen=True)
class ToolRelease:
    name: str
    version: str
    url: str
    sha256: str
    archive_member: str | None = None  # path inside a .tar.gz, .zip, or .deb, if an archive

    @property
    def archive(self) -> str | None:
        if self.archive_member is None:
            return None
        url = self.url.lower()
        if url.endswith(".zip"):
            return "zip"
        return "deb" if url.endswith(".deb") else "tar.gz"


@dataclass(frozen=True)
class ToolPolicy:
    """What run_cli lets the agent do with one tool."""

    # If set, the first positional argument (the subcommand) must be one of these.
    allowed_subcommands: frozenset[str] | None = None
    # Subcommands that open listeners or proxies, copy arbitrary local files, or install
    # code into the tool itself.
    denied_subcommands: frozenset[str] = frozenset()
    denied_options: frozenset[str] = frozenset()
    # Options whose value is a local file; it must be inside the working directory
    # (an https:// URL is also accepted).
    file_options: frozenset[str] = frozenset()


@dataclass(frozen=True)
class CliTool:
    name: str
    release: ToolRelease
    policy: ToolPolicy = field(default_factory=ToolPolicy)


_KUBE_FILE_OPTIONS = frozenset({"-f", "--filename", "-k", "--kustomize"})
PRESETS: dict[str, CliTool] = {
    "kubectl": CliTool(
        "kubectl",
        ToolRelease(
            "kubectl",
            "v1.33.0",
            "https://dl.k8s.io/release/v1.33.0/bin/linux/arm64/kubectl",
            "48541d119455ac5bcc5043275ccda792371e0b112483aa0b29378439cf6322b9",
        ),
        ToolPolicy(
            denied_subcommands=frozenset({"port-forward", "proxy", "cp", "plugin"}),
            file_options=_KUBE_FILE_OPTIONS,
        ),
    ),
    "helm": CliTool(
        "helm",
        ToolRelease(
            "helm",
            "v3.18.4",
            "https://get.helm.sh/helm-v3.18.4-linux-arm64.tar.gz",
            "c0a45e67eef0c7416a8a8c9e9d5d2d30d70e4f4d3f7bea5de28241fffa8f3b89",
            archive_member="linux-arm64/helm",
        ),
        ToolPolicy(
            denied_subcommands=frozenset({"plugin"}),
            file_options=_KUBE_FILE_OPTIONS | {"--values", "--set-file"},
        ),
    ),
}
RELEASES = {name: t.release for name, t in PRESETS.items()}


def _custom(spec: dict[str, Any]) -> CliTool:
    name = spec["name"]
    if name in PRESETS or name == "aws":
        raise ValueError(f"CLI tool {name} is built in; list it by name instead")
    allowed = spec.get("allowed_subcommands")
    return CliTool(
        name,
        ToolRelease(
            name,
            spec.get("version", "unversioned"),
            spec["url"],
            spec["sha256"].lower(),
            spec.get("archive_member"),
        ),
        ToolPolicy(
            allowed_subcommands=frozenset(allowed) if allowed is not None else None,
            denied_subcommands=frozenset(spec.get("denied_subcommands", [])),
            denied_options=frozenset(spec.get("denied_options", [])),
            file_options=frozenset(spec.get("file_options", [])),
        ),
    )


def resolve_tools(cli_tools: Iterable[str | dict[str, Any] | CliTool] | None) -> list[CliTool]:
    """Product ``target.cli_tools`` entries (preset names or definitions) as CliTools."""
    tools: list[CliTool] = []
    for entry in cli_tools or []:
        if isinstance(entry, CliTool):
            tool = entry
        elif isinstance(entry, str):
            if entry not in PRESETS:
                raise ValueError(f"unknown CLI tool: {entry}")
            tool = PRESETS[entry]
        else:
            tool = _custom(entry)
        if any(t.name == tool.name for t in tools):
            raise ValueError(f"CLI tool {tool.name} is listed twice")
        tools.append(tool)
    return tools


_ZIP_EXTRACT = "import sys, zipfile; zipfile.ZipFile(sys.argv[1]).extract(sys.argv[2], sys.argv[3])"


def install_script(
    tools: Iterable[str | dict[str, Any] | CliTool], tools_dir: str = TOOLS_DIR
) -> str:
    """A bash script that downloads, verifies, and installs the tools. Fails on the
    first checksum mismatch, leaving nothing unverified on PATH."""
    resolved = resolve_tools(tools)
    d = shlex.quote(tools_dir)
    lines = ["set -euo pipefail", f"mkdir -p {d}", "tmp=$(mktemp -d)"]
    for t in resolved:
        r, name = t.release, shlex.quote(t.name)
        dl = f'"$tmp"/{name}.download'
        lines.append(f"curl -fsSL --proto =https -o {dl} {shlex.quote(r.url)}")
        lines.append(f'echo {shlex.quote(r.sha256)}"  "{dl} | sha256sum -c --status')
        member = shlex.quote(r.archive_member or "")
        if r.archive == "tar.gz":
            lines.append(f'tar -xzf {dl} -C "$tmp" {member}')
        elif r.archive == "zip":
            lines.append(f'python3 -c {shlex.quote(_ZIP_EXTRACT)} {dl} {member} "$tmp"')
        elif r.archive == "deb":  # ar and tar are in the sandbox; dpkg-deb is not
            lines.append(f'mkdir "$tmp"/deb && (cd "$tmp"/deb && ar x ../{name}.download)')
            lines.append(f'tar -xf "$tmp"/deb/data.tar.* -C "$tmp" {member}')
        src = f'"$tmp"/{shlex.quote(r.archive_member)}' if r.archive_member else dl
        lines.append(f"install -m 0755 {src} {d}/{name}")
    lines.append('rm -rf "$tmp"')
    return "\n".join(lines)
