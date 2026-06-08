# gjall SDK — Project Instructions

The Python SDK for building Gjall Protocol agents. Published to PyPI as **`gjall`**.
This repo was split out of the Gjall monorepo (backend + frontend live in `gjall-api`
and `gjall-web`).

## Layout

```
src/gjall/              the library (serve, CLI `gjall`, provider adapters, models)
tests/                  389 hermetic tests  →  pytest tests/ -q
examples/reference-agent/   minimal runnable agent
mock_agent.py           local AHP stub for protocol testing
docs/guides/            how to build + publish an agent
docs/protocols/         A2A / Gjall / MCP protocol details
legacy/typescript/      ARCHIVED pre-0.8 TS SDK — do not use
```

## Local dev

```bash
uv venv --python 3.11
uv pip install -e ".[dev]"
.venv/bin/python -m pytest tests/ -q
```

## SDK ↔ server contract

> **These three repos (`gjall-api`, `gjall-web`, `gjall-sdk`) are ONE project.**
> The full seam map + per-change checklist lives in **`gjall-api/COORDINATION.md`**
> (this is "Seam B").

The SDK is the **source of truth** for the wire shapes external agents implement.
The `gjall-api` backend installs the *published* `gjall` package (pinned in its
`pyproject.toml`) and runs `scripts/check_sdk_schema.py` in CI, which verifies **four**
contracts against the real shipped artifact:

1. `Capability` fields ⊆ server `GjallCapability`
2. the card this SDK **builds** (`build_agent(...).get_card()`) is **ingestible** by the server (incl. `endpoints.invoke`)
3. the `message/send` envelope the server **builds** is **parseable** by this SDK (`parts[].text`, `message.contextId/taskId`, `intent="self_evaluate"` dispatch)
4. the self-eval JSON operators emit is **parseable** by the server

Any change to those wire shapes is a coordinated, multi-step change:
**bump + publish the SDK → bump the pin in `gjall-api` → update its server
model/handler → the contract check must pass.** An SDK edit is *not* live to the
backend until it's published and re-pinned. See the publish-and-pin sequence in
`COORDINATION.md` and the release steps in `PUBLISHING.md`.

## Release

Tag `v*` → `.github/workflows/publish-gjall.yml` builds, tests the wheel, and publishes
to PyPI via OIDC Trusted Publishing (no stored tokens). See `PUBLISHING.md`.

## Git policy

Never `git commit`, `git push`, or otherwise publish without an explicit request from the
user. Local edits and staging are fine.
