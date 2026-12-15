"""Keep tests independent of lab.yaml files in the developer's parent directories."""

import os

import pytest

from customer_agent_lab import lab

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(autouse=True)
def _lab_ceiling(monkeypatch, tmp_path_factory):
    monkeypatch.setenv(
        lab.CEILING_ENV, os.pathsep.join([REPO_ROOT, str(tmp_path_factory.getbasetemp())])
    )
