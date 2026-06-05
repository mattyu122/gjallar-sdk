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

The SDK is the **source of truth** for the wire models. The `gjall-api` backend installs
the published `gjall` package and runs a contract check (`Capability` ↔ `GjallCapability`).
Changing `Capability`'s fields is a coordinated change: bump the SDK, then bump the pin
in `gjall-api` and update its server model.

## Release

Tag `v*` → `.github/workflows/publish-gjall.yml` builds, tests the wheel, and publishes
to PyPI via OIDC Trusted Publishing (no stored tokens). See `PUBLISHING.md`.

## Git policy

Never `git commit`, `git push`, or otherwise publish without an explicit request from the
user. Local edits and staging are fine.
