"""Service models for unreleased APIs (#28)."""

import io
import json

import boto3
import pytest
from test_endpoints import FakeBoto
from test_judge import _report
from test_lab import BASE, CHARTER

from customer_agent_lab import lab
from customer_agent_lab.cloud.client import janitor_target
from customer_agent_lab.lambdas import janitor, service_models
from customer_agent_lab.report import render
from customer_agent_lab.runner import Customer
from customer_agent_lab.tools.agentcore_backends import SERVICE_MODELS_DIR, CodeInterpreterRunner

MODEL = {
    "version": "2.0",
    "metadata": {
        "apiVersion": "2026-01-01",
        "endpointPrefix": "calfake",
        "protocol": "json",
        "jsonVersion": "1.1",
        "serviceId": "Cal Fake",
        "signatureVersion": "v4",
        "targetPrefix": "CalFake",
    },
    "operations": {
        "ListWidgets": {
            "name": "ListWidgets",
            "http": {"method": "POST", "requestUri": "/"},
            "input": {"shape": "Empty"},
            "output": {"shape": "Empty"},
        }
    },
    "shapes": {"Empty": {"type": "structure", "members": {}}},
}


def write_models(root, service="calfake", version="2026-01-01", model=None):
    d = root / service / version
    d.mkdir(parents=True, exist_ok=True)
    (d / "service-2.json").write_text(json.dumps(model or MODEL))
    (d / "paginators-1.json").write_text('{"pagination": {}}')
    return root


def test_check_reports_each_model(tmp_path):
    models = service_models.check(write_models(tmp_path / "models"))
    assert [(m["service"], m["api_version"], m["service_id"]) for m in models] == [
        ("calfake", "2026-01-01", "Cal Fake")
    ]
    assert len(models[0]["sha256"]) == 64


@pytest.mark.parametrize(
    "setup, match",
    [
        (lambda r: (r / "calfake" / "v1").mkdir(parents=True), "no model found"),
        (lambda r: write_models(r, version="v1"), "YYYY-MM-DD"),
        (lambda r: write_models(r, model={"metadata": {}, "operations": {}}), "serviceId"),
        (lambda r: (r / "README.md").write_text("x"), "is neither"),
        (
            lambda r: (write_models(r) / "calfake" / "2026-01-01" / "notes.txt").write_text("x"),
            "unexpected file",
        ),
        (
            lambda r: (write_models(r) / "calfake" / "2026-01-01" / "x-1.json").write_text("{"),
            "not valid JSON",
        ),
    ],
)
def test_check_rejects_bad_layouts(tmp_path, setup, match):
    root = tmp_path / "models"
    root.mkdir()
    setup(root)
    with pytest.raises(service_models.ServiceModelError, match=match):
        service_models.check(root)


def test_check_rejects_symlinks(tmp_path):
    root = write_models(tmp_path / "models")
    (root / "calfake" / "2026-01-01" / "waiters-2.json").symlink_to(tmp_path / "elsewhere.json")
    with pytest.raises(service_models.ServiceModelError, match="symlinks"):
        service_models.check(root)


def _test_dir(tmp_path, models_rel="models"):
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "guide.md").write_text("# Guide\n")
    text = BASE.replace("docs/guide.md", "guide.md").replace(
        "stage: prod}", f"stage: prod, service_models: {models_rel}}}"
    )
    (tmp_path / "lab.yaml").write_text(text + CHARTER)
    return tmp_path


def test_bundle_copies_models_with_sha256(tmp_path):
    test = _test_dir(tmp_path / "t")
    write_models(test / "models")
    dest = tmp_path / "inputs"
    settings = lab.bundle(lab.load(test), dest)
    assert settings["target"]["service_models"] == "service_models"
    assert (dest / "service_models" / "calfake" / "2026-01-01" / "service-2.json").is_file()
    files = {f["path"]: f for f in json.loads((dest / "sources.json").read_text())["files"]}
    assert len(files["service_models/calfake/2026-01-01/service-2.json"]["sha256"]) == 64
    lab.check_bundle(dest, lab.read_bundle(dest))


def test_bundle_check_rejects_a_bad_layout(tmp_path):
    test = _test_dir(tmp_path / "t")
    write_models(test / "models", version="latest")
    with pytest.raises(lab.LabError, match="YYYY-MM-DD"):
        lab.bundle(lab.load(test), tmp_path / "inputs")


def test_judge_only_files_cannot_hide_in_the_models(tmp_path):
    test = _test_dir(tmp_path / "t")
    write_models(test / "models")
    (test / "models" / "rubric.md").write_text("secret")
    (test / "lab.yaml").write_text((test / "lab.yaml").read_text() + "rubric: models/rubric.md\n")
    with pytest.raises(lab.LabError, match="Judge or the harness only"):
        lab.bundle(lab.load(test), tmp_path / "inputs")


def test_customer_with_models_sets_data_path_and_loader(tmp_path):
    root = write_models(tmp_path / "models")
    base = boto3.Session(region_name="us-west-2")
    customer = Customer(lambda: {}, lambda: base).with_target({}, root)
    assert customer.command_env() == {"AWS_DATA_PATH": str(root)}
    session = customer.session()
    client = session.client("calfake", endpoint_url="https://calfake.example.com")
    assert hasattr(client, "list_widgets")  # loaded from the custom model, no AWS call


def test_code_interpreter_installs_models_and_sets_data_path():
    class FakeCI:
        def __init__(self):
            self.calls = []

        def start(self, **kw):
            pass

        def invoke(self, method, params):
            self.calls.append((method, params))
            out = "/opt/work\n" if params.get("command") == "pwd" else ""
            return {"stream": [{"result": {"structuredContent": {"stdout": out, "exitCode": 0}}}]}

    fake = FakeCI()
    files = {"calfake/2026-01-01/service-2.json": b"{}"}
    runner = CodeInterpreterRunner(
        "ci", "us-west-2", "us-west-2", client=fake, service_models=files
    )
    runner.run(["aws", "calfake", "help"], 60)
    written = [p["content"][0]["path"] for m, p in fake.calls if m == "writeFiles"]
    assert written == [f"{SERVICE_MODELS_DIR}/calfake/2026-01-01/service-2.json"]
    assert f"AWS_DATA_PATH=/opt/work/{SERVICE_MODELS_DIR}" in fake.calls[-1][1]["command"]


class FakeS3:
    def __init__(self, objects):
        self.objects = objects
        self.got = []

    def get_object(self, Bucket, Key):
        self.got.append(Key)
        return {"Body": io.BytesIO(self.objects[Key])}

    def download_file(self, bucket, key, path):
        self.got.append(key)
        with open(path, "wb") as f:
            f.write(self.objects[key])


RUN = "20261216T000000Z-abcdef"


def test_janitor_lambda_loads_the_runs_models(monkeypatch, tmp_path):
    prefix = f"runs/{RUN}/inputs/"
    rel = "service_models/calfake/2026-01-01/service-2.json"
    s3 = FakeS3(
        {
            prefix + "sources.json": json.dumps(
                {"files": [{"path": "service_models/"}, {"path": rel, "sha256": "0" * 64}]}
            ).encode(),
            prefix + rel: json.dumps(MODEL).encode(),
        }
    )

    class FakeBoto3:
        @staticmethod
        def client(name):
            return s3

    added = []
    monkeypatch.setenv("CAL_BUCKET", "bucket")
    monkeypatch.setattr(
        service_models, "add_to_session", lambda session, d: added.append(d) or session
    )
    monkeypatch.setattr(janitor, "Path", lambda p: tmp_path / p.lstrip("/"))
    janitor._load_run_models(FakeBoto3, FakeBoto(), RUN)
    assert s3.got == [prefix + "sources.json", prefix + rel]
    assert (added[0] / "calfake" / "2026-01-01" / "service-2.json").is_file()
    with pytest.raises(ValueError, match="run_id"):
        janitor._load_run_models(FakeBoto3, FakeBoto(), "../other")


def test_fetch_rejects_keys_outside_the_layout(tmp_path):
    with pytest.raises(service_models.ServiceModelError, match="unexpected key"):
        service_models.fetch(FakeS3({}), "b", "p/", ["../../x/y/z"], tmp_path)


def test_janitor_event_and_handler_flag(monkeypatch):
    product = {"target": {"regions": ["us-west-2"], "service_models": "service_models"}}
    event = {"run_id": RUN, **janitor_target(product)}
    assert event["service_models"] is True
    loaded = []
    monkeypatch.setattr(janitor, "_target_session", lambda boto3, account: FakeBoto())
    monkeypatch.setattr(janitor, "_load_run_models", lambda b, s, r: loaded.append(r))
    monkeypatch.setattr(janitor, "run", lambda session, prefix, **kw: {})
    janitor.handler(event, None)
    janitor.handler({"sweep": True, "service_models": True}, None)  # sweeps have no run
    assert loaded == [RUN]


def test_report_names_services_and_versions_only():
    manifest = {
        "run_id": RUN,
        "test": {"name": "t", "product": "p", "sha256": "0" * 64},
        "guide": [],
        "conditions": {
            "models": {"customer_agent": "m", "judge": "m"},
            "region": "us-west-2",
            "stage": "prod",
            "backend": "local",
            "service_models": [
                {"service": "calfake", "api_version": "2026-01-01", "sha256": "0" * 64}
            ],
        },
        "started_at": "s",
        "ended_at": "e",
        "outcome": {"status": "achieved", "summary": ""},
        "items": [],
    }
    text = render(manifest, _report([]))
    assert "- Service models: calfake (2026-01-01)" in text and "0" * 64 not in text


def test_a_provided_model_file_is_laid_out(tmp_path):
    test = _test_dir(tmp_path / "t", "calfake-2026-01-01.normal.json")
    (test / "calfake-2026-01-01.normal.json").write_text(json.dumps(MODEL))
    dest = tmp_path / "inputs"
    settings = lab.bundle(lab.load(test), dest)
    assert settings["target"]["service_models"] == "service_models"
    laid_out = dest / "service_models" / "calfake" / "2026-01-01" / "service-2.json"
    assert json.loads(laid_out.read_text()) == MODEL
    lab.check_bundle(dest, lab.read_bundle(dest))
    sources = json.loads((dest / "sources.json").read_text())["files"]
    assert {"path": "service_models/", "source": "calfake-2026-01-01.normal.json"} in sources


def test_a_directory_may_mix_provided_files_and_the_botocore_layout(tmp_path):
    root = write_models(tmp_path / "models", service="other")
    (root / "calfake-2026-01-01.normal.json").write_text(json.dumps(MODEL))
    other = {**MODEL, "metadata": {**MODEL["metadata"], "serviceId": "Other"}}
    (root / "other" / "2026-01-01" / "service-2.json").write_text(json.dumps(other))
    assert sorted(m["service"] for m in service_models.check(root)) == ["calfake", "other"]
    assert "calfake/2026-01-01/service-2.json" in service_models.files(root)


@pytest.mark.parametrize(
    ("name", "content", "reason"),
    [
        ("calfake.normal.json", MODEL, "is not <service>-<YYYY-MM-DD>"),
        ("calfake-2025-01-01.normal.json", MODEL, "apiVersion 2026-01-01"),
        ("calfake-2026-01-01.normal.json", {"operations": {}}, "serviceId"),
    ],
)
def test_provided_file_errors(tmp_path, name, content, reason):
    (tmp_path / name).write_text(json.dumps(content))
    with pytest.raises(service_models.ServiceModelError, match=reason):
        service_models.check(tmp_path / name)


def test_two_files_for_the_same_model_are_rejected(tmp_path):
    root = write_models(tmp_path / "models")
    (root / "calfake-2026-01-01.normal.json").write_text(json.dumps(MODEL))
    with pytest.raises(service_models.ServiceModelError, match="two files"):
        service_models.check(root)
