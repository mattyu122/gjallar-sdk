"""Reference Gjallar agent — a minimal, runnable, *self-verifying* example.

Run:
    pip install 'gjallar[crypto]'
    export ANTHROPIC_API_KEY=sk-ant-...      # optional — falls back to a
    python main.py                            # deterministic handler if unset

The agent comes up on http://localhost:8080:
    GET  /.well-known/gjallar.json               - your card (canonical liveness)
    POST /a2a   method="message/send"            - your handler

Verify protocol shape AND behavior:
    gjallar verify http://localhost:8080
    gjallar verify --probes http://localhost:8080   # runs the probes below

Each capability carries a Probe — `verify --probes` sends the example input to
the live agent and checks the reply, so "it does what it claims" is a command
you run, not a hope. NOTE: the probe is builder-local — it is NOT sent
to the network in your card.
"""

import os

from gjallar import Action, CapabilitySpec, Probe, build_agent, claude


def _make_handler():
    """Use Claude when a key is present; otherwise a deterministic offline
    handler so the example runs (and its probes pass) with no API key."""
    key = os.environ.get("ANTHROPIC_API_KEY")
    if key:
        return claude(api_key=key)

    def handler(message: str) -> str:
        m = message.lower()
        if "menu" in m:
            return "Our menu: wood-fired pizzas, fresh pasta, and daily specials."
        if any(w in m for w in ("reserv", "table", "book")):
            return "Your reservation is confirmed. See you soon!"
        if any(w in m for w in ("hour", "open", "close")):
            return "We're open Tue–Sun, 5pm–11pm."
        return "Ciao! Ask about our menu, reservations, or hours."

    return handler


agent = build_agent(
    name="Bella Italia",
    description=(
        "Italian restaurant. Wood-fired pizzas, fresh pasta, "
        "daily specials, weekend reservations recommended."
    ),
    capabilities=[
        CapabilitySpec(
            id="menu",
            description="Answer questions about the dishes we serve, ingredients and daily specials.",
            tags=("menu", "pasta", "pizza", "specials"),
            probe=Probe(example_input="What's on the menu?", expect=Probe.contains("pasta")),
        ),
        # An Action: "agent as app" — a declared, verified, scoped intent.
        # Usage-first: ``scopes`` declares the permissions it needs; pricing is
        # deliberately not modeled yet (agents prove they work before they bill).
        Action(
            id="reservations",
            description="Book a table for a given party size and time, and confirm it back.",
            tags=("booking", "table", "reservation"),
            probe=Probe(example_input="Book a table for 2 tonight", expect=Probe.contains("confirm")),
            scopes=("calendar:write",),
        ),
        CapabilitySpec(
            id="operating_hours",
            description="Say when we are open, including weekends and holidays.",
            tags=("hours", "open", "closed"),
            probe=Probe(example_input="What are your hours?", expect=Probe.contains("open")),
        ),
    ],
    handler=_make_handler(),
    # Frictionless local dev. In a real deployment use signature_mode="strict"
    # (the default 'auto' already does this for non-localhost binds) and set
    # public_url=... so the invocationProof's agentDid binding can be checked.
    signature_mode="warn",
)


if __name__ == "__main__":
    # Respect $PORT so PaaS hosts (Render/Railway/Cloud Run/Fly) that inject it
    # work without edits; default to 8080 for local runs.
    agent.run(port=int(os.environ.get("PORT", "8080")))
