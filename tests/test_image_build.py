"""build_image (ADR 0029): CodeBuild stands in for docker build and push. AWS is faked."""

import json

import pytest

from customer_agent_lab import config
from customer_agent_lab.evidence import EvidenceStore, Masker
from customer_agent_lab.tools import image_build
from customer_agent_lab.tools.api_exec import CommandResult

IMAGE = "111122223333.dkr.ecr.us-west-2.amazonaws.com/my-model:v1"
DIGEST = "sha256:" + "a" * 64


class FakeRunner:
    """Answers the commands build_image runs; builds finish after ``polls`` checks."""

    def __init__(self, status="SUCCEEDED", polls=1):
        self.calls: list[list[str]] = []
        self.status, self.polls = status, polls

    def run(self, argv, timeout_seconds):
        self.calls.append(argv)
        out = ""
        if argv[0] == "python3":
            out = "1234\n"
        elif argv[1:3] == ["codebuild", "start-build"]:
            out = json.dumps({"build": {"id": "proj:b-1"}})
        elif argv[1:3] == ["codebuild", "batch-get-builds"]:
            self.polls -= 1
            done = self.polls <= 0
            build = {
                "id": "proj:b-1",
                "buildComplete": done,
                "buildStatus": self.status if done else "IN_PROGRESS",
                "currentPhase": "COMPLETED" if done else "BUILD",
                "logs": {"groupName": "/aws/codebuild/x", "streamName": "s"},
                "phases": [
                    {"phaseType": "BUILD", "phaseStatus": "SUCCEEDED" if done else None},
                    *(
                        [
                            {
                                "phaseType": "POST_BUILD",
                                "phaseStatus": "FAILED",
                                "contexts": [{"message": "push denied for 111122223333"}],
                            }
                        ]
                        if done and self.status == "FAILED"
                        else []
                    ),
                ],
            }
            out = json.dumps({"builds": [build]})
        elif argv[1:3] == ["logs", "get-log-events"]:
            lines = ["Step 1/3 : FROM python:3.12", f"{IMAGE.rsplit(':', 1)[0]}@{DIGEST}"]
            out = json.dumps({"events": [{"message": m + "\n"} for m in lines]})
        return CommandResult(argv, 0, out, "", 0.1)


@pytest.fixture
def store(tmp_path):
    return EvidenceStore(tmp_path, "r1", Masker({"111122223333": "<account-id>"}))


def tools(runner, store, **kw):
    made = image_build.make_image_build_tools(
        runner, store, "r1", "us-west-2", "proj", "staging", sleep=lambda s: None, **kw
    )
    return {t.tool_name: t for t in made}


def test_builds_pushes_and_records_a_substitute(store):
    runner = FakeRunner()
    out = tools(runner, store)["build_image"](
        context_dir="app", image_uri=IMAGE, purpose="guide step 3", build_args=["V=1"]
    )
    assert out["status"] == "pushed" and out["digest"] == DIGEST
    upload = next(c for c in runner.calls if c[1:3] == ["s3", "cp"])
    assert upload[4] == "s3://staging/r1/1.zip"
    start = next(c for c in runner.calls if c[1:3] == ["codebuild", "start-build"])
    request = json.loads(start[start.index("--cli-input-json") + 1])
    assert request["projectName"] == "proj"
    assert request["sourceLocationOverride"] == "staging/r1/1.zip"
    assert request["buildspecOverride"] == image_build.BUILDSPEC
    env = {e["name"]: e["value"] for e in request["environmentVariablesOverride"]}
    assert env["IMAGE_URI"] == IMAGE and env["BUILD_FLAGS"] == "--build-arg V=1"
    items = [i for i in store.items if i.data.get("substitute") == "image_build"]
    assert [i.data["status"] for i in items] == ["started", "pushed"]


def test_a_failed_build_returns_masked_reasons(store):
    out = tools(FakeRunner(status="FAILED"), store)["build_image"](
        context_dir="app", image_uri=IMAGE, purpose="p"
    )
    assert out["status"] == "failed" and "digest" not in out
    assert out["failed_phases"][0]["message"] == "push denied for <account-id>"


def test_a_long_build_is_checked_later(store):
    clock = iter(range(0, 10_000, 100))
    made = image_build.make_image_build_tools(
        FakeRunner(polls=5),
        store,
        "r1",
        "us-west-2",
        "proj",
        "staging",
        sleep=lambda s: None,
        clock=lambda: next(clock),
        max_wait_seconds=150,
    )
    t = {x.tool_name: x for x in made}
    out = t["build_image"](context_dir="app", image_uri=IMAGE, purpose="p")
    assert out["status"] == "in_progress" and out["build_id"] == "proj:b-1"
    assert t["get_image_build"](build_id="other")["status"] == "rejected"
    for _ in range(3):
        out = t["get_image_build"](build_id="proj:b-1")
        if out["status"] != "in_progress":
            break
    assert out["status"] == "pushed"


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"context_dir": "../up"}, "relative path"),
        ({"context_dir": "/etc"}, "relative path"),
        ({"dockerfile": "../Dockerfile"}, "relative path"),
        ({"image_uri": "docker.io/library/x:1"}, "dkr.ecr"),
        ({"image_uri": IMAGE.replace("us-west-2", "us-east-1")}, "region"),
        ({"build_args": ["NOEQUALS"]}, "KEY=VALUE"),
        ({"build_args": ["A=$(id)"]}, "shell characters"),
        ({"base_registries": ["evil.example.com"]}, "ECR registry"),
        ({"platform": "windows/amd64"}, "platform"),
    ],
)
def test_requests_are_checked(store, kwargs, message):
    runner = FakeRunner()
    args = {"context_dir": "app", "image_uri": IMAGE, "purpose": "p", **kwargs}
    out = tools(runner, store)["build_image"](**args)
    assert out["status"] == "rejected" and message in out["reason"]
    assert runner.calls == []


def test_defaults_and_arm():
    req = image_build.check_request(
        "app", IMAGE.rsplit(":", 1)[0], "us-west-2", platform="linux/arm64"
    )
    assert req["image_uri"].endswith(":latest") and "--platform linux/arm64" in req["flags"]
    request = image_build.start_build_input("p", "b", "r1/1.zip", req, "r1")
    assert request["environmentTypeOverride"] == "ARM_CONTAINER"


def test_lab_yaml_accepts_image_builds():
    schema = config.load_schema("lab")
    target = schema["properties"]["target"]["properties"]
    assert set(target["image_builds"]["required"]) == {"project", "bucket"}
