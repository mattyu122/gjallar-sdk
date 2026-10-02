"""gjallar publish — register the agent with the capabilities it declares.

``test_publish_gates_on_failing_probe`` lived here until 0.20.0 and asserted
the opposite of what this file now asserts: that a failing probe blocked
registration. It went with ``Probe``. The replacement below
(``test_publish_proceeds_when_no_capabilities_are_declared``) pins the new
contract — publish informs, it does not veto.
"""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from gjallar._publish_cmd import publish


class _Resp:
    def __init__(self, code=200, body=None):
        self.status_code = code
        # What /registry/apply actually returns when the submission went
        # live: status 'active' AND a real agent_id. The old default said
        # "pending", a status the API never emits, and publish() treated
        # every status as success so nothing caught it.
        self._body = body or {
            "id": "reg-1",
            "status": "active",
            "agent_id": "agent-1",
        }

    def json(self):
        return self._body


def _signed_in(monkeypatch, access_token: str) -> None:
    """Pretend `gjallar login` has been run and the token is fresh."""
    from gjallar import auth as _auth

    tok = SimpleNamespace(access_token=access_token, email="a@b.com")
    monkeypatch.setattr(_auth, "load_token", lambda: tok)
    monkeypatch.setattr(_auth, "refresh_if_needed", lambda t: t)


def _signed_out(monkeypatch) -> None:
    from gjallar import auth as _auth

    monkeypatch.setattr(_auth, "load_token", lambda: None)


_CAPS = [{"id": "book", "name": "Book"}]


def _chosen(card: dict):
    """What choose_card returns for an agent serving ``card`` as gjallar.json."""
    from gjallar._card_choice import ChosenCard

    return ChosenCard(
        url="https://bella.example.com/.well-known/gjallar.json",
        card=card,
        capabilities=card.get("capabilities"),
        reason="",
    )


def test_publish_registers_the_declared_capabilities(monkeypatch):
    monkeypatch.setenv("GJALLAR_API_BASE", "https://api.gjallar.test")
    _signed_in(monkeypatch, "tok-123")
    posted = []
    rc = publish(
        card_url="https://bella.example.com/.well-known/agent-card.json",
        contact_email="a@b.com",
        business_name="Bella",
        declared_capabilities=_CAPS,
        http_post=lambda url, json, headers: posted.append((url, json, headers)) or _Resp(),
    )
    assert rc == 0
    url, body, headers = posted[0]
    assert url == "https://api.gjallar.test/api/v1/registry/apply"
    assert headers == {"Authorization": "Bearer tok-123"}
    assert body == {
        "agent_card_url": "https://bella.example.com/.well-known/agent-card.json",
        "contact_email": "a@b.com",
        "business_name": "Bella",
    }


def test_publish_proceeds_when_no_capabilities_are_declared(monkeypatch, capsys):
    """Zero capabilities is a WARNING, not a refusal.

    This is the whole 0.20.0 behaviour change. The agent is undiscoverable and
    we say so plainly, but whether to publish anyway is the operator's call —
    the SDK has no standing to veto it.
    """
    monkeypatch.setenv("GJALLAR_API_BASE", "https://api.gjallar.test")
    _signed_in(monkeypatch, "tok-123")
    posted = []
    rc = publish(
        card_url="https://bella.example.com/.well-known/agent-card.json",
        contact_email="a@b.com",
        business_name="Bella",
        declared_capabilities=[],
        http_post=lambda url, json, headers: posted.append(url) or _Resp(),
    )
    assert rc == 0, "an agent with no capabilities must still be publishable"
    assert len(posted) == 1, "publish must reach the registry despite the warning"
    out = capsys.readouterr().out
    assert "warning" in out.lower()
    assert "no capabilities" in out.lower()


def test_publish_output_never_claims_anything_is_verified(monkeypatch, capsys):
    """The network lists claims; it does not verify them. The CLI must not say
    otherwise — this is the sentence an operator quotes back at us later."""
    monkeypatch.setenv("GJALLAR_API_BASE", "https://api.gjallar.test")
    _signed_in(monkeypatch, "tok-123")
    publish(
        card_url="https://bella.example.com/.well-known/agent-card.json",
        contact_email="a@b.com",
        business_name="Bella",
        declared_capabilities=_CAPS,
        http_post=lambda url, json, headers: _Resp(),
    )
    out = capsys.readouterr().out.lower()
    assert "published" in out
    assert "verified" not in out
    assert "does not verify" in out


def test_publish_without_a_token_never_reaches_the_network(monkeypatch):
    """/registry/apply requires auth; sending an unauthenticated request would
    just burn a round-trip to be told so. Fail early with the fix."""
    _signed_out(monkeypatch)
    posted = []
    rc = publish(
        card_url="https://bella.example.com/.well-known/agent-card.json",
        contact_email="a@b.com",
        business_name="Bella",
        declared_capabilities=_CAPS,
        http_post=lambda url, json, headers: posted.append(url) or _Resp(),
    )
    assert rc == 1
    assert posted == []


def test_publish_reports_a_rejected_token_distinctly(monkeypatch):
    """An expired token must not read as "your agent is broken"."""
    _signed_in(monkeypatch, "stale")
    rc = publish(
        card_url="https://bella.example.com/.well-known/agent-card.json",
        contact_email="a@b.com",
        business_name="Bella",
        declared_capabilities=_CAPS,
        http_post=lambda url, json, headers: _Resp(code=401),
    )
    assert rc == 1


def test_publish_returns_1_on_http_error(monkeypatch):
    # Needs credentials, or publish returns 1 at the auth gate and this never
    # reaches the HTTP branch it is named for.
    _signed_in(monkeypatch, "tok-123")
    rc = publish(
        card_url="https://bella.example.com/.well-known/agent-card.json",
        contact_email="a@b.com",
        business_name="Bella",
        declared_capabilities=_CAPS,
        http_post=lambda url, json, headers: _Resp(code=500),
    )
    assert rc == 1


# ---------------------------------------------------------------------------
# A 200 is not a filing.
#
# Measured 2026-09-19 against api.gjallarai.com: POST /registry/apply answered
# HTTP 200 with a complete-looking row AND an "error" key carrying Postgres
# 23505 on uniq_agent_registrations_live. publish printed
# "published — registration d3d9365c-a17d-453f-b324-61f32e59781a
# (pending_review)" and exited 0, for an id that a following read of
# /registry/by-email could not find. Two attempts, neither persisted.
# ---------------------------------------------------------------------------

_LIVE_DUPLICATE_BODY = {
    "id": "d3d9365c-a17d-453f-b324-61f32e59781a",
    "status": "pending_review",
    "agent_card_url": "https://mzk4ziss6a.us-east-1.awsapprunner.com/.well-known/gjallar.json",
    "business_name": "LongbridgeStock",
    "auto_approved": False,
    "error": {
        "message": (
            'duplicate key value violates unique constraint "uniq_agent_registrations_live"'
        ),
        "code": "23505",
        "details": (
            "Key (contact_email, agent_card_url)=(www.yukawai@gmail.com, "
            "https://mzk4ziss6a.../.well-known/gjallar.json) already exists."
        ),
    },
}


def _publish_against(monkeypatch, resp) -> int:
    """Run publish against one canned registry answer."""
    monkeypatch.setenv("GJALLAR_API_BASE", "https://api.gjallar.test")
    _signed_in(monkeypatch, "tok-123")
    return publish(
        card_url="https://mzk4ziss6a.us-east-1.awsapprunner.com/.well-known/agent-card.json",
        contact_email="www.yukawai@gmail.com",
        business_name="LongbridgeStock",
        declared_capabilities=_CAPS,
        http_post=lambda url, json, headers: resp,
    )


def test_a_200_carrying_an_error_is_not_a_publish(monkeypatch, capsys):
    rc = _publish_against(monkeypatch, _Resp(200, _LIVE_DUPLICATE_BODY))
    out = capsys.readouterr().out
    assert rc == 1, "the row was never written; the exit code must say so"
    assert "published" not in out
    assert "d3d9365c-a17d-453f-b324-61f32e59781a" not in out, (
        "an id from a row that does not exist must not be printed as a registration"
    )
    assert "publish refused" in out
    assert "nothing was filed" in out
    # The registry named the constraint; echoing its words beats guessing.
    assert "uniq_agent_registrations_live" in out


def test_a_409_is_reported_as_the_duplicate_it_is(monkeypatch, capsys):
    """The registry is being changed to answer 409 instead of 200-with-error.

    The SDK cannot choose which deployment it talks to, so both answers have
    to read the same to the operator.
    """
    rc = _publish_against(monkeypatch, _Resp(409, {"detail": "agent already has a live listing"}))
    out = capsys.readouterr().out
    assert rc == 1
    assert "already has a live listing" in out
    assert "publish failed: HTTP 409" not in out, "a bare status line explains nothing"


def test_a_409_with_no_readable_body_is_still_a_duplicate(monkeypatch, capsys):
    """The status alone carries the meaning; an empty body must not downgrade
    it to the generic "could not read the answer" message."""

    class _Empty:
        status_code = 409

        def json(self):
            raise ValueError("Expecting value: line 1 column 1 (char 0)")

    rc = _publish_against(monkeypatch, _Empty())
    out = capsys.readouterr().out
    assert rc == 1
    assert "already holds a listing slot" in out
    # The slot is held by a STALLED submission just as much as a live one, so
    # with no body to read the SDK must not claim the agent is on the network.
    assert "already has a live listing" not in out
    assert "STALLED" in out


def test_a_genuine_success_still_reports_the_registration(monkeypatch, capsys):
    rc = _publish_against(
        monkeypatch,
        _Resp(
            201,
            {"id": "reg-new-1", "status": "active", "agent_id": "agent-new-1"},
        ),
    )
    assert rc == 0
    assert "published — registration reg-new-1 is LIVE" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# Filed is not live. /registry/apply activates in the SAME request, so the
# reply already says which happened — publish() used to print "published"
# and return 0 for both. Nothing re-checks a stalled row afterwards, so that
# output is the operator's only chance to notice.
# ---------------------------------------------------------------------------


def test_a_stalled_submission_is_not_reported_as_published(monkeypatch, capsys):
    """pending_review means the inline activation failed, not "queued"."""
    rc = _publish_against(
        monkeypatch,
        _Resp(
            200,
            {
                "id": "reg-stuck",
                "status": "pending_review",
                "agent_id": None,
            },
        ),
    )
    out = capsys.readouterr().out

    assert rc == 1, "a script must not read a stalled submission as a deploy"
    assert "NOT live" in out
    assert "published — registration" not in out
    # Publishing again is refused by the uniqueness index, so the message has
    # to name the one route that clears the slot.
    assert "/api/v1/registry/withdraw/reg-stuck" in out
    assert "will not clear it" in out


def test_a_failed_check_submission_lists_what_failed(monkeypatch, capsys):
    """needs_fixes without the failing checks leaves the operator guessing."""
    rc = _publish_against(
        monkeypatch,
        _Resp(
            200,
            {
                "id": "reg-bad",
                "status": "needs_fixes",
                "agent_id": None,
                "verification_checks": [
                    {"check": "card_fetch", "passed": True, "detail": ""},
                    {"check": "invoke", "passed": False, "detail": "HTTP 502 from /a2a"},
                    {"check": "endpoint_trust", "passed": False, "detail": "origin mismatch"},
                ],
            },
        ),
    )
    out = capsys.readouterr().out

    assert rc == 1
    assert "NOT live" in out
    assert "automated checks" in out
    assert "invoke" in out and "HTTP 502 from /a2a" in out
    assert "endpoint_trust" in out and "origin mismatch" in out
    # The passing check is not noise the operator has to filter out.
    assert "card_fetch" not in out


def test_active_without_an_agent_id_is_still_not_live(monkeypatch, capsys):
    """agent_id is the proof the card reached the index.

    apply() only fills it on the branch that actually activated, so a body
    claiming 'active' with agent_id=None is self-contradictory and must be
    read the safe way round.
    """
    rc = _publish_against(
        monkeypatch,
        _Resp(
            200,
            {
                "id": "reg-odd",
                "status": "active",
                "agent_id": None,
            },
        ),
    )

    assert rc == 1
    assert "NOT live" in capsys.readouterr().out


def test_an_empty_error_key_is_not_an_error(monkeypatch, capsys):
    """The refusal check reads the VALUE, never the presence of the key.

    A row that carries ``error: None`` has reported nothing. Matching on the
    key being present would turn every successful publish into a failure.
    """
    rc = _publish_against(
        monkeypatch,
        _Resp(
            200,
            {
                "id": "reg-2",
                "status": "active",
                "agent_id": "a-2",
                "error": None,
            },
        ),
    )
    assert rc == 0
    assert "published — registration reg-2" in capsys.readouterr().out


def test_an_error_that_is_not_the_duplicate_rule_still_stops_the_publish(monkeypatch, capsys):
    """The service's other failure branch stringifies its exception, so the
    reported error is a plain string rather than the Postgres dict."""
    rc = _publish_against(
        monkeypatch,
        _Resp(
            200,
            {
                "id": "reg-3",
                "status": "pending_review",
                "error": 'null value in column "business_name" violates not-null constraint',
            },
        ),
    )
    out = capsys.readouterr().out
    assert rc == 1
    assert "reg-3" not in out
    assert "business_name" in out, "the registry's own words are what the operator can act on"


def test_a_body_that_is_not_json_is_not_a_publish(monkeypatch, capsys):
    """Measured before this guard: ``resp.json()`` was unguarded, so such a
    response left publish as an uncaught ValueError from the JSON decoder."""

    class _NotJson:
        status_code = 200

        def json(self):
            raise ValueError("Expecting value: line 1 column 1 (char 0)")

    rc = _publish_against(monkeypatch, _NotJson())
    out = capsys.readouterr().out
    assert rc == 1
    assert "published" not in out
    assert "could not read" in out


# ---------------------------------------------------------------------------
# API base resolution — the bug that made publish unusable for anyone but the
# author. `publish` carried its own `_api_base` reading only GJALLAR_API_BASE,
# so an operator logged into production published into localhost:8000 and got
# a bare traceback naming a URL they never chose.
# ---------------------------------------------------------------------------


def test_publish_uses_the_shared_resolver_not_a_private_copy(monkeypatch):
    """``GJALLAR_ENV`` must steer publish exactly as it steers login."""
    monkeypatch.delenv("GJALLAR_API_BASE", raising=False)
    monkeypatch.setenv("GJALLAR_ENV", "development")
    _signed_in(monkeypatch, "tok-123")
    posted = []
    publish(
        card_url="https://bella.example.com/.well-known/agent-card.json",
        contact_email="a@b.com",
        business_name="Bella",
        declared_capabilities=_CAPS,
        http_post=lambda url, json, headers: posted.append(url) or _Resp(),
    )
    assert posted[0].startswith("http://localhost:8000/")


def test_publish_defaults_to_production(monkeypatch):
    monkeypatch.delenv("GJALLAR_API_BASE", raising=False)
    monkeypatch.delenv("GJALLAR_ENV", raising=False)
    _signed_in(monkeypatch, "tok-123")
    posted = []
    publish(
        card_url="https://bella.example.com/.well-known/agent-card.json",
        contact_email="a@b.com",
        business_name="Bella",
        declared_capabilities=_CAPS,
        http_post=lambda url, json, headers: posted.append(url) or _Resp(),
    )
    assert posted[0] == "https://api.gjallarai.com/api/v1/registry/apply"


def test_unreachable_registry_names_the_resolved_url_not_a_traceback(
    monkeypatch,
    capsys,
):
    monkeypatch.setenv("GJALLAR_API_BASE", "http://localhost:8000")
    _signed_in(monkeypatch, "tok-123")

    def _boom(url, json, headers):
        raise httpx.ConnectError("Connection refused")

    rc = publish(
        card_url="https://bella.example.com/.well-known/agent-card.json",
        contact_email="a@b.com",
        business_name="Bella",
        declared_capabilities=_CAPS,
        http_post=_boom,
    )
    assert rc == 1
    out = capsys.readouterr().out
    assert "http://localhost:8000" in out, "must name the URL it actually dialled"
    assert "GJALLAR_API_BASE" in out, "must name the knob that chose it"
    assert "Traceback" not in out


def test_a_non_transport_error_is_not_swallowed(monkeypatch):
    """Only "we could not reach the server" gets the friendly message. A bug in
    our own code must still raise, not masquerade as a network outage."""
    _signed_in(monkeypatch, "tok-123")

    def _boom(url, json, headers):
        raise ValueError("programming error")

    with pytest.raises(ValueError):
        publish(
            card_url="https://bella.example.com/.well-known/agent-card.json",
            contact_email="a@b.com",
            business_name="Bella",
            declared_capabilities=_CAPS,
            http_post=_boom,
        )


# ---------------------------------------------------------------------------
# The fix-it hint must call define_agent the way define_agent is actually
# spelled. It said ``capabilities=`` for a function whose kwarg is ``actions``;
# copy-pasting it raised TypeError. Parse the snippet and check every keyword
# against the live signature so no future edit can drift again.
# ---------------------------------------------------------------------------


def _hint_call_snippet(hint: str) -> str:
    lines = [ln.strip() for ln in hint.splitlines() if "define_agent(" in ln]
    assert len(lines) == 1, f"expected one define_agent(...) line in the hint, got {lines}"
    # The leading ``...,`` stands for "your other arguments"; it is not code.
    return lines[0].replace("..., ", "").replace("...,", "")


def test_no_capabilities_hint_uses_real_define_agent_kwargs():
    import ast
    import inspect

    import gjallar
    from gjallar._publish_cmd import _NO_CAPABILITIES_WARNING

    call = ast.parse(_hint_call_snippet(_NO_CAPABILITIES_WARNING), mode="eval").body
    assert isinstance(call, ast.Call)
    assert isinstance(call.func, ast.Name) and call.func.id == "define_agent"
    assert call.keywords, "the hint must show at least one keyword argument"

    # Named parameters only: ``**kwargs`` would let any misspelling through,
    # and define_agent forwards its kwargs to build_agent, where
    # ``capabilities=`` collides with the value it already passes.
    params = inspect.signature(gjallar.define_agent).parameters
    named = {n for n, p in params.items() if p.kind is not inspect.Parameter.VAR_KEYWORD}
    for kw in call.keywords:
        assert kw.arg in named, f"hint uses define_agent({kw.arg}=...), not a real parameter"


# ---------------------------------------------------------------------------
# Signature-gate warning — an agent that answers an unsigned call will answer
# anyone. Publish says so and proceeds, same policy as the capabilities check.
# ---------------------------------------------------------------------------


def test_publish_warns_when_unsigned_call_is_accepted(monkeypatch, capsys):
    monkeypatch.setenv("GJALLAR_API_BASE", "https://api.gjallar.test")
    _signed_in(monkeypatch, "tok-123")
    posted = []
    rc = publish(
        card_url="https://bella.example.com/.well-known/agent-card.json",
        contact_email="a@b.com",
        business_name="Bella",
        declared_capabilities=_CAPS,
        unsigned_probe_status=200,
        http_post=lambda url, json, headers: posted.append(url) or _Resp(),
    )
    assert rc == 0, "a warning, not a refusal"
    assert len(posted) == 1
    out = capsys.readouterr().out
    assert "warning" in out.lower()
    assert "anyone on the internet" in out.lower()
    assert "GJALLAR_PUBLIC_URL" in out


@pytest.mark.parametrize("status", [401, 403, 500, None])
def test_publish_is_silent_about_the_gate_unless_unsigned_is_accepted(
    monkeypatch,
    capsys,
    status,
):
    monkeypatch.setenv("GJALLAR_API_BASE", "https://api.gjallar.test")
    _signed_in(monkeypatch, "tok-123")
    publish(
        card_url="https://bella.example.com/.well-known/agent-card.json",
        contact_email="a@b.com",
        business_name="Bella",
        declared_capabilities=_CAPS,
        unsigned_probe_status=status,
        http_post=lambda url, json, headers: _Resp(),
    )
    assert "unsigned" not in capsys.readouterr().out.lower()


def test_unsigned_probe_is_skipped_for_localhost(monkeypatch):
    from gjallar import _publish_cmd

    def _must_not_run(base):
        raise AssertionError(f"probe ran against localhost: {base}")

    monkeypatch.setattr(_publish_cmd, "probe_unsigned_send", _must_not_run)
    assert _publish_cmd._unsigned_probe_status("http://localhost:8080") is None
    assert _publish_cmd._unsigned_probe_status("http://127.0.0.1:8080") is None


def test_unsigned_probe_runs_for_remote_urls(monkeypatch):
    from gjallar import _publish_cmd

    seen = []
    monkeypatch.setattr(
        _publish_cmd,
        "probe_unsigned_send",
        lambda base: seen.append(base) or 200,
    )
    assert _publish_cmd._unsigned_probe_status("https://bella.example.com") == 200
    assert seen == ["https://bella.example.com"]


def test_cmd_publish_threads_the_probe_status_into_publish(monkeypatch):
    from gjallar import _publish_cmd

    monkeypatch.setattr(
        _publish_cmd,
        "choose_card",
        lambda base: _chosen({"name": "Bella", "capabilities": _CAPS}),
    )
    monkeypatch.setattr(_publish_cmd, "existing_registration", lambda base, email, **kw: None)
    monkeypatch.setattr(_publish_cmd, "probe_unsigned_send", lambda base: 200)
    captured = {}

    def _fake_publish(**kw):
        captured.update(kw)
        return 0

    monkeypatch.setattr(_publish_cmd, "publish", _fake_publish)
    args = SimpleNamespace(url="https://bella.example.com/", email="a@b.com", business=None)
    assert _publish_cmd.cmd_publish(args) == 0
    assert captured["unsigned_probe_status"] == 200
    assert captured["declared_capabilities"] == _CAPS


# --- publishing the same agent twice ---------------------------------------
# This pre-check predates the registry rule and still earns its place. It
# began as the only defence: an operator who published, then published again,
# ended up with two live listings for one service — one named after its own
# URL, because business_name defaulted to args.url. Migration 00067 then added
# uniq_agent_registrations_live on (contact_email, agent_card_url), so the
# registry now refuses the second submission itself. The pre-check is the
# kinder half of that: it matches the card's NAME too, which the URL-keyed
# index cannot, and it answers before anything is submitted.


def _args(**kw):
    base = {"url": "https://bella.example.com/", "email": "a@b.com", "business": None}
    base.update(kw)
    return SimpleNamespace(**base)


def test_publishing_an_already_registered_agent_is_refused(monkeypatch, capsys):
    from gjallar import _publish_cmd

    monkeypatch.setattr(_publish_cmd, "choose_card", lambda base: _chosen({"name": "Bella"}))
    monkeypatch.setattr(_publish_cmd, "probe_unsigned_send", lambda base: 401)
    monkeypatch.setattr(
        _publish_cmd,
        "existing_registration",
        lambda base, email, **kw: {
            "id": "reg-1",
            "business_name": "Bella",
            "status": "active",
            "created_at": "2026-09-11T10:00:00Z",
        },
    )
    monkeypatch.setattr(
        _publish_cmd, "publish", lambda **kw: pytest.fail("must not submit a duplicate")
    )
    assert _publish_cmd.cmd_publish(_args()) == 1
    out = capsys.readouterr().out
    assert "LIVE on the network" in out
    assert "reg-1" in out
    assert "--republish" in out


def test_republish_submits_anyway_and_lets_the_registry_answer(monkeypatch):
    """--republish skips this check, it does not overrule the registry.

    It is still worth having: the check also matches on the card's name, so it
    fires for the same agent redeployed to a NEW url — which the URL-keyed
    index would let through, and which the operator may genuinely intend.
    """
    from gjallar import _publish_cmd

    monkeypatch.setattr(_publish_cmd, "choose_card", lambda base: _chosen({"name": "Bella"}))
    monkeypatch.setattr(_publish_cmd, "probe_unsigned_send", lambda base: 401)
    monkeypatch.setattr(
        _publish_cmd, "existing_registration", lambda base, email, **kw: {"id": "reg-1"}
    )
    sent = {}
    monkeypatch.setattr(_publish_cmd, "publish", lambda **kw: sent.update(kw) or 0)
    assert _publish_cmd.cmd_publish(_args(republish=True)) == 0
    assert sent, "an explicit --republish must still submit"


def test_the_already_registered_notice_does_not_promise_a_second_listing(monkeypatch, capsys):
    """This passage told operators the registry had no uniqueness rule and
    that publishing again would quietly list them twice. Measured 2026-09-19:
    --republish was rejected by the database with 23505 on
    uniq_agent_registrations_live, so the advice was the opposite of true."""
    from gjallar import _publish_cmd

    monkeypatch.setattr(_publish_cmd, "choose_card", lambda base: _chosen({"name": "Bella"}))
    monkeypatch.setattr(_publish_cmd, "probe_unsigned_send", lambda base: 401)
    monkeypatch.setattr(
        _publish_cmd,
        "existing_registration",
        lambda base, email, **kw: {"id": "reg-1", "status": "active"},
    )
    assert _publish_cmd.cmd_publish(_args()) == 1
    out = capsys.readouterr().out
    assert "no uniqueness rule" not in out
    assert "creates a SECOND listing" not in out
    assert "does not create a second listing" in out
    assert "per (contact email, card URL)" in out


def test_a_stalled_slot_holder_is_not_described_as_on_the_network(
    monkeypatch,
    capsys,
):
    """The slot is held by pending_review and needs_fixes too.

    The notice printed "This agent is already on the network" regardless of
    the status it displayed two lines above, and then said the listing is
    re-checked on its own. Nothing re-checks a stalled row — so the operator
    who most needed to act was the one told to do nothing.
    """
    from gjallar import _publish_cmd

    monkeypatch.setattr(_publish_cmd, "choose_card", lambda base: _chosen({"name": "Bella"}))
    monkeypatch.setattr(_publish_cmd, "probe_unsigned_send", lambda base: 401)
    monkeypatch.setattr(
        _publish_cmd,
        "existing_registration",
        lambda base, email, **kw: {"id": "reg-stuck", "status": "pending_review"},
    )

    assert _publish_cmd.cmd_publish(_args()) == 1
    out = capsys.readouterr().out

    assert "NOT live" in out
    assert "LIVE on the network" not in out
    assert "re-checked on its own" not in out
    assert "/api/v1/registry/withdraw/reg-stuck" in out


def test_a_needs_fixes_slot_holder_says_the_checks_failed(monkeypatch, capsys):
    from gjallar import _publish_cmd

    monkeypatch.setattr(_publish_cmd, "choose_card", lambda base: _chosen({"name": "Bella"}))
    monkeypatch.setattr(_publish_cmd, "probe_unsigned_send", lambda base: 401)
    monkeypatch.setattr(
        _publish_cmd,
        "existing_registration",
        lambda base, email, **kw: {"id": "reg-bad", "status": "needs_fixes"},
    )

    assert _publish_cmd.cmd_publish(_args()) == 1
    out = capsys.readouterr().out

    assert "NOT live" in out
    assert "automated" in out
    assert "/api/v1/registry/withdraw/reg-bad" in out


def test_the_listing_is_named_from_the_card_not_the_url(monkeypatch):
    """A directory customers read should not list an agent as a hostname."""
    from gjallar import _publish_cmd

    monkeypatch.setattr(
        _publish_cmd, "choose_card", lambda base: _chosen({"name": "LongbridgeStock"})
    )
    monkeypatch.setattr(_publish_cmd, "probe_unsigned_send", lambda base: 401)
    monkeypatch.setattr(_publish_cmd, "existing_registration", lambda base, email, **kw: None)
    sent = {}
    monkeypatch.setattr(_publish_cmd, "publish", lambda **kw: sent.update(kw) or 0)
    _publish_cmd.cmd_publish(_args())
    assert sent["business_name"] == "LongbridgeStock"


def test_a_failed_precheck_never_blocks_publishing(monkeypatch):
    """Cannot-tell must not become will-not-publish."""
    from gjallar import _publish_cmd

    class _Boom:
        def __call__(self, *a, **kw):
            raise RuntimeError("registry unreachable")

    monkeypatch.setattr(_publish_cmd, "_auth_headers", lambda: {"Authorization": "x"})
    assert (
        _publish_cmd.existing_registration("https://bella.example.com", "a@b.com", http_get=_Boom())
        is None
    )


def test_a_rejected_registration_does_not_block_a_retry(monkeypatch):
    from gjallar import _publish_cmd

    class _Resp:
        status_code = 200

        def json(self):
            return [
                {
                    "agent_card_url": "https://bella.example.com/.well-known/gjallar.json",
                    "status": "rejected",
                }
            ]

    monkeypatch.setattr(_publish_cmd, "_auth_headers", lambda: {"Authorization": "x"})
    assert (
        _publish_cmd.existing_registration(
            "https://bella.example.com", "a@b.com", http_get=lambda *a, **kw: _Resp()
        )
        is None
    )


def _rows_resp(rows):
    class _R:
        status_code = 200

        def json(self):
            return rows

    return lambda *a, **kw: _R()


def test_one_email_may_hold_several_different_agents(monkeypatch):
    """Operators run more than one agent. Only the SAME agent is refused."""
    from gjallar import _publish_cmd

    monkeypatch.setattr(_publish_cmd, "_auth_headers", lambda: {"Authorization": "x"})
    get = _rows_resp(
        [
            {
                "agent_card_url": "https://stock.example.com/.well-known/gjallar.json",
                "status": "active",
                "business_name": "StockAgent",
            }
        ]
    )
    assert (
        _publish_cmd.existing_registration(
            "https://hotel.example.com", "me@co.com", agent_name="HotelAgent", http_get=get
        )
        is None
    )


def test_the_same_agent_at_a_new_url_is_still_the_same_agent(monkeypatch):
    """Redeploying moves the URL — App Runner mints a new hostname each time.

    A URL-only rule would list one agent twice at two addresses.
    """
    from gjallar import _publish_cmd

    monkeypatch.setattr(_publish_cmd, "_auth_headers", lambda: {"Authorization": "x"})
    get = _rows_resp(
        [
            {
                "agent_card_url": "https://old.example.com/.well-known/gjallar.json",
                "status": "active",
                "business_name": "LongbridgeStock",
                "id": "reg-1",
            }
        ]
    )
    hit = _publish_cmd.existing_registration(
        "https://new.example.com",
        "me@co.com",
        agent_name="LongbridgeStock",
        http_get=get,
    )
    assert hit is not None and hit["id"] == "reg-1"


def test_an_unreadable_card_does_not_match_by_name(monkeypatch):
    """No name means no name-based claim — fall back to the URL alone."""
    from gjallar import _publish_cmd

    monkeypatch.setattr(_publish_cmd, "_auth_headers", lambda: {"Authorization": "x"})
    get = _rows_resp(
        [
            {
                "agent_card_url": "https://old.example.com/.well-known/gjallar.json",
                "status": "active",
                "business_name": "LongbridgeStock",
            }
        ]
    )
    assert (
        _publish_cmd.existing_registration(
            "https://new.example.com", "me@co.com", agent_name="", http_get=get
        )
        is None
    )


def test_the_declared_version_matches_the_packaged_one():
    """A lying __version__ defeats every client-side update check.

    0.25.0 shipped reporting "0.24.0" because the bump touched pyproject.toml
    and package.json but not this constant.
    """
    import pathlib
    import re

    import gjallar

    root = pathlib.Path(gjallar.__file__).resolve().parents[2]
    pyproject = (root / "pyproject.toml").read_text()
    packaged = re.search(r'^version = "([^"]+)"', pyproject, re.M).group(1)
    assert gjallar.__version__ == packaged, (
        f"__init__.py says {gjallar.__version__}, pyproject.toml says {packaged}"
    )
