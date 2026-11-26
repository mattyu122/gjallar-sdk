"""Limits below what Gjallar may send are warned about, never refused.

The floors and the exact warning lines are pinned by
tests/vectors/network_floors.json, which the npm suite replays too
(typescript/tests/networkFloors.test.ts), so the lines stay byte-identical
across the two SDKs.
"""

from __future__ import annotations

import json
import logging
import pathlib

import pytest

from gjallar import GjallarAgent
from gjallar.harness import HarnessConfig
from gjallar.harness.floors import (
    NETWORK_FLOOR_BODY_BYTES,
    NETWORK_FLOOR_MESSAGE_BYTES,
    NETWORK_FLOOR_RATE_PER_MIN,
    network_floor_problems,
)

_VECTORS = json.loads(
    (pathlib.Path(__file__).parent / "vectors" / "network_floors.json").read_text(encoding="utf-8")
)
_CASES = _VECTORS["cases"]
_PREFIX = "[gjallar] "


def _floor_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.levelno == logging.WARNING and "Gjallar network floor" in r.getMessage()
    ]


def _agent(cfg: HarnessConfig | None) -> GjallarAgent:
    agent = GjallarAgent(name="Floors", capabilities=[{"id": "x", "name": "X"}])
    agent._harness_config = cfg
    return agent


def test_the_floors_match_the_shared_vectors():
    assert _VECTORS["rate_floor_per_min"] == NETWORK_FLOOR_RATE_PER_MIN
    assert _VECTORS["message_floor_bytes"] == NETWORK_FLOOR_MESSAGE_BYTES
    assert _VECTORS["body_floor_bytes"] == NETWORK_FLOOR_BODY_BYTES


@pytest.mark.parametrize("case", _CASES, ids=[c["why"] for c in _CASES])
def test_network_floor_problems_replays_the_vectors(case):
    problems = network_floor_problems(HarnessConfig(**case["config"]))

    assert [_PREFIX + p for p in problems] == case["warnings"]


@pytest.mark.parametrize("case", _CASES, ids=[c["why"] for c in _CASES])
def test_the_app_factory_logs_each_problem_once_and_still_builds(case, caplog):
    caplog.set_level(logging.WARNING, logger="gjallar")

    app = _agent(HarnessConfig(**case["config"])).create_app()

    assert app is not None
    assert _floor_lines(caplog) == case["warnings"]


def test_an_agent_on_default_limits_prints_no_floor_warning(caplog):
    caplog.set_level(logging.WARNING, logger="gjallar")

    _agent(None).create_app()
    _agent(HarnessConfig()).create_app()

    assert _floor_lines(caplog) == []


def test_a_low_limit_still_serves_requests(caplog):
    from fastapi.testclient import TestClient

    caplog.set_level(logging.WARNING, logger="gjallar")
    client = TestClient(_agent(HarnessConfig(rate_limit="1/sec")).create_app())

    assert client.get("/.well-known/gjallar.json").status_code == 200
    assert len(_floor_lines(caplog)) == 1
