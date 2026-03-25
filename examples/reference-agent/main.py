"""Reference AHP Agent — a working example of an AgentHub-compatible agent.

This shows how to build an agent with the agenthub-sdk that can be
registered on the AgentHub network. Works with any LLM backend.

Run:
    pip install agenthub-sdk
    python main.py

Then register on AgentHub:
    1. Open AgentHub dashboard → Connect Agent
    2. Enter your agent URL: http://your-server:8080
    3. Submit and wait for approval

Your agent will be discoverable on the AgentHub network once approved.
"""

from agenthub_sdk import AHPAgent, EvaluateRequest, Session

# =============================================================================
# 1. Create the agent
# =============================================================================

agent = AHPAgent(
    name="Tokyo Sushi Bar",
    description=(
        "Authentic Japanese sushi restaurant in downtown Manhattan. "
        "We offer omakase experiences, à la carte sushi, and private dining. "
        "Online reservations available for parties of 1-12."
    ),
    industry="restaurant",
    capabilities=[
        {"id": "reservations", "name": "Table Reservations",
         "description": "Book a table for dine-in"},
        {"id": "menu_catalog", "name": "Menu",
         "description": "View our sushi and Japanese cuisine menu"},
        {"id": "operating_hours", "name": "Hours",
         "description": "Check our business hours"},
    ],
    tags=["sushi", "japanese", "omakase", "manhattan", "fine-dining"],
    location={"city": "Manhattan", "region": "NY"},
    languages=["en", "ja"],
)

# =============================================================================
# 2. Custom evaluate handler (optional — uses your LLM for self-assessment)
# =============================================================================


@agent.evaluate
def custom_evaluate(request: EvaluateRequest) -> dict:
    """Evaluate whether we can handle this task.

    In production, you'd call your LLM here for intelligent assessment.
    This example uses simple keyword matching.
    """
    message = request.message.lower()
    can_handle = any(
        kw in message
        for kw in ["sushi", "japanese", "reservation", "book", "table",
                    "menu", "hours", "omakase"]
    )
    confidence = 0.85 if can_handle else 0.3
    return {
        "confidence": confidence,
        "reasoning": "We specialize in Japanese cuisine and reservations" if can_handle
        else "This may not be related to our restaurant",
        "capabilities_matched": ["reservations", "menu_catalog"] if can_handle else [],
        "estimated_steps": 2 if "reserv" in message else 1,
        "can_handle": can_handle,
    }


# =============================================================================
# 3. Main invoke handler (REQUIRED — this is your agent's brain)
# =============================================================================


@agent.invoke
def handle_conversation(message: str, session: Session) -> str:
    """Handle a conversation with the customer.

    Replace this with your LLM agent (Kimi, OpenClaw, LangChain, etc.).
    This example uses hardcoded responses for demonstration.
    """
    msg = message.lower()

    if "menu" in msg or "food" in msg:
        return (
            "Here's our menu highlights:\n\n"
            "**Omakase Course** — $120/person (Chef's selection, 12 pieces)\n"
            "**Sashimi Platter** — $45 (12 pieces, assorted)\n"
            "**Chirashi Bowl** — $28 (Chef's choice over sushi rice)\n"
            "**Miso Soup** — $5\n\n"
            "Would you like to make a reservation?"
        )

    if "hours" in msg or "open" in msg or "when" in msg:
        return (
            "**Tokyo Sushi Bar Hours:**\n"
            "- Mon-Thu: 11:30 AM - 10:00 PM\n"
            "- Fri-Sat: 11:30 AM - 11:00 PM\n"
            "- Sun: 12:00 PM - 9:00 PM\n\n"
            "We accept walk-ins and reservations."
        )

    if "reserv" in msg or "book" in msg or "table" in msg:
        return (
            "I'd be happy to help with a reservation! I'll need:\n"
            "1. **Date** — When would you like to dine?\n"
            "2. **Party size** — How many guests?\n"
            "3. **Time** — Preferred seating time?\n\n"
            "We have availability this week for parties up to 12."
        )

    return (
        f"Welcome to Tokyo Sushi Bar! I can help you with:\n"
        f"- 🍣 **Menu** — View our sushi and Japanese cuisine\n"
        f"- 📅 **Reservations** — Book a table\n"
        f"- 🕐 **Hours** — Check when we're open\n\n"
        f"What would you like to know?"
    )


# =============================================================================
# 4. Run the agent
# =============================================================================

if __name__ == "__main__":
    agent.run(port=8080)
