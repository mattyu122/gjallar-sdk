# Repository split — Gjall monorepo → polyrepo

This repo (`gjall-sdk`) was split out of the Gjall monorepo (`agenthubweb`) using
`git filter-repo`, preserving commit history for every path that touched the SDK.
It was cut from the pushed checkpoint commit `81efd1f` (committed + pushed to GitLab
*before* any split surgery, so the pre-split state stays recoverable independent of
the rewritten history).

## The three repos

| Repo | Surface | Visibility |
|------|---------|------------|
| `gjall-sdk` (this) | Python SDK (`gjall` on PyPI) + examples + protocol docs (`docs/guides`, `docs/protocols`) + archived TS SDK (`legacy/`) | private repo, **public** PyPI package |
| `gjall-api` | FastAPI backend: orchestrator, broadcast, registry, trust, A2A routing, migrations | private |
| `gjall-web` | Vite/React SPA | private |

The surfaces were already code-decoupled in the monorepo (no cross-imports). The only
coupling is the **SDK↔server contract**: `gjall-api`'s `scripts/check_sdk_schema.py`
validates the server's `GjallCapability` against this SDK's `Capability` by importing
the **published `gjall` package** (pinned), so there is no live cross-repo path.

## Verified at split time
- 389 tests pass: `uv venv --python 3.11 && uv pip install -e ".[dev]" && .venv/bin/python -m pytest -q`

## Publishing this repo (no remote yet)
```bash
git remote add origin <your-private-repo-url>
git push -u origin main
```
Note: at split time `github.com/mattyu122/agentstore` returned 403 (no write access);
GitLab was writable. Push where you have write access.

## Known follow-ups
- `legacy/typescript/` is the archived pre-0.8 TS SDK (see `legacy/typescript/ARCHIVED.md`) — not published.
