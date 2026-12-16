"""Endpoint overrides for non-public stages (#26)."""

import pytest
from test_judge import _report
from test_lab import BASE, CHARTER

from customer_agent_lab import config, lab
from customer_agent_lab.cloud.client import janitor_target
from customer_agent_lab.evidence import Masker
from customer_agent_lab.lambdas import endpoints, janitor
from customer_agent_lab.report import render
from customer_agent_lab.runner import Customer
from customer_agent_lab.tools.agentcore_backends import CodeInterpreterRunner
from customer_agent_lab.tools.api_exec import LocalSubprocessRunner

URL = "https://svc.example.com"


def test_check_accepts_https_and_rejects_the_rest():
    assert endpoints.check(None) == {} and endpoints.check({}) == {}
    assert endpoints.check({"sagemaker": URL}) == {"sagemaker": URL}
    with pytest.raises(endpoints.EndpointError, match="https"):
        endpoints.check({"sagemaker": "http://svc.example.com"})
    with pytest.raises(endpoints.EndpointError, match="service name"):
        endpoints.check({"Sage Maker": URL})


def test_env_var_names_follow_the_sdk_convention():
    # Named after the serviceId, not the CLI name (logs -> CloudWatch Logs).
    assert endpoints.env_vars({"sagemaker": URL, "bedrock-agentcore": URL, "logs": URL}) == {
        "AWS_ENDPOINT_URL_SAGEMAKER": URL,
        "AWS_ENDPOINT_URL_BEDROCK_AGENTCORE": URL,
        "AWS_ENDPOINT_URL_CLOUDWATCH_LOGS": URL,
    }
    assert endpoints.env_var("elbv2") == "AWS_ENDPOINT_URL_ELASTIC_LOAD_BALANCING_V2"
    # A model the SDK does not ship (#28) gives its own serviceId.
    assert endpoints.env_vars({"newsvc": URL}, {"newsvc": "New Service"}) == {
        "AWS_ENDPOINT_URL_NEW_SERVICE": URL
    }


class FakeBoto:
    def __init__(self):
        self.calls = []
        self.region_name = "us-west-2"

    def client(self, name, **kw):
        self.calls.append((name, kw))
        return name


def test_session_wrapper_overrides_only_listed_services():
    base = FakeBoto()
    session = endpoints.wrap(base, {"sagemaker": URL})
    session.client("sagemaker", region_name="us-west-2")
    session.client("s3")
    session.client("sagemaker", endpoint_url="https://explicit.example.com")
    assert base.calls == [
        ("sagemaker", {"region_name": "us-west-2", "endpoint_url": URL}),
        ("s3", {}),
        ("sagemaker", {"endpoint_url": "https://explicit.example.com"}),
    ]
    assert session.region_name == "us-west-2"  # everything else is delegated
    assert endpoints.wrap(base, {}) is base


def test_customer_with_endpoints_applies_to_commands_and_sessions():
    base = FakeBoto()
    customer = Customer(lambda: {"AWS_ACCESS_KEY_ID": "k"}, lambda: base)
    assert customer.with_endpoints({}) is customer
    wrapped = customer.with_endpoints({"eks": URL})
    assert wrapped.endpoint_env == {"AWS_ENDPOINT_URL_EKS": URL}
    wrapped.session().client("eks")
    assert base.calls == [("eks", {"endpoint_url": URL})]
    # Same-account AgentCore (no credentials) still gets the variables.
    assert Customer().with_endpoints({"eks": URL}).endpoint_env == {"AWS_ENDPOINT_URL_EKS": URL}


def test_cli_backends_get_the_endpoint_variables(tmp_path):
    env = {"AWS_ENDPOINT_URL_EKS": URL}
    local = LocalSubprocessRunner(tmp_path, lambda: {"AWS_ACCESS_KEY_ID": "k"}, "us-west-2", env)
    assert local._env()["AWS_ENDPOINT_URL_EKS"] == URL

    class FakeCI:
        def __init__(self):
            self.commands = []

        def start(self, **kw):
            pass

        def invoke(self, method, params):
            self.commands.append(params.get("command", ""))
            return {"stream": [{"result": {"structuredContent": {"exitCode": 0}}}]}

    fake = FakeCI()
    CodeInterpreterRunner("ci", "us-west-2", "us-west-2", client=fake, extra_env=env).run(
        ["aws", "eks", "list-clusters"], 60
    )
    assert f"AWS_ENDPOINT_URL_EKS={URL}" in fake.commands[-1]


def test_masker_hides_endpoint_url_and_host():
    masker = Masker()
    for value, placeholder in endpoints.mask_pairs({"eks": URL}):
        masker.add(value, placeholder)
    text = f"Could not connect to the endpoint URL: {URL}/clusters (svc.example.com)"
    assert masker.mask(text) == (
        "Could not connect to the endpoint URL: <endpoint:eks>/clusters (<endpoint-host:eks>)"
    )


def test_janitor_event_carries_overrides_and_lambda_applies_them(monkeypatch):
    product = {"target": {"regions": ["us-west-2"], "endpoint_overrides": {"sagemaker": URL}}}
    event = {"run_id": "20261215T000000Z-aaaaaa", **janitor_target(product)}
    assert event["endpoint_overrides"] == {"sagemaker": URL}

    seen = {}

    def fake_run(session, prefix, **kw):
        seen["session"] = session
        return {}

    monkeypatch.setattr(janitor, "run", fake_run)
    monkeypatch.setattr(janitor, "_target_session", lambda boto3, account: FakeBoto())
    janitor.handler(event, None)
    assert isinstance(seen["session"], endpoints.EndpointSession)
    with pytest.raises(endpoints.EndpointError):
        janitor.handler({**event, "endpoint_overrides": {"sagemaker": "http://x"}}, None)


def test_schema_rejects_non_https_overrides(tmp_path):
    (tmp_path / "guide.md").write_text("# Guide\n")
    bad = "stage: prod, endpoint_overrides: {eks: 'ftp://x'}}"
    lab_yaml = BASE.replace("docs/guide.md", "guide.md").replace("stage: prod}", bad)
    (tmp_path / "lab.yaml").write_text(lab_yaml + CHARTER)
    with pytest.raises(config.ValidationError, match="endpoint_overrides"):
        lab.bundle(lab.load(tmp_path), tmp_path / "inputs")


def test_report_lists_only_service_names():
    manifest = {
        "run_id": "20261215T000000Z-aaaaaa",
        "test": {"name": "t", "product": "p", "sha256": "0" * 64},
        "guide": [],
        "conditions": {
            "models": {"customer_agent": "m", "judge": "m"},
            "region": "us-west-2",
            "stage": "prod",
            "backend": "local",
            "endpoint_overrides": ["eks"],
        },
        "started_at": "s",
        "ended_at": "e",
        "outcome": {"status": "achieved", "summary": ""},
        "items": [],
    }
    text = render(manifest, _report([]))
    assert "- Endpoint overrides: eks" in text and URL not in text


def test_redact_masks_urls_and_hosts_in_janitor_results():
    result = {"error": f"Could not connect to the endpoint URL: {URL}/ (svc.example.com)"}
    assert endpoints.redact(result, {"eks": URL + "/"}) == {
        "error": "Could not connect to the endpoint URL: <endpoint:eks>/ (<endpoint-host:eks>)"
    }
    assert endpoints.redact(result, None) is result
