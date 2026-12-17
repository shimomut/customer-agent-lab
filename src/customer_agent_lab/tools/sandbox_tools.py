"""Customer CLI tools besides the AWS CLI (ADR 0007, ADR 0010).

A product lists the tools its customer has installed in ``target.cli_tools``: either a
built-in preset by name (``kubectl``, ``helm``) or its own definition with a download URL,
SHA-256, optional archive member, and a command policy. On AgentCore they are installed
into the sandbox (Linux arm64 Code Interpreter) and verified with SHA-256 before use.
Locally, the operator's installed binary of the same name is used.

A product can also pin the AWS CLI v2 itself (``target.aws_cli``, ADR 0021): the official
archive is installed into the sandbox the same way, in front of the sandbox's own CLI.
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


# --- AWS CLI v2 pinned by the product (target.aws_cli, #55, ADR 0021) ---------------------

AWS_CLI_DIR = "/tmp/cal-aws-cli"  # install dir; the aws link goes into TOOLS_DIR
AWS_CLI_URL = "https://awscli.amazonaws.com/awscli-exe-linux-{arch}-{version}.zip"
AWS_CLI_ARCHES = ("aarch64", "x86_64")  # the AgentCore sandbox is Linux arm64


@dataclass(frozen=True)
class AwsCli:
    version: str
    sha256: str
    arch: str = "aarch64"

    @property
    def url(self) -> str:
        return AWS_CLI_URL.format(arch=self.arch, version=self.version)


def aws_cli_from(spec: dict[str, Any] | None) -> AwsCli | None:
    """``target.aws_cli`` as an AwsCli (None if the product does not pin one)."""
    if not spec:
        return None
    arch = spec.get("arch", "aarch64")
    if arch not in AWS_CLI_ARCHES:
        raise ValueError(f"aws_cli.arch must be one of {list(AWS_CLI_ARCHES)}")
    return AwsCli(str(spec["version"]), spec["sha256"].lower(), arch)


# zipfile does not keep the executable bits that the installer and its binaries need.
_ZIP_EXTRACT_ALL = (
    "import os, sys, zipfile\n"
    "z = zipfile.ZipFile(sys.argv[1])\n"
    "for i in z.infolist():\n"
    "    p = z.extract(i, sys.argv[2])\n"
    "    mode = (i.external_attr >> 16) & 0o777\n"
    "    if mode:\n"
    "        os.chmod(p, mode)\n"
)


def aws_cli_install_script(
    cli: AwsCli, tools_dir: str = TOOLS_DIR, install_dir: str = AWS_CLI_DIR
) -> str:
    """A bash script that installs the pinned AWS CLI v2 from the official archive, as
    the AWS CLI install guide does without sudo (``install -i <dir> -b <dir>``). It checks
    the architecture first and the SHA-256 before anything is unpacked."""
    d, i = shlex.quote(tools_dir), shlex.quote(install_dir)
    arch = shlex.quote(cli.arch)
    return "\n".join(
        [
            "set -euo pipefail",
            f'if [ "$(uname -m)" != {arch} ]; then',
            f'  echo "aws_cli.arch is {cli.arch} but the sandbox is $(uname -m)" >&2; exit 1',
            "fi",
            f"mkdir -p {d}",
            "tmp=$(mktemp -d)",
            f'curl -fsSL --proto =https -o "$tmp"/awscliv2.zip {shlex.quote(cli.url)}',
            f'echo {shlex.quote(cli.sha256)}"  ""$tmp"/awscliv2.zip | sha256sum -c --status',
            f'python3 -c {shlex.quote(_ZIP_EXTRACT_ALL)} "$tmp"/awscliv2.zip "$tmp"',
            f'"$tmp"/aws/install -i {i} -b {d} --update',
            'rm -rf "$tmp"',
            f"{d}/aws --version",
        ]
    )
