# Gjallar UI Framework — Increment 1 (SDK side) Implementation Plan

> **For agentic workers:** Use superpowers:executing-plans. Steps use checkbox (`- [ ]`) syntax.
> **Git policy (HARD):** This plan does **NOT** auto-commit. Stage changes only; the
> user authorizes every commit explicitly. Replace any "commit" instinct with "run the
> tests and report".

**Goal:** Give the SDK the authoring + wire surface for full-custom agent UI — a
developer declares a `CustomView`, the handler returns `ui.show(...)`, and the agent's
A2A reply carries a standards-shaped UI data part alongside a text fallback. **No action
round-trip, no rendering** (those are Increments 2 and the gjallar-web side).

**Architecture:** Mirror the proven `normalize_capabilities` seam. Views are declared on
`define_agent(views=[...])`, split into a card-shape list (emitted under `card["ui"]
["views"]`, additive) + a builder-local registry (the `CustomView` objects + bundle
hashes). The handler may return a `UIResponse`; it passes through `_wrap_handler` and
`OutputGuard` untouched (only its `.text` fallback is filtered), and `server.py`
serializes it into `parts[]` as a `text` part + a `data` part. The bundle bytes are
hashed deterministically and pinned into the card.

**Tech Stack:** Python 3.11, pydantic v2, FastAPI/Starlette `TestClient`, pytest, hashlib.

**Scope boundary (this repo only):** SDK authoring API, bundle hashing, card emission,
the A2A data part, handler-return plumbing, Seam-C guard test. **Cross-repo (NOT here):**
gjallar-api pinned-bundle storage/serving + ingest + `check_sdk_schema.py` contract #5;
gjallar-web double-iframe mount + attribution chrome. Those are flagged in Task 8.

**Proposed Seam-C card shape** (a `ui.views[]` entry; subject to gjallar-api alignment):
```json
{
  "id": "booking",
  "uri": "ui://did:web:bella.fly.dev/booking",
  "bundleHash": "sha256:…",
  "mimeType": "text/html;profile=mcp-app",
  "csp": {"connect": ["api.bella.com"], "resource": [], "frame": [], "base": []},
  "permissions": []
}
```

**Runtime A2A reply** (what `ui.show("booking", input=…)` becomes):
```json
{"parts": [
  {"kind": "text", "text": "Here is your booking panel."},
  {"kind": "data", "data": {"gjallarUi": {"view": "ui://…/booking", "input": {"date": "tonight"}}}}
]}
```

## File structure

- Create: `src/gjallar/ui.py` — `CSP`, `CustomView`, `UIResponse`, `show()`, `compute_bundle_hash()`, `normalize_views()`, `to_a2a_parts()`
- Modify: `src/gjallar/simple.py` — `build_agent(views=)`, `define_agent(views=)`, `_wrap_handler` pass-through
- Modify: `src/gjallar/agent.py` — store views, `get_card()` emits `ui.views`
- Modify: `src/gjallar/harness/guards.py` — `OutputGuard.apply` accepts `UIResponse`
- Modify: `src/gjallar/server.py` — assemble `parts[]` from a `UIResponse`
- Modify: `src/gjallar/__init__.py` — export `ui`, `CustomView`, `CSP`, `UIResponse`
- Test: `tests/test_ui.py` (units), `tests/test_ui_server.py` (TestClient e2e), additions to `tests/test_card.py`

---

### Task 1: `ui.py` core primitives + deterministic bundle hashing

**Files:** Create `src/gjallar/ui.py`; Test `tests/test_ui.py`

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_ui.py
from __future__ import annotations

import pytest

from gjallar.ui import CSP, CustomView, UIResponse, compute_bundle_hash, show


def test_csp_to_dict_has_four_keys():
    assert CSP(connect=("api.x.com",)).to_dict() == {
        "connect": ["api.x.com"], "resource": [], "frame": [], "base": []
    }


def test_show_returns_uiresponse():
    r = show("booking", input={"date": "tonight"}, text="panel")
    assert isinstance(r, UIResponse)
    assert r.view_id == "booking" and r.input == {"date": "tonight"} and r.text == "panel"


def test_bundle_hash_is_deterministic_and_content_sensitive(tmp_path):
    (tmp_path / "index.html").write_text("<h1>a</h1>")
    h1 = compute_bundle_hash(str(tmp_path))
    h2 = compute_bundle_hash(str(tmp_path))
    assert h1 == h2 and h1.startswith("sha256:")
    (tmp_path / "index.html").write_text("<h1>b</h1>")
    assert compute_bundle_hash(str(tmp_path)) != h1


def test_bundle_hash_rejects_non_directory(tmp_path):
    with pytest.raises(ValueError):
        compute_bundle_hash(str(tmp_path / "missing"))


def test_customview_is_frozen():
    v = CustomView(id="booking", bundle="ui/booking")
    with pytest.raises(Exception):
        v.id = "x"  # frozen dataclass
```

- [ ] **Step 2: Run to verify failure** — `.venv/bin/python -m pytest tests/test_ui.py -q` → FAIL (no module `gjallar.ui`).

- [ ] **Step 3: Implement `src/gjallar/ui.py`**

```python
"""Full-custom UI authoring surface (Seam C, Tier 2).

A developer declares a ``CustomView`` (a built static bundle + its CSP +
permissions); the handler returns ``ui.show(view_id, input=...)``. Views are split
like capabilities: a card-shape list (additive, on the card) + a builder-local
registry. Bundle bytes are hashed deterministically and pinned into the card so the
UI cannot silently change after review. The bundle targets the NEUTRAL MCP Apps
JSON-RPC bridge, which is what makes the same bytes portable to ChatGPT/Claude.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field, replace
from pathlib import Path

_MCP_APP_MIME = "text/html;profile=mcp-app"


@dataclass(frozen=True)
class CSP:
    """Per-view content-security allowlists. Empty = host default-deny."""

    connect: tuple[str, ...] = ()
    resource: tuple[str, ...] = ()
    frame: tuple[str, ...] = ()
    base: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return {
            "connect": list(self.connect),
            "resource": list(self.resource),
            "frame": list(self.frame),
            "base": list(self.base),
        }


@dataclass(frozen=True)
class CustomView:
    """A declared full-custom UI view: a directory of built static assets + its
    security envelope. ``bundle`` is a path; the SDK hashes it at build time."""

    id: str
    bundle: str
    csp: CSP = CSP()
    permissions: tuple[str, ...] = ()


@dataclass(frozen=True)
class UIResponse:
    """What ``ui.show(...)`` returns. Carries the view id (resolved to a uri at
    serialization), the input data, and a text fallback for non-Apps clients."""

    view_id: str
    input: dict = field(default_factory=dict)
    text: str = ""


def show(view_id: str, *, input: dict | None = None, text: str = "") -> UIResponse:
    """Return a UI reply for ``view_id``. ``text`` is the fallback shown to clients
    that cannot render UI (and the model-readable content)."""
    return UIResponse(view_id=view_id, input=dict(input or {}), text=text)


def compute_bundle_hash(bundle: str) -> str:
    """Deterministic content hash over a bundle directory. Order-independent of the
    filesystem walk (sorted), sensitive to relative path + bytes."""
    root = Path(bundle)
    if not root.is_dir():
        raise ValueError(f"bundle path is not a directory: {bundle!r}")
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if p.is_file():
            h.update(p.relative_to(root).as_posix().encode("utf-8"))
            h.update(b"\0")
            h.update(p.read_bytes())
            h.update(b"\0")
    return "sha256:" + h.hexdigest()


def _uri(namespace: str, view_id: str) -> str:
    return f"ui://{namespace}/{view_id}"


def normalize_views(views, *, namespace: str) -> tuple[list[dict], dict[str, CustomView]]:
    """Split declared views into ``(card_dicts, registry)``. Mirrors
    ``normalize_capabilities``. Hashes each bundle once, here."""
    card: list[dict] = []
    registry: dict[str, CustomView] = {}
    for v in views or []:
        if not isinstance(v, CustomView):
            raise TypeError(f"view must be a CustomView, got {type(v).__name__}")
        card.append(
            {
                "id": v.id,
                "uri": _uri(namespace, v.id),
                "bundleHash": compute_bundle_hash(v.bundle),
                "mimeType": _MCP_APP_MIME,
                "csp": v.csp.to_dict(),
                "permissions": list(v.permissions),
            }
        )
        registry[v.id] = v
    return card, registry


def to_a2a_parts(resp: UIResponse, *, uri: str) -> list[dict]:
    """Serialize a UIResponse into A2A artifact parts: a text fallback + a UI data
    part. The text part comes first so text-only clients read it naturally."""
    return [
        {"kind": "text", "text": resp.text},
        {"kind": "data", "data": {"gjallarUi": {"view": uri, "input": resp.input}}},
    ]
```

- [ ] **Step 4: Run to verify pass** — `.venv/bin/python -m pytest tests/test_ui.py -q` → PASS.

---

### Task 2: `normalize_views` + `to_a2a_parts` behavior

**Files:** Test `tests/test_ui.py` (append)

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_ui.py (append)
from gjallar.ui import normalize_views, to_a2a_parts


def test_normalize_views_card_shape(tmp_path):
    (tmp_path / "index.html").write_text("<h1>hi</h1>")
    views = [CustomView(id="booking", bundle=str(tmp_path),
                        csp=CSP(connect=("api.bella.com",)), permissions=("clipboardWrite",))]
    card, reg = normalize_views(views, namespace="did:web:bella.fly.dev")
    e = card[0]
    assert e["id"] == "booking"
    assert e["uri"] == "ui://did:web:bella.fly.dev/booking"
    assert e["mimeType"] == "text/html;profile=mcp-app"
    assert e["bundleHash"].startswith("sha256:")
    assert e["csp"]["connect"] == ["api.bella.com"]
    assert e["permissions"] == ["clipboardWrite"]
    assert "booking" in reg


def test_normalize_views_rejects_non_customview():
    with pytest.raises(TypeError):
        normalize_views(["booking"], namespace="ns")


def test_to_a2a_parts_text_then_data():
    parts = to_a2a_parts(show("booking", input={"x": 1}, text="hi"), uri="ui://ns/booking")
    assert parts[0] == {"kind": "text", "text": "hi"}
    assert parts[1]["kind"] == "data"
    assert parts[1]["data"]["gjallarUi"] == {"view": "ui://ns/booking", "input": {"x": 1}}
```

- [ ] **Step 2: Run** — `.venv/bin/python -m pytest tests/test_ui.py -q` → PASS (code already exists from Task 1; if a test reveals a gap, fix `ui.py`).

---

### Task 3: Thread `views` through `build_agent` / `define_agent` + store on the agent

**Files:** Modify `src/gjallar/agent.py`, `src/gjallar/simple.py`; Test `tests/test_card.py`

- [ ] **Step 1: Write the failing tests** (append to `tests/test_card.py`)

```python
# tests/test_card.py (append)
def test_define_agent_registers_views(tmp_path):
    from gjallar import define_agent
    from gjallar.ui import CustomView

    (tmp_path / "index.html").write_text("<h1>hi</h1>")
    agent = define_agent(
        name="Bella", brain=lambda m: "ok", public_url="https://bella.fly.dev",
        views=[CustomView(id="booking", bundle=str(tmp_path))],
    )
    assert agent.ui_views and agent.ui_views[0]["id"] == "booking"
    assert agent.ui_views[0]["uri"] == "ui://did:web:bella.fly.dev/booking"
    assert agent._ui_view_uris["booking"] == "ui://did:web:bella.fly.dev/booking"


def test_views_namespace_falls_back_to_agent_id(tmp_path):
    from gjallar import build_agent
    from gjallar.ui import CustomView

    (tmp_path / "index.html").write_text("x")
    agent = build_agent(name="Bella", handler=lambda m: "ok",
                        views=[CustomView(id="v", bundle=str(tmp_path))])
    assert agent.ui_views[0]["uri"] == f"ui://{agent.agent_id}/v"
```

- [ ] **Step 2: Run** — `.venv/bin/python -m pytest tests/test_card.py -q` → FAIL.

- [ ] **Step 3a: `agent.py` — add view attributes in `__init__`** (after `self._capability_specs = {}`):

```python
        # Full-custom UI views (Seam C). Card-shape list emitted under card["ui"];
        # registry of the CustomView objects; id->uri map for reply serialization.
        # Populated by build_agent via gjallar.ui.normalize_views.
        self.ui_views: list[dict] = []
        self._ui_view_registry: dict = {}
        self._ui_view_uris: dict[str, str] = {}
```

- [ ] **Step 3b: `simple.py build_agent` — accept + normalize `views`.** Add `views: list | None = None,` to the signature, and after `agent._harness_config = cfg` (before `agent.invoke(...)`):

```python
    # Full-custom UI views (Seam C). Namespace the ui:// uri off the agent's
    # did:web (from public_url) when present, else the stable agent_id.
    from gjallar.ui import normalize_views

    if cfg.public_url:
        from gjallar.signing import _did_web_from_url

        ui_namespace = _did_web_from_url(cfg.public_url)
    else:
        ui_namespace = agent.agent_id
    card_views, view_registry = normalize_views(views, namespace=ui_namespace)
    agent.ui_views = card_views
    agent._ui_view_registry = view_registry
    agent._ui_view_uris = {d["id"]: d["uri"] for d in card_views}
```

- [ ] **Step 3c: `simple.py define_agent` — surface `views`.** Add `views: list | None = None,` to the signature and pass `views=views` into the `build_agent(...)` call.

- [ ] **Step 4: Run** — `.venv/bin/python -m pytest tests/test_card.py -q` → PASS.

---

### Task 4: `get_card()` emits `ui.views` (additive; card unchanged when no views)

**Files:** Modify `src/gjallar/agent.py`; Test `tests/test_card.py`

- [ ] **Step 1: Write the failing tests** (append to `tests/test_card.py`)

```python
# tests/test_card.py (append)
def test_card_emits_ui_views(tmp_path):
    from gjallar import build_agent
    from gjallar.ui import CustomView

    (tmp_path / "index.html").write_text("x")
    card = build_agent(name="B", handler=lambda m: "ok",
                       views=[CustomView(id="v", bundle=str(tmp_path))]).get_card("https://x.com")
    assert card["ui"]["views"][0]["id"] == "v"


def test_card_without_views_has_no_ui_key():
    from gjallar import build_agent

    card = build_agent(name="B", handler=lambda m: "ok").get_card("https://x.com")
    assert "ui" not in card
```

- [ ] **Step 2: Run** — `.venv/bin/python -m pytest tests/test_card.py -q` → FAIL.

- [ ] **Step 3: `agent.py get_card` — emit `ui` additively.** Build the card dict as today, then before `return`:

```python
        card = {
            "gjallar": "1.0",
            # ... unchanged existing keys ...
        }
        # Seam C: full-custom UI views, additive. Absent when none declared so the
        # card stays byte-identical for non-UI agents.
        if self.ui_views:
            card["ui"] = {"views": self.ui_views}
        return card
```

(Refactor the current `return {…}` into `card = {…}` then the conditional + `return card`.)

- [ ] **Step 4: Run** — `.venv/bin/python -m pytest tests/test_card.py -q` → PASS.

---

### Task 5: Handler may return `UIResponse` — pass-through + serialization

**Files:** Modify `src/gjallar/simple.py`, `src/gjallar/harness/guards.py`, `src/gjallar/server.py`; Test `tests/test_ui_server.py`

- [ ] **Step 1: Write the failing e2e test**

```python
# tests/test_ui_server.py
from __future__ import annotations

from starlette.testclient import TestClient

from gjallar import build_agent, ui
from gjallar.ui import CustomView


def _client(tmp_path):
    (tmp_path / "index.html").write_text("<h1>panel</h1>")
    agent = build_agent(
        name="Bella", handler=lambda m: ui.show("booking", input={"date": "tonight"}, text="here"),
        views=[CustomView(id="booking", bundle=str(tmp_path))],
        signature_mode="open",
    )
    return TestClient(agent.create_app())


def test_message_send_emits_ui_data_part(tmp_path):
    client = _client(tmp_path)
    body = {"jsonrpc": "2.0", "id": 1, "method": "message/send",
            "params": {"message": {"parts": [{"kind": "text", "text": "book"}]}}}
    parts = client.post("/a2a", json=body).json()["result"]["artifacts"][0]["parts"]
    kinds = [p["kind"] for p in parts]
    assert "text" in kinds and "data" in kinds
    data = next(p for p in parts if p["kind"] == "data")["data"]["gjallarUi"]
    assert data["view"] == f"ui://{client_agent_id(client)}/booking" or data["view"].startswith("ui://")
    assert data["input"] == {"date": "tonight"}


def client_agent_id(client):  # helper: read the agent id off the card
    return client.get("/.well-known/gjallar.json").json()["agent_id"]


def test_string_handler_still_text_only(tmp_path):
    agent = build_agent(name="B", handler=lambda m: "plain", signature_mode="open")
    client = TestClient(agent.create_app())
    body = {"jsonrpc": "2.0", "id": 1, "method": "message/send",
            "params": {"message": {"parts": [{"kind": "text", "text": "hi"}]}}}
    parts = client.post("/a2a", json=body).json()["result"]["artifacts"][0]["parts"]
    assert parts == [{"kind": "text", "text": "plain"}]
```

- [ ] **Step 2: Run** — `.venv/bin/python -m pytest tests/test_ui_server.py -q` → FAIL (UIResponse gets str-coerced / no data part).

- [ ] **Step 3a: `simple.py _wrap_handler` — pass `UIResponse` through.** Replace the coercion tail of `_adapter`:

```python
        from gjallar.ui import UIResponse

        if isinstance(result, UIResponse):
            return result
        if not isinstance(result, str):
            result = str(result)
        return result
```

- [ ] **Step 3b: `harness/guards.py OutputGuard` — filter only the text of a UIResponse.**

```python
class OutputGuard:
    def __init__(self, cfg: HarnessConfig) -> None:
        self.cfg = cfg

    def apply(self, reply):
        from gjallar.ui import UIResponse

        if isinstance(reply, UIResponse):
            from dataclasses import replace

            return replace(reply, text=self._filter(reply.text))
        return self._filter(reply)

    def _filter(self, reply: str) -> str:
        for f in self.cfg.output_filters:
            reply = f(reply)
        cap = self.cfg.max_output_bytes
        if cap is not None:
            encoded = reply.encode("utf-8")
            if len(encoded) > cap:
                reply = encoded[:cap].decode("utf-8", errors="ignore")
        return reply
```

- [ ] **Step 3c: `server.py _handle_message_send` — assemble parts from a UIResponse.** Replace the reply handling (the `response_text = agent._pipeline().run(...)` result usage and the final `artifacts` block):

```python
        reply = agent._pipeline().run(
            message=text, session=session, client_ip=client_ip,
            gjallar_meta=gjallar_meta, request_id=request_id, is_eval=is_eval,
        )
        # ... keep the existing except/finally blocks unchanged ...

        from gjallar.ui import UIResponse, to_a2a_parts

        if isinstance(reply, UIResponse):
            uri = agent._ui_view_uris.get(reply.view_id)
            if uri is None:
                logger.warning("ui.show referenced unregistered view %r req=%s",
                               reply.view_id, request_id)
                parts = [{"kind": "text", "text": reply.text}]
            else:
                parts = to_a2a_parts(reply, uri=uri)
            reply_len = len(reply.text)
        else:
            parts = [{"kind": "text", "text": reply}]
            reply_len = len(reply)

        logger.info(
            "==> replied to %s | task=%s intent=%s elapsed=%dms len=%d",
            "GJALLAR NETWORK" if gjallar_meta else "caller",
            session.task_id[:8], _intent, int((time.perf_counter() - _t0) * 1000), reply_len,
        )
        return JSONResponse({
            "jsonrpc": "2.0", "id": rpc_id,
            "result": {"taskId": session.task_id, "status": {"state": "completed"},
                       "artifacts": [{"parts": parts}]},
        })
```

Also update `_handle_direct_message`: after `response_text = agent._pipeline().run(...)`, coerce a UIResponse to its text for the flat shape:

```python
        from gjallar.ui import UIResponse

        if isinstance(response_text, UIResponse):
            response_text = response_text.text
```

- [ ] **Step 4: Run** — `.venv/bin/python -m pytest tests/test_ui_server.py -q` → PASS.

---

### Task 6: Exports + Seam-C guard test

**Files:** Modify `src/gjallar/__init__.py`; Test `tests/test_card.py`

- [ ] **Step 1: Write the failing tests** (append to `tests/test_card.py`)

```python
# tests/test_card.py (append)
def test_ui_exports_available():
    import gjallar
    from gjallar import ui

    assert hasattr(gjallar, "CustomView") and hasattr(gjallar, "CSP")
    assert hasattr(ui, "show")


def test_views_do_not_leak_into_capabilities(tmp_path):
    from gjallar import build_agent
    from gjallar.ui import CustomView

    (tmp_path / "i.html").write_text("x")
    card = build_agent(name="B", handler=lambda m: "ok", capabilities=["menu"],
                       views=[CustomView(id="booking", bundle=str(tmp_path))]).get_card("https://x.com")
    assert [c["id"] for c in card["capabilities"]] == ["menu"]
    assert card["ui"]["views"][0]["id"] == "booking"


def test_seam_c_view_card_keys_are_stable(tmp_path):
    """Seam-C contract guard (mirrors what gjallar-api check #5 will assert)."""
    from gjallar import build_agent
    from gjallar.ui import CustomView

    (tmp_path / "i.html").write_text("x")
    e = build_agent(name="B", handler=lambda m: "ok",
                    views=[CustomView(id="v", bundle=str(tmp_path))]).get_card("https://x.com")["ui"]["views"][0]
    assert set(e) == {"id", "uri", "bundleHash", "mimeType", "csp", "permissions"}
    assert set(e["csp"]) == {"connect", "resource", "frame", "base"}
```

- [ ] **Step 2: Run** — `.venv/bin/python -m pytest tests/test_card.py -q` → FAIL on exports.

- [ ] **Step 3: `__init__.py` — export the UI surface.** Add the import and `__all__` entries:

```python
from gjallar import history, ui
# ...
from gjallar.ui import CSP, CustomView, UIResponse
```

Add to `__all__` (a new "Full-custom UI (Seam C)" group): `"ui"`, `"CustomView"`, `"CSP"`, `"UIResponse"`.

- [ ] **Step 4: Run** — `.venv/bin/python -m pytest tests/test_card.py -q` → PASS.

---

### Task 7: Full suite + lint (no regressions)

- [ ] **Step 1:** `.venv/bin/python -m pytest tests/ -q` → all prior tests + new ones green.
- [ ] **Step 2:** `.venv/bin/ruff check src/gjallar/ui.py src/gjallar/simple.py src/gjallar/agent.py src/gjallar/server.py src/gjallar/harness/guards.py` → clean.
- [ ] **Step 3:** Confirm the byte-identical card guards (`test_rich_capability_card_is_byte_identical_to_plain`, `test_unpriced_agent_card_unchanged`, `test_card_without_views_has_no_ui_key`) still pass — proves the change is additive.

---

### Task 8: CHANGELOG + cross-repo coordination notes (docs only)

**Files:** Modify `CHANGELOG.md`; reference `gjallar-api` COORDINATION (no edit here)

- [ ] **Step 1:** Add a `## [0.17.0] - Unreleased` CHANGELOG entry: "Seam C (UI) — SDK
  side: `gjallar.ui` (`CustomView`, `CSP`, `ui.show`, bundle hashing); `define_agent(views=)`;
  card emits additive `ui.views`; handler may return `UIResponse` → A2A text + data part.
  No rendering/action round-trip yet (Increment 2 + gjallar-web)."
- [ ] **Step 2:** Write a short "Seam C — cross-repo TODO" note in the spec's coordination
  section listing the gjallar-api items (pinned-bundle storage + serving on the sandbox
  origin, ingest of `card.ui.views`, `check_sdk_schema.py` contract #5) and the gjallar-web
  items (double-iframe mount, attribution chrome, neutral-bridge host adapter). **Do not
  edit the sibling repos.**
- [ ] **Step 3:** Do **NOT** bump `__version__`, tag, or publish. Report the staged diff
  and stop — the user authorizes commit/version/publish explicitly.

---

## Self-review

- **Spec coverage:** authoring API ✅ (T1), bundle hashing ✅ (T1), A2A data part ✅
  (T1/T5), card emission ✅ (T4), handler plumbing ✅ (T5), contract-#5 local guard ✅
  (T6). Rendering, pinned-bundle serving, action bridge → out of scope (later increments),
  flagged (T8).
- **Type consistency:** `UIResponse.view_id` (str) used uniformly; `normalize_views`
  returns `(list[dict], dict[str, CustomView])`; `_ui_view_uris` is `dict[str,str]`.
- **Additivity:** `get_card` emits `ui` only when views exist → existing byte-identical
  guards hold (T7 Step 3).
- **No placeholders:** every step has concrete code + exact commands.
