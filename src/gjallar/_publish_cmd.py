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
"""

from __future__ import annotations

from collections.abc import Callable

from gjallar._api_base import _api_base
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

  Your agent answered a message/send that carried no invocation proof. On
  the network that means anyone who finds the URL can call it, not just
  Gjallar. The gate flips to strict when the deployed process has
  GJALLAR_PUBLIC_URL set to its own https URL.

  This is a warning, not a refusal — publishing continues."""

_UNREADABLE_CARD_WARNING = """  warning: could not read your card to check what it declares ({reason}).

  Publishing continues — the registry fetches the card itself and will tell
  you if it cannot reach it. If registration comes back needing fixes, start
  by confirming the card is served at the URL above."""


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


def publish(
    *,
    base: str,
    contact_email: str,
    business_name: str,
    http_post: Callable[..., object],
    declared_capabilities: list | None = None,
    unsigned_probe_status: int | None = None,
) -> int:
    """Register the agent at ``base`` with the Gjallar registry.

    ``http_post(url, json=..., headers=...)`` is injected so this is
    unit-testable without a network.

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
    base = base.rstrip("/")
    if declared_capabilities is not None and not declared_capabilities:
        print(f"\n{_NO_CAPABILITIES_WARNING}\n")
    if unsigned_probe_status == 200:
        print(f"\n{_UNSIGNED_ACCEPTED_WARNING}\n")

    payload = {
        "agent_card_url": f"{base}/.well-known/gjallar.json",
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
    if resp.status_code not in (200, 201):
        print(f"  publish failed: HTTP {resp.status_code}")
        return 1
    data = resp.json()
    # The registry returns the row under "id"; "registration_id" was never a
    # field on the response, so this printed "registration None" every time.
    registration_id = data.get("id") or data.get("registration_id") or "?"
    n = len(declared_capabilities or [])
    print(f"\n  published — registration {registration_id} ({data.get('status')}).")
    if n:
        print(f"  submitted {n} declared capabilit{'y' if n == 1 else 'ies'}.")
    print(
        "  the network lists what your agent says it does, in your words, as\n"
        "  your claim. It does not verify or rate those claims — people read\n"
        "  them and decide. An agent that misbehaves is removed."
    )
    return 0


def _read_declared_capabilities(base: str) -> tuple[list | None, str]:
    """The capability list alone, for callers that want only that."""
    card, reason = _read_card(base)
    return (None if card is None else card.get("capabilities")), reason


def _read_card(base: str) -> tuple[dict | None, str]:
    """Read the agent's own card.

    Returns ``(card, reason)`` — ``(None, reason)`` when it could not be read.
    Deliberately reads the CARD rather than importing the
    operator's Python module: the card is the artifact the registry will
    actually fetch, and reading it works identically for an agent written in
    any language.
    """
    import httpx

    try:
        resp = httpx.get(f"{base}/.well-known/gjallar.json", timeout=10)
    except httpx.HTTPError as exc:
        return None, f"{type(exc).__name__}: {exc}"
    if resp.status_code != 200:
        return None, f"HTTP {resp.status_code}"
    try:
        card = resp.json()
    except ValueError as exc:
        return None, f"invalid JSON: {exc}"
    if not isinstance(card, dict):
        return None, "card is not a JSON object"
    caps = card.get("capabilities")
    if caps is None:
        # A card with no capability list is readable; the list is empty.
        return {**card, "capabilities": []}, ""
    if not isinstance(caps, list):
        return None, "card 'capabilities' is not a list"
    return card, ""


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

_ALREADY_REGISTERED = """  This agent is already on the network.

    listing   {name}
    status    {status}
    submitted {created}
    id        {rid}

  Publishing again creates a SECOND listing for the same agent — the registry
  has no uniqueness rule, so both stay live and customers see the agent twice.

  If you are re-publishing after a change, the existing listing is re-checked
  on its own; you do not need to publish again. To create another listing
  anyway, pass --republish."""


def existing_registration(
    base: str,
    contact_email: str,
    *,
    agent_name: str = "",
    http_get: Callable[..., object] | None = None,
) -> dict | None:
    """This caller's own live listing for THIS AGENT, or ``None``.

    Matched on the card URL, and — when the card names the agent — on that name
    as well. The URL alone is not the agent: redeploying moves it (App Runner
    mints a fresh random hostname every time), and a URL-only rule would let
    the same agent be listed twice at two addresses. The name IS the identity
    the network already uses; the SDK derives agent_id as a uuid5 over it, so
    two listings with one name are one agent by the protocol's own definition.

    A different agent under the same email is untouched: operators are expected
    to run several, and only the one already registered is refused.

    Never raises and never blocks on its own failure: an unreachable registry
    or a missing token means "cannot tell", and refusing to publish because a
    PRE-CHECK failed would be worse than the duplicate it guards against.
    """
    import httpx

    headers = _auth_headers()
    if headers is None:
        return None
    card_url = f"{base.rstrip('/')}/.well-known/gjallar.json"
    get = http_get or httpx.get
    try:
        resp = get(
            f"{_api_base()}/api/v1/registry/by-email",
            params={"email": contact_email},
            headers=headers,
            timeout=15,
        )
    except Exception:  # noqa: BLE001 — a failed pre-check must not stop a publish
        return None
    if getattr(resp, "status_code", 0) != 200:
        return None
    try:
        rows = resp.json()
    except ValueError:
        return None
    if not isinstance(rows, list):
        return None
    wanted_name = agent_name.strip().casefold()
    for row in rows:
        if not isinstance(row, dict):
            continue
        if (row.get("status") or "").strip().lower() in _SUPERSEDED_STATUSES:
            continue
        same_url = (row.get("agent_card_url") or "").rstrip("/") == card_url
        same_agent = bool(wanted_name) and (
            (row.get("business_name") or "").strip().casefold() == wanted_name
        )
        if same_url or same_agent:
            return row
    return None


def cmd_publish(args) -> int:
    """CLI entry: read what the agent declares, then register it."""
    import httpx

    base = args.url.rstrip("/")
    card, reason = _read_card(base)
    capabilities = None if card is None else card.get("capabilities")
    if capabilities is None:
        print(f"\n{_UNREADABLE_CARD_WARNING.format(reason=reason)}\n")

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
            )
            + "\n"
        )
        return 1

    return publish(
        base=base,
        contact_email=args.email,
        # The card already names the agent. Defaulting to the URL is how a
        # listing ends up called "https://mzk4ziss6a.us-east-1.awsapprunner.com"
        # in a directory customers read.
        business_name=args.business or (card or {}).get("name") or args.url,
        declared_capabilities=capabilities,
        unsigned_probe_status=_unsigned_probe_status(base),
        http_post=lambda url, json, headers: httpx.post(
            url,
            json=json,
            headers=headers,
            timeout=30,
        ),
    )
