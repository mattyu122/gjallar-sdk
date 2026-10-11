"""Tests for the simple `serve()` / `build_agent()` API.

Also covers the compat-re-export surface: `Capability`, `InvokeRequest`,
`InvokeResponse` must remain importable from the top-level `gjallar`
namespace because hand-written `GjallarAgent`-style agents depend on them.
"""

from __future__ import annotations

import contextlib
import logging

import pytest
from fastapi.testclient import TestClient

from gjallar import GjallarAgent, build_agent

# ---------------------------------------------------------------------------
# build_agent — shape, defaults, cap normalization
# ---------------------------------------------------------------------------


def _sync_handler(message: str) -> str:
    return f"sync: {message}"


async def _async_handler(message: str) -> str:
    return f"async: {message}"


async def _async_with_session(message: str, ctx) -> str:
    return f"async+ctx[{ctx.context_id}]: {message}"


def test_build_agent_returns_ahpagent_instance():
    agent = build_agent(
        name="Test",
        description="A test agent",
        capabilities=["menu_catalog"],
        handler=_sync_handler,
    )
    assert isinstance(agent, GjallarAgent)
    assert agent.name == "Test"
    assert agent.agent_id  # stable ID generated


def test_build_agent_normalizes_string_capabilities():
    agent = build_agent(
        name="Test",
        capabilities=["reservations", "menu_catalog"],
        handler=_sync_handler,
    )
    assert agent.capabilities == [
        {"id": "reservations", "name": "Reservations"},
        {"id": "menu_catalog", "name": "Menu Catalog"},
    ]


def test_build_agent_accepts_dict_capabilities():
    agent = build_agent(
        name="Test",
        capabilities=[{"id": "x", "name": "X", "description": "thing"}],
        handler=_sync_handler,
    )
    assert agent.capabilities[0]["id"] == "x"


def test_build_agent_rejects_invalid_capability_type():
    with pytest.raises(TypeError):
        build_agent(
            name="Test",
            capabilities=[42],  # type: ignore[list-item]
            handler=_sync_handler,
        )


def test_build_agent_rejects_dict_without_id():
    with pytest.raises(ValueError, match="missing 'id'"):
        build_agent(
            name="Test",
            capabilities=[{"name": "No ID"}],
            handler=_sync_handler,
        )


def test_build_agent_stable_ids_across_calls():
    a1 = build_agent(name="Same Name", handler=_sync_handler)
    a2 = build_agent(name="Same Name", handler=_sync_handler)
    assert a1.agent_id == a2.agent_id, "stable ID must be deterministic by name"


# ---------------------------------------------------------------------------
# Handler adapter — sync vs async, 1-arg vs 2-arg
# ---------------------------------------------------------------------------


def _post_a2a(client: TestClient, text: str) -> dict:
    """Hit the invoke endpoint with a canonical A2A message/send request."""
    resp = client.post(
        "/a2a",
        json={
            "jsonrpc": "2.0",
            "method": "message/send",
            "params": {
                "message": {
                    "role": "user",
                    "parts": [{"text": text, "mediaType": "text/plain"}],
                }
            },
            "id": "req-1",
        },
    )
    assert resp.status_code == 200
    return resp.json()


def test_sync_handler_wraps_correctly():
    agent = build_agent(auto_needs=False, gjallar_notice=False, name="Test", handler=_sync_handler)
    client = TestClient(agent.create_app())
    body = _post_a2a(client, "hi")
    artifacts = body["result"]["artifacts"]
    assert artifacts[0]["parts"][0]["text"] == "sync: hi"


def test_async_handler_wraps_correctly():
    agent = build_agent(auto_needs=False, gjallar_notice=False, name="Test", handler=_async_handler)
    client = TestClient(agent.create_app())
    body = _post_a2a(client, "hi")
    artifacts = body["result"]["artifacts"]
    assert artifacts[0]["parts"][0]["text"] == "async: hi"


def test_handler_with_session_receives_session():
    agent = build_agent(
        auto_needs=False, gjallar_notice=False, name="Test", handler=_async_with_session
    )
    client = TestClient(agent.create_app())
    body = _post_a2a(client, "hi")
    text = body["result"]["artifacts"][0]["parts"][0]["text"]
    assert text.startswith("async+ctx[")
    assert text.endswith("]: hi")


def test_handler_non_string_return_coerced():
    def numeric_handler(message: str) -> int:  # type: ignore[return-value]
        return 42  # noqa

    agent = build_agent(name="Test", handler=numeric_handler)
    client = TestClient(agent.create_app())
    body = _post_a2a(client, "hi")
    assert body["result"]["artifacts"][0]["parts"][0]["text"] == "42"


# ---------------------------------------------------------------------------
# End-to-end routes from a serve()-style build
# ---------------------------------------------------------------------------


def test_card_endpoint_served():
    agent = build_agent(
        name="Bella Italia",
        description="Italian restaurant",
        capabilities=["reservations"],
        handler=_sync_handler,
    )
    client = TestClient(agent.create_app())
    resp = client.get("/.well-known/gjallar.json")
    assert resp.status_code == 200
    card = resp.json()
    assert card["name"] == "Bella Italia"
    assert card["agent_id"] == agent.agent_id
    assert {c["id"] for c in card["capabilities"]} == {"reservations"}


def test_invoke_exception_returns_failure_envelope():
    def crash(message: str) -> str:
        raise RuntimeError("boom")

    agent = build_agent(name="Test", handler=crash)
    client = TestClient(agent.create_app())
    resp = client.post(
        "/a2a",
        json={
            "jsonrpc": "2.0",
            "method": "message/send",
            "params": {
                "message": {"role": "user", "parts": [{"text": "hi", "mediaType": "text/plain"}]}
            },
            "id": "req-1",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    # GjallarAgent server handles exceptions via status: failed. Our wrapper lets
    # them propagate to that handler — the key invariant is that the client
    # always gets a well-formed JSON-RPC envelope back, never a 500.
    assert body["jsonrpc"] == "2.0"
    assert "result" in body or "error" in body


# Note: on_signal / on_evaluate / handle_signal / handle_evaluate
# tests removed in 0.8.0 — those APIs no longer exist. Signal is
# server-side (computed by Gjallar from card metadata); self-eval is
# automatic via Gjallar's eval-prompt-through-message/send pattern.
# Operators wire ONLY a handler, nothing else.


# ---------------------------------------------------------------------------
# Port resolution: $PORT env var → 8080 fallback → explicit kwarg
# ---------------------------------------------------------------------------
#
# PaaS hosts (Render / Railway / Cloud Run / Heroku) inject $PORT and
# require the app to listen on it. serve() must respect this without
# the operator having to edit the deploy file — otherwise every existing
# gjallar_deploy.py silently fails on those platforms.
#
# Voyager case that drove this: ``PORT=8081 python gjallar_deploy.py``
# was ignored because serve()'s default was hardcoded to 8080. Anti-
# regression: serve() must honor $PORT when no explicit port kwarg is
# passed.


def _captured_uvicorn_args(monkeypatch, **serve_kwargs):
    """Run serve() with uvicorn.run mocked; return the kwargs it received.

    Lets us assert on the resolved port without actually binding a socket.
    """
    from unittest.mock import patch

    captured: dict = {}

    def fake_uvicorn_run(_app, **kwargs):  # noqa: ANN001
        captured.update(kwargs)

    async def _h(message: str) -> str:
        return "ok"

    with patch("uvicorn.run", fake_uvicorn_run):
        # The simple module imports uvicorn lazily inside serve(),
        # so we have to patch the real module attribute, not the one
        # imported into the simple namespace.
        import uvicorn

        with patch.object(uvicorn, "run", fake_uvicorn_run):
            from gjallar import serve

            serve(name="t", handler=_h, **serve_kwargs)
    return captured


def test_serve_reads_PORT_env_var_when_no_port_kwarg(monkeypatch):
    """``PORT=8081 python deploy.py`` must land the server on 8081 even
    if the deploy file doesn't pass ``port=`` to serve(). This is what
    makes PaaS deploys (Render / Railway / Cloud Run / Heroku) work.
    """
    monkeypatch.setenv("PORT", "8081")
    captured = _captured_uvicorn_args(monkeypatch)
    assert captured.get("port") == 8081, (
        f"serve() ignored $PORT (got port={captured.get('port')!r}); "
        "PaaS hosts that inject $PORT will fail with this regression"
    )


def test_serve_falls_back_to_8080_when_PORT_unset(monkeypatch):
    """Local docker / Fly.io / direct ``python gjallar_deploy.py`` runs
    have no $PORT — serve() should pick 8080 as the documented default.
    """
    monkeypatch.delenv("PORT", raising=False)
    captured = _captured_uvicorn_args(monkeypatch)
    assert captured.get("port") == 8080


def test_serve_explicit_port_kwarg_beats_PORT_env(monkeypatch):
    """If the operator passes ``port=9000`` explicitly, that wins over
    $PORT. Explicit > implicit.
    """
    monkeypatch.setenv("PORT", "8081")
    captured = _captured_uvicorn_args(monkeypatch, port=9000)
    assert captured.get("port") == 9000


def test_serve_friendly_error_on_non_integer_PORT(monkeypatch):
    """Operator typo / bad env file → non-integer $PORT. Raise a
    clear, actionable error instead of bubbling Python's cryptic
    ``invalid literal for int()`` trace that doesn't even mention
    PORT.
    """
    import pytest

    monkeypatch.setenv("PORT", "abc")

    async def _h(message: str) -> str:
        return "ok"

    from gjallar import serve

    with pytest.raises(ValueError, match="PORT environment variable must be an integer"):
        serve(name="t", handler=_h)


# ---------------------------------------------------------------------------
# Compat re-exports — Capability / InvokeRequest / InvokeResponse
#
# Existing GjallarAgent-style agents in the wild import these three names at the
# top level. They used to live in a legacy sibling package; we re-export
# them here so upgrading the library does not break those agents.
# ---------------------------------------------------------------------------


def test_capability_importable_from_top_level():
    from gjallar import Capability

    cap = Capability(id="reservations", name="Table Reservations")
    assert cap.id == "reservations"
    assert cap.name == "Table Reservations"
    assert cap.description == ""
    assert cap.tags == []


def test_invoke_request_importable_from_top_level():
    from gjallar import InvokeRequest

    req = InvokeRequest(message="hi", context_id="s-1")
    assert req.message == "hi"
    assert req.context_id == "s-1"


def test_invoke_response_importable_from_top_level():
    from gjallar import InvokeResponse

    resp = InvokeResponse(response="ok")
    assert resp.response == "ok"
    assert resp.context_id == ""


def test_ahpagent_imports_from_top_level():
    """Regression: verifies the full GjallarAgent + class-based-API import pattern
    used by every agent in deploy_agents/ still resolves.

    Signal / Evaluate / Report request models were removed in 0.10.0
    (signal is server-side; evaluate flows through message/send; outcomes
    are recorded silently). The class-based GjallarAgent + Capability +
    InvokeRequest/Response surface stays.
    """
    from gjallar import (  # noqa: F401  — import-only test
        Capability,
        GjallarAgent,
        InvokeRequest,
        InvokeResponse,
    )


# ---------------------------------------------------------------------------
# Compat decorator aliases — @agent.on_signal / on_evaluate / on_invoke
# ---------------------------------------------------------------------------


def test_on_invoke_accepts_legacy_invoke_request_shape():
    """Agents written with the legacy API use InvokeRequest → InvokeResponse.
    The adapter must translate to the runtime's (message, ctx) → str shape."""
    from gjallar import GjallarAgent, InvokeRequest, InvokeResponse
    from gjallar.models import AgentContext

    agent = GjallarAgent(name="T", capabilities=[{"id": "x"}])
    captured = {}

    @agent.on_invoke
    def handle(req: InvokeRequest) -> InvokeResponse:
        captured["message"] = req.message
        captured["context_id"] = req.context_id
        return InvokeResponse(response=f"echo: {req.message}", context_id=req.context_id)

    result = agent.handle_invoke("hello world", AgentContext(context_id="sess-99", task_id="t-1"))
    assert result == "echo: hello world"
    assert captured == {"message": "hello world", "context_id": "sess-99"}


def test_on_invoke_tolerates_plain_string_return():
    from gjallar import GjallarAgent
    from gjallar.models import AgentContext

    agent = GjallarAgent(name="T", capabilities=[{"id": "x"}])

    @agent.on_invoke
    def handle(req):
        return "just a string"

    assert agent.handle_invoke("hi", AgentContext(context_id="s")) == "just a string"


def test_signing_submodule_exposes_expected_surface():
    """The names the invocation-proof path actually reaches for.

    This used to also pin ``_sha256_hex`` and ``verify_signature``, for a
    consumer that no longer exists — ``deploy_agents/ahp_signing.py`` is gone,
    and nothing in any repo imported them. Both were removed on 2026-09-09:
    they had no caller here either, so the only thing keeping them compiling
    was this test. ``verify_signature`` in particular was a second, unused
    Ed25519 path sitting beside the one the harness really runs
    (``verify_invocation_proof``) — two implementations of the same primitive,
    one of them never exercised outside its own assertions.
    """
    import gjallar.signing as signing
    from gjallar.signing import (  # noqa: F401
        SignatureVerificationResult,
        _b64_decode,
        extract_ed25519_key_from_did,
        resolve_issuer_key,
        verify_invocation_proof,
    )

    assert not hasattr(signing, "verify_signature")
    assert not hasattr(signing, "_sha256_hex")


def test_legacy_health_routes_removed():
    """Both /gjallar/health and /health are removed; liveness is now
    inferred from a successful /.well-known/gjallar.json fetch."""
    from gjallar import GjallarAgent

    agent = GjallarAgent(name="T", capabilities=[{"id": "x"}])

    @agent.on_invoke
    def handle(req):
        return "ok"

    client = TestClient(agent.create_app())
    assert client.get("/gjallar/health").status_code == 404
    assert client.get("/health").status_code == 404
    # The canonical liveness path is now /.well-known/gjallar.json
    assert client.get("/.well-known/gjallar.json").status_code == 200


def test_build_app_alias_for_create_app():
    """Regression: agents in deploy_agents/ call agent.build_app()."""
    from gjallar import GjallarAgent

    agent = GjallarAgent(name="T", capabilities=[{"id": "x"}])

    @agent.on_invoke
    def handle(req):
        return "ok"

    app = agent.build_app()
    # The returned app is the same shape as create_app() produces — a
    # FastAPI instance with the Gjallar routes registered.
    from fastapi import FastAPI

    assert isinstance(app, FastAPI)
    # Both methods should produce equivalent route tables.
    assert {r.path for r in agent.create_app().routes} == {r.path for r in app.routes}


def test_build_agent_rejects_removed_on_signal_kwarg():
    """build_agent no longer accepts on_signal — removed in 0.8.0."""
    import pytest

    from gjallar import build_agent

    with pytest.raises(TypeError, match="on_signal"):
        build_agent(
            name="Test",
            handler=lambda m: "ok",
            on_signal=lambda req: {"volunteer": True, "confidence": 0.8},
        )


def test_build_agent_rejects_removed_on_evaluate_kwarg():
    """build_agent no longer accepts on_evaluate — removed in 0.8.0.
    Self-evaluation is now sent by Gjallar via message/send with a
    structured prompt; ``eval_llm`` answers it (see gjallar.evaluation)."""
    import pytest

    from gjallar import build_agent

    with pytest.raises(TypeError, match="on_evaluate"):
        build_agent(
            name="Test",
            handler=lambda m: "ok",
            on_evaluate=lambda req: {"confidence": 0.7, "can_handle": True},
        )


# --- iteration 1: public surface ---------------------------------------------


def test_public_exports_present():
    import gjallar

    for name in ("Capability", "CapabilitySpec", "Action", "HarnessConfig"):
        assert hasattr(gjallar, name), name


def test_probe_surface_is_gone():
    """0.20.0 removed the probe apparatus from the public API.

    Asserted explicitly so a re-export cannot quietly reintroduce a name whose
    whole premise — the operator grades their own exam — we rejected.
    """
    import gjallar

    for name in ("Probe", "Assertion", "CapabilityState"):
        assert not hasattr(gjallar, name), f"{name} must not be re-exported"
        assert name not in gjallar.__all__, f"{name} must not be in __all__"


def test_build_agent_accepts_security_kwargs():
    from gjallar import build_agent

    agent = build_agent(
        name="B",
        handler=lambda m: "ok",
        signature_mode="open",
        rate_limit="10/min",
        max_message_bytes=1000,
    )
    assert agent._harness_config.signature_mode == "open"
    assert agent._harness_config.rate_limit == "10/min"
    assert agent._harness_config.max_message_bytes == 1000


def test_rate_limit_none_disables_via_kwarg():
    from gjallar import build_agent

    agent = build_agent(name="B", handler=lambda m: "ok", rate_limit=None)
    assert agent._harness_config.rate_limit is None


def test_define_agent_wires_actions_public_url_and_brain():
    from gjallar import Action, define_agent

    agent = define_agent(
        name="Bella",
        public_url="https://bella.example.com",
        actions=[Action(id="menu", description="Show the menu")],
        brain=lambda m: "ok",
    )
    assert agent._harness_config.public_url == "https://bella.example.com"
    cap = agent.get_card("https://bella.example.com")["capabilities"][0]
    assert cap["id"] == "menu"
    assert cap["description"] == "Show the menu"


def test_build_agent_public_url_flows_into_harness_config():
    """public_url is how signature_mode='auto' reaches strict; without this
    kwarg the flagship serve()/build_agent() path could never enable
    enforcement, and guide 05's serve(public_url=...) snippet raised TypeError."""
    agent = build_agent(name="P", handler=_sync_handler, public_url="https://p.example.com")
    assert agent._harness_config.public_url == "https://p.example.com"


def test_serve_and_build_agent_accept_public_url_kwarg():
    import inspect

    from gjallar import serve

    assert "public_url" in inspect.signature(serve).parameters
    assert "public_url" in inspect.signature(build_agent).parameters


# ---------------------------------------------------------------------------
# public_url from the environment — GJALLAR_PUBLIC_URL fills in when neither
# the kwarg nor harness= names one, and an explicit value always wins.
# ---------------------------------------------------------------------------


def _gate_mode(agent) -> str:
    """The signature mode the running pipeline would actually enforce."""
    from gjallar.harness.signature import SignatureGate

    return SignatureGate(agent._harness_config, agent)._mode()


@contextlib.contextmanager
def _gjallar_log_records():
    """Collect records from the ``gjallar`` logger itself.

    ``caplog`` listens on the root logger, and ``serve()`` (exercised earlier in
    this file) sets ``propagate=False`` on ``gjallar`` so uvicorn's handlers
    never double-print. A handler on the logger sees the line either way.
    """
    records: list[logging.LogRecord] = []

    class _Collect(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    lg = logging.getLogger("gjallar")
    handler = _Collect()
    previous_level = lg.level
    lg.addHandler(handler)
    lg.setLevel(logging.INFO)
    try:
        yield records
    finally:
        lg.removeHandler(handler)
        lg.setLevel(previous_level)


def test_public_url_env_flips_gate_to_strict(monkeypatch):
    monkeypatch.setenv("GJALLAR_PUBLIC_URL", "https://env.example.com")
    with _gjallar_log_records() as records:
        agent = build_agent(name="E", handler=_sync_handler)
    assert agent._harness_config.public_url == "https://env.example.com"
    assert _gate_mode(agent) == "strict"
    env_lines = [r for r in records if "GJALLAR_PUBLIC_URL" in r.getMessage()]
    assert len(env_lines) == 1, "exactly one info line must name the env source"
    assert env_lines[0].levelno == logging.INFO
    assert "strict" in env_lines[0].getMessage()


def test_public_url_env_unset_leaves_gate_in_warn_mode(monkeypatch):
    """Unchanged behaviour: no public_url anywhere means warn, not strict."""
    monkeypatch.delenv("GJALLAR_PUBLIC_URL", raising=False)
    agent = build_agent(name="E", handler=_sync_handler)
    assert agent._harness_config.public_url is None
    assert _gate_mode(agent) == "warn"


def test_public_url_env_empty_string_counts_as_unset(monkeypatch):
    """``GJALLAR_PUBLIC_URL=`` must not flip to strict with an empty agentDid."""
    monkeypatch.setenv("GJALLAR_PUBLIC_URL", "")
    agent = build_agent(name="E", handler=_sync_handler)
    assert agent._harness_config.public_url is None
    assert _gate_mode(agent) == "warn"


def test_explicit_public_url_kwarg_beats_env(monkeypatch):
    monkeypatch.setenv("GJALLAR_PUBLIC_URL", "https://env.example.com")
    with _gjallar_log_records() as records:
        agent = build_agent(name="E", handler=_sync_handler, public_url="https://kwarg.example.com")
    assert agent._harness_config.public_url == "https://kwarg.example.com"
    assert not any("GJALLAR_PUBLIC_URL" in r.getMessage() for r in records), (
        "the env must not be consulted, let alone logged, when a kwarg is given"
    )


def test_public_url_via_harness_config_beats_env(monkeypatch):
    """define_agent(public_url=...) reaches build_agent through harness=, not
    the kwarg, so the env fallback must also defer to that route."""
    from gjallar import define_agent
    from gjallar.harness import HarnessConfig

    monkeypatch.setenv("GJALLAR_PUBLIC_URL", "https://env.example.com")
    via_define = define_agent(
        name="E", brain=_sync_handler, public_url="https://define.example.com"
    )
    assert via_define._harness_config.public_url == "https://define.example.com"

    via_harness = build_agent(
        name="E",
        handler=_sync_handler,
        harness=HarnessConfig(public_url="https://harness.example.com"),
    )
    assert via_harness._harness_config.public_url == "https://harness.example.com"


def test_public_url_env_reaches_define_agent_when_nothing_explicit(monkeypatch):
    from gjallar import define_agent

    monkeypatch.setenv("GJALLAR_PUBLIC_URL", "https://env.example.com")
    agent = define_agent(name="E", brain=_sync_handler)
    assert agent._harness_config.public_url == "https://env.example.com"
    assert _gate_mode(agent) == "strict"


def test_a_supplied_harness_keeps_its_task_health_when_an_option_is_applied():
    """Mirrors the npm rebuild test: applying an option to a supplied harness
    must not reset a field the option does not name."""
    from gjallar import HarnessConfig, TaskHealth

    off = build_agent(
        name="T",
        handler=lambda m: "ok",
        rate_limit="1/min",
        harness=HarnessConfig(task_health=None),
    )
    assert off._harness_config.task_health is None

    custom = HarnessConfig(task_health=TaskHealth(min_span_s=0))
    kept = build_agent(name="T", handler=lambda m: "ok", harness=custom)
    assert kept._harness_config.task_health == custom.task_health
