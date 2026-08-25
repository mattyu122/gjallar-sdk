"""``gjallar publish`` — gate on verified probes, then register the agent-app.

Posts to ``POST /api/v1/registry/apply``, which REQUIRES AUTHENTICATION: the
server fetches a card from a URL you name and, where the capability audit is
enabled, sends generated invocations to the agent it names, so an application
has to be attributable to an account. Credentials come from ``gjallar login``
(the device-code flow in ``gjallar.auth``), NOT from an environment variable —
that flow already persists a refresh token and renews it transparently, so a
developer never pastes or re-pastes a bearer string. The registration is filed
under that account's verified email, not the ``--email`` you pass (which the
server treats as advisory).

We run the SDK probes FIRST so a published agent is one whose actions actually
passed — the harness owns that gate, the developer does not self-assert it.
"""

from __future__ import annotations

import os
from collections.abc import Callable

from gjallar._probe_runner import run_probes

_NO_TOKEN_HELP = """  publish needs you to be signed in.

  Registering makes the server fetch a URL you chose and call the agent it
  names, so applications must belong to an account:

      gjallar login

  Only `gjallar init`, `dev` and `spec` work signed out; `wrap` and
  `verify` will start the device-code flow for you."""


def _api_base() -> str:
    return os.environ.get("GJALLAR_API_BASE", "http://localhost:8000").rstrip("/")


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
    specs: dict,
    probe_post: Callable[[dict], dict],
    http_post: Callable[..., object],
) -> int:
    """Probe-gate then register. ``probe_post`` runs a probe against the live
    agent; ``http_post(url, json=..., headers=...)`` posts to the registry. Both
    are injected so this is unit-testable without a network."""
    base = base.rstrip("/")
    report = run_probes(specs, post=probe_post)
    failing = [r for r in report.results if r.state.value == "failing"]
    if failing:
        print(f"\n  publish refused — {len(failing)} capability probe(s) FAILING:")
        for r in failing:
            print(f"    ✗ {r.id}: {r.why}")
        print("  fix the agent (or the probe), re-run `gjallar verify --probes`, then publish.")
        return 1

    payload = {
        "agent_card_url": f"{base}/.well-known/gjallar.json",
        "contact_email": contact_email,
        "business_name": business_name,
    }
    headers = _auth_headers()
    if headers is None:
        print(_NO_TOKEN_HELP)
        return 1
    resp = http_post(
        f"{_api_base()}/api/v1/registry/apply", json=payload, headers=headers,
    )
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
    print(f"\n  published — registration {registration_id} ({data.get('status')}).")
    return 0


def cmd_publish(args) -> int:
    """CLI entry: resolve specs (like ``verify --probes``), probe the live agent,
    then register."""
    import httpx

    from gjallar._verify_cmd import _resolve_specs

    base = args.url.rstrip("/")
    specs = _resolve_specs(getattr(args, "probes_from", None) or "auto")
    if not specs:
        print("  no verifiable capabilities declared — nothing to publish as verified.")
        print("  declare Action(id=..., probe=Probe(...)) so publish can prove the agent works.")
        return 1

    def _probe_post(body: dict) -> dict:
        return httpx.post(f"{base}/a2a", json=body, timeout=30).json()

    return publish(
        base=base,
        contact_email=args.email,
        business_name=args.business or args.url,
        specs=specs,
        probe_post=_probe_post,
        http_post=lambda url, json, headers: httpx.post(
            url, json=json, headers=headers, timeout=30,
        ),
    )
