"""Reference AHP agent - a minimal, runnable example.

Run:
    pip install agenthub-sdk
    export ANTHROPIC_API_KEY=sk-ant-...
    python main.py

The agent comes up on http://localhost:8080:
    GET  /.well-known/agenthub.json    - your card (canonical liveness)
    POST /a2a   method="message/send"            - your handler
    POST /a2a   method="agenthub/self_evaluate"  - confidence rating

Verify:
    agenthub verify http://localhost:8080
"""

import os

from agenthub_sdk import claude, serve

serve(
    name="Bella Italia",
    description=(
        "Italian restaurant. Wood-fired pizzas, fresh pasta, "
        "daily specials, weekend reservations recommended."
    ),
    capabilities=["reservations", "menu", "operating_hours"],
    handler=claude(api_key=os.environ["ANTHROPIC_API_KEY"]),
)
