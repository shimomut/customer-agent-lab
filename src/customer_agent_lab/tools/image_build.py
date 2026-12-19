"""Build and push container images through CodeBuild (ADR 0029).

Bring-your-own-container guides have the customer run ``docker build``, ``docker tag``, and
``docker push`` to Amazon ECR. Neither backend has a Docker daemon the agent may use (the
Code Interpreter has none; the local backend must not build on the operator's machine), so
``build_image`` stands in for those steps: it zips a build context from the agent's working
directory, uploads it to the test account's staging bucket, and runs the test account's
CodeBuild project with a fixed buildspec that logs in to ECR, builds, and pushes.

Every command runs through the run's command runner with the customer's credentials, so
each call stays below the backend's read timeout (ADR 0022). The build itself runs under
the project's role, not the customer's: the report lists the steps that used this
substitute, and the agent checks the result with the customer's own commands
(``aws ecr describe-images``).
"""

from __future__ import annotations

import itertools
import json
import re
import time
from collections.abc import Callable
from pathlib import PurePosixPath
from typing import Any

from strands import tool

from customer_agent_lab.evidence import EvidenceStore
from customer_agent_lab.tools.api_exec import CommandRunner, command_limit, run_command

SUBSTITUTE = "image_build"
STAGING_DIR = ".cal-builds"
MAX_CONTEXT_BYTES = 500 * 1024 * 1024
MAX_WAIT_SECONDS = 1500
POLL_SECONDS = 15
LOG_TAIL_LINES = 60
MAX_LOG_TO_MODEL = 6000

# <account>.dkr.ecr.<region>.amazonaws.com[.cn]/<repository>[:<tag>]
IMAGE_RE = re.compile(
    r"^(?P<registry>\d{12}\.dkr\.ecr\.(?P<region>[a-z0-9-]+)\.amazonaws\.com(?:\.cn)?)"
    r"/(?P<repo>[a-z0-9]+(?:[._/-][a-z0-9]+)*)(?::(?P<tag>[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}))?$"
)
REGISTRY_RE = re.compile(r"^\d{12}\.dkr\.ecr\.[a-z0-9-]+\.amazonaws\.com(?:\.cn)?$")

_LOGIN = (
    "for r in ${IMAGE_URI%%/*} $LOGIN_REGISTRIES; do aws ecr get-login-password --region "
    '"$(echo $r | cut -d. -f4)" | docker login --username AWS --password-stdin "$r"; done'
)
_OK = 'test "$CODEBUILD_BUILD_SUCCEEDING" = 1'
BUILDSPEC = f"""version: 0.2
phases:
  pre_build:
    commands:
      - {_LOGIN}
  build:
    commands:
      - docker build -f "$DOCKERFILE" $BUILD_FLAGS -t "$IMAGE_URI" .
  post_build:
    commands:
      - {_OK} && docker push "$IMAGE_URI"
      - {_OK} && docker inspect --format '{{{{index .RepoDigests 0}}}}' "$IMAGE_URI"
"""

# Runs where the agent's commands run: zips the context and prints its size.
ZIP_SCRIPT = """
import os, sys, zipfile
src, out, limit = sys.argv[1], sys.argv[2], int(sys.argv[3])
total = 0
os.makedirs(os.path.dirname(out), exist_ok=True)
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    for root, dirs, files in os.walk(src):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__")]
        for f in files:
            p = os.path.join(root, f)
            if os.path.islink(p):
                continue
            total += os.path.getsize(p)
            if total > limit:
                sys.exit("the build context is larger than %d bytes" % limit)
            z.write(p, os.path.relpath(p, src))
print(total)
"""

BUILD_DOC = """Build a container image and push it to Amazon ECR: this stands in for the
        guide's `docker build`, `docker tag`, and `docker push` steps (and the `docker
        login` to ECR before them), which cannot run here. Write the Dockerfile and the
        files it copies into a directory in your working directory first (write_file),
        and create the ECR repository as the guide says. The build runs in the test
        account's build service, not on your machine; the report notes that these steps
        used this substitute. Check the pushed image afterwards as the guide does (for
        example aws ecr describe-images).

        Waits up to {wait} minutes; if the build is still running then, call
        get_image_build with the build_id.

        Args:
            context_dir: The build context, relative to your working directory.
            image_uri: <account>.dkr.ecr.<region>.amazonaws.com/<repository>:<tag>, in
                this run's region.
            purpose: One sentence: which guide step this is and what the image is for.
            dockerfile: The Dockerfile, relative to context_dir.
            build_args: KEY=VALUE pairs, as for docker build --build-arg.
            base_registries: Other ECR registries to log in to for the base image
                (<account>.dkr.ecr.<region>.amazonaws.com), as the guide's docker login.
            platform: For example linux/amd64 (the default) or linux/arm64.
        """


class ImageBuildError(ValueError):
    pass


def check_request(
    context_dir: str,
    image_uri: str,
    region: str,
    dockerfile: str = "Dockerfile",
    build_args: list[str] | None = None,
    base_registries: list[str] | None = None,
    platform: str = "",
) -> dict[str, Any]:
    """Validate the agent's request; returns the parts the build needs."""
    for name, path in (("context_dir", context_dir), ("dockerfile", dockerfile)):
        p = PurePosixPath(path)
        if not path or p.is_absolute() or ".." in p.parts or "\\" in path:
            raise ImageBuildError(f"{name} must be a relative path inside the working directory")
    m = IMAGE_RE.match(image_uri)
    if m is None:
        raise ImageBuildError(
            "image_uri must be <account>.dkr.ecr.<region>.amazonaws.com/<repository>:<tag>"
        )
    if m["region"] != region:
        raise ImageBuildError(f"image_uri must be in this run's region ({region})")
    for r in base_registries or []:
        if not REGISTRY_RE.match(r):
            raise ImageBuildError(f"not an ECR registry: {r}")
    flags: list[str] = []
    for a in build_args or []:
        key, sep, value = a.partition("=")
        if not sep or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise ImageBuildError(f"build_args must be KEY=VALUE: {a}")
        if re.search(r"[\s'\"`$\\;|&<>]", value):
            raise ImageBuildError(
                f"build_args values may not contain spaces or shell characters: {a}"
            )
        flags += ["--build-arg", a]
    if platform:
        if not re.fullmatch(r"linux/(amd64|arm64)", platform):
            raise ImageBuildError("platform must be linux/amd64 or linux/arm64")
        flags += ["--platform", platform]
    if not m["tag"]:
        image_uri += ":latest"
    return {
        "image_uri": image_uri,
        "dockerfile": dockerfile,
        "flags": " ".join(flags),
        "registries": " ".join(base_registries or []),
        "arm": platform == "linux/arm64",
    }


def start_build_input(
    project: str, bucket: str, key: str, req: dict[str, Any], run_id: str
) -> dict[str, Any]:
    """The StartBuild request: the project's settings, with this build's source and spec."""
    env = [
        {"name": "IMAGE_URI", "value": req["image_uri"], "type": "PLAINTEXT"},
        {"name": "DOCKERFILE", "value": req["dockerfile"], "type": "PLAINTEXT"},
        {"name": "BUILD_FLAGS", "value": req["flags"], "type": "PLAINTEXT"},
        {"name": "LOGIN_REGISTRIES", "value": req["registries"], "type": "PLAINTEXT"},
        {"name": "CAL_RUN_ID", "value": run_id, "type": "PLAINTEXT"},
    ]
    out: dict[str, Any] = {
        "projectName": project,
        "sourceTypeOverride": "S3",
        "sourceLocationOverride": f"{bucket}/{key}",
        "buildspecOverride": BUILDSPEC,
        "environmentVariablesOverride": env,
        "privilegedModeOverride": True,
        "idempotencyToken": key.replace("/", "-")[-64:],
    }
    if req["arm"]:
        out["environmentTypeOverride"] = "ARM_CONTAINER"
        out["imageOverride"] = "aws/codebuild/amazonlinux-aarch64-standard:3.0"
        out["computeTypeOverride"] = "BUILD_GENERAL1_LARGE"
    return out


def summarize_build(build: dict[str, Any]) -> dict[str, Any]:
    """What the agent and the evidence keep from a BatchGetBuilds entry."""
    failed = [
        {
            "phase": p.get("phaseType"),
            "status": p.get("phaseStatus"),
            "message": "; ".join(c.get("message", "") for c in p.get("contexts") or [])[:500],
        }
        for p in build.get("phases") or []
        if p.get("phaseStatus") not in (None, "SUCCEEDED")
    ]
    logs = build.get("logs") or {}
    return {
        "build_id": build.get("id", ""),
        "build_status": build.get("buildStatus", ""),
        "complete": bool(build.get("buildComplete")),
        "current_phase": build.get("currentPhase", ""),
        "failed_phases": failed,
        "log_group": logs.get("groupName", ""),
        "log_stream": logs.get("streamName", ""),
    }


def digest_from_log(lines: list[str], image_uri: str) -> str:
    """The pushed image's digest, from `docker inspect` in post_build or the push output."""
    repo = image_uri.rsplit(":", 1)[0]
    for line in reversed(lines):
        line = line.strip()
        if line.startswith(f"{repo}@sha256:"):
            return line.split("@", 1)[1]
        m = re.search(r"digest: (sha256:[0-9a-f]{64})", line)
        if m:
            return m.group(1)
    return ""


def make_image_build_tools(
    runner: CommandRunner,
    store: EvidenceStore,
    run_id: str,
    region: str,
    project: str,
    bucket: str,
    *,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    max_wait_seconds: int = MAX_WAIT_SECONDS,
) -> list[Any]:
    """``build_image`` and ``get_image_build`` for ``target.image_builds``."""
    masker = store.masker
    counter = itertools.count(1)
    backend_limit = command_limit(runner)
    limit = min(120, backend_limit) if backend_limit else 120
    builds: dict[str, dict[str, Any]] = {}  # build id -> request

    def aws(*args: str) -> tuple[dict[str, Any] | None, str]:
        argv = ["aws", *args, "--region", region, "--output", "json"]
        result, error, _ = run_command(runner, argv, limit)
        if result is None or result.exit_code != 0 or result.timed_out:
            msg = error or (result.stderr if result else "") or "the command failed"
            return None, masker.mask(msg)[-1500:]
        try:
            return (json.loads(result.stdout) if result.stdout.strip() else {}), ""
        except ValueError:
            return None, "unexpected output"

    def record(status: str, purpose: str, **details: Any) -> Any:
        return store.record(
            "command",
            f"build_image (substitute for docker build/push): {status}: "
            f"{details.get('image_uri', '')}",
            json_data={"tool": "build_image", "status": status, "purpose": purpose, **details},
            data={"substitute": SUBSTITUTE, "status": status, "purpose": purpose},
        )

    def fail(status: str, purpose: str, reason: str, **details: Any) -> dict[str, Any]:
        item = record(status, purpose, reason=reason, **details)
        return {"status": status, "reason": reason, "evidence": item.path}

    def log_tail(info: dict[str, Any]) -> list[str]:
        if not info["log_group"] or not info["log_stream"]:
            return []
        out, _ = aws(
            "logs",
            "get-log-events",
            "--log-group-name",
            info["log_group"],
            "--log-stream-name",
            info["log_stream"],
            "--limit",
            str(LOG_TAIL_LINES),
        )
        events = (out or {}).get("events") or []
        return [e.get("message", "").rstrip("\n") for e in events]  # masked on the way out

    def wait(build_id: str, purpose: str, seconds: float) -> dict[str, Any]:
        req = builds.get(build_id, {})
        deadline = clock() + seconds
        while True:
            out, err = aws("codebuild", "batch-get-builds", "--ids", build_id)
            entries = (out or {}).get("builds") or []
            if not entries:
                return fail("error", purpose, err or "build not found", build_id=build_id)
            info = summarize_build(entries[0])
            if info["complete"] or clock() >= deadline:
                break
            sleep(POLL_SECONDS)
        image_uri = req.get("image_uri", "")
        if not info["complete"]:
            item = record("in_progress", purpose, image_uri=image_uri, **info)
            return {
                "status": "in_progress",
                "build_id": build_id,
                "current_phase": info["current_phase"],
                "next": "call get_image_build with this build_id",
                "evidence": item.path,
            }
        lines = log_tail(info)
        ok = info["build_status"] == "SUCCEEDED"
        digest = digest_from_log(lines, image_uri) if ok else ""
        status = "pushed" if ok else "failed"
        item = record(status, purpose, image_uri=image_uri, digest=digest, log_tail=lines, **info)
        reply: dict[str, Any] = {
            "status": status,
            "image_uri": image_uri,
            "build_id": build_id,
            "build_status": info["build_status"],
            "evidence": item.path,
        }
        if digest:
            reply["digest"] = digest
        if info["failed_phases"]:
            reply["failed_phases"] = info["failed_phases"]
        reply["log_tail"] = "\n".join(lines)[-MAX_LOG_TO_MODEL:]
        return json.loads(masker.mask(json.dumps(reply)))

    def build_image(
        context_dir: str,
        image_uri: str,
        purpose: str,
        dockerfile: str = "Dockerfile",
        build_args: list[str] | None = None,
        base_registries: list[str] | None = None,
        platform: str = "",
    ) -> dict[str, Any]:
        try:
            req = check_request(
                context_dir, image_uri, region, dockerfile, build_args, base_registries, platform
            )
        except ImageBuildError as e:
            return fail("rejected", purpose, str(e), image_uri=image_uri)
        n = next(counter)
        local_zip = f"{STAGING_DIR}/{n}.zip"
        zipped, error, _ = run_command(
            runner,
            ["python3", "-c", ZIP_SCRIPT, context_dir, local_zip, str(MAX_CONTEXT_BYTES)],
            limit,
        )
        if zipped is None or zipped.exit_code != 0:
            reason = masker.mask(error or (zipped.stderr if zipped else ""))[-1500:]
            return fail("error", purpose, f"packing the build context failed: {reason}", **req)
        key = f"{run_id}/{n}.zip"
        uploaded, error, _ = run_command(
            runner,
            ["aws", "s3", "cp", local_zip, f"s3://{bucket}/{key}", "--region", region],
            max(limit, 60),
        )
        if uploaded is None or uploaded.exit_code != 0:
            reason = masker.mask(error or (uploaded.stderr if uploaded else ""))[-1500:]
            return fail("error", purpose, f"uploading the build context failed: {reason}", **req)
        request = start_build_input(project, bucket, key, req, run_id)
        out, err = aws("codebuild", "start-build", "--cli-input-json", json.dumps(request))
        build_id = ((out or {}).get("build") or {}).get("id")
        if not build_id:
            return fail("error", purpose, f"starting the build failed: {err}", **req)
        builds[build_id] = req
        record(
            "started",
            purpose,
            image_uri=req["image_uri"],
            build_id=build_id,
            context_dir=context_dir,
            dockerfile=dockerfile,
            context_bytes=zipped.stdout.strip(),
            build_flags=req["flags"],
            base_registries=req["registries"],
        )
        return wait(build_id, purpose, max_wait_seconds)

    def get_image_build(build_id: str, purpose: str = "") -> dict[str, Any]:
        """Check a build that build_image left running, waiting up to a few more minutes.

        Args:
            build_id: The build_id build_image returned.
            purpose: Optional; why you check now.
        """
        if build_id not in builds:
            return {"status": "rejected", "reason": "not a build started in this run"}
        return wait(build_id, purpose, max_wait_seconds)

    build_image.__doc__ = BUILD_DOC.format(wait=max_wait_seconds // 60)
    return [tool(build_image), tool(get_image_build)]
