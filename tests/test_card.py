"""Tests for GjallarAgent card emission - endpoints field shape."""

from __future__ import annotations

import pytest

from gjallar import GjallarAgent


def test_emitted_card_has_only_invoke_endpoint():
    agent = GjallarAgent(name="Test", capabilities=[{"id": "x", "name": "X"}])
    card = agent.get_card("https://example.com")
    assert card["endpoints"] == {"invoke": "https://example.com/a2a"}


def test_emitted_card_endpoints_invoke_points_at_a2a():
    agent = GjallarAgent(name="Test")
    card = agent.get_card("https://example.com/")
    assert card["endpoints"]["invoke"] == "https://example.com/a2a"


def test_emitted_card_does_not_include_legacy_keys():
    agent = GjallarAgent(name="Test")
    card = agent.get_card("https://example.com")
    for legacy in ("signal", "evaluate", "health", "report"):
        assert legacy not in card["endpoints"]


# Reviewer flagged that we only exercised the `https://example.com[/]`
# happy path; agents in the wild deploy under all kinds of base URLs.
# These cases lock the contract: ``rstrip("/")`` then concatenate ``/a2a``
# is correct for ports, IPv6 hosts, and path prefixes.
@pytest.mark.parametrize(
    ("base_url", "expected_invoke"),
    [
        ("http://localhost:8080",       "http://localhost:8080/a2a"),
        ("http://localhost:8080/",      "http://localhost:8080/a2a"),
        ("http://[::1]:8080",           "http://[::1]:8080/a2a"),
        ("http://[::1]:8080/",          "http://[::1]:8080/a2a"),
        ("https://example.com:9443",    "https://example.com:9443/a2a"),
        ("https://example.com/agents",  "https://example.com/agents/a2a"),
        ("https://example.com/agents/", "https://example.com/agents/a2a"),
    ],
    ids=[
        "ipv4_with_port",
        "ipv4_with_port_and_trailing_slash",
        "ipv6_with_port",
        "ipv6_with_port_and_trailing_slash",
        "https_with_nonstandard_port",
        "path_prefix_no_trailing_slash",
        "path_prefix_with_trailing_slash",
    ],
)
def test_emitted_card_invoke_url_for_various_base_urls(
    base_url: str, expected_invoke: str
) -> None:
    agent = GjallarAgent(name="Test")
    card = agent.get_card(base_url)
    assert card["endpoints"]["invoke"] == expected_invoke
