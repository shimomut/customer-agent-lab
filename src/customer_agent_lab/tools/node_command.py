"""Commands on nodes through Session Manager (ADR 0017, #23).

Customers open a shell on an instance or a cluster node with ``aws ssm start-session``
and run checks there, often on every node of a cluster. The Customer Agent cannot drive
an interactive terminal, so ``run_on_nodes`` runs one command per call on one or more
nodes. The helper :mod:`customer_agent_lab.tools.node_shell` opens a standard session per
node in a pseudo-terminal where the agent's CLI runs, sends the line, reads until a
sentinel with the exit code, and closes the session. Nothing carries over between calls.

The command runs in the node's shell, often as root, so the policy is an allowlist of
programs, checked before any session starts:
- One command per call. Shell features (pipes, ;, &&, redirection, $VAR, backquotes,
  subshells) are rejected, because the node's shell would interpret them. The check
  follows the shell's quoting (#52): inside single quotes everything is literal, and
  inside double quotes only ``$``, backquotes, backslashes, and ``!`` are expanded, so
  only those are rejected there. ``grep -E "a|b" file`` is one plain command.
- The program (the first word) must be in ``allowed_commands``. Shells, privilege
  changes, environment dumps, and remote shells are never allowed.
- Nothing may reach the instance metadata service or process environments, where the
  node's credentials are.
- Scripts (a file the agent wrote in its working directory) only with
  ``node_commands.allow_scripts``. They are not checked line by line, like ``run_script``
  (ADR 0007), and are recorded in full.
Output is masked like every other command (credentials, account IDs).

Every call is recorded, also one whose backend call fails or times out (#51). A call has
one time limit for all its nodes (:func:`call_limits`); the helper stops at it and returns
what each node printed so far, so a long polling script still leaves evidence.
"""

from __future__ import annotations

import json
import re
import shlex
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from strands import tool

from customer_agent_lab.evidence import EvidenceStore
from customer_agent_lab.tools import node_shell
from customer_agent_lab.tools.api_exec import CommandRunner, _inside, _truncate
from customer_agent_lab.tools.sandbox_tools import CliTool, ToolPolicy, ToolRelease

PLUGIN = "session-manager-plugin"
HELPER_FILE = ".cal-node-shell.py"  # in the sandbox's working directory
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
# Characters the node's shell would treat as more than one plain command, outside quotes
# (# starts a comment, which would also hide the sentinel), and the ones it still expands
# inside double quotes (! is history expansion in an interactive shell). Inside single
# quotes nothing is special.
SHELL_META = frozenset(";&|<>`$(){}\\!#")
EXPANDED_IN_DOUBLE_QUOTES = frozenset("$`\\!")
SHELL_FEATURES = (
    "one plain command per call: pipes, ;, &&, redirection, $VAR, backquotes, and "
    "subshells are not supported (quote arguments that contain |, ;, &, <, >, or "
    "parentheses; $, backquotes, backslashes, and ! are not supported even in double "
    "quotes)"
)
METADATA_HOSTS = ("169.254.169.254", "fd00:ec2::254", "instance-data")

_INSTANCE = r"(?:i-[0-9a-f]{8,17}|mi-[0-9a-f]{17})"
_HYPERPOD_NODE = r"sagemaker-cluster:[a-z0-9]{1,63}_[A-Za-z0-9-]{1,63}-i-[0-9a-f]{8,17}"
_ONE = rf"(?:{_INSTANCE}|{_HYPERPOD_NODE})"
_ID_LIST = re.compile(rf"^{_ONE}(?:,{_ONE})*$")
_HYPERPOD = re.compile(r"^hyperpod:([A-Za-z0-9][A-Za-z0-9-]{0,62})(?:/([A-Za-z0-9-]{1,63}))?$")
_TAG = re.compile(r"^tag:([A-Za-z0-9_.:/+@-]{1,128})=([A-Za-z0-9 _.:/+@-]{1,256})$")
NODES_HELP = (
    "nodes must be instance IDs (i-..., mi-..., comma-separated), a HyperPod node "
    "(sagemaker-cluster:<cluster-id>_<group>-<instance-id>), hyperpod:<cluster-name> or "
    "hyperpod:<cluster-name>/<instance-group>, or tag:<key>=<value> (running EC2 instances)"
)


class NodeCommandRejected(ValueError):
    pass


@dataclass(frozen=True)
class NodePolicy:
    allowed_commands: frozenset[str]
    denied_options: frozenset[str] = frozenset()
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS
    allow_scripts: bool = False
    # The Session Manager plugin for the AgentCore sandbox (locally, the operator's
    # installed plugin is used).
    plugin: CliTool | None = None


# The official Linux arm64 package, pinned (checked in the sandbox on 2026-12-16).
PLUGIN_RELEASE = ToolRelease(
    PLUGIN,
    "1.2.896.0",
    "https://s3.amazonaws.com/session-manager-downloads/plugin/1.2.896.0/ubuntu_arm64/"
    "session-manager-plugin.deb",
    "914eeca87b18b55356c58be197080f73742b3ca60d3823f0a45670dc9056aa9c",
    archive_member="usr/local/sessionmanagerplugin/bin/session-manager-plugin",
)


def _plugin(spec: dict[str, Any] | None) -> CliTool:
    release = PLUGIN_RELEASE
    if spec:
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
    allowed = frozenset(spec.get("allowed_commands") or [])
    if not allowed and not spec.get("allow_scripts"):
        raise ValueError("node_commands.allowed_commands must list at least one program")
    if bad := sorted(c for c in allowed if "/" in c or not c or c.strip() != c):
        raise ValueError(f"node_commands.allowed_commands must be program names: {bad}")
    if denied := sorted(allowed & ALWAYS_DENIED):
        raise ValueError(f"node_commands.allowed_commands may not include {denied}")
    timeout = int(spec.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS))
    if not 1 <= timeout <= MAX_TIMEOUT_SECONDS:
        raise ValueError(f"node_commands.timeout_seconds must be 1-{MAX_TIMEOUT_SECONDS}")
    return NodePolicy(
        allowed,
        frozenset(spec.get("denied_options") or []),
        timeout,
        bool(spec.get("allow_scripts", False)),
        _plugin(spec.get("plugin")),
    )


def parse_nodes(nodes: str) -> dict[str, Any]:
    """The node selector the helper resolves."""
    nodes = nodes.strip()
    if _ID_LIST.match(nodes):
        targets = list(dict.fromkeys(nodes.split(",")))
        if len(targets) > node_shell.MAX_NODES:
            raise NodeCommandRejected(f"at most {node_shell.MAX_NODES} nodes per call")
        return {"kind": "ids", "targets": targets}
    if m := _HYPERPOD.match(nodes):
        return {"kind": "hyperpod", "cluster": m[1], **({"group": m[2]} if m[2] else {})}
    if m := _TAG.match(nodes):
        return {"kind": "tag", "key": m[1], "value": m[2]}
    raise NodeCommandRejected(NODES_HELP)


def check(command: str, policy: NodePolicy) -> list[str]:
    """Enforce the policy for one command. Returns the command's words."""
    if len(command) > MAX_COMMAND_CHARS:
        raise NodeCommandRejected(f"command is longer than {MAX_COMMAND_CHARS} characters")
    _check_quoting(command)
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
        allowed = ", ".join(sorted(policy.allowed_commands)) or "(none)"
        raise NodeCommandRejected(f"'{program}' is not available on nodes; programs: {allowed}")
    for word in words[1:]:
        name = word.partition("=")[0]
        if name in policy.denied_options:
            raise NodeCommandRejected(f"option {name} is not available")
    return words


def _check_quoting(command: str) -> None:
    """Reject what the node's shell would interpret, following its quoting rules (#52).

    The remote shell reads the line in a pseudo-terminal, so control characters (newline,
    Ctrl-C, ...) are rejected everywhere, quoted or not.
    """
    if any(ord(c) < 32 or ord(c) == 127 for c in command):
        raise NodeCommandRejected(SHELL_FEATURES)
    quote = ""
    for c in command:
        if quote == "'":
            if c == "'":
                quote = ""
        elif quote == '"':
            if c == '"':
                quote = ""
            elif c in EXPANDED_IN_DOUBLE_QUOTES:
                raise NodeCommandRejected(SHELL_FEATURES)
        elif c in "'\"":
            quote = c
        elif c in SHELL_META:
            raise NodeCommandRejected(SHELL_FEATURES)
    if quote:
        raise NodeCommandRejected("could not parse command: No closing quotation")


def build_spec(
    nodes: str, command: str, script_file: str, policy: NodePolicy, workspace: Path
) -> dict[str, Any]:
    selector = parse_nodes(nodes)
    spec: dict[str, Any] = {"selector": selector, "timeout_seconds": policy.timeout_seconds}
    if script_file and command:
        raise NodeCommandRejected("pass either command or script_file, not both")
    if script_file:
        if not policy.allow_scripts:
            raise NodeCommandRejected("scripts on nodes are not available; run one command")
        if Path(script_file).is_absolute() or not _inside(script_file, workspace):
            raise NodeCommandRejected("script_file must be in the working directory")
        spec["script_file"] = script_file
    else:
        check(command, policy)
        spec["command"] = command
    return spec


def helper_argv(backend: str, spec: dict[str, Any]) -> list[str]:
    """How the command runner starts the helper: the package file locally, the copy
    written into the sandbox on AgentCore."""
    if backend == "local":
        return [sys.executable, "-I", node_shell.__file__, json.dumps(spec)]
    return ["python3", "-I", HELPER_FILE, json.dumps(spec)]


def helper_source() -> bytes:
    return Path(node_shell.__file__).read_bytes()


# Starting the helper, closing the sessions after the deadline, and printing the result.
CLOSE_SECONDS = 30
# Kept free below a backend's own limit for one command (max_call_seconds).
BACKEND_MARGIN_SECONDS = 15
# Finding the nodes and opening a session, before the command runs (usually seconds).
START_SECONDS = 10


def call_limits(policy: NodePolicy, max_call_seconds: float | None = None) -> tuple[int, int]:
    """The helper's deadline for the whole call, and the command runner's timeout.

    Without a backend limit, the deadline lets every round of nodes use the per-node
    timeout. A backend that gives up on a command after ``max_call_seconds`` (the
    AgentCore sandbox, see :class:`CodeInterpreterRunner`) caps both, so the helper
    prints its result, with partial output, before the backend gives up (#51, ADR 0022).
    """
    rounds = -(-node_shell.MAX_NODES // node_shell.MAX_WORKERS)
    deadline = rounds * (policy.timeout_seconds + node_shell.PROMPT_SECONDS) + 120
    if max_call_seconds:
        cap = int(max_call_seconds) - BACKEND_MARGIN_SECONDS - CLOSE_SECONDS
        deadline = max(min(deadline, cap), node_shell.MIN_START_SECONDS + 1)
    return deadline, deadline + CLOSE_SECONDS


def node_limit(policy: NodePolicy, max_call_seconds: float | None = None) -> int:
    """How long one node's command can run: the per-node timeout, or less if the call's
    deadline is shorter (it also covers resolving nodes and opening the session)."""
    deadline, _ = call_limits(policy, max_call_seconds)
    return min(policy.timeout_seconds, deadline - START_SECONDS)


def summarize(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group nodes with the same result, so the model reads each distinct output once."""
    groups: dict[tuple, dict[str, Any]] = {}
    for n in nodes:
        key = (n.get("status"), n.get("exit_code"), n.get("output", ""), n.get("error", ""))
        if key not in groups:
            groups[key] = {
                "nodes": [],
                "status": n.get("status"),
                **({"exit_code": n["exit_code"]} if n.get("exit_code") is not None else {}),
                **({"error": n["error"]} if n.get("error") else {}),
                "output": n.get("output", ""),
            }
        groups[key]["nodes"].append(n["target"])
    return list(groups.values())


RUN_ON_NODES_DOC = """Run one command on one or more nodes (instances or cluster nodes),
        as a customer would in an `aws ssm start-session` shell on each node. Each node
        gets its own session, which runs the command and ends; nothing carries over
        between calls (no working directory, no variables). Nodes with the same result
        are grouped.

        Programs available on nodes: {programs}. One plain command per call: pipes, ;,
        &&, redirection, $VAR, backquotes, and subshells are not supported. Quote
        arguments that contain |, ;, &, <, >, or parentheses (for example
        grep -E "a|b" file); $, backquotes, backslashes, and ! are not supported even
        in double quotes.{scripts}

        Time limit: a command is stopped after about {node_limit} seconds and reported
        as timed_out with the output so far, and a call ends after at most about
        {call_limit} seconds for all its nodes (8 run at a time; nodes not started by
        then are reported as not_run). Split longer polling into several calls.

        Args:
            nodes: Which nodes: instance IDs (i-..., mi-..., comma-separated), a HyperPod
                node (sagemaker-cluster:<cluster-id>_<group>-<instance-id>), all running
                nodes of a HyperPod cluster (hyperpod:<cluster-name>) or of one instance
                group (hyperpod:<cluster-name>/<group>), or running EC2 instances by tag
                (tag:<key>=<value>). At most 64 nodes.
            command: The command line, starting with one of the programs above.
            purpose: One sentence on what you expect this to show and why.
            script_file: {script_arg}
        """
SCRIPTS_ON = (
    "\n\n        Instead of a command you can run a short bash script on the nodes: write it "
    "with write_file\n        and pass its path as script_file (at most "
    f"{node_shell.MAX_SCRIPT_FILE_BYTES} bytes)."
)


def _call_helper(
    runner: CommandRunner, argv: list[str], timeout_seconds: int
) -> tuple[dict[str, Any], float]:
    """Run the helper and return its result and the duration. A backend call that
    raises or times out becomes an ``error`` with what the helper printed, if anything,
    so the call is still recorded (#51)."""
    start = time.monotonic()
    try:
        result = runner.run(argv, timeout_seconds)
    except Exception as e:  # the backend (Code Interpreter, subprocess) failed
        error = f"the node helper did not return: {type(e).__name__}: {str(e)[:500]}"
        return {"error": error}, round(time.monotonic() - start, 2)
    duration = round(result.duration_seconds, 2)
    try:
        out = json.loads(result.stdout.strip().splitlines()[-1])
        if not isinstance(out, dict):
            raise ValueError("not an object")
        return out, duration
    except (ValueError, IndexError):
        pass
    if result.timed_out:
        error = f"the node helper did not finish in {timeout_seconds}s"
    else:
        error = f"node helper failed: {result.stderr.strip()[-500:]}"
    partial = {
        k: v[-4000:]
        for k, v in (("stdout", result.stdout), ("stderr", result.stderr))
        if v and v.strip()
    }
    return {"error": error, **({"partial": partial} if partial else {})}, duration


def make_node_tool(
    runner: CommandRunner, store: EvidenceStore, policy: NodePolicy, backend: str
) -> Any:
    masker = store.masker
    max_call = getattr(runner, "max_call_seconds", None)
    deadline, runner_timeout = call_limits(policy, max_call)

    def run_on_nodes(nodes: str, command: str, purpose: str, script_file: str = "") -> dict:
        base = {"tool": "run_on_nodes", "nodes": nodes, "purpose": purpose}
        try:
            spec = build_spec(
                masker.unmask(nodes),
                masker.unmask(command),
                script_file,
                policy,
                store.workspace_dir,
            )
        except NodeCommandRejected as e:
            store.record(
                "command",
                f"rejected on nodes: {command or script_file}",
                data={**base, "command": command, "rejected": str(e)},
            )
            return {"status": "rejected", "reason": str(e)}

        spec["deadline_seconds"] = deadline
        out, duration = _call_helper(runner, helper_argv(backend, spec), runner_timeout)
        out = json.loads(masker.mask(json.dumps(out)))
        item = store.record(
            "command",
            f"nodes ({len(out.get('nodes', []))}): {command or script_file}",
            json_data={
                **base,
                "command": command,
                "script_file": script_file or None,
                "selector": spec["selector"],
                "duration_seconds": duration,
                **out,
            },
            data={
                **base,
                "nodes_run": len(out.get("nodes", [])),
                **({"error": out["error"][:300]} if "error" in out else {}),
            },
        )
        if "error" in out:
            return {"status": "error", "reason": out["error"], "evidence": item.path}
        groups = summarize(out["nodes"])
        truncated = False
        for g in groups:
            g["output"], cut = _truncate(g["output"], 4000)
            truncated = truncated or cut
        return {
            "status": "completed",
            "node_count": len(out["nodes"]),
            "results": groups,
            **({"note": out["note"]} if out.get("note") else {}),
            "truncated": truncated,
            "evidence": item.path,
        }

    programs = ", ".join(f"`{p}`" for p in sorted(policy.allowed_commands)) or "(none)"
    run_on_nodes.__doc__ = RUN_ON_NODES_DOC.format(
        programs=programs,
        node_limit=node_limit(policy, max_call),
        call_limit=deadline,
        scripts=SCRIPTS_ON if policy.allow_scripts else "",
        script_arg=(
            "Path of a bash script in your working directory, instead of command "
            "(leave command empty)."
            if policy.allow_scripts
            else "Not available; leave empty."
        ),
    )
    return tool(run_on_nodes)
