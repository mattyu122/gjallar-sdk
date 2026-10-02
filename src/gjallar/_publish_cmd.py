"""``gjallar publish`` — register the agent on the Gjallar network.

Posts to ``POST /api/v1/registry/apply``, which REQUIRES AUTHENTICATION: the
server fetches a card from a URL you name and calls the agent it names, so an
application has to be attributable to an account. Credentials come from
``gjallar login`` (the device-code flow in ``gjallar.auth``), NOT from an
environment variable — that flow already persists a refresh token and renews it
transparently, so a developer never pastes or re-pastes a bearer string. The
registration is filed under that account's verified email, not the ``--email``
you pass (which the server treats as advisory).

What publish does NOT do, as of 0.20.0: gate on locally-run probes. It used to
run the operator's own probes and refuse to register if any failed. That gate
was removed because it never bought anyone anything — the operator wrote both
the question and the answer key, and the result never left their laptop (probes
were stripped from the wire card, so the registry never saw one). What it DID
do was block honest publishes: ``gjallar init`` scaffolds no probes, so publish
refused outright, and an agent that correctly set ``GJALLAR_PUBLIC_URL`` ran its
signature gate in strict mode and 401'd its own unsigned probes.

Publish now does what it says: it submits what the agent declares. The
capabilities on the card are the operator's claim, presented to people as the
operator's claim, and they decide. An agent that misbehaves is demoted off the
network afterwards — enforcement is post-hoc, on the network's own evidence.

Which card it submits, as of 0.32.0: the standard A2A card at
``/.well-known/agent-card.json`` when the agent serves a complete one, else
gjallar.json — ``gjallar._card_choice`` has the rule and why it falls back.
"""

from __future__ import annotations

from collections.abc import Callable

from gjallar._api_base import _api_base
from gjallar._card_choice import card_urls, choose_card
from gjallar._verify_cmd import (
    UNSIGNED_ACCEPTED_HINT,
    _is_localhost,
    probe_unsigned_send,
)

_NO_TOKEN_HELP = """  publish needs you to be signed in.

  Registering makes the server fetch a URL you chose and call the agent it
  names, so applications must belong to an account:

      gjallar login

  Only `gjallar init` and `gjallar spec` work signed out; `gjallar verify`
  will start the device-code flow for you."""

_NO_CAPABILITIES_WARNING = """  warning: your card declares no capabilities.

  Capabilities are how people find you. The network matches a person's
  plain-language question against what each agent SAYS it does, so an agent
  that says nothing is an agent nobody is routed to.

  This is a warning, not a refusal — publishing continues. To fix it, add
  capabilities to your agent and redeploy:

      define_agent(..., actions=["reservations", "menu"])"""

_UNSIGNED_ACCEPTED_WARNING = f"""  warning: {UNSIGNED_ACCEPTED_HINT}.

  Your agent answered a message that carried no invocation proof. On
  the network that means anyone who finds the URL can call it, not just
  Gjallar. The gate flips to strict when the deployed process has
  GJALLAR_PUBLIC_URL set to its own https URL.

  This is a warning, not a refusal — publishing continues."""

_UNREADABLE_CARD_WARNING = """  warning: could not read your card to check what it declares ({reason}).

  Publishing continues with {url} — the registry fetches the card itself and
  will tell you if it cannot reach it. If registration comes back needing
  fixes, start by confirming a card is served at that URL."""


def _unreachable_help(api_base: str, exc: Exception) -> str:
    """Message for "the registry did not answer at all".

    Names the RESOLVED base URL, which is the whole point: this command used
    to carry its own ``_api_base`` that read only ``GJALLAR_API_BASE``, so an
    operator logged into production published into localhost and got a raw
    ``ConnectError`` traceback naming a URL they never chose. The resolved
    URL plus the env var that chose it is the difference between a bug report
    and a one-line fix.
    """
    return (
        f"\n  publish failed: could not reach the Gjallar API at {api_base}\n"
        f"  ({type(exc).__name__}: {exc})\n\n"
        "  the URL above is what your environment resolved to:\n"
        "    GJALLAR_API_BASE   — explicit URL, wins everything\n"
        "    GJALLAR_ENV=development — use a backend on http://localhost:8000\n"
        "    neither set        — https://api.gjallarai.com (the default)\n\n"
        "  if that URL is right, the service may be down — retry shortly.\n"
        "  if it is not, set GJALLAR_API_BASE (or unset GJALLAR_ENV) and\n"
        "  re-run `gjallar login` so your token matches the environment you\n"
        "  are publishing into."
    )


def _auth_headers() -> dict[str, str] | None:
    """Bearer header for the registry, or None when not signed in.

    Refreshes a near-expiry token in place, matching ``cli.py``'s pattern: a
    developer who logged in last week should not have publish fail on them.
    """
    from gjallar import auth as _auth

    token = _auth.load_token()
    if token is None:
        return None
    try:
        token = _auth.refresh_if_needed(token)
    except _auth.AuthError:
        return None
    return {"Authorization": f"Bearer {token.access_token}"}


# The two unique indexes migration 00067 put on agent_registrations, by name.
# A refusal is matched on these rather than on the SQLSTATE, because 23505 is
# every unique constraint on the table and says nothing about which one fired.
_DUPLICATE_INDEXES = (
    "uniq_agent_registrations_live",
    "uniq_agent_registrations_one_per_identity",
)

# Used only when the registry said nothing usable — an older deployment that
# answers 200-with-an-error rather than 409. Deliberately does NOT claim the
# existing listing is live: ``uniq_agent_registrations_live`` also indexes
# ``pending_review`` and ``needs_fixes``, so a stalled submission holds the
# slot exactly as a live listing does, and telling that operator their agent
# is fine sends them away from the one thing that would fix it.
_DUPLICATE_REFUSED = """  publish refused: the registry already holds a listing slot for this agent.

  One listing per (contact email, card URL) is allowed and the second was
  refused, so nothing was filed by this command.

  A slot is held by a STALLED submission just as much as by a live listing,
  so this on its own does not tell you your agent is on the network. Check
  which it is before deciding what to do — GET /api/v1/registry/by-email
  lists your submissions and their status."""

_NOT_FILED = """  publish failed: the registry answered, but reported an error instead of
  filing the registration:

    {error}

  Nothing was registered. Any id in that answer names a row that does not
  exist, so do not record it — fix the cause above and publish again."""

_UNREADABLE_RESPONSE = """  publish failed: the registry answered HTTP {status} with a body this
  client could not read as JSON.

  Nothing in that answer confirms a registration, so treat it as not made.
  Re-run publish; if it keeps happening, report the status above."""


def _response_body(resp) -> object:
    """The decoded JSON body, or ``None`` when it does not decode.

    ``resp.json()`` used to be called unguarded on every 200. Measured
    through the injected ``http_post``: a response whose body does not decode
    left ``publish`` by raising the decoder's ValueError — a traceback where
    the operator needed a sentence. It is read once here because the body is
    also what decides whether the publish happened at all.
    """
    try:
        return resp.json()
    except Exception:
        return None


def _registry_error(body: object) -> str:
    """The registry's own words for a refusal, or ``""`` when it reported none.

    Three shapes, because one SDK meets more than one registry version.
    Measured 2026-09-19 against api.gjallarai.com: ``error`` was a dict of
    ``message`` / ``code`` / ``details`` carrying the Postgres refusal. The
    service's own fallback branch stringifies its exception instead, so
    ``error`` can be a plain string. A FastAPI refusal carries ``detail``.

    Only a TRUTHY value counts as a report: a body that carries the key with
    nothing in it has said nothing, and reading presence alone would turn
    every successful publish into a failure.
    """
    if not isinstance(body, dict):
        return ""
    reported = body.get("error") or body.get("detail")
    if isinstance(reported, str):
        return reported.strip()
    if isinstance(reported, dict):
        said = [str(reported[key]) for key in ("message", "details") if reported.get(key)]
        return " — ".join(said)
    return str(reported) if reported else ""


def _refusal_message(status_code: int, body: object) -> str | None:
    """Why the registry did not file this registration, or ``None`` if it did.

    A 200 is not a filing. Measured 2026-09-19 against api.gjallarai.com:
    POST /registry/apply answered HTTP 200 carrying a complete-looking row —
    id, status, business_name, card_data — AND an ``error`` naming Postgres
    23505 on uniq_agent_registrations_live. Nothing was written, and publish
    printed "published — registration d3d9365c-a17d-453f-b324-61f32e59781a
    (pending_review)" for an id that a following read of /registry/by-email
    could not find.

    Both shapes are handled on purpose. The registry is being changed to
    answer 409, but an SDK does not get to pick which deployment it talks to:
    an old client meets the new registry and a new client meets the old one.
    """
    error = _registry_error(body)
    if status_code == 409 or any(index in error for index in _DUPLICATE_INDEXES):
        if error:
            # The registry reads the row that actually blocked this and names
            # its state. Its words beat a guess made here, and a guess made
            # here used to contradict them in the same output.
            return f"  publish refused — nothing was filed.\n\n    {error}"
        return _DUPLICATE_REFUSED
    if error:
        return _NOT_FILED.format(error=error)
    if isinstance(body, dict):
        return None
    return _UNREADABLE_RESPONSE.format(status=status_code)


# A submission is filed and activated in the SAME request, so the reply
# already says which happened: ``status`` is 'active' and ``agent_id`` is a
# real id, or it is not. publish() used to print "published — registration
# <id> (pending_review)." and return 0 for both, leading with the one word
# the operator actually reads. Nothing downstream re-checks a stalled row, so
# that output was the only chance to notice.
_NOT_LIVE_STUCK = """  submitted, but NOT live — registration {rid} (status {status}).

  The registry files a submission and activates it in the same request. This
  one was filed and the activation did not finish, so your agent is not on
  the network. Nothing watches that state afterwards: no queue, no retry and
  no alert, so this message is the only signal you get.

  Publishing again will not clear it — the filed row holds your one listing
  slot for this card URL and the registry refuses the second. Retire it
  first, then publish again:

      POST {api_base}/api/v1/registry/withdraw/{rid}"""

_NOT_LIVE_CHECKS = """  submitted, but NOT live — registration {rid} (status {status}).

  Your agent did not pass the registry's automated checks, so it was filed
  without being activated and is not on the network.
{failed}
  Fix the agent, then retire this submission and publish again — the filed
  row holds your one listing slot, so publishing over it is refused:

      POST {api_base}/api/v1/registry/withdraw/{rid}"""


def _failed_checks(data: dict) -> str:
    """The checks the registry says failed, one per line, or ``""``.

    ``verification_checks`` is stored on the row and therefore comes back on
    the reply. Without it the operator is told only that "checks failed" and
    has to go read the row to learn which.
    """
    checks = data.get("verification_checks")
    if not isinstance(checks, list):
        return ""
    lines = [
        f"    - {c.get('check')}: {c.get('detail') or 'failed'}"
        for c in checks
        if isinstance(c, dict) and not c.get("passed")
    ]
    return "\n  what failed:\n" + "\n".join(lines) + "\n" if lines else ""


def _not_live_message(data: dict, rid: str, status: str, api_base: str) -> str:
    """Why this submission is not on the network, and what clears it."""
    template = _NOT_LIVE_CHECKS if status == "needs_fixes" else _NOT_LIVE_STUCK
    return template.format(
        rid=rid,
        status=status or "unknown",
        api_base=api_base,
        failed=_failed_checks(data),
    )


def publish(
    *,
    card_url: str,
    contact_email: str,
    business_name: str,
    http_post: Callable[..., object],
    declared_capabilities: list | None = None,
    unsigned_probe_status: int | None = None,
) -> int:
    """Register the agent whose card is at ``card_url`` with the registry.

    ``card_url`` is submitted exactly as given; ``cmd_publish`` passes the
    card :func:`choose_card` picked. ``http_post(url, json=..., headers=...)``
    is injected so this is unit-testable without a network.

    ``declared_capabilities`` is what the agent's card says it can do, read by
    the caller. An empty list earns a WARNING and publishing proceeds — an
    agent with no capabilities is undiscoverable, which is the operator's
    problem to weigh, not ours to veto. ``None`` means the caller could not
    read the card at all and has already said so.

    ``unsigned_probe_status`` is the HTTP status the agent gave one UNSIGNED
    ``message/send``, gathered by the caller. ``200`` earns the same kind of
    WARNING: the agent will answer callers who proved nothing. Any other value
    (a rejection, an unreachable agent, or ``None`` when the caller skipped
    the probe) says nothing publish needs to repeat.
    """
    if declared_capabilities is not None and not declared_capabilities:
        print(f"\n{_NO_CAPABILITIES_WARNING}\n")
    if unsigned_probe_status == 200:
        print(f"\n{_UNSIGNED_ACCEPTED_WARNING}\n")

    payload = {
        "agent_card_url": card_url,
        "contact_email": contact_email,
        "business_name": business_name,
    }
    headers = _auth_headers()
    if headers is None:
        print(_NO_TOKEN_HELP)
        return 1
    api_base = _api_base()
    try:
        resp = http_post(
            f"{api_base}/api/v1/registry/apply",
            json=payload,
            headers=headers,
        )
    except Exception as exc:  # noqa: BLE001 — narrowed to transport errors below
        import httpx

        if not isinstance(exc, httpx.TransportError):
            raise
        print(_unreachable_help(api_base, exc))
        return 1
    if resp.status_code in (401, 403):
        print(
            f"  publish refused: HTTP {resp.status_code} — the registry rejected "
            "your credentials. Run `gjallar login` and try again."
        )
        return 1
    # 409 joins the success codes here only so its body is read for the words
    # the registry used; _refusal_message never lets one through as a publish.
    if resp.status_code not in (200, 201, 409):
        print(f"  publish failed: HTTP {resp.status_code}")
        return 1
    body = _response_body(resp)
    refusal = _refusal_message(resp.status_code, body)
    if refusal is not None:
        print(f"\n{refusal}\n")
        return 1
    data = body if isinstance(body, dict) else {}
    # The registry returns the row under "id"; "registration_id" was never a
    # field on the response, so this printed "registration None" every time.
    registration_id = data.get("id") or data.get("registration_id") or "?"
    status = (data.get("status") or "").strip().lower()
    n = len(declared_capabilities or [])

    # 'active' is the only status that means the agent is on the network, and
    # the reply carries agent_id=None whenever it is not. Exit non-zero so a
    # script or CI step cannot read a stalled submission as a deployment.
    if status != "active" or data.get("agent_id") is None:
        print("\n" + _not_live_message(data, registration_id, status, api_base) + "\n")
        return 1

    print(f"\n  published — registration {registration_id} is LIVE on the network.")
    if n:
        print(f"  submitted {n} declared capabilit{'y' if n == 1 else 'ies'}.")
    print(
        "  the network lists what your agent says it does, in your words, as\n"
        "  your claim. It does not verify or rate those claims — people read\n"
        "  them and decide. An agent that misbehaves is removed."
    )
    return 0


def _unsigned_probe_status(base: str) -> int | None:
    """Ask a deployed agent whether it accepts an unsigned call.

    Skipped for localhost: the registry cannot fetch such a URL anyway, and a
    local ``gjallar dev`` run is expected to be in warn mode.
    """
    if _is_localhost(base):
        return None
    return probe_unsigned_send(base)


# A registration in one of these states does not stand in the way of a fresh
# one — retrying after a rejection is the normal path, not a duplicate.
_SUPERSEDED_STATUSES = frozenset({"rejected", "revoked", "withdrawn", "demoted"})

_ALREADY_REGISTERED = """  This agent already holds a listing slot.

    listing   {name}
    status    {status}
    submitted {created}
    id        {rid}

{verdict}

  Publishing again does not create a second listing: the registry allows one
  per (contact email, card URL) and refuses the second, so the application is
  rejected rather than filed.

  That rule keys on the exact URL. This check is wider: it matches both of
  your agent's card URLs (gjallar.json and agent-card.json) and the name its
  card declares, because an agent redeployed to a NEW url, or moving from one
  card to the other, gets past the URL rule, and the registry's second rule,
  one listing per (contact email, agent identity), only applies once a
  listing is approved and given an identity. To submit anyway, pass
  --republish."""

_PRECHECK_UNAVAILABLE = """  note: could not check whether this agent is already listed ({reason}).

  Publishing continues. If it already holds a listing, made with either of
  its card URLs, this submission may be filed without going live — check the
  status it reports below."""


def _already_registered_verdict(status: str, rid: str) -> str:
    """Whether the slot-holder is actually on the network, and what to do.

    This block used to read "This agent is already on the network" with no
    regard for the status printed two lines above it, and then told the
    operator the listing is re-checked on its own. For the two non-live
    statuses that is false twice over: nothing re-checks a stalled row, and
    the reassurance sends the one operator who needs to act away from the
    only route that would clear it.
    """
    state = (status or "").strip().lower()
    withdraw = f"POST /api/v1/registry/withdraw/{rid}"
    if state == "active":
        return (
            "  It is LIVE on the network. If you are re-publishing after a\n"
            "  change, you do not need to: the existing listing is re-checked\n"
            "  on its own."
        )
    if state == "pending_review":
        return (
            "  It is NOT live. The submission was filed but its activation did\n"
            "  not finish, and nothing retries that state. Retire it with\n"
            f"  {withdraw}, then publish again."
        )
    if state == "needs_fixes":
        return (
            "  It is NOT live. The submission did not pass the automated\n"
            "  checks. Fix the agent, retire this one with\n"
            f"  {withdraw}, then publish again."
        )
    return (
        "  Whether it is live depends on the status above — only 'active'\n"
        "  means the agent is on the network."
    )


def existing_registration(
    base: str,
    contact_email: str,
    *,
    agent_name: str = "",
    http_get: Callable[..., object] | None = None,
) -> dict | None:
    """This caller's own live listing for THIS AGENT, or ``None``.

    Matched on the card URL — either of the agent's two, since a listing made
    with gjallar.json before 0.32.0 is this agent as much as one made with
    agent-card.json — and, when the card names the agent, on that name as
    well. The URL alone is not the agent: redeploying moves it (App Runner
    mints a fresh random hostname every time), and a URL-only rule would let
    the same agent be listed twice at two addresses. The name IS the identity
    the network already uses; the SDK derives agent_id as a uuid5 over it, so
    two listings with one name are one agent by the protocol's own definition.

    A different agent under the same email is untouched: operators are expected
    to run several, and only the one already registered is refused.

    Never raises and never blocks on its own failure: an unreachable registry
    or a missing token means "cannot tell", and refusing to publish because a
    PRE-CHECK failed would be worse than the duplicate it guards against. A
    registry that could not answer is said in one line, though: since 0.32.0
    the registry's own URL rule no longer catches an agent re-published with
    its other card, so this check is the only one that fires before filing.
    A missing token says nothing, because publish refuses on it anyway.
    """
    import httpx

    headers = _auth_headers()
    if headers is None:
        return None
    own_urls = card_urls(base)
    get = http_get or httpx.get
    try:
        resp = get(
            f"{_api_base()}/api/v1/registry/by-email",
            params={"email": contact_email},
            headers=headers,
            timeout=15,
        )
    except Exception as exc:  # noqa: BLE001 — a failed pre-check must not stop a publish
        return _precheck_unavailable(type(exc).__name__)
    status = getattr(resp, "status_code", 0)
    if status != 200:
        return _precheck_unavailable(f"HTTP {status}")
    try:
        rows = resp.json()
    except ValueError:
        return _precheck_unavailable("unreadable answer")
    if not isinstance(rows, list):
        return _precheck_unavailable("unexpected answer")
    wanted_name = agent_name.strip().casefold()
    for row in rows:
        if not isinstance(row, dict):
            continue
        if (row.get("status") or "").strip().lower() in _SUPERSEDED_STATUSES:
            continue
        same_url = (row.get("agent_card_url") or "").rstrip("/") in own_urls
        same_agent = bool(wanted_name) and (
            (row.get("business_name") or "").strip().casefold() == wanted_name
        )
        if same_url or same_agent:
            return row
    return None


def _precheck_unavailable(reason: str) -> None:
    """Say the duplicate pre-check could not run, and carry on."""
    print(f"\n{_PRECHECK_UNAVAILABLE.format(reason=reason)}\n")
    return None


def cmd_publish(args) -> int:
    """CLI entry: read what the agent declares, then register it."""
    import httpx

    base = args.url.rstrip("/")
    chosen = choose_card(base)
    card = chosen.card
    if chosen.capabilities is None:
        warning = _UNREADABLE_CARD_WARNING.format(reason=chosen.reason, url=chosen.url)
        print(f"\n{warning}\n")

    already = existing_registration(
        base, args.email, agent_name=str((card or {}).get("name") or "")
    )
    if already is not None and not getattr(args, "republish", False):
        print(
            "\n"
            + _ALREADY_REGISTERED.format(
                name=already.get("business_name") or "(unnamed)",
                status=already.get("status") or "unknown",
                created=(already.get("created_at") or "unknown")[:10],
                rid=already.get("id") or "unknown",
                verdict=_already_registered_verdict(
                    already.get("status") or "",
                    already.get("id") or "unknown",
                ),
            )
            + "\n"
        )
        return 1

    return publish(
        card_url=chosen.url,
        contact_email=args.email,
        # The card already names the agent. Defaulting to the URL is how a
        # listing ends up called "https://mzk4ziss6a.us-east-1.awsapprunner.com"
        # in a directory customers read.
        business_name=args.business or (card or {}).get("name") or args.url,
        declared_capabilities=chosen.capabilities,
        unsigned_probe_status=_unsigned_probe_status(base),
        http_post=lambda url, json, headers: httpx.post(
            url,
            json=json,
            headers=headers,
            timeout=30,
        ),
    )
