"""Commands on a node through Session Manager (ADR 0017, #23).

Customers open a shell on an instance or a cluster node with ``aws ssm start-session``.
The Customer Agent cannot drive an interactive terminal, so ``run_on_node`` runs one
command per call: the harness starts a session with the product's ``InteractiveCommands``
Session document, passes the command as its ``command`` parameter, and returns the output
when the session ends.

The command runs in a shell on the node, under the node's own permissions. The policy is
an allowlist of programs, checked before the session starts:
- One command per call. Shell features (pipes, ;, &&, redirection, $VAR, backquotes,
  subshells) are rejected, because the node's shell would interpret them.
- The program (the first word) must be in ``allowed_commands``. Shells, privilege
  changes, environment dumps, and remote shells are never allowed.
- Nothing may reach the instance metadata service, where the node's credentials are.
- Output is masked like every other command (credentials, account IDs).
"""

from __future__ import annotations

import json
import re
import shlex
from dataclasses import dataclass
from typing import Any

from strands import tool

from customer_agent_lab.evidence import EvidenceStore
from customer_agent_lab.tools.api_exec import CommandRunner, _truncate
from customer_agent_lab.tools.sandbox_tools import CliTool, ToolPolicy, ToolRelease

PLUGIN = "session-manager-plugin"
DEFAULT_TIMEOUT_SECONDS = 120
MAX_TIMEOUT_SECONDS = 900
MAX_COMMAND_CHARS = 1000

# Never allowed, whatever the product lists: shells and privilege changes would turn one
# command into arbitrary access; environment dumps can print credentials; remote shells
# and raw sockets reach past the node.
ALWAYS_DENIED = frozenset(
    {
        "sh",
        "bash",
        "dash",
        "zsh",
        "ksh",
        "fish",
        "su",
        "sudo",
        "doas",
        "runuser",
        "env",
        "printenv",
        "export",
        "set",
        "eval",
        "exec",
        "source",
        ".",
        "ssh",
        "scp",
        "sftp",
        "nc",
        "ncat",
        "netcat",
        "socat",
        "telnet",
    }
)
# Characters the node's shell would treat as more than one plain command.
SHELL_META = re.compile(r"[;&|<>`$(){}\\\n\r]")
METADATA_HOSTS = ("169.254.169.254", "fd00:ec2::254", "instance-data")
# Instance or managed node IDs, and HyperPod cluster nodes
# (sagemaker-cluster:<cluster-id>_<instance-group>-<instance-id>).
TARGET_PATTERN = re.compile(
    r"^(?:i-[0-9a-f]{8,17}|mi-[0-9a-f]{17}"
    r"|sagemaker-cluster:[a-z0-9]{1,63}_[A-Za-z0-9-]{1,63}-i-[0-9a-f]{8,17})$"
)
DOCUMENT_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{3,128}$")
# Lines the Session Manager plugin prints around the command's output. Session IDs carry
# the caller's role session name, so they are dropped.
_PLUGIN_LINES = re.compile(
    r"^(?:Starting session with SessionId: \S+|Exiting session with sessionId: \S+\.?)\s*$",
    re.MULTILINE,
)


class NodeCommandRejected(ValueError):
    pass


@dataclass(frozen=True)
class NodePolicy:
    document: str
    allowed_commands: frozenset[str]
    denied_options: frozenset[str] = frozenset()
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS
    # Where the AgentCore sandbox gets the Session Manager plugin (locally, the operator's
    # installed plugin is used).
    plugin: CliTool | None = None


def _plugin(spec: dict[str, Any] | None) -> CliTool | None:
    if not spec:
        return None
    release = ToolRelease(
        PLUGIN,
        spec.get("version", "unversioned"),
        spec["url"],
        spec["sha256"].lower(),
        spec.get("archive_member"),
    )
    # Installed for the AWS CLI to call; run_cli does not offer it (empty allowlist).
    return CliTool(PLUGIN, release, ToolPolicy(allowed_subcommands=frozenset()))


def policy_from(spec: dict[str, Any] | None) -> NodePolicy | None:
    """``target.node_commands`` as a policy (None if the product has none). Raises
    ValueError on a policy that cannot be enforced."""
    if not spec:
        return None
    document = spec.get("document", "")
    if not DOCUMENT_PATTERN.match(document):
        raise ValueError(f"node_commands.document is not a document name: {document!r}")
    allowed = frozenset(spec.get("allowed_commands") or [])
    if not allowed:
        raise ValueError("node_commands.allowed_commands must list at least one program")
    if bad := sorted(c for c in allowed if "/" in c or not c or c.strip() != c):
        raise ValueError(f"node_commands.allowed_commands must be program names: {bad}")
    if denied := sorted(allowed & ALWAYS_DENIED):
        raise ValueError(f"node_commands.allowed_commands may not include {denied}")
    timeout = int(spec.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS))
    if not 1 <= timeout <= MAX_TIMEOUT_SECONDS:
        raise ValueError(f"node_commands.timeout_seconds must be 1-{MAX_TIMEOUT_SECONDS}")
    return NodePolicy(
        document,
        allowed,
        frozenset(spec.get("denied_options") or []),
        timeout,
        _plugin(spec.get("plugin")),
    )


def check(target: str, command: str, policy: NodePolicy) -> list[str]:
    """Enforce the policy for one command on one node. Returns the command's words."""
    if not TARGET_PATTERN.match(target):
        raise NodeCommandRejected(
            "target must be an instance ID (i-...), a managed node ID (mi-...), or a "
            "HyperPod node (sagemaker-cluster:<cluster-id>_<group>-<instance-id>)"
        )
    if len(command) > MAX_COMMAND_CHARS:
        raise NodeCommandRejected(f"command is longer than {MAX_COMMAND_CHARS} characters")
    if SHELL_META.search(command):
        raise NodeCommandRejected(
            "one plain command per call: pipes, ;, &&, redirection, $VAR, backquotes, "
            "and subshells are not supported"
        )
    lowered = command.lower()
    if any(host in lowered for host in METADATA_HOSTS):
        raise NodeCommandRejected("the instance metadata service is not available")
    if "environ" in lowered:  # /proc/<pid>/environ holds process environments
        raise NodeCommandRejected("process environments are not available")
    try:
        words = shlex.split(command)
    except ValueError as e:
        raise NodeCommandRejected(f"could not parse command: {e}") from e
    if not words:
        raise NodeCommandRejected("empty command")
    program = words[0]
    if program in ALWAYS_DENIED or program not in policy.allowed_commands:
        allowed = ", ".join(sorted(policy.allowed_commands))
        raise NodeCommandRejected(f"'{program}' is not available on the node; programs: {allowed}")
    for word in words[1:]:
        name = word.partition("=")[0]
        if name in policy.denied_options:
            raise NodeCommandRejected(f"option {name} is not available")
    return words


def session_argv(target: str, command: str, policy: NodePolicy) -> list[str]:
    """The ``aws ssm start-session`` call that runs ``command`` on ``target``."""
    return [
        "aws",
        "ssm",
        "start-session",
        "--target",
        target,
        "--document-name",
        policy.document,
        "--parameters",
        json.dumps({"command": [command]}),
    ]


def clean_output(text: str) -> str:
    """Drop the plugin's session lines and terminal carriage returns."""
    return _PLUGIN_LINES.sub("", text.replace("\r\n", "\n").replace("\r", "\n")).strip("\n")


RUN_ON_NODE_DOC = """Run one command on a node (an instance or a cluster node) in a
        Session Manager session, as a customer would with `aws ssm start-session`.
        The session runs the command and ends; nothing carries over between calls (no
        working directory, no variables). Use it for the checks a customer would run in a
        shell on the node.

        Programs available on the node: {programs}. One plain command per call: pipes,
        ;, &&, redirection, $VAR, backquotes, and subshells are not supported.

        Args:
            target: The node: an instance ID (i-...), a managed node ID (mi-...), or a
                HyperPod node (sagemaker-cluster:<cluster-id>_<group>-<instance-id>).
            command: The command line, starting with one of the programs above.
            purpose: One sentence on what you expect this command to show and why.
        """


def make_node_tool(runner: CommandRunner, store: EvidenceStore, policy: NodePolicy) -> Any:
    masker = store.masker

    def run_on_node(target: str, command: str, purpose: str) -> dict[str, Any]:
        real_target, real_command = masker.unmask(target), masker.unmask(command)
        try:
            check(real_target, real_command, policy)
        except NodeCommandRejected as e:
            store.record(
                "command",
                f"rejected on node: {command}",
                data={
                    "tool": "run_on_node",
                    "target": target,
                    "command": command,
                    "purpose": purpose,
                    "rejected": str(e),
                },
            )
            return {"status": "rejected", "reason": str(e)}

        result = runner.run(session_argv(real_target, real_command, policy), policy.timeout_seconds)
        stdout = masker.mask(clean_output(result.stdout))
        stderr = masker.mask(clean_output(result.stderr))
        item = store.record(
            "command",
            f"node exit {result.exit_code}: {command}",
            json_data={
                "tool": "run_on_node",
                "target": masker.mask(real_target),
                "document": policy.document,
                "command": command,
                "purpose": purpose,
                "exit_code": result.exit_code,
                "timed_out": result.timed_out,
                "duration_seconds": round(result.duration_seconds, 2),
                "stdout": stdout,
                "stderr": stderr,
            },
            data={"tool": "run_on_node", "exit_code": result.exit_code, "purpose": purpose},
        )
        out, out_cut = _truncate(stdout)
        err, err_cut = _truncate(stderr, 3000)
        return {
            "status": "timed_out" if result.timed_out else "completed",
            # The exit code of `aws ssm start-session`, which may differ from the command's.
            "session_exit_code": result.exit_code,
            "stdout": out,
            "stderr": err,
            "truncated": out_cut or err_cut,
            "evidence": item.path,
        }

    programs = ", ".join(f"`{p}`" for p in sorted(policy.allowed_commands))
    run_on_node.__doc__ = RUN_ON_NODE_DOC.format(programs=programs)
    return tool(run_on_node)
