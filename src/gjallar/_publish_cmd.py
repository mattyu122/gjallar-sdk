"""``gjallar publish`` — gate on verified probes, then register the agent-app.

Reuses the public ``POST /api/v1/registry/apply`` endpoint (no auth): the server
fetches the agent's card from the URL and verifies it server-side. We run the SDK
probes FIRST so a published agent is one whose actions actually passed — the
harness owns that gate, the developer does not self-assert it.
"""

from __future__ import annotations

import os
from collections.abc import Callable

from gjallar._probe_runner import run_probes


def _api_base() -> str:
    return os.environ.get("GJALLAR_API_BASE", "http://localhost:8000").rstrip("/")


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
    agent; ``http_post(url, json=...)`` posts to the registry. Both are injected
    so this is unit-testable without a network."""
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
    resp = http_post(f"{_api_base()}/api/v1/registry/apply", json=payload)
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
        http_post=lambda url, json: httpx.post(url, json=json, timeout=30),
    )
