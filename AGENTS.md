# gjallar SDK — Project Instructions

SDKs for building Gjallar Protocol agents, in **two languages that must stay wire-identical**:

| Package | Registry | Source | Status |
|---|---|---|---|
| `gjallar` | PyPI | `src/gjallar/` | **source of truth** for every wire shape |
| `gjallar-sdk` | npm | `typescript/` | port of the published Python release |

> ## 🔒 THE ONE RULE: never change one SDK alone
>
> **Every change to `src/gjallar/` (pip) MUST land in `typescript/` (npm) in the
> SAME change, and both publish together at the SAME version number.** A
> Python-side edit is NOT done until the TypeScript side matches. This is not a
> nice-to-have: an agent built on npm and one built on pip must be
> indistinguishable to the network, and drift is invisible until it breaks a
> real operator in production.
>
> A change is complete only when **all** of these are true:
> 1. ported into `typescript/` (+ `typescript/DESIGN.md` if the contract moved)
> 2. tests mirrored — whatever the Python suite locks, vitest locks
> 3. **both** versions bumped to the same number (`pyproject.toml` +
>    `src/gjallar/__init__.py` · `typescript/package.json` +
>    `typescript/src/index.ts`'s `VERSION`), then `npm install
>    --package-lock-only` in `typescript/` so `package-lock.json`'s two
>    `version` fields follow. Nothing else updates them: no test or gate reads
>    that field, so a stale lockfile disagrees with `package.json` silently and
>    stays wrong for releases at a time
> 4. both changelogs updated
> 5. `typescript/scripts/cross_check.py` passes (plus `pytest tests/ -q` and
>    `cd typescript && npx tsc --noEmit && npx vitest run`)
> 6. **both** tags pushed: `vX.Y.Z` (PyPI) and `ts-vX.Y.Z` (npm)
>
> Ecosystem details SHOULD be adapted (`npm install` not `pip install`, JS
> frameworks in `wrap`, async instead of threadpool). Wire shapes, guard
> defaults, error envelopes, and security posture must NEVER differ. Any
> accepted deviation goes in `typescript/DESIGN.md` → "Accepted deviations"
> with its reason; an undocumented deviation is a bug.
>
> Same rule in reverse and cross-repo: a wire change originating in
> `gjallar-api` (Seam B) must land in BOTH SDKs before anything can rely on it.

This repo was split out of the Gjallar monorepo (backend + frontend live in `gjallar-api`
and `gjallar-web`).

## Layout

```
src/gjallar/            the Python library (serve, CLI `gjallar`, provider adapters, models)
tests/                  hermetic Python tests  →  pytest tests/ -q
typescript/             the npm package `gjallar-sdk` (TS port; see typescript/DESIGN.md)
examples/reference-agent/   minimal runnable agent
mock_agent.py           local Gjallar-protocol stub for protocol testing
docs/README.md          the docs hub — start here, it indexes the rest
docs/glossary.md        one definition per term; the tie-breaker when two docs disagree
docs/guides/            how to build + publish an agent
docs/protocols/         A2A / Gjallar / MCP protocol details
```

## Local dev

```bash
# Python
uv venv --python 3.11
uv pip install -e ".[dev]"
.venv/bin/python -m pytest tests/ -q

# TypeScript / npm
cd typescript && npm ci && npm run typecheck && npm test && npm run build
```

`npm test` is `vitest run`, `npm run typecheck` is `tsc --noEmit`, and
`npm run build` is `tsc -p tsconfig.build.json` — those three are the only
scripts in `typescript/package.json`.

## Python ↔ TypeScript parity

The Python source is ground truth; `typescript/DESIGN.md` is the porting contract
(module map, pinned wire details, accepted deviations). **Any change to a wire shape,
guard default, or error envelope must land in BOTH SDKs.**

The gate is `typescript/scripts/cross_check.py` — it runs a real strict-mode Node
agent against the real gjallar-api signer and the *published* Python wheel, proving
card deep-equality (incl. uuid5 `agent_id`), signed-envelope acceptance, and
unsigned/replay rejection. Run it from the `gjallar-api` repo (it needs that venv):

```bash
cd ../gjallar-api && SUPABASE_URL=https://stub.supabase.co SUPABASE_SERVICE_KEY=stub \
  OPENAI_API_KEY=stub ANTHROPIC_API_KEY=stub \
  .venv/bin/python ../gjallar-sdk/typescript/scripts/cross_check.py
```

## SDK ↔ server contract

> **These three repos (`gjallar-api`, `gjallar-web`, `gjallar-sdk`) are ONE project.**
> The full seam map + per-change checklist lives in **`gjallar-api/COORDINATION.md`**
> (this is "Seam B").

The SDK is the **source of truth** for the wire shapes external agents implement.
The `gjallar-api` backend installs the *published* `gjallar` package (pinned in its
`pyproject.toml`) and runs `scripts/check_sdk_schema.py` in CI, which verifies **five**
contracts against the real shipped artifact:

1. `Capability` fields ⊆ server `GjallarCapability`
2. the card this SDK **builds** (`build_agent(...).get_card()`) is **ingestible** by the server (incl. `endpoints.invoke`)
3. the `message/send` envelope the server **builds** is **parseable** by this SDK (`parts[].text`, `message.contextId/taskId`, `intent="self_evaluate"` dispatch)
4. the self-eval JSON operators emit is **parseable** by the server
5. **strict signatures** — the server SIGNS every outbound `message/send` (task
   invoke, self-eval broadcast, registration probe); a strict-mode SDK agent
   must ACCEPT the signed envelope and REJECT unsigned/replayed ones. Dormant
   (auto-skipped) while a pre-harness (< 0.14) SDK is pinned, so a green run
   does not by itself prove this contract was exercised — check the pin.

Any change to those wire shapes is a coordinated, multi-step change:
**bump + publish the SDK → bump the pin in `gjallar-api` → update its server
model/handler → the contract check must pass.** An SDK edit is *not* live to the
backend until it's published and re-pinned. See the publish-and-pin sequence in
`COORDINATION.md` and the release steps in `PUBLISHING.md`.

## Release

Apply [gjallar-sdk-release](docs/skills/gjallar-sdk-release/SKILL.md) whenever
publishing or completing a production SDK release. Every release must include
an operator email and a detailed console Notifications notice, including routine
fixes; both channels use the same release content. Publication alone is
not workflow completion. Track notification failures and unknown outcomes
explicitly. This standing email instruction does not authorize commits, pushes,
package publication, or agent deployment. The skill is a procedure, not a
background mailer; unattended delivery still needs an email provider and CI wiring.

Every future reviewed release record requires a release-specific
`coding_agent_prompt` shown in both channels. Keep the developer-facing
`skills/gjallar-agent/SKILL.md` upgrade workflow current and its npm copy identical.
The developer skill is separate from the maintainer release workflow; its
installer refreshes from the installed package, never a remote latest copy.

Two disjoint tag namespaces, both OIDC Trusted Publishing (no stored tokens):

| Tag | Pipeline | Publishes |
|---|---|---|
| `v*` (e.g. `v0.16.1`) | `.github/workflows/publish-gjallar.yml` | the wheel → PyPI |
| `ts-v*` (e.g. `ts-v0.16.1`) | **`.gitlab-ci.yml`** (GitLab) / `.github/workflows/publish-gjallar-npm.yml` (mirror) | `gjallar-sdk` → npm (with provenance) |

Each pipeline gates on its own tests and refuses to publish when the tag and the
package version disagree. See `PUBLISHING.md` (Python) and `typescript/README.md` (npm).

> ⚠️ **Know which remote you tag.** This repo's home is **GitLab**
> (`gitlab.com/agentstore/gjallar-sdk`); `github` is a mirror. GitHub Actions
> workflows only run on the github remote, `.gitlab-ci.yml` only on GitLab. npm's
> trusted publisher must be configured for **one** provider — the one you tag on.
> Wire the npm publisher to GitLab CI/CD (Namespace `agentstore`, Project
> `gjallar-sdk`, CI file `.gitlab-ci.yml`, Environment `npm`) unless you move the
> release flow to the mirror.
>
> ⚠️ npm has **no "pending publisher"** flow: `gjallar-sdk` must be published once
> with a classic token before a trusted publisher can be configured at all.

## Git policy

Never `git commit`, `git push`, or otherwise publish without an explicit request from the
user. Local edits and staging are fine.
