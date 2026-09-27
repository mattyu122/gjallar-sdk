# Repository split — Gjallar monorepo → polyrepo

This repo (`gjallar-sdk`) was split out of the Gjallar monorepo (`agenthubweb`) using
`git filter-repo`, preserving commit history for every path that touched the SDK.
It was cut from the pushed checkpoint commit `81efd1f` (committed + pushed to GitLab
*before* any split surgery, so the pre-split state stays recoverable independent of
the rewritten history).

## The three repos

| Repo | Surface | Visibility |
|------|---------|------------|
| `gjallar-sdk` (this) | Python SDK (`gjallar` on PyPI) + TypeScript SDK (`typescript/`) + examples + protocol docs (`docs/guides`, `docs/protocols`) | private repo, **public** PyPI and npm packages |
| `gjallar-api` | FastAPI backend: orchestrator, broadcast, registry, trust, A2A routing, migrations | private |
| `gjallar-web` | Vite/React SPA | private |

The surfaces were already code-decoupled in the monorepo (no cross-imports). The only
coupling is the **SDK↔server contract**: `gjallar-api`'s `scripts/check_sdk_schema.py`
validates the server's `GjallarCapability` against this SDK's `Capability` by importing
the **published `gjallar` package** (pinned), so there is no live cross-repo path.

## Verified at split time
- 389 tests pass: `uv venv --python 3.11 && uv pip install -e ".[dev]" && .venv/bin/python -m pytest -q`

## Migration status

Content migration is **complete and byte-verified**: all 57 SDK files from the
monorepo (`packages/gjall/` → repo root)
are present with identical git blob hashes at the split base. No monorepo commit
after `81efd1f` touched the SDK, so nothing is stranded upstream.

One thing the split dropped and has since been restored:

- **CI test gate** — the monorepo's `sdk-python` job (pytest on push/PR) was not
  carried over, leaving the published package gated only by `publish-gjallar.yml`
  on `v*` tags. Restored as `.github/workflows/ci.yml`.

## Known follow-ups
- **Lint gate** — done: ruff is pinned exactly in the `dev` extra, the drifted findings are
  cleared, and `ruff check` + `ruff format --check` gate both `.gitlab-ci.yml` (`python:lint`)
  and `.github/workflows/ci.yml`. `gjallar-api` still carries the same debt.
- Two tests (`test_auth`, `test_telemetry` 0600-mode assertions) fail on Windows — `os.chmod`
  only toggles the read-only bit on NTFS. They pass on the Linux CI runner.
- `[project.urls] Repository` still points at `github.com/mattyu122/agentstore`, which was
  unwritable at split time; the live remote is GitLab.
