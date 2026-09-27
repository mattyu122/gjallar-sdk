"""Tests for handler decorators.

As of 0.8.0, the only user-facing decorator is ``@agent.invoke``. The
previously-deprecated ``@agent.signal`` / ``@agent.evaluate`` /
``@agent.report`` decorators (and their ``@agent.on_*`` aliases) were
removed in 0.8.0 — signal is server-side, self-eval is auto-handled via
the eval-prompt-through-message/send pattern, and outcome reports are
recorded silently by Gjallar.
"""

from __future__ import annotations

import warnings

import pytest

from gjallar import GjallarAgent


def test_at_agent_invoke_does_not_warn():
    """@agent.invoke is the canonical handler decorator — no deprecation
    noise when an operator uses it."""
    agent = GjallarAgent(name="Test")
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)

        @agent.invoke
        def my_handler(message, ctx):
            return "ok"


def test_at_agent_on_invoke_legacy_shape_still_works():
    """@agent.on_invoke supports the (InvokeRequest) -> InvokeResponse
    signature for older agents. Still alive in 0.8.0 because it's a
    distinct shape, not a deprecation of a server-side concept."""
    from gjallar.models import AgentContext, InvokeRequest, InvokeResponse

    agent = GjallarAgent(name="Test")

    @agent.on_invoke
    def my_handler(req: InvokeRequest) -> InvokeResponse:
        return InvokeResponse(response=f"got: {req.message}")

    result = agent.handle_invoke("hello", AgentContext(context_id="s1", task_id="t1"))
    assert result == "got: hello"


@pytest.mark.parametrize(
    "removed_attr", ["signal", "evaluate", "report", "on_signal", "on_evaluate", "on_report"]
)
def test_removed_decorators_no_longer_exist(removed_attr):
    """Regression: these were deprecated in 0.4.0 and removed in 0.8.0.
    Accessing them on a fresh GjallarAgent must raise AttributeError so users
    on old code get a clear error instead of silent no-op behavior."""
    agent = GjallarAgent(name="Test")
    assert not hasattr(agent, removed_attr), (
        f"{removed_attr!r} was removed in 0.8.0 — see CHANGELOG and "
        f"docs/protocols/GJALLAR-spec.md for the migration path"
    )
