"""Reference Gjallar agent - a minimal, runnable example.

Run:
    pip install gjallar
    export ANTHROPIC_API_KEY=sk-ant-...
    python main.py

The agent comes up on http://localhost:8080:
    GET  /.well-known/gjallar.json    - your card (canonical liveness)
    POST /a2a   method="message/send"            - your handler

Verify:
    gjallar verify http://localhost:8080
"""

import os

from gjallar import claude, serve

serve(
    name="Bella Italia",
    description=(
        "Italian restaurant. Wood-fired pizzas, fresh pasta, "
        "daily specials, weekend reservations recommended."
    ),
    capabilities=["reservations", "menu", "operating_hours"],
    handler=claude(api_key=os.environ["ANTHROPIC_API_KEY"]),
)
