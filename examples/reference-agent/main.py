"""Reference Gjall agent - a minimal, runnable example.

Run:
    pip install gjall
    export ANTHROPIC_API_KEY=sk-ant-...
    python main.py

The agent comes up on http://localhost:8080:
    GET  /.well-known/gjall.json    - your card (canonical liveness)
    POST /a2a   method="message/send"            - your handler
    POST /a2a   method="agenthub/self_evaluate"  - confidence rating

Verify:
    gjall verify http://localhost:8080
"""

import os

from gjall import claude, serve

serve(
    name="Bella Italia",
    description=(
        "Italian restaurant. Wood-fired pizzas, fresh pasta, "
        "daily specials, weekend reservations recommended."
    ),
    capabilities=["reservations", "menu", "operating_hours"],
    handler=claude(api_key=os.environ["ANTHROPIC_API_KEY"]),
)
