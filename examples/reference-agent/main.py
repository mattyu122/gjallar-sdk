"""Reference Gjallar agent — a minimal, runnable example.

Run:
    pip install 'gjallar[crypto]'
    export ANTHROPIC_API_KEY=sk-ant-...      # optional — falls back to a
    python main.py                            # deterministic handler if unset

The agent comes up on http://localhost:8080:
    GET  /.well-known/gjallar.json               - your card (canonical liveness)
    POST /a2a   method="message/send"            - your handler

Check it answers:
    gjallar verify http://localhost:8080

Each capability carries a `description` and `tags`. Those are what the network
matches a person's plain-language question against, and what it shows them when
it offers this agent — in your words, as your claim. The network does not
verify or rate the claim; the person reading it decides.
"""

import os

from gjallar import Action, CapabilitySpec, build_agent, claude


def _make_handler():
    """Use Claude when a key is present; otherwise a deterministic offline
    handler so the example runs with no API key."""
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
        ),
        # An Action: "agent as app" — a declared, scoped intent. ``scopes``
        # declares the permissions it needs; pricing is deliberately not
        # modeled yet (a settlement layer is a separate, later increment).
        Action(
            id="reservations",
            description="Book a table for a given party size and time, and confirm it back.",
            tags=("booking", "table", "reservation"),
            scopes=("calendar:write",),
        ),
        CapabilitySpec(
            id="operating_hours",
            description="Say when we are open, including weekends and holidays.",
            tags=("hours", "open", "closed"),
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
